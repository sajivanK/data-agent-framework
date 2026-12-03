"""get_metric: one governed number (or a small table of them) with its trust receipt.

The model never writes SQL. It names a metric, filters, a period and a grouping;
this module checks every one against the catalog, resolves the user's words to
values in the data, assembles SQL from reviewed parts only, runs it read-only and
returns the result together with the metric's trust receipt.

    user words  ->  catalog check  ->  SQL from reviewed parts  ->  numbers + receipt

What can enter SQL text: the relation, columns and expressions of the catalog
(reviewed files) and the time grains. What cannot: anything the user typed. Filter
values and dates are always query parameters.

A blocked receipt withholds the values: the answer says why instead of a number.
"""

from __future__ import annotations

import difflib
from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from psycopg import sql
from psycopg.rows import dict_row

from core.semantic.catalog import TIME_GRAINS, Catalog, Dimension, Metric, normalize
from core.semantic.periods import Period, PeriodError, parse_period

SWISS = ZoneInfo("Europe/Zurich")
MAX_GROUP_BY = 2
GRAIN_FORMAT = {"day": "YYYY-MM-DD", "week": 'IYYY-"W"IW', "month": "YYYY-MM",
                "quarter": 'YYYY-"Q"Q', "year": "YYYY"}
RECEIPT_FIELDS = ("status", "summary", "blocking_reasons", "data_as_of", "synthetic", "freshness",
                  "checks", "checks_passed", "checks_warned", "checks_failed", "limits", "known_limits",
                  "definition", "definition_source", "version")


class SemanticError(ValueError):
    """The request cannot be answered as asked. Carries what would be valid."""

    def __init__(self, code: str, message: str, allowed: list | None = None):
        super().__init__(message)
        self.code, self.message, self.allowed = code, message, allowed or []

    def as_dict(self) -> dict:
        return {"error": self.code, "message": self.message, "allowed": self.allowed}


# ---------------------------------------------------------------------------
# Resolving the user's words
# ---------------------------------------------------------------------------

def resolve_metric(catalog: Catalog, text: str) -> Metric:
    key = normalize(text)
    if key in catalog.metric_aliases:
        return catalog.metrics[catalog.metric_aliases[key]]
    close = difflib.get_close_matches(key, list(catalog.metric_aliases), n=5, cutoff=0.6)
    suggestions = sorted({catalog.metric_aliases[c] for c in close})
    raise SemanticError("unknown_metric", f"No governed metric matches {text!r}.",
                        suggestions or sorted(catalog.metrics))


def dimension_values(conn, catalog: Catalog, table_key: str, dim: Dimension) -> dict[str, str | None]:
    """Values of a dimension in the data, with their labels."""
    table = catalog.tables[table_key]
    label = sql.Identifier(dim.label_column) if dim.label_column else sql.SQL("null")
    q = sql.SQL("select distinct {col}::text, {label}::text from {rel} where {col} is not null order by 1").format(
        col=sql.Identifier(dim.column), label=label, rel=sql.Identifier(*table.relation.split(".")))
    with conn.cursor() as cur:
        cur.execute(q)
        return {v: lab for v, lab in cur.fetchall()}


def resolve_value(catalog: Catalog, dim: Dimension, text: str, known: dict[str, str | None]) -> str:
    """One user value to a value of the dimension. Exact (code, label, vocabulary)
    first, then a unique whole-word match in a label (e.g. 'Seeblick')."""
    key = normalize(text)
    for value, label in known.items():
        if key == normalize(value) or (label and key == normalize(label)):
            return value
    aliases = catalog.value_aliases.get(dim.name, {})
    if key in aliases:
        target = aliases[key]
        if target not in known:
            # A vocabulary entry pointing at a value the data does not have is a
            # configuration error; answering 0 would hide it.
            raise SemanticError("unknown_value",
                                f"{text!r} means {dim.name} {target!r} in the vocabulary, which has no "
                                "records here (check the vocabulary).",
                                [f"{v} ({lab})" if lab else v for v, lab in known.items()][:40])
        return target
    words = [v for v, lab in known.items()
             if f" {key} " in f" {normalize(lab or '')} " or f" {key} " in f" {normalize(v)} "]
    if len(words) == 1:
        return words[0]
    listed = [f"{v} ({lab})" if lab else v for v, lab in known.items()]
    if len(words) > 1:
        raise SemanticError("ambiguous_value", f"{text!r} matches several {dim.name} values.",
                            [f"{v} ({known[v]})" if known[v] else v for v in words])
    raise SemanticError("unknown_value", f"No {dim.name} matches {text!r}.", listed[:40])


