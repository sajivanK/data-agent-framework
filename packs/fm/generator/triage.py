"""The agent's triage: what the Service Desk Agent decides in its first seconds.

For each arrival this reproduces one agent run, using the live agent's rules
(agent_facts.py) and the rates in synthetic.yaml:

  1. Intake: is the sender known, can the unit be matched, is it a request at all?
  2. The model: optional safety rule, small model, and a large-model retry when
     the small model's output is invalid or unsure.
  3. Building checks (only when the building is resolved): coverage, the SLA
     deadlines with the vendored sla.py, free technician slots from the slot
     book, the contract clause, and the cost limit check. Requests from
     agent.current_behaviour_from on use the help desk as of 2026-12-03: the
     contract's canton plus its Annex B overrides; older ones the building's canton.
  4. The decision by the role card's rules: any matching rule escalates, no
     rule means routine. A routine run holds the first free slot.
  5. The timeline of tool calls, so the writers can produce realistic rows.

Runs are simulated in arrival order and share one slot book, so a slot held
by an earlier run is taken for a later one.

Simplification for M1: the model is always right about category and urgency
(except for messages that are not requests). Misclassification can be added
later as one more rate.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from packs.fm.generator import agent_facts as F
from packs.fm.generator.arrivals import Arrival
from packs.fm.generator.config import GeneratorError
from packs.fm.generator.slots import SlotBook


@dataclass(frozen=True)
class Extraction:
    attempt: int                 # 0 = safety rule, 1 = small model, 2 = large model retry
    source: str                  # safety_rule, small_model, large_model
    model: str | None
    category: str | None
    urgency: str | None
    is_service_request: bool | None
    confidence: float | None
    validation_error_count: int
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_microusd: int | None
    latency_ms: int | None
    created_at: datetime


@dataclass(frozen=True)
class ToolCall:
    server: str
    tool: str
    latency_ms: int
    ended_at: datetime           # tool_calls.created_at


@dataclass(frozen=True)
class SlaRule:
    response_hours: int
    resolution_hours: int
    business_hours_only: bool
    clause_ref: str


@dataclass(frozen=True)
class Triage:
    run_no: int                  # 1, 2, 3 ... in arrival order. The writers turn it into agent_runs.id.
    arrival: Arrival
    article_at: datetime         # first customer article: the SLA clock starts here
    category: str                # what the agent writes to fm_category
    urgency: str
    building_resolved: bool
    reasons: tuple[str, ...]
    decision: str                # routine or escalated
    group: str
    agent_status: str
    run_status: str
    zammad_priority: str | None  # None: stays at the default, no history row
    tags: tuple[str, ...]
    approval_reason: str | None  # escalated runs only
    covered: bool | None
    candidate_slot_ids: tuple[int, ...]   # find_technician result, at most 3
    no_slot_reason: str | None            # no_technician_with_skill_in_region or no_free_slots
    sla_achievable: bool | None           # None when not checked (emergency, no slot, no SLA)
    held_slot_id: int | None              # routine runs only
    sla_rule: SlaRule | None
    calendar_canton: str | None      # what compute_sla_deadline reports; None before the switch
    calendar_overrides: int | None   # number of the contract's override days; None before the switch
    response_due: datetime | None    # exact, from sla.py
    resolution_due: datetime | None
    fm_sla_due: datetime | None      # response_due cut to whole seconds, as Zammad stores it
    extractions: tuple[Extraction, ...]
    tool_calls: tuple[ToolCall, ...]
    run_started_at: datetime
    run_finished_at: datetime


# ---------------------------------------------------------------------------
# Reference lookups, built once
# ---------------------------------------------------------------------------

class Lookups:
    def __init__(self, ref):
        contracts = {c["contract_number"]: c for c in ref.rows("helpdesk", "contracts")}
        self.contract_id = {n: c["id"] for n, c in contracts.items()}
        self.coverage = {(r["contract_id"], r["category"]): r["covered"] == "t"
                         for r in ref.rows("helpdesk", "contract_coverage")}
        self.rules = {(r["contract_id"], r["urgency"]): SlaRule(
                          int(r["response_hours"]), int(r["resolution_hours"]),
                          r["business_hours_only"] == "t", r["clause_ref"])
                      for r in ref.rows("helpdesk", "sla_rules")}
        # Since 2026-12-03: the contract's business-hours canton and its Annex B days.
        self.contract_canton = {n: c["business_hours_canton"] for n, c in contracts.items()}
        self.overrides: dict[str, dict[date, bool]] = {n: {} for n in contracts}
        number_of = {c["id"]: n for n, c in contracts.items()}
        for o in ref.rows("helpdesk", "contract_calendar_overrides"):
            self.overrides[number_of[o["contract_id"]]][date.fromisoformat(o["day"])] = o["is_holiday"] == "t"

    def rule(self, contract_number: str, urgency: str) -> SlaRule:
        key = (self.contract_id[contract_number], urgency)
        if key not in self.rules:
            raise GeneratorError(f"no SLA rule for {contract_number} / {urgency}")
        return self.rules[key]

    def covered(self, contract_number: str, category: str) -> bool:
        key = (self.contract_id[contract_number], category)
        if key not in self.coverage:
            raise GeneratorError(f"no coverage row for {contract_number} / {category}")
        return self.coverage[key]


# ---------------------------------------------------------------------------
# SLA deadlines: the agent's own code, the agent's own inputs
# ---------------------------------------------------------------------------

def sla_deadlines(sla, rule: SlaRule, article_at: datetime, canton: str,
                  overrides: dict[date, bool] | None = None):
    """Response and resolution deadlines exactly as the live agent computes them.

    Before 2026-12-03 the agent passed the BUILDING's canton and no overrides.
    Since then it passes the contract's business_hours_canton and the contract's
    overrides (sla.py commit 2bc67ea). overrides=None calls sla.py the old way.
    """
    extra = {} if overrides is None else {"overrides": overrides}
    response = sla.deadline(article_at, rule.response_hours, rule.business_hours_only, canton, **extra)
    resolution = sla.deadline(article_at, rule.resolution_hours, rule.business_hours_only, canton, **extra)
    return response, resolution, response.replace(microsecond=0)


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------

def _uniform_int(rng: random.Random, bounds) -> int:
    return rng.randint(int(bounds[0]), int(bounds[1]))


def _ms(n: float) -> timedelta:
    return timedelta(milliseconds=n)


def triage_one(arrival: Arrival, run_no: int, cfg: dict, look: Lookups, sla, book: SlotBook) -> Triage:
    rng = random.Random(f"{cfg['seed']}:triage:{arrival.building_code}:"
                        f"{arrival.unit_number}:{arrival.received_at.isoformat()}")
    intake, agent = cfg["intake"], cfg["agent"]
    reasons: set[str] = set()
    current = arrival.received_at.date() >= agent["current_behaviour_from"]
    # Draws added in M4.3 use their own stream, so the main stream (and with it every
    # existing request) stays exactly as before.
    rng_usage = random.Random(f"{cfg['seed']}:usage:{arrival.building_code}:"
                              f"{arrival.unit_number}:{arrival.received_at.isoformat()}")

    # 1. Intake ----------------------------------------------------------------
    article_at = arrival.received_at + _ms(_uniform_int(rng, cfg["zammad_behaviour"]["article_offset_ms"]))
    if rng.random() < intake["unknown_sender"]:
        reasons |= {"unknown_sender", "unit_unclear"}     # SOURCED: run 97
    elif rng.random() < intake["unit_unclear"]:
        reasons.add("unit_unclear")                       # SOURCED: run 98
    building_resolved = "unit_unclear" not in reasons

    is_request = rng.random() >= intake["not_a_request"]
    if is_request:
        category, urgency = arrival.category, arrival.urgency
    else:
        reasons.add("not_a_request")
        category = F.NOT_A_REQUEST_CLASSIFICATION["category"]
        urgency = F.NOT_A_REQUEST_CLASSIFICATION["urgency"]

    # Timeline: run start, then get_ticket and identify_sender ------------------
    run_started_at = arrival.received_at + timedelta(seconds=rng.uniform(*agent["run_start_delay_seconds"]))
    calls: list[ToolCall] = []
    clock = run_started_at

    def call(tool: str, first: bool = False) -> None:
        nonlocal clock
        gap = _uniform_int(rng, F.FIRST_CALL_GAP_MS if first else F.CALL_GAP_MS)
        latency = _uniform_int(rng, F.TOOL_LATENCY_MS[tool])
        clock = clock + _ms(gap + latency)
        calls.append(ToolCall(F.SERVER[tool], tool, latency, clock))

    call(F.BEFORE_MODEL[0], first=True)
    call(F.BEFORE_MODEL[1])

    # 2. The model --------------------------------------------------------------
    extractions: list[Extraction] = []
    if urgency == "emergency" and rng.random() < agent["safety_rule_share_of_emergencies"]:
        extractions.append(Extraction(0, "safety_rule", None, None, None, None, None, 0,
                                      None, None, None, None, clock + _ms(1)))

    def model_call(attempt: int, source: str, low: bool) -> Extraction:
        nonlocal clock
        m = agent[source]
        latency = _uniform_int(rng, m["latency_ms"])
        clock = clock + _ms(latency)
        conf = rng.uniform(*agent["confidence"]["low" if low else "confident"])
        return Extraction(attempt, source, m["name"], category, urgency, is_request,
                          round(conf, 2), 0,
                          _uniform_int(rng, m["prompt_tokens"]), _uniform_int(rng, m["completion_tokens"]),
                          _uniform_int(rng, m["cost_microusd"]), latency, clock)

    roll = rng.random()
    if roll < agent["small_model_invalid_share"]:
        # Output failed validation. Logged without tokens or cost before the switch
        # (SOURCED: run 97), with them after it (dispatch-workflow, 2026-12-03).
        sm = agent["small_model"]
        latency = _uniform_int(rng, sm["failed_latency_ms"])
        clock = clock + _ms(latency)
        usage = ((_uniform_int(rng_usage, sm["failed_prompt_tokens"]),
                  _uniform_int(rng_usage, sm["failed_completion_tokens"]),
                  _uniform_int(rng_usage, sm["failed_cost_microusd"])) if current else (None, None, None))
        extractions.append(Extraction(1, "small_model", sm["name"], None, None, None,
                                      None, 1, *usage, latency, clock))
        extractions.append(model_call(2, "large_model", low=False))
    elif roll < agent["small_model_invalid_share"] + agent["small_model_low_confidence_share"]:
        extractions.append(model_call(1, "small_model", low=True))
        still_low = rng.random() < agent["large_model_still_low_share"]
        extractions.append(model_call(2, "large_model", low=still_low))
    else:
        extractions.append(model_call(1, "small_model", low=False))
    # The agent keeps the attempt with the highest confidence (extract.py:169).
    kept = max((e.confidence for e in extractions if e.confidence is not None))
    if kept < F.CONFIDENCE_THRESHOLD:
        reasons.add("low_confidence")

    if urgency == "emergency":
        reasons.add("emergency")

    # 3. Building checks ---------------------------------------------------------
    covered, rule, candidates, no_slot_reason, sla_achievable = None, None, [], None, None
    response_due = resolution_due = fm_sla_due = None
    calendar_canton = calendar_overrides = None
    if building_resolved:
        call("check_coverage")
        covered = look.covered(arrival.contract_number, category)
        call("compute_sla_deadline")
        rule = look.rule(arrival.contract_number, urgency)
        # The agent uses the article time with full precision (SOURCED: ticket 102).
        if current:
            calendar_canton = look.contract_canton[arrival.contract_number]
            overrides = look.overrides[arrival.contract_number]
            calendar_overrides = len(overrides)
            response_due, resolution_due, fm_sla_due = sla_deadlines(
                sla, rule, article_at, calendar_canton, overrides)
        else:
            response_due, resolution_due, fm_sla_due = sla_deadlines(sla, rule, article_at, arrival.canton)
        call("find_technician")
        candidates = book.find(arrival.region, category, clock)   # free slots from "now"
        if not candidates:
            no_slot_reason = ("no_free_slots" if book.skilled(arrival.region, category)
                              else "no_technician_with_skill_in_region")
        call("get_clause")

        if not covered:
            reasons.add("not_covered")
        if not candidates:
            reasons.add("no_technician")
        if rng.random() < agent["cost_risk_share"]:
            reasons.add("cost_risk")
        if candidates and not (F.SLA_CHECK_SKIPS_EMERGENCY and urgency == "emergency"):
            sla_achievable = candidates[0].starts_at <= resolution_due
            if not sla_achievable:
                reasons.add("sla_at_risk")

    # 4. The decision (role card) and acting on it ---------------------------------
    ordered = tuple(r for r in F.REASON_ORDER if r in reasons)
    escalated = bool(ordered)
    outcome = F.ESCALATED if escalated else F.ROUTINE
    held_slot_id = None
    if not escalated:
        call("hold_slot")
        book.hold(candidates[0], run_no, clock)   # routine always has a candidate
        held_slot_id = candidates[0].id
    if "cost_risk" in reasons:
        call("get_clause")                     # the cost limit clause (4.1) is quoted
    for tool in F.WRITE_BACK:
        call(tool)
    run_finished_at = clock + _ms(_uniform_int(rng, (1, 8)))

    tags = (F.TAG_ALWAYS,)
    if escalated:
        tags += (F.TAG_ESCALATED,) + tuple(F.RULES[r][2] for r in ordered if F.RULES[r][2])

    return Triage(
        run_no=run_no, arrival=arrival, article_at=article_at, category=category, urgency=urgency,
        building_resolved=building_resolved, reasons=ordered,
        decision="escalated" if escalated else "routine",
        group=outcome["group"], agent_status=outcome["agent_status"], run_status=outcome["run_status"],
        zammad_priority=F.ZAMMAD_PRIORITY[urgency], tags=tags,
        approval_reason="; ".join(F.RULES[r][0] for r in ordered) if escalated else None,
        covered=covered, candidate_slot_ids=tuple(c.id for c in candidates),
        no_slot_reason=no_slot_reason, sla_achievable=sla_achievable, held_slot_id=held_slot_id,
        sla_rule=rule, calendar_canton=calendar_canton, calendar_overrides=calendar_overrides,
        response_due=response_due, resolution_due=resolution_due, fm_sla_due=fm_sla_due,
        extractions=tuple(extractions), tool_calls=tuple(calls),
        run_started_at=run_started_at, run_finished_at=run_finished_at,
    )


def triage_all(arrivals: list[Arrival], cfg: dict, ref, sla, book: SlotBook) -> list[Triage]:
    """One run per arrival, in arrival order, sharing the slot book."""
    look = Lookups(ref)
    return [triage_one(a, i + 1, cfg, look, sla, book) for i, a in enumerate(arrivals)]
