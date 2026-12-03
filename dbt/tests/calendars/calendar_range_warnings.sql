{{ config(severity = 'warn') }}
-- The calendars cover whole years from deployment config (calendars.years). Past the
-- last year, deadlines become NULL and sla_deadlines_computed_for_every_policy fails.
-- This warns early:
--   - the latest load is less than 180 days before the end of the last year
--   - an override day lies outside the generated years (it would have no effect)
with bounds as (
    select min(day) as first_day, max(day) as last_day from {{ ref('dim_business_intervals') }}
),
as_of as (
    select max(snapshot_exported_at) as as_of from {{ source('ops', 'load_runs') }}
    where loaded_at = (select max(loaded_at) from {{ source('ops', 'load_runs') }})
)
select 'calendar years run out soon' as problem, null::text as contract_number,
       b.last_day as day, a.as_of
from bounds b cross join as_of a
where a.as_of + interval '180 days' > b.last_day
union all
select 'override outside calendar years', c.contract_number, o.day, null
from {{ source('helpdesk', 'contract_calendar_overrides') }} o
join {{ source('helpdesk', 'contracts') }} c on c.id = o.contract_id
cross join bounds b
where o.day < b.first_day or o.day > b.last_day
