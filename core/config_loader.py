"""Write deployment config, pack values and generated calendars into raw_config.

dbt reads mappings from these tables, so the SQL models stay identical across
deployments. Tables are created once and truncated on every load, so dbt views
that depend on them are never dropped.
"""

from __future__ import annotations

import json

import psycopg

from core.calendars import build_calendars, calendar_id_for, calendar_rows
from core.definitions import Deployment, load_metrics, load_pack

CONFIG_DDL = [
    """CREATE TABLE IF NOT EXISTS raw_config.deployment_info (
         deployment text PRIMARY KEY, display_name text, pack text NOT NULL,
         spec_version text, loaded_at timestamptz NOT NULL DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS raw_config.pack_values (
         enum_name text NOT NULL, value text NOT NULL, sort_order integer NOT NULL,
         PRIMARY KEY (enum_name, value))""",
    """CREATE TABLE IF NOT EXISTS raw_config.settings (
         key text PRIMARY KEY, value text NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS raw_config.capabilities (
         name text PRIMARY KEY, enabled boolean NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS raw_config.priority_map (
         source text NOT NULL, source_value text NOT NULL, priority text NOT NULL,
         PRIMARY KEY (source, source_value))""",
    """CREATE TABLE IF NOT EXISTS raw_config.status_map (
         source_state_type text PRIMARY KEY, status text NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS raw_config.category_map (
         source_value text PRIMARY KEY, category text NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS raw_config.zammad_users (
         role text PRIMARY KEY, login text NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS raw_config.contract_calendars (
         contract_number text PRIMARY KEY, calendar_id text NOT NULL,
         subdivision text NOT NULL, clause_ref text)""",
    """CREATE TABLE IF NOT EXISTS raw_config.calendars (
         calendar_id text PRIMARY KEY, name text NOT NULL, timezone text NOT NULL,
         country text, subdivision text, business_hours jsonb NOT NULL, generated_by text NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS raw_config.calendar_holidays (
         calendar_id text NOT NULL, holiday_date date NOT NULL, name text NOT NULL,
         PRIMARY KEY (calendar_id, holiday_date))""",
    """CREATE TABLE IF NOT EXISTS raw_config.metrics (
         metric_id text PRIMARY KEY, version text NOT NULL, label text NOT NULL,
         unit text NOT NULL, model text NOT NULL, scope text NOT NULL, formula text NOT NULL,
         definition text NOT NULL, definition_source text NOT NULL, caveats jsonb NOT NULL)""",
]

TABLES_IN_LOAD_ORDER = [
    "deployment_info", "pack_values", "settings", "capabilities", "priority_map", "status_map",
    "category_map", "zammad_users", "contract_calendars", "calendars", "calendar_holidays",
    "metrics",
]


def _insert(cur: psycopg.Cursor, table: str, columns: list[str], rows: list[tuple]) -> None:
    if not rows:
        return
    cols = ", ".join(columns)
    marks = ", ".join(["%s"] * len(columns))
    cur.executemany(f"INSERT INTO raw_config.{table} ({cols}) VALUES ({marks})", rows)


def load_config(conn: psycopg.Connection, dep: Deployment) -> dict[str, int]:
    raw = dep.raw
    pack = load_pack(raw["pack"])
    cal_cfg = raw["calendars"]

    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS raw_config")
        for ddl in CONFIG_DDL:
            cur.execute(ddl)
        cur.execute("TRUNCATE " + ", ".join(f"raw_config.{t}" for t in TABLES_IN_LOAD_ORDER))

        _insert(cur, "deployment_info", ["deployment", "display_name", "pack", "spec_version"],
                [(dep.name, raw.get("display_name"), pack["pack"], str(pack.get("spec_version")))])
        _insert(cur, "pack_values", ["enum_name", "value", "sort_order"],
                [(enum, v, i) for enum, vals in pack["values"].items() for i, v in enumerate(vals)])
        _insert(cur, "settings", ["key", "value"],
                [(k, str(v)) for k, v in (raw.get("settings") or {}).items()])
        _insert(cur, "capabilities", ["name", "enabled"],
                [(k, bool(v)) for k, v in (raw.get("capabilities") or {}).items()])
        _insert(cur, "priority_map", ["source", "source_value", "priority"],
                [(src, str(sv), p) for src, m in (raw.get("priority_map") or {}).items() for sv, p in m.items()])
        _insert(cur, "status_map", ["source_state_type", "status"],
                list((raw.get("status_map") or {}).items()))
        _insert(cur, "category_map", ["source_value", "category"],
                list((raw.get("category_map") or {}).items()))
        _insert(cur, "zammad_users", ["role", "login"],
                list((raw.get("zammad_users") or {}).items()))

        contract_cals = raw.get("contract_calendars") or {}
        _insert(cur, "contract_calendars", ["contract_number", "calendar_id", "subdivision", "clause_ref"],
                [(num, calendar_id_for(cal_cfg["id_prefix"], c["subdivision"]), c["subdivision"],
                  c.get("clause_ref")) for num, c in contract_cals.items()])

        # Subdivisions: every one named by a contract, plus those found by the
        # configured query (e.g. building cantons, already loaded into raw_*).
        subdivisions = {c["subdivision"] for c in contract_cals.values()}
        if cal_cfg.get("subdivisions_query"):
            cur.execute(cal_cfg["subdivisions_query"])
            subdivisions |= {r[0] for r in cur.fetchall() if r[0]}
        cal_rows, hol_rows = calendar_rows(build_calendars(cal_cfg, subdivisions))
        _insert(cur, "calendars", ["calendar_id", "name", "timezone", "country", "subdivision",
                                   "business_hours", "generated_by"], cal_rows)
        _insert(cur, "calendar_holidays", ["calendar_id", "holiday_date", "name"], hol_rows)

        # Governed metrics of the pack (trust receipts), definitions resolved from settings.
        metrics = load_metrics(pack["pack"], {k: str(v) for k, v in (raw.get("settings") or {}).items()})
        _insert(cur, "metrics", ["metric_id", "version", "label", "unit", "model", "scope", "formula",
                                 "definition", "definition_source", "caveats"],
                [(m["metric_id"], m["version"], m["label"], m["unit"], m["model"], m["scope"],
                  m["formula"], m["definition"], m["definition_source"], json.dumps(m["caveats"]))
                 for m in metrics])

        counts = {}
        for t in TABLES_IN_LOAD_ORDER:
            cur.execute(f"SELECT count(*) FROM raw_config.{t}")
            counts[t] = cur.fetchone()[0]
    return counts
