-- SPEC 8, reconciliation: two independent implementations must agree.
-- The help desk's agent computes fm_sla_due in Python (sla.py, building canton).
-- Our engine computes the same deadline in SQL from calendars and contracts.
-- Same inputs, same answer within 60 seconds (the agent starts at the first article,
-- a few milliseconds after the ticket, and Zammad cuts to whole seconds).
-- A failure names the tickets: one of the two implementations is wrong.
select number, building_calendar_id, started_at,
       response_due_at_building_calendar as our_deadline,
       agent_response_due_at             as agent_deadline,
       extract(epoch from response_due_at_building_calendar - agent_response_due_at) as diff_seconds
from {{ ref('fct_work_order_sla') }}
where agent_response_due_at is not null
  and building_calendar_id is not null
  and abs(extract(epoch from response_due_at_building_calendar - agent_response_due_at)) > 60
