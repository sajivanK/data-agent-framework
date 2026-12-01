"""Loading and validating deployment, connector and pack definitions.

No database code here, so the export script can use it on the host
with only PyYAML installed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# The repo root, worked out from this file's location, so every path works
# no matter which folder you run a command from.
REPO_ROOT = Path(__file__).resolve().parent.parent

# Allowed raw column types, and how Postgres reports each one back.
# The loader (Step 8) uses the second value to detect if a table's shape changed.
RAW_TYPES = {
    "bigint": "bigint",
    "integer": "integer",
    "real": "real",
    "numeric": "numeric",
    "text": "text",
    "text[]": "text[]",
    "boolean": "boolean",
    "date": "date",
    "timestamp": "timestamp without time zone",
    "timestamptz": "timestamp with time zone",
    "jsonb": "jsonb",
}


class ConfigError(Exception):
    """A definition file is missing, malformed or inconsistent."""


# ---------- The objects the YAML files turn into ----------

@dataclass(frozen=True)
class Column:
    name: str
    type: str
    expr: str | None = None     # SELECT expression on the source, if not just the name

    @property
    def pg_type(self) -> str:
        return RAW_TYPES[self.type]


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    source_table: str | None = None
    where: str | None = None
    source_query: str | None = None

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]


@dataclass(frozen=True)
class Connector:
    name: str
    tables: dict[str, Table]


@dataclass
class Source:
    key: str                     # e.g. "zammad", from deployment.yaml
    connector: Connector
    snapshot: dict[str, Any] = field(default_factory=dict)

    @property
    def raw_schema(self) -> str:
        return f"raw_{self.key}"


@dataclass
class Deployment:
    name: str
    path: Path
    raw: dict[str, Any]          # the full deployment.yaml, for settings and mappings
    sources: dict[str, Source]

    @property
    def default_snapshot_dir(self) -> Path:
        return self.path / "snapshot"

    def placeholders(self) -> dict[str, str]:
        """Values for {placeholders} in connector `where` clauses."""
        logins = list((self.raw.get("zammad_users") or {}).values())
        return {"zammad_user_logins": ", ".join(sql_literal(v) for v in logins) or "NULL"}


# ---------- Small SQL helpers ----------

def sql_literal(value: str) -> str:
    """'O'Brien' -> 'O''Brien'. A quote inside a value can never break the SQL."""
    return "'" + str(value).replace("'", "''") + "'"


def quote_ident(name: str) -> str:
    """A table or column name in double quotes, safe even for names like `type` or `from`."""
    return '"' + name.replace('"', '""') + '"'


# ---------- Reading files ----------

def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"File not found: {path}")
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    return data


def load_connector(name: str) -> Connector:
    path = REPO_ROOT / "connectors" / name / "tables.yaml"
    data = _read_yaml(path)
    tables: dict[str, Table] = {}
    for tname, tdef in (data.get("tables") or {}).items():
        cols = []
        for c in tdef.get("columns") or []:
            ctype = c.get("type")
            if ctype not in RAW_TYPES:
                raise ConfigError(f"{path}: {tname}.{c.get('name')}: unsupported type {ctype!r}")
            cols.append(Column(name=c["name"], type=ctype, expr=c.get("expr")))
        if not cols:
            raise ConfigError(f"{path}: table {tname} has no columns")
        pk = tuple(tdef.get("primary_key") or ())
        missing = [k for k in pk if k not in {c.name for c in cols}]
        if not pk or missing:
            raise ConfigError(f"{path}: table {tname} needs a primary_key made of its columns")
        tables[tname] = Table(
            name=tname,
            columns=tuple(cols),
            primary_key=pk,
            source_table=tdef.get("source_table"),
            where=tdef.get("where"),
            source_query=tdef.get("source_query"),
        )
    return Connector(name=data.get("connector", name), tables=tables)


