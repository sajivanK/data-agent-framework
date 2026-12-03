"""The technicians' calendar: slots, and who holds or books them.

Mirrors the help desk's technician_slots table and its find_technician tool:
active technicians get fixed two-hour slots on weekdays, and a slot is free,
held (by an agent run, waiting for a human to confirm) or booked.

Because the simulation runs in time order, a slot held by an earlier ticket
is not free for a later one. That is what makes `no_technician` (everyone
booked) and `sla_at_risk` (the first free slot is too late) appear when a
region gets busy, just like in the live system.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from packs.fm.generator.agent_facts import MAX_CANDIDATES
from packs.fm.generator.config import GeneratorError

LOCAL = ZoneInfo("Europe/Zurich")


@dataclass
class Slot:
    id: int
    technician_id: int
    technician_name: str
    region: str
    skills: frozenset[str]
    starts_at: datetime          # UTC
    ends_at: datetime
    status: str = "free"         # free, held, booked
    held_for_run: int | None = None


@dataclass(frozen=True)
class SlotAction:
    at: datetime
    slot_id: int
    action: str                  # hold, book (a human books a free slot), confirm (held -> booked), release
    run_no: int
    user_id: int | None = None   # the dispatcher's Zammad user id; None for the agent's hold

    @property
    def actor(self) -> str:
        """As the help desk's slot_events records it (migration 008)."""
        return "agent" if self.action == "hold" else "dispatcher"


@dataclass
class SlotBook:
    slots: list[Slot]
    log: list[SlotAction] = field(default_factory=list)
    _by_skill: dict[tuple[str, str], list[Slot]] = field(default_factory=dict)
    _starts: dict[tuple[str, str], list[datetime]] = field(default_factory=dict)

    def __post_init__(self):
        for s in self.slots:          # slots are already in (start, name) order
            for skill in s.skills:
                self._by_skill.setdefault((s.region, skill), []).append(s)
        for key, items in self._by_skill.items():
            self._starts[key] = [s.starts_at for s in items]

    def find(self, region: str, category: str, earliest: datetime) -> list[Slot]:
        """find_technician: free slots from `earliest`, by start time then name, at most 3."""
        key = (region, category)
        items = self._by_skill.get(key, [])
        found = []
        for s in items[bisect_left(self._starts.get(key, []), earliest):]:
            if s.status == "free":
                found.append(s)
                if len(found) == MAX_CANDIDATES:
                    break
        return found

    def get(self, slot_id: int) -> Slot:
        return self.slots[slot_id - 1]          # ids are 1, 2, 3 ... in list order

    def skilled(self, region: str, category: str) -> bool:
        return (region, category) in self._by_skill

    def _change(self, slot: Slot, at: datetime, action: str, run_no: int,
                expect: str, status: str, held_for: int | None, user_id: int | None = None) -> None:
        if slot.status != expect:
            raise GeneratorError(f"slot {slot.id} is {slot.status}, cannot {action} it")
        slot.status, slot.held_for_run = status, held_for
        self.log.append(SlotAction(at, slot.id, action, run_no, user_id))

    def hold(self, slot: Slot, run_no: int, at: datetime) -> None:
        """The agent holds a free slot (hold_slot)."""
        self._change(slot, at, "hold", run_no, "free", "held", run_no)

    def confirm(self, slot: Slot, run_no: int, at: datetime, user_id: int) -> None:
        """A dispatcher confirms the slot the agent held (help desk confirm_slot, since 2026-12-03)."""
        self._change(slot, at, "confirm", run_no, "held", "booked", run_no, user_id)

    def book(self, slot: Slot, run_no: int, at: datetime, user_id: int) -> None:
        """A dispatcher books a free slot directly (help desk book_slot, since 2026-12-03)."""
        self._change(slot, at, "book", run_no, "free", "booked", run_no, user_id)

    def release(self, slot: Slot, run_no: int, at: datetime, user_id: int) -> None:
        """A dispatcher gives a held slot back (release_slot: only the run that holds it)."""
        if slot.held_for_run != run_no:
            raise GeneratorError(f"run {run_no} cannot release slot {slot.id}, run {slot.held_for_run} holds it")
        self._change(slot, at, "release", run_no, "held", "free", None, user_id)


def build_slot_book(cfg: dict, ref) -> SlotBook:
    grid = cfg["technician_slots"]
    first = cfg["period"]["start"]
    last = cfg["period"]["end"] + timedelta(days=grid["days_after_period"])
    technicians = [t for t in ref.rows("helpdesk", "technicians") if t["active"] == "t"]

    # Each technician keeps the public holidays of their home canton (help desk
    # migration 008, 2026-12-03), from the same holidays package as the help desk.
    days_off: dict[str, frozenset[date]] = {}
    if grid["skip_public_holidays"]:
        import holidays
        years = list(range(first.year, last.year + 1))
        for t in technicians:
            canton = t.get("home_canton") or ""
            if not canton:
                raise GeneratorError(f"technician {t['name']} has no home_canton in the reference "
                                     "export (help desk migration 008 not applied?)")
            if canton not in days_off:
                days_off[canton] = frozenset(holidays.country_holidays("CH", subdiv=canton, years=years))

    raw = []
    day = first
    while day <= last:
        if day.weekday() < 5 or not grid["weekdays_only"]:
            for hour in grid["hours_local"]:
                start = datetime.combine(day, time(hour), tzinfo=LOCAL).astimezone(timezone.utc)
                end = start + timedelta(hours=grid["length_hours"])
                for t in technicians:
                    if day in days_off.get(t.get("home_canton") or "", frozenset()):
                        continue
                    raw.append((start, t["name"], t, end))
        day += timedelta(days=1)

    raw.sort(key=lambda r: (r[0], r[1]))     # find_technician orders by start, then name
    slots = [Slot(id=i + 1, technician_id=int(t["id"]), technician_name=name, region=t["region"],
                  skills=frozenset(t["skills"].strip("{}").split(",")), starts_at=start, ends_at=end)
             for i, (start, name, t, end) in enumerate(raw)]
    return SlotBook(slots)
