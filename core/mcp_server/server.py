"""MCP server: governed metrics with trust receipts, for Claude Desktop and other MCP clients.

The model never writes SQL. It discovers metrics and the values it may filter on,
asks for a metric with filters, a period and a grouping, drills into the records
behind a number, and quotes the trust receipt. Every tool runs read-only as
analytics_reader (canonical, marts and verification only), on the engine in
core/semantic that the golden questions test.

Tools
    list_metrics      what can be asked, with each metric's receipt status
    describe_metric   definition, formula, filters and groupings of one metric
    list_values       the values a dimension has (clients, buildings, categories ...)
    get_metric        the number(s), with the count behind them and the receipt
    list_records      the work orders or agent runs behind a number
    get_work_order    one work order: codes, states, deadlines and its timeline
    get_receipt       the full trust receipt of a metric

Errors the model can fix (an unknown client, a wrong period) come back as a result
with the valid options, never as an exception, so the model can try again.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from psycopg.rows import dict_row

from core.db import connect_reader
from core.semantic.catalog import TIME_GRAINS, Catalog, load_catalog
from core.semantic.engine import (SemanticError, dimension_values, get_metric as _get_metric,
                                  list_records as _list_records, resolve_metric)

SWISS = ZoneInfo("Europe/Zurich")
log = logging.getLogger("daf.mcp")

INSTRUCTIONS = """\
You answer questions about a facility management company's service operations with
governed metrics. Every number in your answer comes from these tools, or is simple
arithmetic on numbers they returned. Never estimate or recall a number.

How to work:
1. If unsure which metric fits, call list_metrics. Use list_values to find valid
   clients, buildings or categories; nicknames such as a city or German words
   (Heizung, Notfall) usually work directly in filters.
2. Call get_metric. For "why" or "which ones", follow with list_records
   (which=not_matching lists e.g. the breached requests behind an SLA rate).
3. Before doing arithmetic yourself, check whether a tool can answer directly: filters
   can exclude values ({"category": {"not": ["other"]}}), and group_by splits a number.
   A tool's number comes with a receipt; yours does not.
4. If a tool returns an error, read its message and allowed values and try again.

How to answer:
- Give the value with the count it rests on ("97.9% of 94 requests"), the period
  exactly as resolved, and the client or other filter as resolved.
- End with the receipt's summary line, shortened if needed but keeping: synthetic or
  real data, the as-of time, and any limits.
- If a result has small_sample, say the number rests on few records.
- If selection_limits are present, mention them (e.g. 3 of 94 requests without a
  resolved building).
- If the receipt status is blocked, do not state the number; say why, using
  blocking_reasons.
- If you compute a number yourself (a difference, a share, a rate without some
  records), label it as derived and show its inputs, e.g. "derived: (186 - 108) /
  (425 - 108) = 24.6%".
- completed_at means work was done only when completion is "completed"; "rejected"
  and "closed_directly" requests were closed without work.
- If no metric fits the question, say so and offer the closest one. Do not answer
  from general knowledge.
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                            open_world_hint=False)


