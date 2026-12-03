{{ config(severity = 'warn') }}
-- Work orders whose priority is a fallback (no agent run left, so Zammad's priority,
-- which has no "emergency") and whose deadline therefore differs from the agent's
-- fm_sla_due. The agent knew the real urgency; we do not. These SLA results are
-- uncertain: a ticket the agent handled as an emergency is judged here as p2 or lower.
-- Seen on live data 2026-12-03: emergency test tickets whose runs a demo reset deleted.
select number, priority, priority_source, agent_calendar_id, started_at,
       response_due_at_agent_calendar as our_deadline,
       agent_response_due_at          as agent_deadline,
       round(extract(epoch from response_due_at_agent_calendar - agent_response_due_at) / 3600, 2)
           as diff_hours
from {{ ref('fct_work_order_sla') }}
where agent_response_due_at is not null
  and sla_policy_id is not null
  and priority_source is distinct from 'automation'
  and (response_due_at_agent_calendar is null
       or abs(extract(epoch from response_due_at_agent_calendar - agent_response_due_at)) > 60)
