-- SPEC 8, reconciliation: two independent implementations must agree.
-- The help desk's agent computes fm_sla_due in Python (sla.py). Our engine computes
-- the same deadline in SQL, on the same calendar the agent used for that ticket
-- (agent_calendar_id: the canton and overrides its compute_sla_deadline result reports,
-- or the building's canton for calls from before 2026-12-03).
-- Same inputs, same answer within 60 seconds (the agent starts at the first article,
-- a few milliseconds after the ticket, and Zammad cuts to whole seconds).
-- A failure names the tickets: one of the two implementations is wrong. A row with no
-- agent calendar at all fails too: the agent reported a canton we have no calendar for.
--
-- Same inputs also means the same urgency. Only work orders whose priority comes from
-- the agent's run (priority_source = 'automation') are compared here. Without the run
-- (deleted by a demo reset) the priority falls back to Zammad's, which cannot say
-- "emergency"; those are compared by the warning sla_fallback_priority_disagrees_with_agent.
select number, agent_calendar_basis, agent_reported_canton, agent_reported_override_days,
       agent_calendar_id, started_at,
       response_due_at_agent_calendar as our_deadline,
       agent_response_due_at          as agent_deadline,
       extract(epoch from response_due_at_agent_calendar - agent_response_due_at) as diff_seconds
from {{ ref('fct_work_order_sla') }}
where agent_response_due_at is not null
  and sla_policy_id is not null
  and priority_source = 'automation'
  and (agent_calendar_id is null
       or response_due_at_agent_calendar is null
       or abs(extract(epoch from response_due_at_agent_calendar - agent_response_due_at)) > 60)
