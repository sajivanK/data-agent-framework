"""The whole simulation: arrivals, the agent, and the people, in true time order.

This is a discrete-event simulation. Every action is an event with a time, and
a priority queue always hands out the earliest one next. That matters because
actions compete for the same technician slots: a slot a dispatcher books at
10:05 must already be taken when a ticket arriving at 10:06 looks for one.

Events:
  triage      a request arrives, the agent runs (triage.py) and may hold a slot
  dispatch    a person picks the ticket up: decides the approval, replies,
              confirms or books a slot, or merges or closes the ticket
  reopen      the tenant writes again after the ticket was closed
  redispatch  a person picks the reopened ticket up and sends a technician again

Everything a person does is SIMULATED from the rates in synthetic.yaml. The
live help desk records none of it yet except in Zammad (M7 list).

The result is one Life per ticket: the agent's triage, the approval decision,
and the list of Zammad events (replies, state changes) with their times. The
writers (6c) turn Lives into rows and cut everything after the snapshot time.
"""

from __future__ import annotations

import heapq
import math
import random
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from packs.fm.generator.agent_facts import REASON_ORDER
from packs.fm.generator.arrivals import Arrival, generate_arrivals
from packs.fm.generator.slots import SlotBook, build_slot_book
from packs.fm.generator.triage import Lookups, Triage, triage_one

LOCAL = ZoneInfo("Europe/Zurich")
SYSTEM_USER = 1          # Zammad's "-" user: auto-closes pending close tickets (SOURCED: ticket #77)


@dataclass(frozen=True)
class ZEvent:
    """Something a person or Zammad does to a ticket after the agent run."""
    at: datetime
    kind: str            # reply (public agent article), customer_article, state
    user_id: int | None  # None: the ticket's customer
    data: dict = field(default_factory=dict)   # state: from, to, pending_time


@dataclass
class Approval:
    status: str                      # approved, edited, rejected
    created_at: datetime
    decided_at: datetime
    decided_by: int                  # the dispatcher's Zammad user id


@dataclass
class Life:
    triage: Triage
    rng: random.Random
    duplicate_of: int | None = None  # run_no of the original ticket
    approval: Approval | None = None
    events: list[ZEvent] = field(default_factory=list)
    slot_ids: list[int] = field(default_factory=list)   # slots that did the work (one per visit)
    contractor_visits: int = 0                           # work done without a slot
    first_reply_at: datetime | None = None
    completed_at: datetime | None = None                 # first time the work was done
    reopened: bool = False
    outcome: str = ""                                    # done, rejected, merged

    @property
    def run_no(self) -> int:
        return self.triage.run_no

    def state(self, at: datetime, old: str, new: str, user: int | None, **data) -> None:
        self.events.append(ZEvent(at, "state", user, {"from": old, "to": new, **data}))


@dataclass
class Result:
    lives: list[Life]
    book: SlotBook
    snapshot_at: datetime
    clock: Clock
    business: dict[int, bool]    # run_no -> counts working hours (True) or clock hours


def snapshot_time(cfg: dict) -> datetime:
    """The moment the synthetic snapshot is taken: midnight after the period ends."""
    end = cfg["period"]["end"] + timedelta(days=1)
    return datetime.combine(end, time(0), tzinfo=LOCAL).astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Working time: people work Monday to Friday, 08:00 to 17:00, not on the canton's
# holidays. Same calendar as the help desk's sla.py, so we reuse its building blocks.
# ---------------------------------------------------------------------------

