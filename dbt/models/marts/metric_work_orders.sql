-- metric_work_orders: one row per work order with every dimension the governed metrics
-- can filter or group by, already joined (M5 semantic layer). The query engine
-- (core/semantic) only ever reads this table and metric_automation_runs, never joins,
-- so every join that could go wrong lives here, in dbt, under tests.
--
--   client, contract       the work order's client and contract (NULL: unknown sender)
--   building, region       the building the work order is at (a unit's parent building)
--   category               canonical category (coarse, e.g. hvac)
--   subcategory            the help desk's own category (detailed, e.g. heating)
--   lifecycle              open, finished (completed or closed) or cancelled
--   completion             completed, closed_directly or rejected (what completed_at means)
--   response_status,
--   resolution_status      from fct_work_order_sla; not_applicable without a contract
with work_orders as (select * from {{ ref('work_orders') }}),
sla as (select work_order_id, response_status, resolution_status from {{ ref('fct_work_order_sla') }}),
locations as (select * from {{ ref('locations') }}),
clients as (select * from {{ ref('clients') }}),
contracts as (select * from {{ ref('contracts') }})
select
    w.work_order_id,
    w.number,
    w.created_at,
    c.code                                         as client_code,
    c.name                                         as client_name,
    k.contract_number,
    k.tier                                         as contract_tier,
    b.code                                         as building_code,
    b.name                                         as building_name,
    b.region,
    w.category,
    nullif(w.source_category, '')                  as subcategory,
    w.priority,
    w.priority_source,
    w.work_type,
    w.status,
    case when w.status in ('completed', 'closed') then 'finished'
         when w.status = 'cancelled' then 'cancelled'
         else 'open' end                           as lifecycle,
    w.completion_kind                              as completion,
    w.reopen_count,
    w.first_response_at,
    w.completed_at,
    w.completion_kind,
    w.closed_at,
    s.response_status,
    s.resolution_status
from work_orders w
left join sla s on s.work_order_id = w.work_order_id
left join clients c on c.client_id = w.client_id
left join contracts k on k.contract_id = w.contract_id
left join locations l on l.location_id = w.location_id
left join locations b on b.location_id = coalesce(l.parent_location_id, l.location_id)
