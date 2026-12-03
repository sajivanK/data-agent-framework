-- A finished work order is 'rejected' exactly when the SLA model excludes its
-- resolution as rejected_by_dispatcher (M5.3). Both read the same dispatcher decision;
-- this keeps the two rules from drifting apart. Returns work order ids only.
select w.work_order_id
from {{ ref('work_orders') }} w
join {{ ref('fct_work_order_sla') }} f on f.work_order_id = w.work_order_id
where w.completed_at is not null
  and w.status <> 'cancelled'
  and ((w.completion_kind = 'rejected') <> (f.exclusion_reason is not distinct from 'rejected_by_dispatcher'))
