"""Loading and validating deployment, connector and pack definitions.

Kept free of database code so that scripts/export_snapshot.py can use it on the
host with only PyYAML installed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

# Raw column types allowed in connector definitions, and how Postgres reports
# them back through format_type(). Keeping the list short keeps the raw layer simple.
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


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    expr: str | None = None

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
    key: str
    connector: Connector
    snapshot: dict[str, Any] = field(default_factory=dict)

    @property
    def raw_schema(self) -> str:
        return f"raw_{self.key}"


@dataclass
class Deployment:
    name: str
    path: Path
    raw: dict[str, Any]
    sources: dict[str, Source]

    @property
    def default_snapshot_dir(self) -> Path:
        return self.path / "snapshot"

    def placeholders(self) -> dict[str, str]:
        """Values for {placeholders} in connector `where` clauses."""
        logins = list((self.raw.get("zammad_users") or {}).values())
        return {"zammad_user_logins": ", ".join(sql_literal(v) for v in logins) or "NULL"}


def sql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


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


METRIC_UNITS = {"count", "ratio", "usd", "chf", "minutes", "hours"}
METRIC_SCOPES = {"sla", "work_orders", "automation"}


def load_metrics(pack: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
    """The pack's governed metrics (packs/<pack>/metrics.yaml), definitions resolved.

    A metric's definition is either its own text or the value of a deployment
    setting (the contract's wording). A missing setting is a config error, so a
    receipt can never show an empty definition.
    """
    path = REPO_ROOT / "packs" / pack / "metrics.yaml"
    if not path.is_file():
        return []
    data = _read_yaml(path).get("metrics") or {}
    out = []
    for metric_id, m in data.items():
        where = f"{path.name}: metric {metric_id}"
        for key in ("version", "label", "unit", "model", "scope", "formula"):
            if not m.get(key):
                raise ConfigError(f"{where}: missing {key}")
        if not re.fullmatch(r"\d+\.\d+\.\d+", str(m["version"])):
            raise ConfigError(f"{where}: version must look like 1.0.0")
        if m["unit"] not in METRIC_UNITS:
            raise ConfigError(f"{where}: unit must be one of {sorted(METRIC_UNITS)}")
        if m["scope"] not in METRIC_SCOPES:
            raise ConfigError(f"{where}: scope must be one of {sorted(METRIC_SCOPES)}")
        if bool(m.get("definition")) == bool(m.get("definition_setting")):
            raise ConfigError(f"{where}: give exactly one of definition, definition_setting")
        definition = m.get("definition")
        if m.get("definition_setting"):
            definition = settings.get(m["definition_setting"])
            if not definition:
                raise ConfigError(f"{where}: deployment setting {m['definition_setting']!r} is missing")
        out.append({"metric_id": metric_id, "version": str(m["version"]), "label": m["label"],
                    "unit": m["unit"], "model": m["model"], "scope": m["scope"],
                    "formula": " ".join(str(m["formula"]).split()),
                    "definition": " ".join(str(definition).split()),
                    "definition_source": (f"setting {m['definition_setting']}"
                                          if m.get("definition_setting") else "metrics.yaml"),
                    "caveats": [" ".join(str(c).split()) for c in (m.get("caveats") or [])]})
    return out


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
    raw = dep.raw
    pack = load_pack(raw.get("pack", ""))
    values = pack["values"]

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


def build_export_query(table: Table, placeholders: dict[str, str]) -> str:
    """SELECT used on the source to produce the raw CSV for one table."""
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
    cols = ",\n  ".join(f"{quote_ident(c.name)} {c.pg_type}" for c in table.columns)
    pk = ", ".join(quote_ident(k) for k in table.primary_key)
    return (f"CREATE TABLE IF NOT EXISTS {quote_ident(schema)}.{quote_ident(table.name)} (\n"
            f"  {cols},\n  PRIMARY KEY ({pk})\n)")