def load_pack(name: str) -> dict[str, Any]:
    data = _read_yaml(REPO_ROOT / "packs" / name / "pack.yaml")
    if not isinstance(data.get("values"), dict):
        raise ConfigError(f"pack {name}: missing `values`")
    return data


def load_deployment(name: str) -> Deployment:
    path = REPO_ROOT / "deployments" / name
    raw = _read_yaml(path / "deployment.yaml")
    if raw.get("deployment") != name:
        raise ConfigError(f"{path / 'deployment.yaml'}: `deployment` must be {name!r}")
    sources = {}
    for key, sdef in (raw.get("sources") or {}).items():
        if not key.isidentifier() or key.lower() != key:
            raise ConfigError(f"source key {key!r} must be lower-case letters, digits and underscores")
        sources[key] = Source(key=key, connector=load_connector(sdef["connector"]),
                              snapshot=sdef.get("snapshot") or {})
    if not sources:
        raise ConfigError(f"deployment {name}: no sources defined")
    dep = Deployment(name=name, path=path, raw=raw, sources=sources)
    _validate_deployment(dep)
    return dep


def _validate_deployment(dep: Deployment) -> None:
    """Your Step 6 check, now built in: every mapping must point into the pack."""
    raw = dep.raw
    values = load_pack(raw.get("pack", ""))["values"]

    def check_in(kind: str, items: dict[str, Any], allowed_key: str) -> None:
        allowed = set(values[allowed_key])
        bad = {k: v for k, v in items.items() if v not in allowed}
        if bad:
            raise ConfigError(f"{kind}: values not in pack `{allowed_key}`: {bad}")

    for src, mapping in (raw.get("priority_map") or {}).items():
        check_in(f"priority_map.{src}", mapping, "priority")
    check_in("status_map", raw.get("status_map") or {}, "status")
    check_in("category_map", raw.get("category_map") or {}, "category")

    cal = raw.get("calendars") or {}
    for key in ("country", "timezone", "id_prefix", "years", "business_hours"):
        if key not in cal:
            raise ConfigError(f"calendars.{key} is required")
    days = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
    if set(cal["business_hours"]) != days:
        raise ConfigError("calendars.business_hours must list mon..sun (use [] for closed days)")
    for contract, cdef in (raw.get("contract_calendars") or {}).items():
        if not isinstance(cdef, dict) or not cdef.get("subdivision"):
            raise ConfigError(f"contract_calendars.{contract}: subdivision is required")


# ---------- Building SQL ----------

def build_export_query(table: Table, placeholders: dict[str, str]) -> str:
    """The SELECT run on the source to produce one table's CSV.

    ORDER BY the primary key: the same data always gives the same file,
    so the checksum only changes when the data really changes.
    """
    select = ", ".join(f"{c.expr or quote_ident(c.name)} AS {quote_ident(c.name)}" for c in table.columns)
    order = ", ".join(quote_ident(k) for k in table.primary_key)
    if table.source_query:
        inner = table.source_query.format(**placeholders)
        cols = ", ".join(quote_ident(c.name) for c in table.columns)
        return f"SELECT {cols} FROM ({inner}) AS q ORDER BY {order}"
    sql = f"SELECT {select} FROM {quote_ident(table.source_table or table.name)}"
    if table.where:
        sql += f" WHERE {table.where.format(**placeholders)}"
    return f"{sql} ORDER BY {order}"


def build_raw_ddl(schema: str, table: Table) -> str:
    """CREATE TABLE for the raw copy (used by the loader in Step 8)."""
    cols = ",\n  ".join(f"{quote_ident(c.name)} {c.pg_type}" for c in table.columns)
    pk = ", ".join(quote_ident(k) for k in table.primary_key)
    return (f"CREATE TABLE IF NOT EXISTS {quote_ident(schema)}.{quote_ident(table.name)} (\n"
            f"  {cols},\n  PRIMARY KEY ({pk})\n)")