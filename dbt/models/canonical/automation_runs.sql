-- automation_runs: one row per agent run on a work order (SPEC 5.12).
-- Cost is the sum of extraction costs. Known gap: the help desk logs a failed model
-- call without tokens or cost (run 97), so cost slightly understates retries.
with runs as (select * from {{ source('helpdesk', 'agent_runs') }}),
extractions as (select * from {{ source('helpdesk', 'extractions') }}),
tool_calls as (select * from {{ source('helpdesk', 'tool_calls') }}),
approvals as (select * from {{ source('helpdesk', 'approvals') }}),
model_stats as (
    select
        run_id,
        count(*) filter (where source <> 'safety_rule')            as model_calls,
        array_agg(distinct model order by model) filter (where model is not null) as models_used,
        (sum(cost_microusd) / 1e6)::numeric(12, 6)                 as cost
    from extractions
    group by run_id
),
tool_stats as (
    select run_id, count(*) as tool_calls from tool_calls group by run_id
)
select
    {{ canonical_key("'helpdesk'", "'agent_runs:' || r.id") }}           as run_id,
    {{ canonical_key("'zammad'", "'tickets:' || r.zammad_ticket_id") }}  as work_order_id,
    'dispatch_agent'                           as automation_name,
    r.role_card_version                        as automation_version,
    r.status,
    r.decision,
    r.reasons,
    coalesce(m.model_calls, 0)::integer        as model_calls,
    coalesce(t.tool_calls, 0)::integer         as tool_calls,
    m.models_used,
    m.cost,
    'USD'                                      as cost_currency,  -- model prices are in USD
    (r.decision = 'escalated')                 as needed_human,
    a.status                                   as human_decision,
    a.decided_at                               as human_decided_at,
    -- Same id space as work_order_events.actor_id (Zammad user id). NULL for decisions
    -- made before the help desk recorded it (dispatch-workflow, 2026-12-03).
    a.decided_by_zammad_user_id::text          as human_decided_by_id,
    r.has_error,
    r.started_at,
    r.finished_at,
    'helpdesk'                                 as source_system,
    'agent_runs:' || r.id                      as source_id
from runs r
left join model_stats m on m.run_id = r.id
left join tool_stats t on t.run_id = r.id
left join approvals a on a.run_id = r.id
