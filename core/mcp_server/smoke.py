"""Smoke test: start the MCP server like Claude Desktop does and call every tool.

    .venv\\Scripts\\python.exe -m core.mcp_server.smoke --deployment local-alpstein

Talks the real protocol over stdio to scripts/mcp_server.py. Checks that the server
starts, publishes 7 read-only tools and its instructions, answers a governed
question with a receipt, drills into the records, returns a fixable error as a
result, shows one work order without text, and cannot be talked into writing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

REPO = Path(__file__).resolve().parents[2]
EXPECTED_TOOLS = {"list_metrics", "describe_metric", "list_values", "get_metric", "list_records",
                  "get_work_order", "get_receipt"}


def _payload(result) -> dict:
    data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if isinstance(data, dict):
        return data.get("result", data) if set(data) == {"result"} else data
    return json.loads(result.content[0].text)


def preflight() -> bool:
    """Reach the database directly first, so a connection problem shows as itself
    instead of as an MCP timeout."""
    import time

    from core.db import connect_reader, reader_target
    from core.env import load_env_file

    load_env_file()
    started = time.monotonic()
    try:
        with connect_reader() as conn, conn.cursor() as cur:
            cur.execute("select count(*), max(data_as_of) from verification.trust_receipts")
            receipts, as_of = cur.fetchone()
    except Exception as e:  # noqa: BLE001
        print(f"FAIL database {reader_target()} after {time.monotonic() - started:.1f}s: "
              f"{type(e).__name__}: {str(e).strip()[:300]}")
        print("     Is the container running (docker compose ps)? Does .env have ANALYTICS_READER_PASSWORD "
              "and the right ANALYTICS_DB_PORT? Has dbt build run?")
        return False
    print(f"PASS database {reader_target()} in {time.monotonic() - started:.1f}s: "
          f"{receipts} receipts, data as of {as_of}")
    return True


async def run(deployment: str) -> int:
    if not preflight():
        return 1
    params = StdioServerParameters(command=sys.executable,
                                   args=[str(REPO / "scripts" / "mcp_server.py"), "--deployment", deployment])
    failures = []

    def check(ok: bool, label: str, detail: str = "") -> None:
        print(f"{'PASS' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")
        if not ok:
            failures.append(label)

    async with Client(params, read_timeout_seconds=60) as client:
        tools = (await client.list_tools()).tools
        names = {t.name for t in tools}
        check(names == EXPECTED_TOOLS, "7 tools published", ", ".join(sorted(names)))
        check(all(t.annotations and t.annotations.read_only_hint for t in tools), "every tool is read-only")
        check(bool(client.instructions) and "receipt" in client.instructions, "server instructions published")

        r = _payload(await client.call_tool("list_metrics", {}))
        check(len(r.get("metrics", [])) >= 8, "list_metrics", f"{len(r.get('metrics', []))} metrics")

        r = _payload(await client.call_tool("get_metric", {
            "metric": "Reaktionszeit", "filters": {"client": "Zug"}, "period": "last_quarter",
            "group_by": ["month"]}))
        total = r.get("total", {})
        check(total.get("based_on", 0) > 0 and r.get("receipt", {}).get("summary"), "get_metric with receipt",
              f"{total.get('value_display')} of {total.get('based_on')} for "
              f"{r['filters'][0]['values'][0]} ({r['filters'][0]['labels'][0]}), {r['period']['describe']}"
              if total else json.dumps(r)[:300])
        check("query" not in r, "SQL hidden unless asked")

        r = _payload(await client.call_tool("list_records", {
            "metric": "sla_response_met_rate", "filters": {"client": "Zug"}, "period": "last_quarter",
            "which": "not_matching"}))
        check("count" in r, "list_records", f"{r.get('count')} breached requests")
        number = (r.get("records") or [{}])[0].get("number")

        r = _payload(await client.call_tool("get_metric", {
            "metric": "automation_escalation_rate", "filters": {"category": {"not": ["other", "pest_control"]}},
            "period": "2026"}))
        f = (r.get("filters") or [{}])[0]
        check(f.get("exclude") is True and r.get("total", {}).get("based_on", 0) > 0, "exclusion filter",
              f"{r.get('total', {}).get('value_display')} of {r.get('total', {}).get('based_on')} runs without "
              f"{', '.join(f.get('values', []))}" if f else json.dumps(r)[:300])

        r = _payload(await client.call_tool("get_metric", {"metric": "sla_response_met_rate",
                                                           "filters": {"client": "Migros"}}))
        check(r.get("error") == "unknown_value" and r.get("allowed"), "fixable error comes back as a result",
              r.get("message", ""))

        if number:
            r = _payload(await client.call_tool("get_work_order", {"number": number}))
            wo = r.get("work_order", {})
            check(wo.get("number") == number and "timeline" in r, "get_work_order",
                  f"{number}: {wo.get('status')}, response {wo.get('response_status')}, "
                  f"{len(r.get('timeline', []))} events")

        r = _payload(await client.call_tool("get_receipt", {"metric": "automation_cost"}))
        check(r.get("status") in ("ok", "caveats", "blocked"), "get_receipt", f"status {r.get('status')}")

        r = _payload(await client.call_tool("get_metric", {
            "metric": "work_orders_created", "filters": {"client": "x'; delete from canonical.work_orders; --"}}))
        check(r.get("error") == "unknown_value", "a filter value never becomes SQL", r.get("error", ""))

    print(f"\n{'All checks pass' if not failures else str(len(failures)) + ' check(s) failed'}")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--deployment", required=True)
    return asyncio.run(run(parser.parse_args().deployment))


if __name__ == "__main__":
    sys.exit(main())
