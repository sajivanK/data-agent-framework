"""Command line for framework tooling.

  python -m core.cli load --deployment local-alpstein
  python -m core.cli load --deployment local-alpstein --snapshot-dir <path>
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from core.definitions import REPO_ROOT, ConfigError, load_deployment

def cmd_load(args: argparse.Namespace) -> int:
    from core.config_loader import load_config
    from core.db import connect
    from core.ingestion import load_snapshot

    dep = load_deployment(args.deployment)
    snapshot_dir = Path(args.snapshot_dir) if args.snapshot_dir else dep.default_snapshot_dir
    if not snapshot_dir.is_absolute():
        snapshot_dir = REPO_ROOT / snapshot_dir
    print(f"Loading deployment {dep.name} from {snapshot_dir}")

    with connect() as conn:          # one transaction: raw data AND config, all or nothing
        run_id = load_snapshot(conn, dep, snapshot_dir, recreate=args.recreate)
        counts = load_config(conn, dep)
        conn.commit()

    print("Config:")
    for table, n in counts.items():
        print(f"  raw_config.{table:<30} {n:>7} rows")
    print(f"Done. load_run_id={run_id}")
    return 0


def cmd_calendars(args: argparse.Namespace) -> int:
    from core.calendars import build_calendars

    dep = load_deployment(args.deployment)
    cfg = dict(dep.raw["calendars"])
    if args.year:
        cfg["years"] = [args.year]
    for cal in build_calendars(cfg, {args.subdivision}):
        if cal.subdivision != args.subdivision:
            continue                   # skip 24x7
        print(f"{cal.calendar_id} ({cal.timezone}, {cal.generated_by})")
        for d, name in cal.holidays:
            print(f"  {d.isoformat()}  {d.strftime('%a')}  {name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("load", help="load a snapshot and the deployment config")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.add_argument("--snapshot-dir", help="default: deployments/<name>/snapshot")
    p.add_argument("--recreate", action="store_true", help="rebuild raw tables whose shape changed")
    p.set_defaults(func=cmd_load)

    p = sub.add_parser("calendars", help="print the generated holidays for one subdivision")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.add_argument("--subdivision", required=True)
    p.add_argument("--year", type=int)
    p.set_defaults(func=cmd_calendars)

    args = parser.parse_args(argv)
    if not args.deployment:
        parser.error("--deployment is required (or set DEPLOYMENT)")
    try:
        return args.func(args)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())