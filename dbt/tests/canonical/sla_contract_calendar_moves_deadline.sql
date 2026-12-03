{{ config(severity = 'warn') }}
-- Where the contract's calendar as it stands today (canton plus Annex B) and the calendar
-- the agent used for a ticket have different days off, the deadline we judge by differs
-- from the one the help desk showed. Typical causes: SEE5 tickets from before
-- 2026-12-03 (agent used Nidwalden, contract says Lucerne), and Zug tickets on the
-- days Annex B added. Lists every work order where that changed a deadline, and by how much.
select number, calendar_id as contract_calendar, agent_calendar_id, agent_calendar_basis,
       started_at,
       response_due_at, response_due_at_agent_calendar,
       resolution_due_at, resolution_due_at_agent_calendar,
       round(extract(epoch from resolution_due_at - resolution_due_at_agent_calendar) / 3600, 1)
           as resolution_shift_hours
from {{ ref('fct_work_order_sla') }}
where agent_calendar_id is not null
  and (response_due_at <> response_due_at_agent_calendar
       or resolution_due_at <> resolution_due_at_agent_calendar)
