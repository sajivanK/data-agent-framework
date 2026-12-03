"""The writers: turn simulated lives into a snapshot with exactly the live shapes.

The output is a normal snapshot folder (one CSV per table and a manifest), so the
normal loader loads it with --snapshot-dir. Three rules keep it honest:

  1. Same columns, same formats. Column lists come from the connectors, so a CSV
     can never drift from what the real export produces. Values look like the
     connector's output too, including its privacy rules: no values on
     notification rows, no owner names, arguments and results only for
     allowlisted tools.
  2. A ticket row is the sum of its history. Every change is first written as a
     history row; the ticket row is then folded from those rows. They cannot
     disagree, because one is computed from the other.
  3. Nothing after the snapshot time. Rows created later are dropped and every
     state is "as of" that moment, like a real export taken that night.

Reference tables are copied byte for byte from the real snapshot, except
history_attributes: Zammad creates attribute rows the first time one is used,
so attributes the synthetic history needs but the live system has not used yet
are appended with new ids, the way Zammad would.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from core.definitions import load_deployment
from core.manifest import MANIFEST_NAME, build_manifest
from packs.fm.generator import agent_facts as F
from packs.fm.generator.config import GeneratorError, config_path
from packs.fm.generator.reference import REFERENCE_TABLES
from packs.fm.generator.simulation import Life, Result
from packs.fm.generator.sla_guard import VENDOR_DIR, content_hash

LOCAL = ZoneInfo("Europe/Zurich")
GENERATED = {
    "zammad": ["tickets", "ticket_articles", "histories", "history_attributes"],
    "helpdesk": ["agent_runs", "extractions", "tool_calls", "approvals", "technician_slots",
                 "slot_events"],
}
TICKET_ID_OFFSET = 1000          # synthetic ticket ids 1001, 1002 ... (live ids are below 200)
TICKET_NUMBER_OFFSET = 70000     # synthetic ticket numbers 70001 ... (live numbers are 54xxx)
CUSTOMER_ID_OFFSET = 2000        # one synthetic customer user per unit; users are never exported

# Allowlisted tools whose arguments and results are exported (connector rule).
EXPORTED_TOOLS = {"check_coverage", "compute_sla_deadline", "find_technician", "hold_slot",
                  "release_slot", "set_triage_fields", "move_to_group", "add_tags"}

# History attributes whose values the connector keeps (connectors/zammad/tables.yaml).
VALUE_ATTRIBUTES = {"state", "group", "priority", "tag", "fm_category", "fm_building", "fm_unit",
                    "fm_sla_due", "fm_agent_status", "close_at", "last_close_at", "pending_time",
                    "first_response_at", "last_contact_at", "last_contact_customer_at",
                    "last_contact_agent_at", "last_owner_update_at"}

# ---------------------------------------------------------------------------
# Formats, exactly as psql's COPY ... CSV produces them
# ---------------------------------------------------------------------------

def zts(dt: datetime | None) -> str | None:
    """Zammad timestamp: UTC without zone, millisecond precision."""
    if dt is None:
        return None
    dt = dt.astimezone(timezone.utc)
    return f"{dt:%Y-%m-%d %H:%M:%S}.{dt.microsecond // 1000:03d}"


def hts(dt: datetime | None) -> str | None:
    """Help desk timestamptz in UTC."""
    if dt is None:
        return None
    return f"{dt.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S.%f}+00"


def hvalue(dt: datetime) -> str:
    """A time inside a Zammad history value: whole seconds, 'UTC' (SOURCED: ticket #77)."""
    return f"{dt.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC"


def iso_z(dt: datetime) -> str:
    """Zammad API style, as in get_ticket and set_triage_fields results."""
    dt = dt.astimezone(timezone.utc)
    return f"{dt:%Y-%m-%dT%H:%M:%S}.{dt.microsecond // 1000:03d}Z"


def iso_utc(dt: datetime) -> str:
    """Help desk tool style, e.g. 2026-12-02T09:49:56.332000+00:00."""
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def swiss_label(dt: datetime) -> str:
    """e.g. 'Wed 2026-12-02 10:49 (Swiss time)' (SOURCED: compute_sla_deadline result)."""
    return f"{dt.astimezone(LOCAL):%a %Y-%m-%d %H:%M} (Swiss time)"


def b(value: bool | None) -> str | None:
    return None if value is None else ("t" if value else "f")


def field(value) -> str:
    """One CSV field. NULL is empty and unquoted, an empty string is "" (as COPY does)."""
    if value is None:
        return ""
    text = str(value)
    if text == "" or any(c in text for c in ',"\n\r') or text != text.strip():
        return '"' + text.replace('"', '""') + '"'
    return text


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(",".join(columns) + "\n")
        for row in rows:
            missing = set(columns) - set(row)
            if missing:
                raise GeneratorError(f"{path.name}: row without {sorted(missing)}")
            f.write(",".join(field(row[c]) for c in columns) + "\n")


# ---------------------------------------------------------------------------
# Lookups by name, never by id
# ---------------------------------------------------------------------------

@dataclass
class Ids:
    group: dict[str, int]
    state: dict[str, int]
    priority: dict[str, int]
    article_type: dict[str, int]
    sender: dict[str, int]
    history_type: dict[str, int]
    history_attribute: dict[str, int]
    history_attribute_rows: list[dict]
    ticket_object: int
    agent_user: int
    system_user: int
    org_of_contract: dict[str, int]
    unit_id: dict[tuple[str, str], int]
    building_seq: dict[str, int]
    contract: dict[str, dict]
    coverage_clause: dict[tuple[str, str], str]


def _by_name(rows: list[dict], what: str, needed: list[str]) -> dict[str, int]:
    ids = {r["name"]: int(r["id"]) for r in rows}
    missing = [n for n in needed if n not in ids]
    if missing:
        raise GeneratorError(f"reference {what} has no {missing}")
    return ids


def build_ids(ref, dep) -> Ids:
    z = lambda t: ref.rows("zammad", t)
    h = lambda t: ref.rows("helpdesk", t)

    # History attributes: append the ones live Zammad has not created yet.
    attr_rows = [dict(r) for r in z("history_attributes")]
    attrs = {r["name"]: int(r["id"]) for r in attr_rows}
    next_id = max(attrs.values(), default=0) + 1
    for name in sorted(VALUE_ATTRIBUTES - {"first_response_at", "last_contact_agent_at"}):
        if name not in attrs:
            attrs[name] = next_id
            attr_rows.append({"id": str(next_id), "name": name})
            next_id += 1

    users = {r["login"]: int(r["id"]) for r in z("users")}
    zu = dep.raw["zammad_users"]
    for role in ("system", "service_agent"):
        if zu[role] not in users:
            raise GeneratorError(f"reference users have no {role} ({zu[role]})")

    org_by_client = {c["id"]: int(c["zammad_org_id"]) for c in h("client_orgs")}
    buildings = {b_["id"]: b_["code"] for b_ in h("buildings")}
    number_of = {c["id"]: c["contract_number"] for c in h("contracts")}
    return Ids(
        group=_by_name(z("groups"), "groups", ["Inbox", "Dispatch", "Needs Review"]),
        state=_by_name(z("ticket_states"), "ticket_states",
                       ["new", "open", "pending reminder", "pending close", "closed", "merged"]),
        priority=_by_name(z("ticket_priorities"), "ticket_priorities", ["1 low", "2 normal", "3 high"]),
        article_type=_by_name(z("ticket_article_types"), "ticket_article_types", ["web", "note"]),
        sender=_by_name(z("ticket_article_senders"), "ticket_article_senders", ["Agent", "Customer"]),
        history_type=_by_name(z("history_types"), "history_types",
                              ["created", "updated", "added", "notification"]),
        history_attribute=attrs, history_attribute_rows=attr_rows,
        ticket_object=_by_name(z("history_objects"), "history_objects", ["Ticket"])["Ticket"],
        agent_user=users[zu["service_agent"]], system_user=users[zu["system"]],
        org_of_contract={c["contract_number"]: org_by_client[c["client_org_id"]]
                         for c in h("contracts")},
        unit_id={(buildings[u["building_id"]], u["unit_number"]): int(u["id"]) for u in h("units")},
        building_seq={code: i for i, code in enumerate(sorted(buildings.values()), start=1)},
        contract={c["contract_number"]: c for c in h("contracts")},
        coverage_clause={(number_of[r["contract_id"]], r["category"]): r["clause_ref"]
                         for r in h("contract_coverage")},
    )


# ---------------------------------------------------------------------------
# One ticket: history rows first, then the ticket row folded from them
# ---------------------------------------------------------------------------

class TicketWriter:
    def __init__(self, life: Life, ids: Ids, cfg: dict, snap: datetime):
        self.life, self.ids, self.cfg, self.snap = life, ids, cfg, snap
        self.t = life.triage
        self.rng = random.Random(f"{cfg['seed']}:write:{life.run_no}")
        self.ticket_id = TICKET_ID_OFFSET + life.run_no
        a = self.t.arrival
        # One customer user per unit; building-level reports come from the property manager.
        if a.unit_number:
            self.customer = CUSTOMER_ID_OFFSET + ids.unit_id[(a.building_code, a.unit_number)]
        else:
            self.customer = CUSTOMER_ID_OFFSET + 90000 + ids.building_seq[a.building_code]
        # Zammad organization of the ticket: none for a sender it does not know. Zammad
        # creates such a sender as a new customer without organization (SOURCED: 54106).
        self.organization_id = ids.org_of_contract[a.contract_number]
        if "unknown_sender" in self.t.reasons:
            self.customer += 50000            # someone the help desk does not know
            self.organization_id = None
        self.history: list[dict] = []
        self.articles: list[dict] = []
        empty = cfg["zammad_behaviour"]["empty_text_field"]
        # Ticket fields that history changes. Unset text fields are '' (SOURCED).
        self.f = {"state": "new", "group": F.START_GROUP, "priority": F.ZAMMAD_DEFAULT_PRIORITY,
                  "fm_category": empty, "fm_building": empty, "fm_unit": empty,
                  "fm_sla_due": None, "fm_agent_status": empty, "pending_time": None,
                  "close_at": None, "last_close_at": None, "last_owner_update_at": None,
                  "last_contact_at": None, "last_contact_customer_at": None}
        self.updated_at, self.updated_by = a.received_at, self.customer

    # -- low level ---------------------------------------------------------------
    def row(self, at, htype, attribute=None, value_from=None, value_to=None,
            id_from=None, id_to=None, user=None) -> None:
        if at > self.snap:
            return
        keep = attribute in VALUE_ATTRIBUTES          # the connector's privacy rule
        self.history.append({
            "history_type_id": self.ids.history_type[htype],
            "history_object_id": self.ids.ticket_object,
            "history_attribute_id": self.ids.history_attribute[attribute] if attribute else None,
            "o_id": self.ticket_id, "related_o_id": None,
            "id_from": id_from, "id_to": id_to,
            "value_from": value_from if keep else None, "value_to": value_to if keep else None,
            "created_by_id": user, "created_at": at,
        })

    def change(self, at, user, attribute, new, value=None, id_from=None, id_to=None) -> None:
        """Change one ticket field, with its history row. value: how history shows it."""
        if at > self.snap:
            return
        old = self.f[attribute]
        if new == old:
            return                                    # Zammad logs only real changes
        show = lambda v: hvalue(v) if isinstance(v, datetime) else v
        self.row(at, "updated", attribute, show(old) if old not in (None, "") else None,
                 value if value is not None else show(new), id_from, id_to, user)
        self.f[attribute] = new
        self.updated_at, self.updated_by = max(self.updated_at, at), user

    def article(self, at, sender, atype, internal, user) -> int | None:
        if at > self.snap:
            return None
        self.articles.append({"ticket_id": self.ticket_id, "type_id": self.ids.article_type[atype],
                              "sender_id": self.ids.sender[sender], "internal": b(internal),
                              "created_by_id": user, "created_at": at})
        return len(self.articles) - 1

    def notify(self, at, user, count=1) -> None:
        for _ in range(count):
            at = at + timedelta(seconds=self.rng.uniform(*self.cfg["zammad_behaviour"]["notification_delay_seconds"]))
            self.row(at, "notification", user=user)

    # -- the story of the ticket ---------------------------------------------------
    def write(self) -> None:
        t, life, a = self.t, self.life, self.t.arrival
        # Created by the customer through the web form, with the customer's first article.
        self.row(a.received_at, "created", user=self.customer)
        self.first_article = self.article(t.article_at, "Customer", "web", False, self.customer)
        contact = t.article_at + timedelta(milliseconds=self.rng.uniform(15, 35))
        self.change(contact, self.customer, "last_contact_at", t.article_at)
        self.change(contact, self.customer, "last_contact_customer_at", t.article_at)
        self.notify(a.received_at, self.customer)

        self.agent_writes()
        for e in life.events:
            if e.kind == "reply":
                self.article(e.at, "Agent", "note", False, e.user_id)
            elif e.kind == "customer_article":
                self.article(e.at, "Customer", "web", False, self.customer)
                self.change(e.at, self.customer, "last_contact_at", e.at)
                self.change(e.at, self.customer, "last_contact_customer_at", e.at)
            elif e.kind == "state":
                self.state(e.at, e.user_id if e.user_id is not None else self.customer, e.data)

    def _call_moment(self, tool: str) -> tuple[datetime, int]:
        call = next(c for c in self.t.tool_calls if c.tool == tool)
        start = call.ended_at - timedelta(milliseconds=call.latency_ms)
        return start + timedelta(milliseconds=call.latency_ms * self.rng.uniform(0.25, 0.4)), call

    def agent_writes(self) -> None:
        """What the agent's helpdesk tools write into Zammad (SOURCED: tickets 77 and 102)."""
        t, agent = self.t, self.ids.agent_user
        at, _ = self._call_moment("set_triage_fields")
        if t.zammad_priority:
            self.change(at, agent, "priority", t.zammad_priority,
                        id_from=self.ids.priority[F.ZAMMAD_DEFAULT_PRIORITY],
                        id_to=self.ids.priority[t.zammad_priority])
        self.change(at, agent, "fm_category", t.category)
        if t.building_resolved:
            self.change(at, agent, "fm_building", t.arrival.building_code)
            self.change(at, agent, "fm_unit", t.arrival.unit_number or "")
            self.change(at, agent, "fm_sla_due", t.fm_sla_due)
        self.change(at, agent, "fm_agent_status", t.agent_status)

        at, _ = self._call_moment("add_internal_note")
        self.article(at, "Agent", "note", True, agent)

        start = next(c for c in t.tool_calls if c.tool == "add_tags")
        at = start.ended_at - timedelta(milliseconds=start.latency_ms)
        for tag in t.tags:
            at += timedelta(milliseconds=self.rng.uniform(40, 50))
            self.row(at, "added", "tag", None, tag, user=agent)

        at, call = self._call_moment("move_to_group")
        self.change(at, agent, "group", t.group, id_from=self.ids.group[F.START_GROUP],
                    id_to=self.ids.group[t.group])
        self.notify(call.ended_at, agent, count=3)

    def state(self, at, user, data) -> None:
        """A state change and the rows Zammad writes with it (SPEC section 12)."""
        old, new = data["from"], data["to"]
        self.change(at, user, "state", new, id_from=self.ids.state[old], id_to=self.ids.state[new])
        if new in ("pending close", "pending reminder"):
            if self.f["last_owner_update_at"]:
                self.change(at, user, "last_owner_update_at", None)
            self.change(at, user, "pending_time", data["pending_time"])
        elif new == "open":
            if self.f["pending_time"]:
                self.change(at, user, "pending_time", None)
            self.change(at, user, "last_owner_update_at", at)
        elif new == "closed":
            if self.f["close_at"] is None:
                self.change(at, user, "close_at", at)
                self.change(at, user, "last_close_at", at)
            else:
                self.change(at, user, "last_close_at", at)
            if self.f["pending_time"]:
                self.change(at, user, "pending_time", None)
        self.notify(at, user)

    def ticket_row(self) -> dict:
        t, f, a = self.t, self.f, self.t.arrival
        close_at, last_close_at = f["close_at"], f["last_close_at"]
        if close_at is not None and last_close_at == close_at:
            # Zammad writes the two in separate statements: up to 1 ms apart (SOURCED: ticket #73).
            skew = self.rng.randint(*self.cfg["zammad_behaviour"]["close_time_skew_ms"])
            last_close_at = close_at + timedelta(milliseconds=skew)
        return {
            "id": self.ticket_id, "number": str(TICKET_NUMBER_OFFSET + self.life.run_no),
            "group_id": self.ids.group[f["group"]], "priority_id": self.ids.priority[f["priority"]],
            "state_id": self.ids.state[f["state"]], "organization_id": self.organization_id,
            "owner_id": self.ids.system_user,            # tickets stay unassigned (SOURCED: owner set once in 38)
            "customer_id": self.customer,
            "first_response_at": None,                   # a public note does not set it (SPEC 12)
            "close_at": zts(close_at), "last_close_at": zts(last_close_at),
            "pending_time": zts(f["pending_time"]),
            "fm_category": f["fm_category"], "fm_building": f["fm_building"], "fm_unit": f["fm_unit"],
            "fm_sla_due": zts(f["fm_sla_due"]), "fm_agent_status": f["fm_agent_status"],
            "created_by_id": self.customer, "updated_by_id": self.updated_by,
            "created_at": zts(a.received_at), "updated_at": zts(self.updated_at),
        }


# ---------------------------------------------------------------------------
# The help desk side
# ---------------------------------------------------------------------------

def _tool_json(life: Life, call, writer: TicketWriter, ids: Ids, book) -> tuple[dict | None, dict | None]:
    """Arguments and result of an allowlisted tool, in the live shapes (SOURCED: runs 92 to 100)."""
    t, a = life.triage, life.triage.arrival
    if call.tool not in EXPORTED_TOOLS:
        return None, None
    ticket_id = writer.ticket_id
    if call.tool == "check_coverage":
        c = ids.contract[a.contract_number]
        args = {"category": t.category, "building_code": a.building_code}
        res = {"ok": True, "tier": a.tier, "reason": None,
               "status": "covered" if t.covered else "not_covered", "covered": t.covered,
               "category": t.category, "clause_ref": ids.coverage_clause[(a.contract_number, t.category)],
               "building_code": a.building_code, "cost_limit_chf": int(c["cost_limit_rappen"]) / 100,
               "requires_human": not t.covered,          # ASSUMPTION for not_covered (never seen live)
               "contract_number": a.contract_number, "after_hours_service": c["after_hours_service"] == "t"}
        return args, res
    if call.tool == "compute_sla_deadline":
        r = t.sla_rule
        args = {"urgency": t.urgency, "received_at": iso_z(t.article_at), "building_code": a.building_code}
        res = {"ok": True, "tier": a.tier,
               "clock": "business_hours" if r.business_hours_only else "around_the_clock",  # business_hours: ASSUMPTION
               "urgency": t.urgency, "clause_ref": r.clause_ref, "response_hours": r.response_hours,
               "contract_number": a.contract_number, "received_at_utc": iso_utc(t.article_at),
               "resolution_hours": r.resolution_hours,
               "response_due_utc": iso_utc(t.response_due), "resolution_due_utc": iso_utc(t.resolution_due),
               "response_due_local": swiss_label(t.response_due),
               "resolution_due_local": swiss_label(t.resolution_due)}
        if t.calendar_canton is not None:
            # Since 2026-12-03 the result names the calendar it used (SOURCED: help desk
            # reports of 2026-12-03). calendar_source is left out: its values are not
            # known from live data yet.
            res.update({"calendar_canton": t.calendar_canton, "building_canton": a.canton,
                        "calendar_overrides": t.calendar_overrides})
        return args, res
    if call.tool == "find_technician":
        args = {"category": t.category, "building_code": a.building_code}
        if not t.candidate_slot_ids:
            return args, {"ok": True, "found": False, "region": a.region, "category": t.category,
                          "reason": t.no_slot_reason}
        cands = []
        for sid in t.candidate_slot_ids:
            s = book.get(sid)
            cands.append({"ends_at": iso_utc(s.ends_at), "slot_id": s.id, "starts_at": iso_utc(s.starts_at),
                          "starts_local": swiss_label(s.starts_at),
                          "technician_id": s.technician_id, "technician_name": s.technician_name})
        return args, {"ok": True, "found": True, "region": a.region, "category": t.category, "candidates": cands}
    if call.tool == "hold_slot":
        s = book.get(t.held_slot_id)
        return ({"run_id": life.run_no, "slot_id": s.id},
                {"ok": True, "held": {"ends_at": iso_utc(s.ends_at), "slot_id": s.id,
                                      "starts_at": iso_utc(s.starts_at), "starts_local": swiss_label(s.starts_at),
                                      "technician_id": s.technician_id}, "run_id": life.run_no})
    if call.tool == "set_triage_fields":
        args = {"category": t.category, "priority": t.urgency, "ticket_id": ticket_id,
                "agent_status": t.agent_status}
        updated = ["fm_agent_status", "fm_category"]
        # No "title": the connector strips it (M2 decision), so the synthetic rows do too.
        ticket = {"group": F.START_GROUP, "state": "new",
                  "number": str(TICKET_NUMBER_OFFSET + life.run_no),
                  "priority": t.zammad_priority or F.ZAMMAD_DEFAULT_PRIORITY, "ticket_id": ticket_id,
                  "created_at": iso_z(a.received_at), "customer_id": writer.customer,
                  "fm_category": t.category, "fm_agent_status": t.agent_status,
                  "organization_id": writer.organization_id}
        if t.building_resolved:   # keys only when the building is known: ASSUMPTION (run 97 not exported)
            args.update({"sla_due_utc": iso_utc(t.response_due), "unit_number": a.unit_number or "",
                         "building_code": a.building_code})
            updated += ["fm_building", "fm_sla_due", "fm_unit"]
            ticket.update({"fm_unit": a.unit_number or "", "fm_sla_due": iso_z(t.fm_sla_due),
                           "fm_building": a.building_code})
        if t.zammad_priority:
            updated.append("priority_id")
        return args, {"ok": True, "ticket": ticket, "updated": sorted(updated)}
    if call.tool == "move_to_group":
        return ({"group": t.group, "ticket_id": ticket_id},
                {"ok": True, "group": t.group, "ticket_id": ticket_id})
    if call.tool == "add_tags":
        return ({"tags": list(t.tags), "ticket_id": ticket_id},
                {"ok": True, "tags": list(t.tags), "ticket_id": ticket_id})
    return None, None


# ---------------------------------------------------------------------------
# The whole snapshot
# ---------------------------------------------------------------------------

def write_snapshot(result: Result, cfg: dict, ref, deployment: str, out_dir: Path) -> dict:
    dep = load_deployment(deployment)
    snap = result.snapshot_at
    ids = build_ids(ref, dep)

    if out_dir.resolve() == Path(ref.snapshot_dir).resolve():
        raise GeneratorError("output_dir is the reference snapshot: refusing to overwrite real data")
    manifest_path = out_dir / MANIFEST_NAME
    if manifest_path.exists() and not json.loads(manifest_path.read_text(encoding="utf-8")).get("synthetic"):
        raise GeneratorError(f"{out_dir} holds a real snapshot: refusing to overwrite it")
    if out_dir.exists():
        shutil.rmtree(out_dir)

    tickets, articles, histories = [], [], []
    runs, extractions, tool_calls, approvals = [], [], [], []
    for life in result.lives:
        t = life.triage
        if t.arrival.received_at > snap:
            continue
        w = TicketWriter(life, ids, cfg, snap)
        w.write()
        tickets.append(w.ticket_row())
        first_article_index = len(articles)
        articles.extend(w.articles)
        histories.extend(w.history)

        if t.run_started_at > snap:
            continue
        runs.append({"id": life.run_no, "zammad_ticket_id": w.ticket_id,
                     "zammad_article_id": first_article_index,   # replaced by the real id below
                     "role_card_version": cfg["agent"]["role_card_version"],
                     "status": t.run_status, "decision": t.decision,
                     "reasons": "{" + ",".join(t.reasons) + "}", "has_error": "f",
                     "started_at": hts(t.run_started_at), "finished_at": hts(t.run_finished_at)})
        for e in t.extractions:
            extractions.append({"run_id": life.run_no, "attempt": e.attempt, "source": e.source,
                                "model": e.model, "model_category": e.category, "model_urgency": e.urgency,
                                "is_service_request": b(e.is_service_request),
                                "confidence": None if e.confidence is None else f"{e.confidence:.2f}",
                                "validation_error_count": e.validation_error_count,
                                "prompt_tokens": e.prompt_tokens, "completion_tokens": e.completion_tokens,
                                "cost_microusd": e.cost_microusd, "latency_ms": e.latency_ms,
                                "created_at": e.created_at})
        for c in t.tool_calls:
            args, res = _tool_json(life, c, w, ids, result.book)
            tool_calls.append({"run_id": life.run_no, "server": c.server, "tool": c.tool,
                               "arguments": None if args is None else json.dumps(args, ensure_ascii=False),
                               "result": None if res is None else json.dumps(res, ensure_ascii=False),
                               "allowed": "t", "denied_reason": None, "latency_ms": c.latency_ms,
                               "created_at": c.ended_at})
        if life.approval:
            decided = life.approval.decided_at <= snap
            approvals.append({"run_id": life.run_no, "reason": t.approval_reason,
                              "status": life.approval.status if decided else "pending",
                              "decided_by_zammad_user_id": life.approval.decided_by if decided else None,
                              "decided_at": hts(life.approval.decided_at) if decided else None,
                              "created_at": hts(life.approval.created_at)})

    # Ids in time order, like a database that inserts as things happen.
    articles.sort(key=lambda r: (r["created_at"], r["ticket_id"]))
    for i, r in enumerate(articles, start=1):
        r["id"] = i
    first_article = {}
    for r in articles:
        first_article.setdefault(r["ticket_id"], r["id"])
    for r in runs:
        r["zammad_article_id"] = first_article[r["zammad_ticket_id"]]
    for r in articles:
        r["created_at"] = zts(r["created_at"])

    histories.sort(key=lambda r: (r["created_at"], r["o_id"]))
    for i, r in enumerate(histories, start=1):
        r["id"] = i
        r["created_at"] = zts(r["created_at"])

    for rows in (extractions, tool_calls):
        rows.sort(key=lambda r: (r["created_at"], r["run_id"]))
        for i, r in enumerate(rows, start=1):
            r["id"] = i
            r["created_at"] = hts(r["created_at"])
    for i, r in enumerate(approvals, start=1):
        r["id"] = i

    # Slots as of the snapshot: replay every hold, confirm, book and release up to then.
    # Each change is also a slot_events row, as the help desk's trigger writes it
    # (migration 008): the agent's hold as actor agent without a user, the rest as a
    # dispatcher with a Zammad user id. Unlike the live table, which starts on
    # 2026-12-03, the synthetic history covers the whole period.
    transition = {"hold": ("free", "held"), "confirm": ("held", "booked"),
                  "book": ("free", "booked"), "release": ("held", "free")}
    status, held_for, slot_events = {}, {}, []
    for action in result.book.log:            # log order: the order the changes happened in
        if action.at <= snap:
            before, after = transition[action.action]
            status[action.slot_id] = after
            held_for[action.slot_id] = None if action.action == "release" else action.run_no
            slot_events.append({"id": len(slot_events) + 1, "slot_id": action.slot_id,
                                "run_id": action.run_no, "from_status": before, "to_status": after,
                                "actor": action.actor,
                                "zammad_user_id": None if action.actor == "agent" else action.user_id,
                                "at": hts(action.at)})
    slots = [{"id": s.id, "technician_id": s.technician_id, "starts_at": hts(s.starts_at),
              "ends_at": hts(s.ends_at), "status": status.get(s.id, "free"),
              "held_for_run_id": held_for.get(s.id)} for s in result.book.slots]

    # Write: columns always come from the connector definitions.
    tables = {("zammad", "tickets"): tickets, ("zammad", "ticket_articles"): articles,
              ("zammad", "histories"): histories, ("zammad", "history_attributes"): ids.history_attribute_rows,
              ("helpdesk", "agent_runs"): runs, ("helpdesk", "extractions"): extractions,
              ("helpdesk", "tool_calls"): tool_calls, ("helpdesk", "approvals"): approvals,
              ("helpdesk", "technician_slots"): slots, ("helpdesk", "slot_events"): slot_events}
    counts = {}
    for (source, name), rows in tables.items():
        columns = [c.name for c in dep.sources[source].connector.tables[name].columns]
        write_csv(out_dir / source / f"{name}.csv", columns, rows)
        counts[f"{source}.{name}"] = len(rows)

    # Reference tables: copied byte for byte from the real snapshot.
    for source, names in REFERENCE_TABLES.items():
        for name in names:
            if name in GENERATED.get(source, []):
                continue
            (out_dir / source).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(ref.snapshot_dir) / source / f"{name}.csv", out_dir / source / f"{name}.csv")

    # Every table the connectors define must now exist.
    sources = {key: list(src.connector.tables) for key, src in dep.sources.items()}
    for source, names in sources.items():
        for name in names:
            if not (out_dir / source / f"{name}.csv").is_file():
                raise GeneratorError(f"synthetic snapshot is missing {source}.{name}")

    manifest = build_manifest(out_dir, deployment, sources, exported_at=snap,
                              notes="Synthetic operations (M1 generator). Reference tables copied "
                                    f"from the real export of {ref.exported_at}.")
    manifest["synthetic"] = True
    manifest["generator"] = {
        "seed": cfg["seed"],
        "config_sha256": hashlib.sha256(config_path(deployment).read_bytes()).hexdigest(),
        "sla_py_sha256": content_hash(VENDOR_DIR / "sla.py"),
        "reference_exported_at": ref.exported_at,
    }
    (out_dir / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return counts
