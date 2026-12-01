"""Load a snapshot (CSV files + manifest) into raw_<source> schemas.

Everything runs in the caller's transaction: a failed load changes nothing.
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
  PRIMARY KEY (load_run_id, source, table_name)
)
"""


def _existing_columns(cur: psycopg.Cursor, schema: str, table: str) -> list[tuple[str, str]] | None:
    """Column names and types of a table as Postgres sees them, or None if it doesn't exist."""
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
    """Create the raw table if missing. If it exists with a different shape, stop (or rebuild with --recreate)."""
    expected = [(c.name, RAW_TYPES[c.type]) for c in table.columns]
    existing = _existing_columns(cur, schema, table.name)
    if existing is not None and existing != expected:
        if not recreate:
            raise LoadError(
                f"{schema}.{table.name} does not match the connector definition.\n"
                f"  in database: {existing}\n  expected:    {expected}\n"
                f"Run the load with --recreate to rebuild raw tables.")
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

    run_id = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(OPS_DDL)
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

                # Guarantee 1: the file is exactly what the export wrote.
                digest = sha256_file(path)
                if digest != entry["sha256"]:
                    raise LoadError(f"{path}: checksum does not match manifest (file changed after export?)")

                # Guarantee 2: the columns are exactly the connector's columns.
                header = _read_header(path)
                if sorted(header) != sorted(table.column_names) or len(header) != len(set(header)):
                    raise LoadError(f"{path}: header {header} does not match connector columns "
                                    f"{table.column_names}")

                # Guarantee 3: the raw table has the declared shape.
                _ensure_table(cur, source.raw_schema, table, recreate)

                # Replace the contents. COPY streams the file straight into Postgres.
                target = f"{quote_ident(source.raw_schema)}.{quote_ident(tname)}"
                cur.execute(f"TRUNCATE {target}")
                cols = ", ".join(quote_ident(h) for h in header)
                with path.open("rb") as f, cur.copy(
                        f"COPY {target} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true)") as copy:
                    for chunk in iter(lambda: f.read(1 << 16), b""):
                        copy.write(chunk)
                # Guarantee 4 happens inside COPY: a duplicate primary key raises an error here.

                # The database must now hold exactly the rows the manifest promised.
                cur.execute(f"SELECT count(*) FROM {target}")
                loaded = cur.fetchone()[0]
                if loaded != entry["rows"]:
                    raise LoadError(f"{target}: loaded {loaded} rows, manifest says {entry['rows']}")

                cur.execute(
                    "INSERT INTO ops.load_runs (load_run_id, deployment, source, table_name, row_count, "
                    "file_sha256, snapshot_exported_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (run_id, dep.name, key, tname, loaded, digest, exported_at),
                )
                print(f"  {source.raw_schema}.{tname:<30} {loaded:>7} rows")
    return run_id