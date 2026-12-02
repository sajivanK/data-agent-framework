"""Command line for the synthetic generator.

  python -m packs.fm.generator check     --deployment local-alpstein
  python -m packs.fm.generator arrivals  --deployment local-alpstein
  python -m packs.fm.generator triage    --deployment local-alpstein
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

# fm_sla_due of live tickets: the generator's SLA path must reproduce every one.
# (ticket, building, urgency, first article time UTC, fm_sla_due in Zammad UTC).
# SOURCED: tickets 77 and 102 to 110 (102 to 110 are runs 92 to 100).
LIVE_SLA_CASES = [
    (77,  "RHP7",  "normal",    "2026-11-24 03:55:14.400", "2026-12-01 10:00:00"),
    (102, "SEE12", "high",      "2026-12-02 05:49:56.332", "2026-12-02 09:49:56"),
    (103, "BTW3",  "normal",    "2026-12-02 05:50:04.644", "2026-12-04 13:00:00"),
    (104, "SEE12", "emergency", "2026-12-02 05:50:11.059", "2026-12-02 06:50:11"),
    (105, "RHP7",  "normal",    "2026-12-02 05:50:19.401", "2026-12-09 10:00:00"),
    (106, "RHP7",  "normal",    "2026-12-02 05:50:29.694", "2026-12-09 10:00:00"),
    (109, "BTW3",  "high",      "2026-12-02 05:51:36.756", "2026-12-02 15:00:00"),
    (110, "SEE12", "low",       "2026-12-02 05:51:49.103", "2026-12-04 13:00:00"),
]


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def check_live_sla(cfg: dict, ref, sla) -> int:
    from packs.fm.generator.arrivals import build_sites
    from packs.fm.generator.triage import Lookups, sla_deadlines

    look = Lookups(ref)
    sites = {s.code: s for s in build_sites(cfg, ref)}
    for ticket, building, urgency, article_at, expected in LIVE_SLA_CASES:
        site = sites[building]
        rule = look.rule(site.contract["contract_number"], urgency)
        _, _, fm_sla_due = sla_deadlines(sla, rule, _utc(article_at), site.canton)
        if fm_sla_due != _utc(expected):
            raise GeneratorError(f"ticket {ticket}: generator gives fm_sla_due {fm_sla_due}, "
                                 f"Zammad has {expected}")
    return len(LIVE_SLA_CASES)


def cmd_check(args: argparse.Namespace) -> int:
    cfg = load_config(args.deployment)
    print(f"synthetic.yaml   ok (seed {cfg['seed']}, {cfg['period']['start']} to {cfg['period']['end']})")

    sla = load_vendored_sla()
    print("sla.py           checksum matches VENDORED.md")

    ref = load_reference(REPO_ROOT / cfg["reference_snapshot"], args.deployment)
    units = Counter(u["type"] for u in ref.rows("helpdesk", "units"))
    print(f"reference        exported {ref.exported_at}, checksums ok")
    print(f"                 {len(ref.rows('helpdesk', 'contracts'))} contracts, "
          f"{len(ref.rows('helpdesk', 'buildings'))} buildings, "
          f"{len(ref.rows('helpdesk', 'technicians'))} technicians")
    print("                 units: " + ", ".join(f"{n} {k}" for k, n in sorted(units.items())))

    check_against_reference(cfg, ref)
    print("synthetic.yaml   every name matches the reference data")
    n = check_live_sla(cfg, ref, sla)
    print(f"sla              generator reproduces fm_sla_due of all {n} live tickets")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    from packs.fm.generator.arrivals import generate_arrivals
    from packs.fm.generator.slots import build_slot_book
    from packs.fm.generator.triage import triage_all

    cfg = load_config(args.deployment)
    ref = load_reference(REPO_ROOT / cfg["reference_snapshot"], args.deployment)
    check_against_reference(cfg, ref)
    sla = load_vendored_sla()
    book = build_slot_book(cfg, ref)
    runs = triage_all(generate_arrivals(cfg, ref), cfg, ref, sla, book)
    total = len(runs)

    escalated = sum(r.decision == "escalated" for r in runs)
    low, high = cfg["targets"]["escalation_rate"]
    rate = escalated / total
    print(f"{total} agent runs, {escalated} escalated = {rate:.1%} "
          f"({'inside' if low <= rate <= high else 'OUTSIDE'} the target {low:.0%} to {high:.0%})")

    _table("Reasons (a run can have several)", Counter(x for r in runs for x in r.reasons), total)
    print("\nEscalation rate per contract")
    for contract in sorted({r.arrival.contract_number for r in runs}):
        mine = [r for r in runs if r.arrival.contract_number == contract]
        n = sum(r.decision == "escalated" for r in mine)
        print(f"  {contract:<16}{n:>5} of {len(mine):<5}{n / len(mine):6.1%}")
    _table("Groups", Counter(r.group for r in runs), total)
    _table("Extractions (source / model)",
           Counter(f"{e.source} {e.model or ''}".strip() for r in runs for e in r.extractions), total)

    _table("Why find_technician found nothing",
           Counter(r.no_slot_reason for r in runs if r.no_slot_reason), total)
    held = sum(r.held_slot_id is not None for r in runs)
    print(f"\nSlots: {len(book.slots)} in the calendar, {held} held by routine runs")
    unresolved = sum(not r.building_resolved for r in runs)
    with_due = sum(r.fm_sla_due is not None for r in runs)
    print(f"\nBuilding not resolved: {unresolved} runs (fm_building '', no fm_sla_due)")
    print(f"fm_sla_due computed:   {with_due} runs")

    lengths = sorted((r.run_finished_at - r.run_started_at).total_seconds() for r in runs)
    cost = sum(e.cost_microusd or 0 for r in runs for e in r.extractions) / 1e6
    print(f"Run length:            median {lengths[total // 2]:.1f} s, "
          f"95th percentile {lengths[int(total * 0.95)]:.1f} s, longest {lengths[-1]:.1f} s")
    print(f"Model cost:            {cost:.2f} USD for {total} runs")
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
    p = sub.add_parser("triage", help="simulate the agent's triage and print a summary")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.set_defaults(func=cmd_triage)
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