# ---------------------------------------------------------------------------
# The query
# ---------------------------------------------------------------------------

def _receipt(conn, metric: Metric) -> dict:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("select * from verification.trust_receipts where metric_id = %s", (metric.id,))
        row = cur.fetchone()
    if row is None:
        raise SemanticError("no_receipt", f"Metric {metric.id} has no trust receipt: run dbt build first.")
    if row["version"] != metric.version:
        raise SemanticError(
            "catalog_out_of_date",
            f"metrics.yaml has {metric.id} v{metric.version}, the loaded config v{row['version']}. "
            "Load the deployment again and run dbt build.")
    return row


def _number(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() and abs(value) < 10**15 else float(value)
    return value


def _display(metric: Metric, value) -> str | None:
    if value is None:
        return None
    if metric.is_ratio:
        return f"{value * 100:.1f}%"
    if metric.unit == "usd":
        return f"{value:.4f} USD"
    return f"{value:,}".replace(",", "'") if isinstance(value, int) else f"{value:.2f}"


class _Selection:
    """A metric, its receipt, and the WHERE clause for the user's filters and period."""

    def __init__(self, conn, catalog: Catalog, metric: str, filters: dict | None, period: str | None):
        m = resolve_metric(catalog, metric)
        self.metric, self.table = m, catalog.table_of(m)
        self.receipt = _receipt(conn, m)
        as_of = self.receipt["data_as_of"]
        self.as_of = as_of
        self.reference_date = as_of.astimezone(SWISS).date() if as_of else datetime.now(SWISS).date()

        self.period: Period | None = None
        if period:
            if m.kind == "snapshot":
                raise SemanticError("period_not_applicable",
                                    f"{m.id} is a snapshot at the data's as-of time "
                                    f"({as_of}); it takes no period.")
            try:
                self.period = parse_period(period, self.reference_date)
            except PeriodError as e:
                raise SemanticError("bad_period", str(e),
                                    ["2026", "2026-Q3", "2026-10", "2026-W14", "2026-10-05", "2026-03..2026-05",
                                     "last_month", "last_quarter", "this_year", "year_to_date",
                                     "last_30_days"]) from e

        self.filters = []
        for dim_name, raw in (filters or {}).items():
            if dim_name not in self.table.dimensions:
                raise SemanticError("unknown_dimension", f"{m.id} cannot be filtered by {dim_name!r}.",
                                    list(self.table.dimensions))
            dim = catalog.dimensions[dim_name]
            known = dimension_values(conn, catalog, m.table, dim)
            # {"not": value or [values]} excludes instead of selecting (M5.3), so "the
            # rate without the always-escalated categories" is a governed number too.
            exclude = isinstance(raw, dict)
            if exclude:
                if set(raw) != {"not"}:
                    raise SemanticError("bad_filter",
                                        f"Filter {dim_name!r}: give a value, a list of values, or "
                                        '{"not": value or list} to exclude.')
                raw = raw["not"]
            texts = raw if isinstance(raw, list) else [raw]
            if not texts:
                raise SemanticError("bad_filter", f"Filter {dim_name!r} has no values.")
            values = [resolve_value(catalog, dim, str(t), known) for t in texts]
            self.filters.append({"dimension": dim_name, "exclude": exclude, "asked": texts, "values": values,
                                 "labels": [known.get(v) for v in values]})

        self.relation = sql.Identifier(*self.table.relation.split("."))
        self.local_time = sql.SQL("({} at time zone 'Europe/Zurich')").format(sql.Identifier(self.table.time_column))
        self.params: dict = {}
        self.where = [sql.SQL("({})").format(sql.SQL(m.population))]
        for i, f in enumerate(self.filters):
            col = sql.Identifier(catalog.dimensions[f["dimension"]].column)
            if f["exclude"]:
                # Records without a value are kept: they are not one of the excluded values.
                self.where.append(sql.SQL("({c} is null or not ({c}::text = any({p})))").format(
                    c=col, p=sql.Placeholder(f"f{i}")))
            else:
                self.where.append(sql.SQL("{}::text = any({})").format(col, sql.Placeholder(f"f{i}")))
            self.params[f"f{i}"] = f["values"]
        if self.period:
            self.where.append(sql.SQL("{t} >= {s} and {t} < {e}").format(
                t=self.local_time, s=sql.Placeholder("period_start"), e=sql.Placeholder("period_end")))
            self.params["period_start"] = datetime.combine(self.period.start, time())
            self.params["period_end"] = datetime.combine(self.period.end, time())

    @property
    def blocked(self) -> bool:
        return self.receipt["status"] == "blocked"

    def describe_period(self) -> dict | None:
        p = self.period
        return ({"asked": p.text, "start": p.start.isoformat(), "end": p.last_day.isoformat(),
                 "describe": p.describe()} if p else None)

    def receipt_summary(self) -> dict:
        return {k: (v.isoformat() if hasattr(v, "isoformat") else v)
                for k, v in self.receipt.items() if k in RECEIPT_FIELDS}

    def shown_params(self) -> dict:
        return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in self.params.items()}


