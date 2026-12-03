-- sla_policies: one row per set of SLA targets (SPEC 5.9): one per contract and urgency.
-- calendar_id is the CONTRACT's calendar (contract:<number>): the canton its clause 1.2
-- names plus the days its Annex B adds or removes. Not the building's canton.
-- How it is applied (24x7 clock, contract calendar, location fallback): fct_work_order_sla.
with sla_rules as (
    select * from {{ source('helpdesk', 'sla_rules') }}
),
contracts as (
    select * from {{ source('helpdesk', 'contracts') }}
),
contract_calendars as (
    select * from {{ source('config', 'contract_calendars') }}
),
priority_map as (
    select * from {{ source('config', 'priority_map') }} where source = 'urgency'
)
select
    {{ canonical_key("'helpdesk'", "'sla_rules:' || r.contract_id || ':' || r.urgency") }} as sla_policy_id,
    {{ canonical_key("'helpdesk'", "'contracts:' || r.contract_id") }}  as contract_id,
    c.contract_number || ' ' || p.priority || ' (' || r.urgency || ')' as name,
    p.priority,
    r.urgency                                  as source_priority,
    case when r.business_hours_only then 'business_hours' else '24x7' end as clock,
    case when cc.contract_number is not null then 'contract:' || cc.contract_number end as calendar_id,
    cc.clause_ref                              as calendar_clause_ref,
    {{ setting('sla_pause_on_hold') }}::boolean                         as pause_on_hold,
    r.response_hours * 60                      as response_target_min,
    null::integer                              as update_target_min,
    r.resolution_hours * 60                    as resolution_target_min,
    {{ setting('sla_response_definition') }}   as response_definition,
    {{ setting('sla_resolution_definition') }} as resolution_definition,
    r.clause_ref,
    'helpdesk'                                 as source_system,
    'sla_rules:' || r.contract_id || ':' || r.urgency as source_id
from sla_rules r
join contracts c on c.id = r.contract_id
left join contract_calendars cc on cc.contract_number = c.contract_number
left join priority_map p on p.source_value = r.urgency
