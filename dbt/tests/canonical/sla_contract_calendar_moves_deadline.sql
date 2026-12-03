{{ config(severity = 'warn') }}
-- Where the contract's calendar (clause 1.2) and the building's canton have different
-- holidays, the deadline the client signed differs from the one the help desk shows.
-- Lists every work order where that changed a deadline, and by how much.
select number, calendar_id as contract_calendar, building_calendar_id,
       started_at,
       response_due_at, response_due_at_building_calendar,
       resolution_due_at, resolution_due_at_building_calendar,
       round(extract(epoch from resolution_due_at - resolution_due_at_building_calendar) / 3600, 1)
           as resolution_shift_hours
from {{ ref('fct_work_order_sla') }}
where building_calendar_id is not null
  and (response_due_at <> response_due_at_building_calendar
       or resolution_due_at <> resolution_due_at_building_calendar)