def get_metric(conn, catalog: Catalog, metric: str, filters: dict | None = None,
               period: str | None = None, group_by: list[str] | str | None = None) -> dict:
    """Compute one governed metric. Raises SemanticError for anything not answerable."""
    sel = _Selection(conn, catalog, metric, filters, period)
    m, table = sel.metric, sel.table
    notes: list[str] = []

    # Group by ----------------------------------------------------------------
    groups = [group_by] if isinstance(group_by, str) else list(group_by or [])
    if len(groups) > MAX_GROUP_BY:
        raise SemanticError("too_many_groups", f"Group by at most {MAX_GROUP_BY} dimensions.")
    allowed_groups = list(table.dimensions) + ([] if m.kind == "snapshot" else sorted(TIME_GRAINS))
    for g in groups:
        if g in TIME_GRAINS and m.kind == "snapshot":
            raise SemanticError("time_grain_not_applicable",
                                f"{m.id} is a snapshot; it cannot be grouped by {g}.", allowed_groups)
        if g not in allowed_groups:
            raise SemanticError("unknown_dimension", f"{m.id} cannot be grouped by {g!r}.", allowed_groups)

    rel, local_time, params, where = sel.relation, sel.local_time, sel.params, sel.where
    resolved_filters, resolved_period, receipt = sel.filters, sel.period, sel.receipt
    value_sql = (sql.SQL("({})::numeric / nullif(count(*), 0)").format(sql.SQL(m.numerator))
                 if m.is_ratio else sql.SQL("({})").format(sql.SQL(m.value)))
    measures = [sql.SQL("{} as value").format(value_sql),
                sql.SQL("count(*) as based_on")]
    if m.is_ratio:
        measures.append(sql.SQL("({}) as numerator").format(sql.SQL(m.numerator)))
    for lid, (_, cond) in table.limits.items():
        measures.append(sql.SQL("count(*) filter (where {}) as {}").format(sql.SQL(cond), sql.Identifier(f"limit_{lid}")))

    def build(with_groups: bool) -> sql.Composed:
        select, group_cols = [], []
        if with_groups:
            for i, g in enumerate(groups):
                if g in TIME_GRAINS:
                    expr = sql.SQL("to_char(date_trunc({g}, {t}), {f})").format(
                        g=sql.Literal(g), t=local_time, f=sql.Literal(GRAIN_FORMAT[g]))
                    select.append(sql.SQL("{} as {}").format(expr, sql.Identifier(f"g{i}")))
                    group_cols.append(expr)
                else:
                    dim = catalog.dimensions[g]
                    select.append(sql.SQL("{}::text as {}").format(sql.Identifier(dim.column), sql.Identifier(f"g{i}")))
                    group_cols.append(sql.Identifier(dim.column))
                    if dim.label_column:
                        select.append(sql.SQL("max({}::text) as {}").format(
                            sql.Identifier(dim.label_column), sql.Identifier(f"g{i}_label")))
        q = sql.SQL("select {cols} from {rel} where {where}").format(
            cols=sql.SQL(", ").join(select + measures), rel=rel, where=sql.SQL(" and ").join(where))
        if group_cols:
            q = q + sql.SQL(" group by {g} order by {p} limit {n}").format(
                g=sql.SQL(", ").join(group_cols),
                p=sql.SQL(", ").join(sql.SQL(f"{i + 1} nulls last") for i in range(len(groups))),
                n=sql.Literal(int(catalog.settings["max_groups"]) + 1))
        return q

    blocked = sel.blocked
    min_sample = int(catalog.settings["min_sample"])

    def run(q: sql.Composed) -> list[dict]:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(q, params)
            rows = cur.fetchall()
        out = []
        for r in rows:
            based_on = int(r["based_on"])
            value = None if blocked else _number(r["value"])
            if value is None and not blocked and not m.is_ratio and based_on == 0:
                value = 0
            row = {}
            for i, g in enumerate(groups):
                if f"g{i}" in r:
                    row[g] = r[f"g{i}"]
                    if f"g{i}_label" in r:
                        row[f"{g}_label"] = r[f"g{i}_label"]
            row.update({"value": value, "value_display": _display(m, value), "based_on": based_on})
            if m.is_ratio:
                row["numerator"] = None if blocked else int(r["numerator"] or 0)
            row["small_sample"] = based_on < min_sample
            row["limits"] = {lid: int(r[f"limit_{lid}"]) for lid in table.limits if r[f"limit_{lid}"]}
            out.append(row)
        return out

    total_query = build(with_groups=False)
    total = run(total_query)[0]
    rows, truncated = [], False
    grouped_query = None
    if groups:
        grouped_query = build(with_groups=True)
        rows = run(grouped_query)
        if len(rows) > int(catalog.settings["max_groups"]):
            rows, truncated = rows[: int(catalog.settings["max_groups"])], True
            notes.append(f"Only the first {catalog.settings['max_groups']} groups are shown.")

    if blocked:
        notes.append("Values withheld: the trust receipt is blocked. Say why instead of giving a number.")
    elif total["based_on"] == 0:
        notes.append("No records match this selection, so there is no value to report.")
    if total["small_sample"] or any(r["small_sample"] for r in rows):
        notes.append(f"Some results rest on fewer than {min_sample} records: say so when quoting them.")
    if groups:
        notes.append("Groups with no records in the selection are not listed.")

    selection_limits = [{"id": lid, "label": label, "records": total["limits"].get(lid, 0),
                         "out_of": total["based_on"]}
                        for lid, (label, _) in table.limits.items() if total["limits"].get(lid, 0)]
    shown = (grouped_query or total_query).as_string(conn)
    return {
        "metric": {"id": m.id, "label": m.label, "version": m.version, "unit": m.unit, "kind": m.kind,
                   "definition": receipt["definition"], "formula": m.formula},
        "period": sel.describe_period(),
        "as_of": sel.as_of.isoformat() if sel.as_of else None,
        "reference_date": sel.reference_date.isoformat(),
        "filters": resolved_filters,
        "group_by": groups,
        "total": total,
        "rows": rows,
        "truncated": truncated,
        "selection_limits": selection_limits,
        "receipt": sel.receipt_summary(),
        "notes": notes,
        "query": {"sql": shown, "params": sel.shown_params()},
    }


