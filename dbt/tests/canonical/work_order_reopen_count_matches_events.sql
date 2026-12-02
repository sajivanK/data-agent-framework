-- SPEC 8: reopen_count equals the number of transitions from completed or closed
-- back to an active status, counted independently from the events.
with reopens as (
    select work_order_id, count(*) as n
    from {{ ref('work_order_events') }}
    where event_type = 'status_change'
      and from_value in ('completed', 'closed')
      and to_value in ('new', 'in_progress', 'on_hold')
    group by work_order_id
)
select w.number, w.reopen_count, coalesce(r.n, 0) as reopens_in_events
from {{ ref('work_orders') }} w
left join reopens r on r.work_order_id = w.work_order_id
where w.reopen_count <> coalesce(r.n, 0)