class Clock:
    def __init__(self, sla):
        self.sla = sla

    def add(self, start: datetime, hours: float, business: bool, canton: str) -> datetime:
        if not business:
            return start + timedelta(hours=hours)
        sla = self.sla
        cur = start.astimezone(sla.SWISS)
        left = timedelta(hours=hours)
        while True:
            day = cur.date()
            if not sla.is_business_day(day, canton):
                cur = datetime.combine(day + timedelta(days=1), sla.OPEN, tzinfo=sla.SWISS)
                continue
            if cur.time() < sla.OPEN:
                cur = datetime.combine(day, sla.OPEN, tzinfo=sla.SWISS)
            close = datetime.combine(day, sla.CLOSE, tzinfo=sla.SWISS)
            if cur >= close:
                cur = datetime.combine(day + timedelta(days=1), sla.OPEN, tzinfo=sla.SWISS)
                continue
            if left <= close - cur:
                return (cur + left).astimezone(timezone.utc)
            left -= close - cur
            cur = datetime.combine(day + timedelta(days=1), sla.OPEN, tzinfo=sla.SWISS)


    def hours_between(self, start: datetime, end: datetime, business: bool, canton: str) -> float:
        """The inverse of add(): working hours (or clock hours) from start to end."""
        if not business:
            return (end - start).total_seconds() / 3600
        sla, total = self.sla, 0.0
        cur, end_local = start.astimezone(sla.SWISS), end.astimezone(sla.SWISS)
        while cur < end_local:
            day = cur.date()
            nxt = datetime.combine(day + timedelta(days=1), sla.OPEN, tzinfo=sla.SWISS)
            if sla.is_business_day(day, canton):
                lo = max(cur, datetime.combine(day, sla.OPEN, tzinfo=sla.SWISS))
                hi = min(end_local, datetime.combine(day, sla.CLOSE, tzinfo=sla.SWISS))
                if hi > lo:
                    total += (hi - lo).total_seconds() / 3600
            cur = nxt
        return total


def _lognormal(rng: random.Random, median: float, sigma: float) -> float:
    return rng.lognormvariate(math.log(median), sigma)


def _minutes(rng: random.Random, bounds) -> timedelta:
    return timedelta(minutes=rng.uniform(*bounds))


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------

