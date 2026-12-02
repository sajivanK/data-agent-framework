-- SPEC 8: the last status event of a work order matches its status. 'assigned' is
-- derived (new + a held slot), so it counts as 'new' here. No status event at all
-- means the work order must still be new.
with last_event as (
    select distinct on (work_order_id) work_order_id, to_value
    from {{ ref('work_order_events') }}
    where event_type = 'status_change'
    order by work_order_id, occurred_at desc, event_id desc
)
select w.number, w.status, e.to_value as last_event_status
from {{ ref('work_orders') }} w
left join last_event e on e.work_order_id = w.work_order_id
where (case when w.status = 'assigned' then 'new' else w.status end)
      is distinct from coalesce(e.to_value, 'new')
