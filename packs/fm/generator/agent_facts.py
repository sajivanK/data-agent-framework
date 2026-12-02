"""How the live Service Desk Agent behaves, copied from live data.

These are facts, not settings. Each one was observed in the live help desk
(runs 92 to 100, tickets 77 and 102 to 110, role card 1.3.0) and the generator
reproduces it exactly. Never tune these to get nicer numbers: if the agent
changes, re-check the live data and update the fact and its source note.
Rates (how often something happens) live in synthetic.yaml instead.
"""

from __future__ import annotations

# The role card's escalate_when rules, in order. Every matching rule is recorded
# (not only the first), in this order, in agent_runs.reasons; approvals.reason
# is their sentences joined with "; ". Tags are added per rule.
# SOURCED: rolecards/dispatch_agent.yaml lines 80 to 148 (role card 1.3.0),
# agent/rolecard.py:204. Matches runs 94 to 100 and their approvals and tags.
RULES = {
    # id:               (sentence, clause, tag or None)
    "emergency":         ("Emergency. A human must coordinate the response now.", "Clause 7.1", "emergency"),
    "extraction_failed": ("The request could not be read reliably.", "Clause 7.1", None),
    "not_a_request":     ("The message is not a service request, for example thanks or a billing question. A person answers it.", "Clause 7.1", None),
    "unknown_sender":    ("Sender is not a registered contact. Verify before any work.", "Clause 2.3", "unknown_sender"),
    "unit_unclear":      ("The unit could not be matched to the sender's registered units.", "Clause 7.1", None),
    "low_confidence":    ("The classification is uncertain.", "Clause 7.1", None),
    "not_covered":       ("The contract excludes this category. A human gives the answer.", "Clause 7.3", "not_covered"),
    "not_defined":       ("The contract does not define coverage for this request.", "Clause 7.1", "not_defined"),
    "cost_risk":         ("The request may need a replacement or exceed the cost limit.", "Clause 4.1", "above_cost_limit"),
    "no_technician":     ("No active technician with this skill is available in the region.", "Clause 7.1", "no_technician"),
    "sla_at_risk":       ("The earliest technician slot is after the SLA resolution deadline. A human must arrange faster help.", "Clause 5.0", None),
    "tool_error":        ("A system the agent depends on returned an error.", "Clause 7.1", None),
}
REASON_ORDER = tuple(RULES)

# Rules the generator never fires in M1, and why:
#   extraction_failed  both models invalid: never seen live, no rate to base it on
#   not_defined        every building has an active contract with a row per category
#   tool_error         never seen live
NOT_GENERATED = ("extraction_failed", "not_defined", "tool_error")

TAG_ALWAYS = "agent_processed"        # every processed ticket
TAG_ESCALATED = "needs_review"        # every escalated ticket, right after TAG_ALWAYS

# Help desk urgency -> Zammad priority name. None: the ticket keeps its default
# "2 normal" and no priority history row is written. SOURCED: 18 priority rows.
ZAMMAD_PRIORITY = {"emergency": "3 high", "high": "3 high", "normal": None, "low": "1 low"}
ZAMMAD_DEFAULT_PRIORITY = "2 normal"

# Decision -> Zammad group, fm_agent_status, agent_runs.status.
# SOURCED: runs 92 to 100 and the group history (Inbox -> Dispatch / Needs Review).
ROUTINE = {"group": "Dispatch", "agent_status": "triaged", "run_status": "done"}
ESCALATED = {"group": "Needs Review", "agent_status": "escalated", "run_status": "escalated"}
START_GROUP = "Inbox"

# The model re-runs with the large model when the small model's output fails
# validation or its confidence is below this threshold. The best attempt (highest
# confidence) is kept, and a kept confidence below the threshold escalates with
# low_confidence. A confidence of exactly 0.75 is enough.
# SOURCED: agent/extract.py:158-171 (min_confidence, keeps the higher confidence),
# agent/pipeline.py:58 (threshold read from the role card's low_confidence rule),
# scripts/test_rolecard.py:113 ("confidence exactly 0.75 is enough").
CONFIDENCE_THRESHOLD = 0.75

# sla_at_risk: the first candidate slot must START at or before the resolution
# deadline (<=). Emergencies are never checked: an on-call technician goes, no
# planned slot. SOURCED: agent/pipeline.py:179-186.
SLA_CHECK_SKIPS_EMERGENCY = True

# find_technician: active technicians of the building's region with the skill,
# free slots starting at or after now, ordered by start time and then technician
# name, at most 3. No result means no_technician, both when nobody has the skill
# and when every skilled technician is booked. hold_slot takes the first candidate.
# SOURCED: mcp_servers/facility/server.py:260-297, agent/pipeline.py:196 and 210-224.
MAX_CANDIDATES = 3

# A message that is not a service request is classified like this. SOURCED: run 100.
NOT_A_REQUEST_CLASSIFICATION = {"category": "other", "urgency": "low"}

# Tool calls: (server, tool). SOURCED: tool_calls of runs 92 to 100.
SERVER = {
    "get_ticket": "helpdesk", "set_triage_fields": "helpdesk", "add_internal_note": "helpdesk",
    "add_tags": "helpdesk", "move_to_group": "helpdesk",
    "identify_sender": "facility", "check_coverage": "facility",
    "compute_sla_deadline": "facility", "find_technician": "facility", "hold_slot": "facility",
    "get_clause": "knowledge",
}

# Order of a run. SOURCED: runs 92 to 100.
#   always:                 get_ticket > identify_sender > (model) >
#   building resolved:      check_coverage > compute_sla_deadline > find_technician > get_clause
#   ... and cost_risk:      a second get_clause. The agent quotes the clause behind each
#                           reason only for citable clauses: in practice Clause 4.1 of
#                           cost_risk. Clause 2.3 (unknown_sender) needs a resolved unit,
#                           which an unknown sender never has. (pipeline.py:226-235)
#   routine:                hold_slot
#   always:                 set_triage_fields > add_internal_note > add_tags > move_to_group
BEFORE_MODEL = ("get_ticket", "identify_sender")
WRITE_BACK = ("set_triage_fields", "add_internal_note", "add_tags", "move_to_group")

# Latency per tool call in ms. SOURCED: runs 92 and 97 (two samples per tool),
# widened a little. tool_calls.created_at is the END of the call.
TOOL_LATENCY_MS = {
    "get_ticket": (85, 110), "identify_sender": (14, 20),
    "check_coverage": (10, 14), "compute_sla_deadline": (11, 15),
    "find_technician": (10, 14), "get_clause": (18, 24), "hold_slot": (11, 15),
    "set_triage_fields": (260, 340), "add_internal_note": (130, 180),
    "add_tags": (120, 250), "move_to_group": (230, 290),
}
# Pause between two calls, in ms. SOURCED: runs 92 and 97.
FIRST_CALL_GAP_MS = (30, 50)
CALL_GAP_MS = (3, 30)