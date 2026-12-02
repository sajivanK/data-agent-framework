-- contract_terms: one row per machine-readable term (SPEC 5.8).
-- Three kinds, all origin = structured_source (seeded in the help desk database):
--   SLA targets      two rows per sla_rules row (response and resolution hours)
--   scope            one row per contract_coverage row (included or excluded)
--   cost limit       one row per contract
-- source_category is kept on scope terms: several help desk categories map to one
-- canonical category (doors_locks and structural both become building_fabric), and
-- a contract can include one and exclude the other. See the conflict test.
with sla_rules as (
    select * from {{ source('helpdesk', 'sla_rules') }}
),
coverage as (
    select * from {{ source('helpdesk', 'contract_coverage') }}
),
contracts as (
    select * from {{ ref('contracts') }}
),
priority_map as (
    select * from {{ source('config', 'priority_map') }} where source = 'urgency'
),
category_map as (
    select * from {{ source('config', 'category_map') }}
),
sla_terms as (
    select
        'sla_rules:' || r.contract_id || ':' || r.urgency || ':' || m.metric as source_id,
        {{ canonical_key("'helpdesk'", "'contracts:' || r.contract_id") }}  as contract_id,
        'sla_target'                           as term_type,
        null::text                             as category,
        null::text                             as source_category,
        p.priority,
        r.urgency                              as source_priority,
        m.metric,
        m.hours::numeric                       as threshold_value,
        'hours'                                as unit,
        r.clause_ref,
        null::text                             as notes
    from sla_rules r
    cross join lateral (values ('response_hours', r.response_hours),
                               ('resolution_hours', r.resolution_hours)) as m(metric, hours)
    left join priority_map p on p.source_value = r.urgency
),
scope_terms as (
    select
        'contract_coverage:' || v.contract_id || ':' || v.category                 as source_id,
        {{ canonical_key("'helpdesk'", "'contracts:' || v.contract_id") }}  as contract_id,
        case when v.covered then 'scope_included' else 'scope_excluded' end      as term_type,
        m.category,
        v.category                             as source_category,
        null::text                             as priority,
        null::text                             as source_priority,
        null::text                             as metric,
        null::numeric                          as threshold_value,
        null::text                             as unit,
        v.clause_ref,
        v.notes
    from coverage v
    left join category_map m on m.source_value = v.category
),
cost_terms as (
    select
        c.source_id || ':cost_limit'           as source_id,
        c.contract_id,
        'cost_limit'                           as term_type,
        null::text, null::text, null::text, null::text,
        'job_cost_limit'                       as metric,
        c.job_cost_limit                       as threshold_value,
        c.currency                             as unit,
        null::text                             as clause_ref,   -- not recorded in the source
        null::text                             as notes
    from contracts c
    where c.job_cost_limit is not null
),
all_terms as (
    select * from sla_terms
    union all select * from scope_terms
    union all select * from cost_terms
)
select
    {{ canonical_key("'helpdesk'", "t.source_id") }} as term_id,
    t.contract_id,
    t.term_type,
    t.category,
    t.source_category,
    t.priority,
    t.source_priority,
    t.metric,
    t.threshold_value,
    t.unit,
    null::numeric                              as penalty_pct,
    null::numeric                              as penalty_cap_pct,
    t.clause_ref,
    null::text                                 as source_quote,
    t.notes,
    'structured_source'                        as origin,
    null::numeric                              as extraction_confidence,
    null::text                                 as verified_by,
    null::timestamptz                          as verified_at,
    'helpdesk'                                 as source_system,
    t.source_id
from all_terms t
