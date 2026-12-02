"""Command line for the synthetic generator.

  python -m packs.fm.generator check     --deployment local-alpstein
  python -m packs.fm.generator arrivals  --deployment local-alpstein
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import datetime, timezone

from core.definitions import REPO_ROOT
from packs.fm.generator.config import GeneratorError, check_against_reference, load_config
from packs.fm.generator.reference import load_reference
from packs.fm.generator.sla_guard import load_vendored_sla

from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Europe/Zurich")

# Ticket #77 (RHP7, Basel-Stadt, normal urgency, 48 business hours to respond).
# Its fm_sla_due in Zammad is the reference answer the vendored code must reproduce.
TICKET_77 = {
    "received_at": datetime(2026, 11, 24, 3, 55, 14, tzinfo=timezone.utc),
    "hours": 48, "business_hours_only": True, "canton": "BS",
    "expected": datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
}


def cmd_check(args: argparse.Namespace) -> int:
    cfg = load_config(args.deployment)
    print(f"synthetic.yaml   ok (seed {cfg['seed']}, {cfg['period']['start']} to {cfg['period']['end']})")

    sla = load_vendored_sla()
    print("sla.py           checksum matches VENDORED.md")
    t = TICKET_77
    got = sla.deadline(t["received_at"], t["hours"], t["business_hours_only"], t["canton"])
    if got != t["expected"]:
        raise GeneratorError(f"sla.py gave {got} for ticket #77, Zammad has {t['expected']}")
    print(f"sla.py           reproduces ticket #77: {got:%Y-%m-%d %H:%M} UTC")

    ref = load_reference(REPO_ROOT / cfg["reference_snapshot"], args.deployment)
    units = Counter(u["type"] for u in ref.rows("helpdesk", "units"))
    print(f"reference        exported {ref.exported_at}, checksums ok")
    print(f"                 {len(ref.rows('helpdesk', 'contracts'))} contracts, "
          f"{len(ref.rows('helpdesk', 'buildings'))} buildings, "
          f"{len(ref.rows('helpdesk', 'technicians'))} technicians")
    print("                 units: " + ", ".join(f"{n} {k}" for k, n in sorted(units.items())))

    check_against_reference(cfg, ref)
    print("synthetic.yaml   every name matches the reference data")
    return 0


def _table(title: str, counts: Counter, total: int, order=None) -> None:
    print(f"\n{title}")
    for key in (order or sorted(counts)):
        n = counts.get(key, 0)
        print(f"  {str(key):<16}{n:>5}  {n / total:6.1%}  {'#' * round(60 * n / total)}")


def cmd_arrivals(args: argparse.Namespace) -> int:
    from packs.fm.generator.arrivals import build_sites, expected_counts, generate_arrivals

    cfg = load_config(args.deployment)
    ref = load_reference(REPO_ROOT / cfg["reference_snapshot"], args.deployment)
    check_against_reference(cfg, ref)
    arrivals = generate_arrivals(cfg, ref)
    total = len(arrivals)
    low, high = cfg["targets"]["tickets_total"]
    verdict = "inside" if low <= total <= high else "OUTSIDE"
    print(f"{total} requests, {verdict} the target range {low} to {high}")

    _table("Per month", Counter(a.received_at.astimezone(LOCAL).strftime("%Y-%m") for a in arrivals), total)
    per_building = Counter(a.building_code for a in arrivals)
    expected = expected_counts(cfg, ref)
    print("\nPer building (normal range = expected +/- 2 x sqrt(expected), about 95% of runs)")
    print(f"  {'building':<10}{'units':>6}{'from':>12}{'expected':>10}{'range':>12}{'actual':>8}")
    for site in build_sites(cfg, ref):
        exp = expected[site.code]
        low, high = exp - 2 * exp ** 0.5, exp + 2 * exp ** 0.5
        actual = per_building.get(site.code, 0)
        flag = "" if low <= actual <= high else "  <- outside"
        print(f"  {site.code:<10}{len(site.units):>6}{site.window[0].isoformat():>12}"
              f"{exp:>10.0f}{f'{low:.0f}-{high:.0f}':>12}{actual:>8}{flag}")

    _table("Per category", Counter(a.category for a in arrivals), total)
    _table("Per urgency", Counter(a.urgency for a in arrivals), total, ref.enum("urgency_level"))
    _table("Per weekday (Swiss time)",
           Counter(a.received_at.astimezone(LOCAL).strftime("%a") for a in arrivals), total,
           ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
    _table("Per arrival window", Counter(a.arrival_window for a in arrivals), total)
    heating = [a for a in arrivals if a.category == "heating"]
    _table("Heating per month (share of all heating)",
           Counter(a.received_at.astimezone(LOCAL).strftime("%Y-%m") for a in heating), len(heating))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m packs.fm.generator")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check", help="check config, vendored code and reference data")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("arrivals", help="simulate arrivals and print a summary")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.set_defaults(func=cmd_arrivals)
    args = parser.parse_args(argv)
    if not args.deployment:
        parser.error("--deployment is required (or set DEPLOYMENT)")
    try:
        return args.func(args)
    except (GeneratorError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())