class Simulation:
    def __init__(self, cfg: dict, ref, sla):
        self.cfg, self.sla = cfg, sla
        self.h = cfg["handling"]
        self.look = Lookups(ref)
        self.book = build_slot_book(cfg, ref)
        self.clock = Clock(sla)
        self.queue: list = []
        self.seq = 0                  # tie-breaker: same time, first scheduled goes first
        self.lives: list[Life] = []
        self.run_no_of: dict[int, int] = {}     # id(arrival) -> run_no
        self.duplicate_of: dict[int, Arrival] = {}

    # -- queue ------------------------------------------------------------------
    def schedule(self, at: datetime, kind: str, payload) -> None:
        self.seq += 1
        heapq.heappush(self.queue, (at, self.seq, kind, payload))

    def run(self, arrivals: list[Arrival]) -> Result:
        for a in self._with_duplicates(arrivals):
            self.schedule(a.received_at, "triage", a)
        handlers = {"triage": self.on_triage, "dispatch": self.on_dispatch,
                    "reopen": self.on_reopen, "redispatch": self.on_redispatch}
        while self.queue:
            at, _, kind, payload = heapq.heappop(self.queue)
            handlers[kind](at, payload)
        return Result(self.lives, self.book, snapshot_time(self.cfg), self.clock,
                      {l.run_no: self._business(l) for l in self.lives})

    def _with_duplicates(self, arrivals: list[Arrival]) -> list[Arrival]:
        """Some problems are reported twice. The copy arrives a little later."""
        out = list(arrivals)
        for a in arrivals:
            rng = random.Random(f"{self.cfg['seed']}:duplicate:{a.building_code}:{a.received_at.isoformat()}")
            if rng.random() < self.cfg["intake"]["duplicate"]:
                copy = replace(a, received_at=a.received_at + _minutes(rng, self.h["duplicate_delay_minutes"]))
                out.append(copy)
                self.duplicate_of[id(copy)] = a
        return out

    # -- helpers ----------------------------------------------------------------
    def _weak(self, life: Life) -> tuple[float, float]:
        """(first_response_factor, resolution_factor) from the weak spots that match."""
        a, t = life.triage.arrival, life.triage
        month = a.received_at.astimezone(LOCAL).month
        response = resolution = 1.0
        for spot in self.cfg["weak_spots"]:
            m = spot["match"]
            if (m.get("building", a.building_code) == a.building_code
                    and m.get("region", a.region) == a.region
                    and m.get("category", t.category) == t.category
                    and month in m.get("months", range(1, 13))):
                response *= spot.get("first_response_factor", 1.0)
                resolution *= spot.get("resolution_factor", 1.0)
        return response, resolution

    def _business(self, life: Life) -> bool:
        """Do people count working hours or clock hours for this ticket?"""
        t = life.triage
        if t.urgency == "emergency":
            return False
        return t.sla_rule.business_hours_only if t.sla_rule else True

    def _dispatcher(self, life: Life) -> int:
        return life.rng.choice(self.cfg["dispatcher_user_ids"])

    def _outcome(self, life: Life) -> str:
        outcomes = self.cfg["approvals"]["outcomes"]
        key = next((r for r in REASON_ORDER if r in life.triage.reasons and r in outcomes), "default")
        weights = outcomes[key]
        names = sorted(weights)
        return life.rng.choices(names, weights=[weights[n] for n in names])[0]

    # -- events -----------------------------------------------------------------
    def on_triage(self, at: datetime, arrival: Arrival) -> None:
        run_no = len(self.lives) + 1
        triage = triage_one(arrival, run_no, self.cfg, self.look, self.sla, self.book)
        rng = random.Random(f"{self.cfg['seed']}:life:{arrival.building_code}:"
                            f"{arrival.unit_number}:{arrival.received_at.isoformat()}")
        life = Life(triage, rng)
        self.run_no_of[id(arrival)] = run_no
        original = self.duplicate_of.get(id(arrival))
        if original is not None:
            life.duplicate_of = self.run_no_of[id(original)]
        self.lives.append(life)

        # When does a person pick it up? Lognormal around the group's median.
        t = triage
        if t.urgency == "emergency":
            median_min, business = self.h["first_response_median_min"]["emergency"], False
        else:
            median_min, business = self.h["first_response_median_min"][t.group], self._business(life)
        factor, _ = self._weak(life)
        minutes = _lognormal(rng, median_min * factor, self.h["response_spread"])
        start = max(t.run_finished_at, t.article_at)
        pickup = self.clock.add(start, minutes / 60, business, t.arrival.canton)
        self.schedule(pickup, "dispatch", life)

    def on_dispatch(self, at: datetime, life: Life) -> None:
        t, rng = life.triage, life.rng
        user = self._dispatcher(life)

        if t.decision == "escalated":
            decided = max(t.run_finished_at + timedelta(seconds=1),
                          at - _minutes(rng, self.cfg["approvals"]["decision_minutes_before_reply"]))
            status = "rejected" if life.duplicate_of else self._outcome(life)
            life.approval = Approval(status, t.run_finished_at, decided, user)

        # A duplicate: merge it into the first report, give back any held slot.
        if life.duplicate_of:
            if t.held_slot_id:
                self.book.release(self.book.get(t.held_slot_id), life.run_no, at, user)
            life.state(at, "new", "merged", user)
            life.outcome = "merged"
            return

        # The first public reply: this is the response (clause 5.0).
        life.first_reply_at = at
        life.events.append(ZEvent(at, "reply", user))

        if life.approval and life.approval.status == "rejected":
            # Not a request, not covered, or not a real sender: answer and close.
            closed = at + _minutes(rng, self.h["rejected_close_minutes"])
            life.state(closed, "new", "closed", user)
            life.outcome = "rejected"
            return

        life.state(at, "new", "open", user)
        visit_end = self._send_technician(life, at, user, held_slot_id=t.held_slot_id)
        self._finish_work(life, at, visit_end, user, first_visit=True)

    def _send_technician(self, life: Life, at: datetime, user: int, held_slot_id: int | None) -> datetime:
        """Confirm the held slot, or book the first free one. Returns when the visit ends."""
        t = life.triage
        if t.urgency == "emergency":
            life.contractor_visits += 1       # on-call technician, no planned slot (pipeline.py:179)
            return at
        if held_slot_id:
            slot = self.book.get(held_slot_id)
            if slot.starts_at >= at:
                self.book.confirm(slot, life.run_no, at, user)
                life.slot_ids.append(slot.id)
                return slot.ends_at
            # The held slot already passed while nobody confirmed it: give it back.
            self.book.release(slot, life.run_no, at, user)
        found = self.book.find(t.arrival.region, t.category, at)
        if not found:
            life.contractor_visits += 1       # nobody in the region with the skill: external firm
            return at
        self.book.book(found[0], life.run_no, at, user)
        life.slot_ids.append(found[0].id)
        return found[0].ends_at

    def _finish_work(self, life: Life, start: datetime, visit_end: datetime, user: int,
                     first_visit: bool) -> None:
        t, rng, h = life.triage, life.rng, self.h
        canton, business = t.arrival.canton, self._business(life)
        _, weak = self._weak(life)

        if t.urgency == "emergency":
            median = h["emergency_resolution_median_hours"]
        else:
            median = h["resolution_median_hours"][t.category] * h["tier_speed"][t.arrival.tier]
        median *= weak
        if not first_visit:
            median *= h["reopen_resolution_factor"]
        hours = _lognormal(rng, median, h["resolution_spread"])
        done = max(self.clock.add(start if not first_visit else t.article_at, hours, business, canton),
                   visit_end)

        # Sometimes the technician has to wait for parts or access (pending reminder).
        if rng.random() < h["on_hold_share"]:
            hold_from = visit_end + _minutes(rng, (5, 60))
            hold_until = self.clock.add(hold_from, _lognormal(rng, h["on_hold_median_hours"],
                                                              h["resolution_spread"]), True, canton)
            life.state(hold_from, "open", "pending reminder", user, pending_time=hold_until)
            life.state(hold_until, "pending reminder", "open", user, pending_time=None)
            done = max(done, self.clock.add(hold_until, rng.uniform(1, 4), True, canton))

        if first_visit:
            life.completed_at = done
        # Work done: pending close for 72 h, then Zammad closes it (system user).
        pending = done + timedelta(hours=h["pending_close_hours"])
        life.state(done, "open", "pending close", user, pending_time=pending)
        closed = pending + _minutes(rng, h["auto_close_delay_minutes"])
        life.state(closed, "pending close", "closed", SYSTEM_USER, pending_time=None)
        life.outcome = "done"

        if first_visit:
            rate = h["reopen_rate"].get(t.category, h["reopen_rate"]["default"])
            if rng.random() < rate:
                days = rng.uniform(*h["reopen_after_days"])
                self.schedule(closed + timedelta(days=days), "reopen", life)

    def on_reopen(self, at: datetime, life: Life) -> None:
        """The tenant writes again: Zammad reopens the ticket."""
        life.reopened = True
        life.events.append(ZEvent(at, "customer_article", None))
        life.state(at, "closed", "open", None)
        t = life.triage
        minutes = _lognormal(life.rng, self.h["first_response_median_min"]["Dispatch"], self.h["response_spread"])
        pickup = self.clock.add(at, minutes / 60, self._business(life), t.arrival.canton)
        self.schedule(pickup, "redispatch", life)

    def on_redispatch(self, at: datetime, life: Life) -> None:
        user = self._dispatcher(life)
        life.events.append(ZEvent(at, "reply", user))
        visit_end = self._send_technician(life, at, user, held_slot_id=None)
        self._finish_work(life, at, visit_end, user, first_visit=False)


def simulate(cfg: dict, ref, sla) -> Result:
    result = Simulation(cfg, ref, sla).run(generate_arrivals(cfg, ref))
    for life in result.lives:
        life.events.sort(key=lambda e: e.at)
    return result
