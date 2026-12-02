-- SPEC 8: completed_at is after the last reopen. A completion before a reopen
-- would make a reopened job look finished on time.
with last_reopen as (
    select work_order_id, max(occurred_at) as at
    from {{ ref('work_order_events') }}
    where event_type = 'status_change'
      and from_value in ('completed', 'closed') and to_value in ('new', 'in_progress', 'on_hold')
    group by work_order_id
)
select w.number, w.completed_at, r.at as last_reopen_at
from {{ ref('work_orders') }} w
join last_reopen r on r.work_order_id = w.work_order_id
where w.completed_at is not null and w.completed_at <= r.at
