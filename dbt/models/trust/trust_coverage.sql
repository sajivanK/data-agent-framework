{{ config(
    materialized = 'incremental',
    on_schema_change = 'sync_all_columns',
    pre_hook = "{% if is_incremental() %}delete from {{ this }}{% endif %}"
) }}
-- trust_coverage: how many records a metric's answer rests on, and how many of them
-- rest on missing or guessed inputs. One row per scope and item; trust_receipts shows
-- the rows of a metric's scope.
--
-- Incremental on purpose: emptied and refilled on every run, never dropped. dbt drops a
-- rebuilt table with CASCADE, which would also drop trust_receipts built on it. Each row
-- names the load it was computed for, so counts left from an older load show as such.
--
--   records     records the item is about
--   out_of      the population it is counted in
--   is_caveat   true: a reader must be told when records > 0 (a limit of the answer);
--               false: context only (e.g. how many tickets the cross-check compared, or
--               deadlines that moved without changing any outcome)
--   label       reads after the number: "<records> <label>"
--
-- Outcomes under the agent's deadline use the same rule as ours: clock time against
-- the deadline moment.
with sla as (select * from {{ ref('fct_work_order_sla') }}),
work_orders as (select * from {{ ref('work_orders') }}),
runs as (select * from {{ ref('automation_runs') }}),
sla_outcomes as (
    select
        s.*,
        s.sla_policy_id is not null and s.response_status <> 'excluded'        as in_scope,
        case when s.first_response_at is not null
                 then case when s.first_response_at <= s.response_due_at_agent_calendar then 'met' else 'breached' end
             when s.as_of > s.response_due_at_agent_calendar then 'breached' else 'open' end as response_outcome_agent,
        case when s.response_status in ('at_risk', 'on_track') then 'open' else s.response_status end
                                                                               as response_outcome,
        case when s.completed_at is not null
                 then case when s.completed_at <= s.resolution_due_at_agent_calendar then 'met' else 'breached' end
             when s.as_of > s.resolution_due_at_agent_calendar then 'breached' else 'open' end as resolution_outcome_agent,
        case when s.resolution_status in ('at_risk', 'on_track') then 'open' else s.resolution_status end
                                                                               as resolution_outcome,
        s.agent_response_due_at is not null and s.priority_source = 'automation' as cross_checked,
        abs(extract(epoch from s.response_due_at_agent_calendar - s.agent_response_due_at)) <= 60 as cross_check_matches
    from sla s
),
sla_counts as (
    select
        count(*)                                                                          as work_orders,
        count(*) filter (where in_scope)                                                  as in_scope,
        count(*) filter (where sla_policy_id is null)                                     as no_contract,
        count(*) filter (where in_scope and priority_source <> 'automation')              as guessed_priority,
        count(*) filter (where in_scope and priority_source <> 'automation'
                           and agent_response_due_at is not null and not cross_check_matches) as guessed_disagrees,
        count(*) filter (where in_scope and cross_checked)                                as cross_checked,
        count(*) filter (where in_scope and cross_checked and not cross_check_matches)    as cross_check_mismatch,
        count(*) filter (where in_scope and agent_calendar_id is not null
                           and (response_due_at <> response_due_at_agent_calendar
                                or resolution_due_at <> resolution_due_at_agent_calendar)) as deadline_differs,
        count(*) filter (where in_scope and agent_calendar_id is not null
                           and (response_outcome <> response_outcome_agent
                                or (resolution_status <> 'excluded'
                                    and resolution_outcome <> resolution_outcome_agent))) as outcome_differs,
        count(*) filter (where in_scope and (response_status in ('at_risk', 'on_track')
                                             or resolution_status in ('at_risk', 'on_track'))) as still_open
    from sla_outcomes
),
wo_counts as (
    select
        count(*)                                                                   as work_orders,
        count(*) filter (where source_organization_id is null)                     as without_client,
        count(*) filter (where location_id is null and status <> 'cancelled')       as without_location,
        count(*) filter (where priority_source <> 'automation')                    as guessed_priority,
        count(*) filter (where source_run_id is null)                              as without_run
    from work_orders
),
run_counts as (
    select count(*) as runs, count(*) filter (where has_error) as runs_with_error from runs
),
latest_load as (
    select max(load_run_id::text) as load_run_id
    from {{ source('ops', 'load_runs') }}
    where loaded_at = (select max(loaded_at) from {{ source('ops', 'load_runs') }})
),
items as (
select 'sla' as scope, 'in_scope' as item,
       'requests counted by the SLA metrics (a contract applies, not a cancelled duplicate)' as label,
       in_scope as records, work_orders as out_of, false as is_caveat
from sla_counts
union all
select 'sla', 'no_contract', 'requests without a contract (unknown sender), left out',
       no_contract, work_orders, true from sla_counts
union all
select 'sla', 'guessed_priority',
       'requests judged on a guessed priority (no agent run left, and Zammad''s priority has no emergency)',
       guessed_priority, in_scope, true from sla_counts
union all
select 'sla', 'guessed_priority_disagrees',
       'requests where that guess contradicts the deadline the agent set',
       guessed_disagrees, in_scope, true from sla_counts
union all
select 'sla', 'cross_checked',
       'requests whose deadline was cross-checked against the agent''s own calculation',
       cross_checked, in_scope, false from sla_counts
union all
select 'sla', 'cross_check_mismatch', 'cross-checked requests where the two calculations disagree',
       cross_check_mismatch, cross_checked, true from sla_counts
union all
select 'sla', 'deadline_differs_from_agent',
       'requests whose contract deadline differs from the one the help desk showed (calendar changes, Annex B)',
       deadline_differs, in_scope, false from sla_counts
union all
select 'sla', 'outcome_differs_from_agent',
       'requests met or breached differently under the deadline the help desk showed',
       outcome_differs, in_scope, true from sla_counts
union all
select 'sla', 'still_open', 'requests still open, judged at the data''s as-of time',
       still_open, in_scope, false from sla_counts
union all
select 'work_orders', 'without_client', 'work orders from unknown senders (no client)',
       without_client, work_orders, true from wo_counts
union all
select 'work_orders', 'without_location', 'work orders without a resolved building',
       without_location, work_orders, true from wo_counts
union all
select 'work_orders', 'guessed_priority', 'work orders with a fallback priority (no agent run left)',
       guessed_priority, work_orders, true from wo_counts
union all
select 'automation', 'work_orders_without_run',
       'work orders without an agent run (deleted by a demo reset, or the agent was not running)',
       without_run, work_orders, true from wo_counts
union all
select 'automation', 'runs_with_error', 'agent runs that ended with an error',
       runs_with_error, runs, true from run_counts
)
select i.*, l.load_run_id, now() as computed_at
from items i
cross join latest_load l
