"""Command line for the synthetic generator.

  python -m packs.fm.generator check     --deployment local-alpstein
  python -m packs.fm.generator arrivals  --deployment local-alpstein
  python -m packs.fm.generator triage    --deployment local-alpstein
  python -m packs.fm.generator simulate  --deployment local-alpstein
  python -m packs.fm.generator generate  --deployment local-alpstein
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


# The help desk as of 2026-12-03: the contract's canton plus its Annex B overrides.
# (description, building, urgency, received at Swiss time, response due Swiss time).
# SOURCED: the help desk's calendar report of 2026-12-03 (BTW1/BTW3, Zug contract):
# with the Easter Monday override due Wed 31 March, without it Tue 30 March.
CURRENT_SLA_CASES = [
    ("Zug, Annex B Easter Monday", "BTW3", "normal", "2027-03-25 10:00:00", "2027-03-31 16:00:00"),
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
    for name, building, urgency, received_local, expected_local in CURRENT_SLA_CASES:
        site = sites[building]
        number = site.contract["contract_number"]
        rule = look.rule(number, urgency)
        received = datetime.fromisoformat(received_local).replace(tzinfo=LOCAL)
        _, _, due = sla_deadlines(sla, rule, received.astimezone(timezone.utc),
                                  look.contract_canton[number], look.overrides[number])
        expected = datetime.fromisoformat(expected_local).replace(tzinfo=LOCAL).astimezone(timezone.utc)
        if due != expected:
            raise GeneratorError(f"{name}: generator gives {due.astimezone(LOCAL)}, the help desk "
                                 f"gives {expected_local} (contract calendar with overrides)")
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
    print(f"                 and the help desk's contract-calendar example ({len(CURRENT_SLA_CASES)} case)")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    from packs.fm.generator.simulation import simulate

    cfg = load_config(args.deployment)
    ref = load_reference(REPO_ROOT / cfg["reference_snapshot"], args.deployment)
    check_against_reference(cfg, ref)
    sla = load_vendored_sla()
    result = simulate(cfg, ref, sla)       # the agent's view of the full simulation
    runs = [life.triage for life in result.lives]
    book = result.book
    total = len(runs)

    escalated = sum(r.decision == "escalated" for r in runs)
    low, high = cfg["sanity_ranges"]["escalation_rate"]
    rate = escalated / total
    print(f"{total} agent runs, {escalated} escalated = {rate:.1%} "
          f"({'inside' if low <= rate <= high else 'OUTSIDE, look for a bug:'} the sanity range {low:.0%} to {high:.0%})")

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
    print(f"\nSlots: {len(book.slots)} in the calendar, {held} held by routine runs at triage")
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
    low, high = cfg["sanity_ranges"]["tickets_total"]
    verdict = "inside" if low <= total <= high else "OUTSIDE, look for a bug:"
    print(f"{total} requests, {verdict} the sanity range {low} to {high}")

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


def _median(values):
    values = sorted(values)
    return values[len(values) // 2] if values else float("nan")


def cmd_simulate(args: argparse.Namespace) -> int:
    from packs.fm.generator.simulation import simulate

    cfg = load_config(args.deployment)
    ref = load_reference(REPO_ROOT / cfg["reference_snapshot"], args.deployment)
    check_against_reference(cfg, ref)
    result = simulate(cfg, ref, load_vendored_sla())
    snap, lives, targets = result.snapshot_at, result.lives, cfg["sanity_ranges"]
    total = len(lives)

    def verdict(value, key):
        low, high = targets[key]
        return f"{value:.1%}  ({'inside' if low <= value <= high else 'OUTSIDE, look for a bug:'} the sanity range {low:.0%} to {high:.0%})"

    print(f"{total} tickets ({sum(l.duplicate_of is not None for l in lives)} duplicates), "
          f"as of the snapshot {snap.astimezone(LOCAL):%Y-%m-%d %H:%M} Swiss time")
    low, high = targets["tickets_total"]
    print(f"Ticket total {total}: {'inside' if low <= total <= high else 'OUTSIDE, look for a bug:'} the sanity range {low} to {high}")

    def state_at(life):
        state = "new"
        for e in life.events:
            if e.kind == "state" and e.at <= snap:
                state = e.data["to"]
        return state
    _table("Zammad state at the snapshot", Counter(state_at(l) for l in lives), total,
           ["new", "open", "pending reminder", "pending close", "closed", "merged"])

    escalated = [l for l in lives if l.approval]
    def approval_at(life):
        return life.approval.status if life.approval.decided_at <= snap else "pending"
    _table("Approvals at the snapshot (simulated workflow)",
           Counter(approval_at(l) for l in escalated), len(escalated),
           ["pending", "approved", "edited", "rejected"])

    # Quick SLA view with the agent's own deadlines. M3 computes the official numbers.
    resp = [l for l in lives if l.triage.response_due and l.outcome != "merged"
            and ((l.first_reply_at and l.first_reply_at <= snap) or l.triage.response_due <= snap)]
    resp_met = sum(bool(l.first_reply_at) and l.first_reply_at <= l.triage.response_due for l in resp)
    reso = [l for l in lives if l.triage.resolution_due and l.outcome == "done"
            and (l.completed_at <= snap or l.triage.resolution_due <= snap)]
    reso_met = sum(l.completed_at <= l.triage.resolution_due for l in reso)
    done = [l for l in lives if l.completed_at and l.completed_at <= snap]
    reopened = sum(any(e.kind == "customer_article" and e.at <= snap for e in l.events) for l in done)
    print("\nQuick SLA view (the agent's own deadlines, fm_sla_due; M3 computes the official numbers)")
    print(f"  Response met       {resp_met:>4} of {len(resp):<4} {verdict(resp_met / len(resp), 'response_sla_compliance')}")
    print(f"  Resolution met     {reso_met:>4} of {len(reso):<4} {verdict(reso_met / len(reso), 'resolution_sla_compliance')}")
    print(f"  First-time fix     {len(done) - reopened:>4} of {len(done):<4} "
          f"{verdict(1 - reopened / len(done), 'first_time_fix_rate')}")

    print("\nFirst reply, median clock minutes after receipt")
    for group in ("Dispatch", "Needs Review"):
        mins = [(l.first_reply_at - l.triage.arrival.received_at).total_seconds() / 60
                for l in lives if l.first_reply_at and l.triage.group == group
                and l.triage.urgency != "emergency"]
        print(f"  {group:<16}{_median(mins):>8.0f}   ({len(mins)} tickets)")
    mins = [(l.first_reply_at - l.triage.arrival.received_at).total_seconds() / 60
            for l in lives if l.first_reply_at and l.triage.urgency == "emergency"]
    print(f"  {'emergency':<16}{_median(mins):>8.0f}   ({len(mins)} tickets)")

    print("\nWeak spots: median hours from receipt to work done, in each ticket's own clock")
    print("  (working hours, or clock hours for 24x7 rules). Emergencies left out. A spot with")
    print("  months is compared with the same place and category in other months.")
    def own_hours(l):
        t = l.triage
        return result.clock.hours_between(t.article_at, l.completed_at,
                                          result.business[l.run_no], t.arrival.canton)
    for spot in cfg["weak_spots"]:
        m = spot["match"]
        def place(l):
            a = l.triage.arrival
            return (m.get("building", a.building_code) == a.building_code
                    and m.get("region", a.region) == a.region)
        def in_months(l):
            return l.triage.arrival.received_at.astimezone(LOCAL).month in m.get("months", range(1, 13))
        same = [l for l in lives if l.completed_at and l.triage.category == m["category"]
                and l.triage.urgency != "emergency"]
        hit = [l for l in same if place(l) and in_months(l)]
        rest = [l for l in same if place(l) and not in_months(l)] if "months" in m else \
               [l for l in same if not place(l)]
        hours = lambda ls: _median([own_hours(l) for l in ls])
        ratio = hours(hit) / hours(rest) if rest and hit else float("nan")
        print(f"  {spot['name']:<30}{hours(hit):>6.0f} h ({len(hit):>3})  vs {hours(rest):>5.0f} h "
              f"({len(rest):>3})   x{ratio:.1f}  (designed x{spot['resolution_factor']})")

    status = {}
    for action in result.book.log:
        if action.at <= snap:
            status[action.slot_id] = {"hold": "held", "confirm": "booked", "book": "booked",
                                      "release": "free"}[action.action]
    counts = Counter(status.get(s.id, "free") for s in result.book.slots)
    contractor = sum(l.contractor_visits for l in lives)
    print(f"\nSlots at the snapshot: {counts['booked']} booked, {counts['held']} held, "
          f"{counts['free']} free. Visits without a slot (on-call or external): {contractor}")
    print(f"Outcomes: {Counter(l.outcome for l in lives)}")
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    from packs.fm.generator.simulation import simulate
    from packs.fm.generator.writers import write_snapshot

    cfg = load_config(args.deployment)
    ref = load_reference(REPO_ROOT / cfg["reference_snapshot"], args.deployment)
    check_against_reference(cfg, ref)
    sla = load_vendored_sla()
    check_live_sla(cfg, ref, sla)
    result = simulate(cfg, ref, sla)
    out_dir = REPO_ROOT / cfg["output_dir"]
    counts = write_snapshot(result, cfg, ref, args.deployment, out_dir)
    print(f"Synthetic snapshot as of {result.snapshot_at.astimezone(LOCAL):%Y-%m-%d %H:%M} Swiss time "
          f"written to {cfg['output_dir']}")
    for table, n in counts.items():
        print(f"  {table:<32}{n:>7} rows")
    print("Reference tables copied from the real export. manifest.json is marked synthetic.")
    print(f"Load it with: python -m core.cli load --deployment {args.deployment} "
          f"--snapshot-dir {cfg['output_dir']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m packs.fm.generator")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check", help="check config, vendored code and reference data")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("generate", help="simulate and write the synthetic snapshot")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.set_defaults(func=cmd_generate)
    p = sub.add_parser("simulate", help="run the full simulation and print a summary")
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.set_defaults(func=cmd_simulate)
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
