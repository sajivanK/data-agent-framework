{#
  The checks that guard each governed metric, with their latest result. Shared by
  trust_metric_tests (the drill-down view) and trust_receipts, so the receipt never
  depends on another view: dbt drops a rebuilt view with CASCADE, which would take the
  receipt with it exactly when a failed run skips rebuilding it.

  A test guards a metric when everything it tests feeds the metric: each of the test's
  parents is the metric's model or upstream of it, sources included (dbt graph). A test
  that also touches a table the metric never reads belongs to the metrics reading that
  table. status: latest recorded result, or not_run when the test has no result yet.
#}
{% macro trust_guarding_tests_sql() %}
    select
        g.metric_id,
        g.test_id,
        g.test_name,
        coalesce(l.status, 'not_run')          as status,
        l.failures,
        l.severity,
        l.run_started_at                       as tested_at
    from (
        with recursive upstream (metric_id, node_id) as (
            select m.metric_id, n.unique_id
            from {{ source('config', 'metrics') }} m
            join {{ source('verification', 'dbt_nodes') }} n
              on n.resource_type = 'model' and n.name = m.model
            union
            select u.metric_id, e.parent_id
            from upstream u
            join {{ source('verification', 'dbt_edges') }} e on e.child_id = u.node_id
        ),
        test_parents as (
            select t.unique_id as test_id, t.name as test_name, e.parent_id
            from {{ source('verification', 'dbt_nodes') }} t
            join {{ source('verification', 'dbt_edges') }} e on e.child_id = t.unique_id
            where t.resource_type = 'test'
        )
        select distinct m.metric_id, tp.test_id, tp.test_name
        from (select distinct metric_id from upstream) m
        cross join (select distinct test_id, test_name from test_parents) tp
        where not exists (
            select 1 from test_parents p
            where p.test_id = tp.test_id
              and not exists (select 1 from upstream u
                              where u.metric_id = m.metric_id and u.node_id = p.parent_id))
    ) g
    left join (
        select distinct on (unique_id) unique_id, status, failures, severity, run_started_at
        from {{ source('verification', 'run_results') }}
        where resource_type = 'test'
        order by unique_id, run_started_at desc
    ) l on l.unique_id = g.test_id
{% endmacro %}
