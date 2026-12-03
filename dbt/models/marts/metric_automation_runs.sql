-- metric_automation_runs: one row per agent run with the dimensions of its work order
-- (M5 semantic layer, see metric_work_orders). cost is in cost_currency (USD).
with runs as (select * from {{ ref('automation_runs') }}),
work_orders as (select * from {{ ref('metric_work_orders') }})
select
    r.run_id,
    r.started_at,
    w.number                                       as work_order_number,
    w.client_code,
    w.client_name,
    w.contract_number,
    w.contract_tier,
    w.building_code,
    w.building_name,
    w.region,
    w.category,
    w.subcategory,
    w.priority,
    r.decision,
    r.needed_human,
    r.has_error,
    r.model_calls,
    r.cost,
    r.cost_currency
from runs r
left join work_orders w on w.work_order_id = r.work_order_id
