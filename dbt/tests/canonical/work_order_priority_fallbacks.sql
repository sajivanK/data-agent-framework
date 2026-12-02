{{ config(severity = 'warn') }}
-- SPEC 8: every work order with an SLA policy should take its priority from the
-- source field or the automation. Fallbacks to the Zammad priority are counted:
-- Zammad's 3 levels cannot tell emergency from high.
select number, priority, source_priority
from {{ ref('work_orders') }}
where priority_source = 'source_priority'