def _clean(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(SWISS).strftime("%Y-%m-%d %H:%M %Z")
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


TITLE = "Facility management data (governed metrics)"


def build_server(deployment: str, *, auth=None, auth_server_provider=None) -> MCPServer:
    catalog: Catalog = load_catalog(deployment)
    server = MCPServer(name="fm-data", title=TITLE, instructions=INSTRUCTIONS, version="0.5.3",
                       auth=auth, auth_server_provider=auth_server_provider)

    def guarded(fn):
        """Run a tool body; return user-fixable errors as results, log the rest."""
        try:
            return fn()
        except SemanticError as e:
            return e.as_dict()
        except Exception as e:  # noqa: BLE001 - never leak internals to the model
            log.exception("tool failed")
            return {"error": "internal_error",
                    "message": f"The data service failed ({type(e).__name__}). Ask the operator to check "
                               "the server log; do not guess an answer."}

    @server.tool(annotations=READ_ONLY)
    def list_metrics() -> dict:
        """List every governed metric: id, what it measures, how it can be filtered and
        grouped, and its trust receipt status. Start here when unsure which metric fits."""
        def body():
            with connect_reader() as conn, conn.cursor(row_factory=dict_row) as cur:
                cur.execute("select metric_id, status, summary from verification.trust_receipts")
                receipts = {r["metric_id"]: r for r in cur.fetchall()}
            out = []
            for m in catalog.metrics.values():
                table = catalog.table_of(m)
                out.append({
                    "id": m.id, "label": m.label, "unit": m.unit, "kind": m.kind, "formula": m.formula,
                    "filter_by": list(table.dimensions),
                    "group_by": list(table.dimensions) + ([] if m.kind == "snapshot" else sorted(TIME_GRAINS)),
                    "takes_period": m.kind == "flow",
                    "receipt_status": receipts.get(m.id, {}).get("status", "missing"),
                })
            return {"metrics": out,
                    "periods": "2026, 2026-Q3, 2026-10, 2026-W14, 2026-10-05, ranges like 2026-03..2026-05, "
                               "or last_month, last_quarter, this_year, year_to_date, last_30_days "
                               "(relative to the data's as-of date)"}
        return guarded(body)

    @server.tool(annotations=READ_ONLY)
    def describe_metric(metric: str) -> dict:
        """Everything about one metric: its definition (for SLAs the contract's own words),
        formula, version, the filters and groupings it accepts, and its receipt summary."""
        def body():
            m = resolve_metric(catalog, metric)
            table = catalog.table_of(m)
            with connect_reader() as conn, conn.cursor(row_factory=dict_row) as cur:
                cur.execute("select status, summary, definition, definition_source, known_limits "
                            "from verification.trust_receipts where metric_id = %s", (m.id,))
                r = cur.fetchone() or {}
            return _clean({
                "id": m.id, "label": m.label, "version": m.version, "unit": m.unit, "kind": m.kind,
                "definition": r.get("definition"), "definition_source": r.get("definition_source"),
                "formula": m.formula, "is_rate": m.is_ratio,
                "filter_by": {d: catalog.dimensions[d].description for d in table.dimensions},
                "group_by": list(table.dimensions) + ([] if m.kind == "snapshot" else sorted(TIME_GRAINS)),
                "drill_down": ("list_records with which=matching / not_matching / all"
                               if m.is_ratio else "list_records with which=all"),
                "receipt_status": r.get("status"), "receipt_summary": r.get("summary"),
                "known_limits": r.get("known_limits"),
            })
        return guarded(body)

    @server.tool(annotations=READ_ONLY)
    def list_values(dimension: str) -> dict:
        """The values a dimension has in the data, with labels and the extra words that
        also match (e.g. client nicknames, German category names). Dimensions: client,
        contract, building, region, category, subcategory, priority, lifecycle, completion, decision."""
        def body():
            if dimension not in catalog.dimensions:
                raise SemanticError("unknown_dimension", f"No dimension {dimension!r}.", sorted(catalog.dimensions))
            dim = catalog.dimensions[dimension]
            table = next(t for t in catalog.tables.values() if dimension in t.dimensions)
            aliases: dict[str, list[str]] = {}
            for word, target in catalog.value_aliases.get(dimension, {}).items():
                aliases.setdefault(target, []).append(word)
            with connect_reader() as conn:
                known = dimension_values(conn, catalog, table.key, dim)
            return {"dimension": dimension, "description": dim.description,
                    "values": [{"value": v, "label": lab, "also_matches": sorted(aliases.get(v, []))}
                               for v, lab in known.items()]}
        return guarded(body)

    @server.tool(annotations=READ_ONLY)
    def get_metric(metric: str, filters: dict[str, str | list[str] | dict[str, str | list[str]]] | None = None, period: str | None = None,
                   group_by: list[str] | None = None, include_sql: bool = False) -> dict:
        """Compute a governed metric. metric: an id from list_metrics or a plain word for it.
        filters: e.g. {"client": "Zug", "category": "Heizung"} (values: list_values);
        {"category": {"not": ["other", "pest_control"]}} excludes values instead.
        period: e.g. "2026-Q3", "last_month", "2026-03..2026-05" (flow metrics only).
        group_by: up to two of the metric's dimensions or day/week/month/quarter/year.
        Returns the total, one row per group, the count each rests on (based_on), the
        limits inside this selection, and the trust receipt to quote."""
        def body():
            with connect_reader() as conn:
                result = _get_metric(conn, catalog, metric, filters, period, group_by)
            if not include_sql:
                result.pop("query", None)
            return _clean(result)
        return guarded(body)

    @server.tool(annotations=READ_ONLY)
    def list_records(metric: str, filters: dict[str, str | list[str] | dict[str, str | list[str]]] | None = None, period: str | None = None,
                     which: str = "all", limit: int = 25) -> dict:
        """The work orders (or agent runs) behind a metric's number, same filters and
        period as get_metric. For a rate, which=not_matching lists e.g. the breached or
        reopened records, which=matching the ones that met it. Codes and states only,
        most recent first, at most 100."""
        def body():
            with connect_reader() as conn:
                return _clean(_list_records(conn, catalog, metric, filters, period, which, limit))
        return guarded(body)

    @server.tool(annotations=READ_ONLY)
    def get_work_order(number: str) -> dict:
        """One work order by its number: client, building, category, priority, status,
        SLA deadlines and outcomes, and its timeline of status and priority changes.
        No message text or personal data."""
        def body():
            with connect_reader() as conn, conn.cursor(row_factory=dict_row) as cur:
                cur.execute("""
                    select m.number, w.title, m.created_at, m.client_code, m.client_name, m.contract_number,
                           m.building_code, m.building_name, m.category, m.subcategory, m.priority,
                           m.priority_source, m.status, m.reopen_count, m.first_response_at, m.completed_at, m.completion,
                           m.closed_at, f.response_due_at, f.response_status, f.resolution_due_at,
                           f.resolution_status, f.exclusion_reason, f.calendar_id
                    from marts.metric_work_orders m
                    join canonical.work_orders w on w.work_order_id = m.work_order_id
                    left join marts.fct_work_order_sla f on f.work_order_id = m.work_order_id
                    where m.number = %s""", (str(number).strip(),))
                wo = cur.fetchone()
                if wo is None:
                    raise SemanticError("unknown_work_order", f"No work order {number!r}.")
                cur.execute("""
                    select e.occurred_at, e.event_type, e.actor_type, e.field_name, e.from_value, e.to_value
                    from canonical.work_order_events e
                    join canonical.work_orders w on w.work_order_id = e.work_order_id
                    where w.number = %s
                      and e.event_type in ('created', 'status_change', 'priority_change', 'queue_change',
                                           'assignment_change', 'customer_message', 'agent_message')
                    order by e.occurred_at, e.event_id limit 60""", (str(number).strip(),))
                events = cur.fetchall()
            return _clean({"work_order": wo, "timeline": events,
                           "note": "Message events show only that a message was written, never its text. completion says what "
                                   "completed_at means: completed (work done), closed_directly or rejected (no work)."})
        return guarded(body)

    @server.tool(annotations=READ_ONLY)
    def get_receipt(metric: str) -> dict:
        """The full trust receipt of a metric: status, blocking reasons, data freshness,
        how many checks guard it and which warned or failed, and every coverage count."""
        def body():
            m = resolve_metric(catalog, metric)
            with connect_reader() as conn, conn.cursor(row_factory=dict_row) as cur:
                cur.execute("select * from verification.trust_receipts where metric_id = %s", (m.id,))
                r = cur.fetchone()
            if r is None:
                raise SemanticError("no_receipt", f"Metric {m.id} has no trust receipt yet.")
            r.pop("model_checksum", None)
            r.pop("load_run_id", None)
            return _clean(r)
        return guarded(body)

    return server


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    from core.env import load_env_file

    load_env_file()
    parser = argparse.ArgumentParser(prog="core.mcp_server", description=__doc__.split("\n\n")[0])
    parser.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    parser.add_argument("--http", action="store_true",
                        help="serve over streamable HTTP with OAuth instead of stdio (remote clients)")
    parser.add_argument("--public-url", default=os.environ.get("MCP_PUBLIC_URL"),
                        help="the https address clients reach (the tunnel), e.g. https://x.trycloudflare.com")
    parser.add_argument("--port", type=int, default=int(os.environ.get("MCP_HTTP_PORT", "8765")))
    parser.add_argument("--check", action="store_true",
                        help="print the startup check (process, sandbox, database reachability) and exit")
    args = parser.parse_args(argv)
    if args.check:
        from core.mcp_server.diagnostics import startup_check

        print("\n".join(startup_check()))
        return 0
    if not args.deployment:
        print("Give --deployment or set DEPLOYMENT in .env", file=sys.stderr)
        return 2
    # stdout carries the protocol: every log line goes to stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    from core.mcp_server.diagnostics import start_in_background

    if not args.http:
        server = build_server(args.deployment)
        start_in_background()  # logs what this process sees; never delays the handshake
        server.run("stdio")
        return 0
    return _serve_http(args)


def _serve_http(args) -> int:
    """Streamable HTTP on 127.0.0.1 behind a tunnel, every MCP request needs an OAuth token."""
    import os
    from urllib.parse import urlparse

    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
    from mcp.server.transport_security import TransportSecuritySettings

    from core.mcp_server.diagnostics import start_in_background
    from core.mcp_server.oauth import SCOPE, OwnerPasswordProvider, add_login_routes

    password = os.environ.get("MCP_OWNER_PASSWORD", "")
    public = (args.public_url or "").rstrip("/")
    url = urlparse(public)
    if not public or not url.netloc or (url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost")):
        print("Give --public-url (or MCP_PUBLIC_URL): the https address of your tunnel.", file=sys.stderr)
        return 2
    try:
        provider = OwnerPasswordProvider(password, public)
    except ValueError as e:
        print(f"{e} (set it in .env)", file=sys.stderr)
        return 2
    auth = AuthSettings(issuer_url=public, resource_server_url=f"{public}/mcp", validate_token_resource=True,
                        required_scopes=[SCOPE],
                        client_registration_options=ClientRegistrationOptions(
                            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
                        revocation_options=RevocationOptions(enabled=True))
    server = build_server(args.deployment, auth=auth, auth_server_provider=provider)
    add_login_routes(server, provider, TITLE)
    # Only the tunnel's host name (and local testing) may address this server.
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[url.netloc, f"127.0.0.1:{args.port}", f"localhost:{args.port}"],
        allowed_origins=[f"{url.scheme}://{url.netloc}", f"http://127.0.0.1:{args.port}",
                         f"http://localhost:{args.port}"])
    start_in_background()
    log.info("HTTP server for %s on 127.0.0.1:%s, public at %s/mcp", args.deployment, args.port, public)
    server.run("streamable-http", host="127.0.0.1", port=args.port, transport_security=security)
    return 0
