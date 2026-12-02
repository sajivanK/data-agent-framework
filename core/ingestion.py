"""Load a snapshot (CSV files + manifest) into raw_<source> schemas.

Guarantees:
- every file matches the checksum and row count in its manifest
- every CSV header matches the connector definition exactly
- raw tables have the declared columns and types; drift fails the load
  unless --recreate is given
- primary keys are enforced, so duplicate rows fail the load
- everything runs in the caller's transaction: a failed load changes nothing
- every load records whether the snapshot was synthetic (ops.load_runs.synthetic),
  so any number downstream can say if it came from real operations
"""

from __future__ import annotations

import csv
import uuid
from datetime import datetime
from pathlib import Path

import psycopg

from core.definitions import Deployment, RAW_TYPES, Table, build_raw_ddl, quote_ident
from core.manifest import read_manifest, sha256_file


class LoadError(Exception):
    pass


OPS_DDL = """
CREATE TABLE IF NOT EXISTS ops.load_runs (
  load_run_id          uuid        NOT NULL,
  deployment           text        NOT NULL,
  source               text        NOT NULL,
  table_name           text        NOT NULL,
  row_count            bigint      NOT NULL,
  file_sha256          text        NOT NULL,
  snapshot_exported_at timestamptz,
  loaded_at            timestamptz NOT NULL DEFAULT now(),
  synthetic            boolean,
  PRIMARY KEY (load_run_id, source, table_name)
)
"""
# Added in M1 step 6d. Rows loaded before that keep NULL: "not recorded", never a guess.
OPS_MIGRATIONS = [
    "ALTER TABLE ops.load_runs ADD COLUMN IF NOT EXISTS synthetic boolean",
]


def _existing_columns(cur: psycopg.Cursor, schema: str, table: str) -> list[tuple[str, str]] | None:
    cur.execute(
        """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod)
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
        """,
        (schema, table),
    )
    rows = cur.fetchall()
    return rows or None


def _ensure_table(cur: psycopg.Cursor, schema: str, table: Table, recreate: bool) -> None:
    expected = [(c.name, RAW_TYPES[c.type]) for c in table.columns]
    existing = _existing_columns(cur, schema, table.name)
    if existing is not None and existing != expected:
        if not recreate:
            raise LoadError(
                f"{schema}.{table.name} does not match the connector definition.\n"
                f"  in database: {existing}\n  expected:    {expected}\n"
                f"Run the load with --recreate to rebuild raw tables (dependent dbt views are "
                f"dropped and rebuilt by the next dbt run).")
        cur.execute(f"DROP TABLE {quote_ident(schema)}.{quote_ident(table.name)} CASCADE")
    cur.execute(build_raw_ddl(schema, table))


def _read_header(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as f:
        header = next(csv.reader(f), None)
    if not header:
        raise LoadError(f"{path}: empty file, expected a CSV header")
    return header


def load_snapshot(conn: psycopg.Connection, dep: Deployment, snapshot_dir: Path,
                  recreate: bool = False) -> uuid.UUID:
    manifest = read_manifest(snapshot_dir)
    if manifest.get("deployment") != dep.name:
        raise LoadError(f"Snapshot is for deployment {manifest.get('deployment')!r}, not {dep.name!r}")
    exported_at = datetime.fromisoformat(manifest["exported_at"]) if manifest.get("exported_at") else None
    synthetic = manifest.get("synthetic", False)
    if not isinstance(synthetic, bool):
        raise LoadError(f"manifest 'synthetic' must be true or false, got {synthetic!r}")
    if synthetic:
        gen = manifest.get("generator", {})
        print(f"  SYNTHETIC snapshot (generator seed {gen.get('seed')}, reference export "
              f"{gen.get('reference_exported_at')}). Numbers from this load are not real operations.")
    else:
        print(f"  Real export of {manifest.get('exported_at')}")

    run_id = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(OPS_DDL)
        for statement in OPS_MIGRATIONS:
            cur.execute(statement)
        for key, source in dep.sources.items():
            m_tables = (manifest.get("sources", {}).get(key) or {}).get("tables")
            if m_tables is None:
                raise LoadError(f"Manifest has no entry for source {key!r}")
            missing = set(source.connector.tables) - set(m_tables)
            if missing:
                raise LoadError(f"Snapshot for {key!r} is missing tables: {sorted(missing)}")

            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {quote_ident(source.raw_schema)}")
            for tname, table in source.connector.tables.items():
                entry = m_tables[tname]
                path = snapshot_dir / entry["file"]
                if not path.is_file():
                    raise LoadError(f"Missing file {path}")
                digest = sha256_file(path)
                if digest != entry["sha256"]:
                    raise LoadError(f"{path}: checksum does not match manifest (file changed after export?)")

                header = _read_header(path)
                if sorted(header) != sorted(table.column_names) or len(header) != len(set(header)):
                    raise LoadError(f"{path}: header {header} does not match connector columns "
                                    f"{table.column_names}")

                _ensure_table(cur, source.raw_schema, table, recreate)
                target = f"{quote_ident(source.raw_schema)}.{quote_ident(tname)}"
                cur.execute(f"TRUNCATE {target}")
                cols = ", ".join(quote_ident(h) for h in header)
                with path.open("rb") as f, cur.copy(
                        f"COPY {target} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true)") as copy:
                    for chunk in iter(lambda: f.read(1 << 16), b""):
                        copy.write(chunk)

                cur.execute(f"SELECT count(*) FROM {target}")
                loaded = cur.fetchone()[0]
                if loaded != entry["rows"]:
                    raise LoadError(f"{target}: loaded {loaded} rows, manifest says {entry['rows']}")

                cur.execute(
                    "INSERT INTO ops.load_runs (load_run_id, deployment, source, table_name, row_count, "
                    "file_sha256, snapshot_exported_at, synthetic) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (run_id, dep.name, key, tname, loaded, digest, exported_at, synthetic),
                )
                print(f"  {target:<45} {loaded:>7} rows")
    return run_id