def list_records(conn, catalog: Catalog, metric: str, filters: dict | None = None,
                 period: str | None = None, which: str = "all", limit: int = 25) -> dict:
    """The records behind a metric's number: the same selection as get_metric.

    which: all (the whole population), matching (the condition holds, e.g. met),
    not_matching (it does not, e.g. breached). Only for ratio metrics the last two.
    Shows ids, codes and states only (the table's record_columns), never text.
    """
    sel = _Selection(conn, catalog, metric, filters, period)
    m, table = sel.metric, sel.table
    if which not in ("all", "matching", "not_matching"):
        raise SemanticError("bad_which", "which must be all, matching or not_matching.",
                            ["all", "matching", "not_matching"])
    where = list(sel.where)
    if which != "all":
        if not m.is_ratio:
            raise SemanticError("bad_which", f"{m.id} is not a rate; only which=all applies.", ["all"])
        cond = sql.SQL("({})").format(sql.SQL(m.condition))
        where.append(cond if which == "matching" else sql.SQL("not coalesce({}, false)").format(cond))
    limit = max(1, min(int(limit), 100))
    cols = sql.SQL(", ").join(sql.Identifier(c) for c in table.record_columns)
    base = sql.SQL("from {rel} where {w}").format(rel=sel.relation, w=sql.SQL(" and ").join(where))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql.SQL("select count(*) as n ") + base, sel.params)
        count = int(cur.fetchone()["n"])
        records = []
        if not sel.blocked:
            cur.execute(sql.SQL("select {c} ").format(c=cols) + base
                        + sql.SQL(" order by {t} desc limit {n}").format(
                            t=sql.Identifier(table.time_column), n=sql.Literal(limit)), sel.params)
            for r in cur.fetchall():
                records.append({k: (v.astimezone(SWISS).strftime("%Y-%m-%d %H:%M") if isinstance(v, datetime)
                                    else _number(v)) for k, v in r.items()})
    notes = []
    if sel.blocked:
        notes.append("Records withheld: the trust receipt is blocked.")
    elif count > len(records):
        notes.append(f"Showing the {len(records)} most recent of {count} records.")
    return {
        "metric": {"id": m.id, "label": m.label, "version": m.version},
        "which": which,
        "condition": m.condition,
        "period": sel.describe_period(),
        "filters": sel.filters,
        "count": count,
        "records": records,
        "times": "Swiss time",
        "receipt": sel.receipt_summary(),
        "notes": notes,
    }
