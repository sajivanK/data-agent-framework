{{ config(severity = 'warn') }}
-- SPEC 8, cross-source: the contract's business-hours calendar (clause 1.2) differs
-- from the calendar of the work order's building. Holidays then differ between what
-- the client signed and where the work happens. The contract wins (SPEC 5.9); this
-- lists where it matters (SEE5: Nidwalden building, Lucerne contract).
select l_building.code as building, p.calendar_id as contract_calendar,
       l.calendar_id as location_calendar, count(*) as work_orders
from {{ ref('work_orders') }} w
join {{ ref('sla_policies') }} p on p.sla_policy_id = w.sla_policy_id
join {{ ref('locations') }} l on l.location_id = w.location_id
join {{ ref('locations') }} l_building
  on l_building.location_id = coalesce(l.parent_location_id, l.location_id)
where p.calendar_id <> l.calendar_id
group by 1, 2, 3
