{{ config(severity = 'warn') }}
-- Tickets with no Zammad organization: the sender is not a known contact of any client
-- (the agent's unknown_sender). They have no client, contract or SLA policy, and their
-- SLA status is not_applicable. Expected, and listed so the share stays visible.
select w.number, w.status, w.created_at, w.source_run_id
from {{ ref('work_orders') }} w
where w.source_organization_id is null
