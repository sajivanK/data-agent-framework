{{ config(severity = 'warn') }}
-- SPEC 7.3: tickets whose building the agent could not resolve have no location.
-- Expected for unknown senders and unclear units; listed so the share stays visible.
select w.number, w.source_category
from {{ ref('work_orders') }} w
where w.location_id is null and w.status <> 'cancelled'
