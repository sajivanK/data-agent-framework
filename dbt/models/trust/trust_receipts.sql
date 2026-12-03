-- trust_receipts: one row per governed metric. Every answer about a metric quotes its
-- receipt: what is measured (definition, formula, version), how old the data is and
-- whether it is real, which checks guard it and how they ended, and how many records
-- rest on missing or guessed inputs.
--
-- status
--   blocked   do not give the number as fact: a guarding test failed, errored, was
--             skipped or never ran; tests or tables have not been rebuilt since the
--             latest load; or the metric's model is unknown to dbt
--   caveats   the number stands, but the reader must be told something: synthetic
--             data, stale data, warnings, guessed inputs or a known limit
--   ok        nothing to add
--
-- A view on purpose: it always shows the latest results, also those written by the
-- on-run-end hook after the tests of the run that built it. It reads only objects that
-- dbt never drops (config, ops, the hook tables and the incremental trust_coverage),
-- so it survives a failed run: a blocked receipt must still be there to say so.
with metrics as (select * from {{ source('config', 'metrics') }}),
settings as (select * from {{ source('config', 'settings') }}),
deployment as (select * from {{ source('config', 'deployment_info') }}),
nodes as (select * from {{ source('verification', 'dbt_nodes') }}),
edges as (select * from {{ source('verification', 'dbt_edges') }}),
results as (select * from {{ source('verification', 'run_results') }}),
metric_tests as ({{ trust_guarding_tests_sql() }}),
coverage as (select * from {{ ref('trust_coverage') }}),
latest_load as (
    select
        max(load_run_id::text)                 as load_run_id,
        max(snapshot_exported_at)              as data_as_of,
        max(loaded_at)                         as loaded_at,
        bool_or(synthetic)                     as synthetic,
        count(*)                               as tables_loaded,
        sum(row_count)                         as rows_loaded
    from {{ source('ops', 'load_runs') }}
    where loaded_at = (select max(loaded_at) from {{ source('ops', 'load_runs') }})
),
max_age as (
    select value::numeric as hours from settings where key = 'freshness_max_age_hours'
),
metric_models as (
    select m.metric_id, n.unique_id as model_id, n.checksum as model_checksum
    from metrics m
    left join nodes n on n.resource_type = 'model' and n.name = m.model
),
upstream_tables as (
    -- tables the metric is built from (views are always current, so only tables count)
    with recursive walk (metric_id, node_id) as (
        select metric_id, model_id from metric_models where model_id is not null
        union
        select w.metric_id, e.parent_id from walk w join edges e on e.child_id = w.node_id
    )
    select w.metric_id, n.unique_id, n.name
    from walk w
    join nodes n on n.unique_id = w.node_id
    where n.resource_type = 'model' and n.materialized in ('table', 'incremental')
),
latest_builds as (
    select distinct on (unique_id) unique_id, status, run_started_at
    from results
    where resource_type = 'model'
    order by unique_id, run_started_at desc
),
builds as (
    select
        u.metric_id,
        count(*)                                                        as tables,
        jsonb_agg(u.name order by u.name) filter (
            where b.status is distinct from 'success'
               or b.run_started_at < (select loaded_at from latest_load))  as tables_not_rebuilt
    from upstream_tables u
    left join latest_builds b on b.unique_id = u.unique_id
    group by u.metric_id
),
tests as (
    select
        metric_id,
        count(*)                                                        as checks,
        count(*) filter (where status = 'pass')                         as passed,
        count(*) filter (where status = 'warn')                         as warned,
        count(*) filter (where status in ('fail', 'error'))             as failed,
        count(*) filter (where status in ('skipped', 'not_run'))        as not_run,
        min(tested_at)                                                  as oldest_check_at,
        max(tested_at)                                                  as latest_check_at,
        coalesce(jsonb_agg(jsonb_build_object('check', test_name, 'records', failures)
                           order by test_name) filter (where status = 'warn'), '[]')   as warnings,
        coalesce(jsonb_agg(jsonb_build_object('check', test_name, 'status', status, 'records', failures)
                           order by test_name)
                 filter (where status in ('fail', 'error', 'skipped', 'not_run')), '[]') as failures
    from metric_tests
    group by metric_id
),
coverage_by_scope as (
    select
        scope,
        bool_and(load_run_id = (select load_run_id from latest_load)) as for_latest_load,
        jsonb_agg(jsonb_build_object('item', item, 'label', label, 'records', records,
                                     'out_of', out_of, 'is_caveat', is_caveat)
                  order by is_caveat, item)                             as coverage,
        coalesce(jsonb_agg(jsonb_build_object('item', item, 'label', label, 'records', records,
                                              'out_of', out_of))
                 filter (where is_caveat and records > 0), '[]')        as limits
    from coverage
    group by scope
),
assembled as (
    select
        m.metric_id,
        m.label,
        m.version,
        m.unit,
        m.definition,
        m.definition_source,
        m.formula,
        m.model,
        mm.model_checksum,
        d.deployment,
        l.load_run_id,
        l.data_as_of,
        l.loaded_at,
        coalesce(l.synthetic, false)                                    as synthetic,
        round((extract(epoch from now() - l.data_as_of) / 3600)::numeric, 1) as data_age_hours,
        case when coalesce(l.synthetic, false) then 'synthetic'
             when l.data_as_of is null then 'unknown'
             when extract(epoch from now() - l.data_as_of) / 3600 > coalesce((select hours from max_age), 26)
                 then 'stale'
             else 'fresh' end                                           as freshness,
        coalesce(t.checks, 0)                                           as checks,
        coalesce(t.passed, 0)                                           as checks_passed,
        coalesce(t.warned, 0)                                           as checks_warned,
        coalesce(t.failed, 0)                                           as checks_failed,
        coalesce(t.not_run, 0)                                          as checks_not_run,
        t.oldest_check_at,
        t.latest_check_at,
        coalesce(t.oldest_check_at >= l.loaded_at, false)               as checked_after_load,
        coalesce(t.warnings, '[]')                                      as warnings,
        coalesce(t.failures, '[]')                                      as failures,
        coalesce(b.tables_not_rebuilt, '[]')                            as tables_not_rebuilt,
        coalesce(c.coverage, '[]')                                      as coverage,
        coalesce(c.limits, '[]')                                        as limits,
        coalesce(c.for_latest_load, false)                              as coverage_current,
        m.caveats                                                       as known_limits
    from metrics m
    left join metric_models mm on mm.metric_id = m.metric_id
    left join tests t on t.metric_id = m.metric_id
    left join builds b on b.metric_id = m.metric_id
    left join coverage_by_scope c on c.scope = m.scope
    cross join latest_load l
    cross join deployment d
),
judged as (
    select
        a.*,
        array_remove(array[
            case when a.model_checksum is null then 'the metric''s model is unknown to dbt' end,
            case when a.checks = 0 then 'no checks guard this metric' end,
            case when not a.coverage_current then 'coverage counts were not computed for the latest load' end,
            case when a.checks_failed > 0 then a.checks_failed || ' check(s) failed' end,
            case when a.checks_not_run > 0 then a.checks_not_run || ' check(s) skipped or never run' end,
            case when a.checks > 0 and not a.checked_after_load then 'checks have not run since the latest load' end,
            case when jsonb_array_length(a.tables_not_rebuilt) > 0
                 then 'tables not rebuilt since the latest load: '
                      || (select string_agg(x, ', ') from jsonb_array_elements_text(a.tables_not_rebuilt) x) end
        ], null)                                                        as blocking_reasons
    from assembled a
)
select
    j.metric_id,
    j.label,
    j.version,
    case when cardinality(j.blocking_reasons) > 0 then 'blocked'
         when j.synthetic or j.freshness <> 'fresh' or j.checks_warned > 0
              or jsonb_array_length(j.limits) > 0 or jsonb_array_length(j.known_limits) > 0 then 'caveats'
         else 'ok' end                                                  as status,
    -- one line a person can read under any answer
    concat_ws(' ',
        case when j.synthetic then 'Synthetic data (not real operations),'
             else 'Real data,' end,
        'as of ' || to_char(j.data_as_of at time zone 'Europe/Zurich', 'YYYY-MM-DD HH24:MI') || ' Swiss time'
            || case when j.freshness = 'stale' then ' (stale: ' || j.data_age_hours || ' h old).' else '.' end,
        j.checks_passed || ' of ' || j.checks || ' checks passed'
            || case when j.checks_warned > 0 then ', ' || j.checks_warned || ' with warnings' else '' end
            || case when j.checks_failed + j.checks_not_run > 0
                    then ', ' || (j.checks_failed + j.checks_not_run) || ' failed or not run' else '' end || '.',
        case when jsonb_array_length(j.limits) > 0
             then 'Limits: ' || (select string_agg((x ->> 'records') || ' of ' || (x ->> 'out_of') || ' '
                                                   || (x ->> 'label'), '; ')
                                 from jsonb_array_elements(j.limits) x) || '.' end,
        case when jsonb_array_length(j.known_limits) > 0
             then (select string_agg(x, ' ') from jsonb_array_elements_text(j.known_limits) x) end,
        'Metric ' || j.metric_id || ' v' || j.version || '.'
    )                                                                   as summary,
    j.blocking_reasons,
    j.unit,
    j.definition,
    j.definition_source,
    j.formula,
    j.model,
    j.model_checksum,
    j.deployment,
    j.load_run_id,
    j.data_as_of,
    j.loaded_at,
    j.synthetic,
    j.freshness,
    j.data_age_hours,
    j.checks,
    j.checks_passed,
    j.checks_warned,
    j.checks_failed,
    j.checks_not_run,
    j.checked_after_load,
    j.latest_check_at,
    j.warnings,
    j.failures,
    j.tables_not_rebuilt,
    j.limits,
    j.known_limits,
    j.coverage
from judged j
