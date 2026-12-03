"""Command line for framework tooling.

  python -m core.cli load --deployment local-alpstein
  python -m core.cli load --deployment local-alpstein --snapshot-dir tests/fixtures/local-alpstein-snapshot
  python -m core.cli manifest <snapshot-dir> --deployment local-alpstein
  python -m core.cli calendars --deployment local-alpstein --subdivision LU --year 2026
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from core.definitions import REPO_ROOT, ConfigError, load_deployment


def _deployment_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"),
                   help="deployment name under deployments/ (default: $DEPLOYMENT)")


def cmd_load(args: argparse.Namespace) -> int:
    from core.config_loader import load_config
    from core.db import connect
    from core.ingestion import load_snapshot

    dep = load_deployment(args.deployment)
    snapshot_dir = Path(args.snapshot_dir) if args.snapshot_dir else dep.default_snapshot_dir
    if not snapshot_dir.is_absolute():
        snapshot_dir = REPO_ROOT / snapshot_dir
    print(f"Loading deployment {dep.name} from {snapshot_dir}")

    with connect() as conn:  # one transaction: all or nothing
        run_id = load_snapshot(conn, dep, snapshot_dir, recreate=args.recreate)
        counts = load_config(conn, dep)
        conn.commit()

    print("Config:")
    for table, n in counts.items():
        print(f"  raw_config.{table:<38} {n:>7} rows")
    print(f"Done. load_run_id={run_id}")
    return 0


def cmd_manifest(args: argparse.Namespace) -> int:
    from core.manifest import build_manifest

    dep = load_deployment(args.deployment)
    snapshot_dir = Path(args.snapshot_dir)
    sources = {key: list(src.connector.tables) for key, src in dep.sources.items()}
    manifest = build_manifest(snapshot_dir, dep.name, sources, notes=args.notes)
    total = sum(t["rows"] for s in manifest["sources"].values() for t in s["tables"].values())
    print(f"Wrote {snapshot_dir / 'manifest.json'} ({total} rows across "
          f"{sum(len(s['tables']) for s in manifest['sources'].values())} tables)")
    return 0


def cmd_calendars(args: argparse.Namespace) -> int:
    from core.calendars import build_calendars

    dep = load_deployment(args.deployment)
    cfg = dict(dep.raw["calendars"])
    if args.year:
        cfg["years"] = [args.year]
    for cal in build_calendars(cfg, {args.subdivision}):
        if cal.subdivision != args.subdivision:
            continue
        print(f"{cal.calendar_id} ({cal.timezone}, {cal.generated_by})")
        for d, name in cal.holidays:
            print(f"  {d.isoformat()}  {name}")
    return 0


def cmd_metric(args: argparse.Namespace) -> int:
    import json

    from core.db import connect
    from core.semantic.catalog import load_catalog
    from core.semantic.engine import SemanticError, get_metric

    filters: dict[str, list[str]] = {}
    for item in args.filter or []:
        if "=" not in item:
            print(f"--filter needs dimension=value, got {item!r}", file=sys.stderr)
            return 2
        dim, value = item.split("=", 1)
        filters.setdefault(dim.strip(), []).append(value.strip())
    catalog = load_catalog(args.deployment)
    with connect() as conn:
        try:
            result = get_metric(conn, catalog, args.metric, filters, args.period, args.group_by)
        except SemanticError as e:
            print(json.dumps(e.as_dict(), indent=2, ensure_ascii=False))
            return 1
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
        return 0
    m = result["metric"]
    print(f"{m['label']} (v{m['version']})")
    if result["period"]:
        print(f"  period   {result['period']['describe']} (asked: {result['period']['asked']})")
    for f in result["filters"]:
        shown = ", ".join(f"{v} ({lab})" if lab else v for v, lab in zip(f["values"], f["labels"]))
        print(f"  filter   {f['dimension']} = {shown} (asked: {', '.join(f['asked'])})")
    t = result["total"]
    shown_total = t["value_display"] or ("no records" if t["based_on"] == 0 else "withheld")
    print(f"  total    {shown_total}  based on {t['based_on']}")
    for r in result["rows"]:
        keys = "  ".join(str(r.get(g)) + (f" {r[g + '_label']}" if r.get(g + '_label') else "") for g in result["group_by"])
        flag = "  (small sample)" if r["small_sample"] else ""
        shown = r["value_display"] or ("no records" if r["based_on"] == 0 else "withheld")
        print(f"    {keys:<40} {shown:>10}  n={r['based_on']}{flag}")
    for lim in result["selection_limits"]:
        print(f"  limit    {lim['records']} of {lim['out_of']} {lim['label']}")
    print(f"  receipt  {result['receipt']['status']}: {result['receipt']['summary']}")
    for note in result["notes"]:
        print(f"  note     {note}")
    return 0


def cmd_golden(args: argparse.Namespace) -> int:
    from core.db import connect
    from core.semantic.golden import run_golden

    with connect() as conn:
        return run_golden(conn, args.deployment)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("load", help="load a snapshot and the deployment config into the analytics DB")
    _deployment_arg(p)
    p.add_argument("--snapshot-dir", help="default: deployments/<name>/snapshot")
    p.add_argument("--recreate", action="store_true", help="rebuild raw tables whose shape changed")
    p.set_defaults(func=cmd_load)

    p = sub.add_parser("manifest", help="write manifest.json for a hand-made snapshot or fixture")
    p.add_argument("snapshot_dir")
    _deployment_arg(p)
    p.add_argument("--notes")
    p.set_defaults(func=cmd_manifest)

    p = sub.add_parser("metric", help="answer one governed metric with its trust receipt (semantic layer)")
    p.add_argument("metric", help="metric id or a word for it, e.g. sla_response_met_rate or 'response sla'")
    _deployment_arg(p)
    p.add_argument("--period", help="e.g. 2026, 2026-Q3, 2026-10, last_month, 2026-03..2026-05")
    p.add_argument("--filter", action="append", metavar="DIM=VALUE", help="e.g. client=Zug (repeatable)")
    p.add_argument("--group-by", action="append", metavar="DIM", help="a dimension or day/week/month/quarter/year")
    p.add_argument("--json", action="store_true", help="the full result as JSON")
    p.set_defaults(func=cmd_metric)

    p = sub.add_parser("golden", help="run the golden questions against independent oracle queries")
    _deployment_arg(p)
    p.set_defaults(func=cmd_golden)

    p = sub.add_parser("calendars", help="print the generated holidays for one subdivision")
    _deployment_arg(p)
    p.add_argument("--subdivision", required=True)
    p.add_argument("--year", type=int)
    p.set_defaults(func=cmd_calendars)

    args = parser.parse_args(argv)
    if not getattr(args, "deployment", None):
        parser.error("--deployment is required (or set DEPLOYMENT)")
    try:
        return args.func(args)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001  (show a clean message, keep the exit code)
        print(f"Error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
