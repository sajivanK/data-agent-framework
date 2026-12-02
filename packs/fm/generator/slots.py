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


@dataclass
class SlotBook:
    slots: list[Slot]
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

    def skilled(self, region: str, category: str) -> bool:
        return (region, category) in self._by_skill

    def hold(self, slot: Slot, run_no: int) -> None:
        if slot.status != "free":
            raise GeneratorError(f"slot {slot.id} is {slot.status}, cannot hold it")
        slot.status, slot.held_for_run = "held", run_no


def build_slot_book(cfg: dict, ref) -> SlotBook:
    grid = cfg["technician_slots"]
    if grid["skip_public_holidays"]:
        raise GeneratorError(
            "technician_slots.skip_public_holidays: true is not supported yet. A region "
            "spans several cantons, so first decide which canton's holidays a technician keeps")

    first = cfg["period"]["start"]
    last = cfg["period"]["end"] + timedelta(days=grid["days_after_period"])
    technicians = [t for t in ref.rows("helpdesk", "technicians") if t["active"] == "t"]

    raw = []
    day = first
    while day <= last:
        if day.weekday() < 5 or not grid["weekdays_only"]:
            for hour in grid["hours_local"]:
                start = datetime.combine(day, time(hour), tzinfo=LOCAL).astimezone(timezone.utc)
                end = start + timedelta(hours=grid["length_hours"])
                for t in technicians:
                    raw.append((start, t["name"], t, end))
        day += timedelta(days=1)

    raw.sort(key=lambda r: (r[0], r[1]))     # find_technician orders by start, then name
    slots = [Slot(id=i + 1, technician_id=int(t["id"]), technician_name=name, region=t["region"],
                  skills=frozenset(t["skills"].strip("{}").split(",")), starts_at=start, ends_at=end)
             for i, (start, name, t, end) in enumerate(raw)]
    return SlotBook(slots)