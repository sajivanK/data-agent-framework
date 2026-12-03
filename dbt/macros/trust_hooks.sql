{#
  Trust receipts (M4.2) need to know, inside the database, which tests ran when and
  with what result, and which tables each metric depends on. dbt keeps both only in
  files (run_results.json, manifest.json). These project hooks write them to the
  verification schema on every run:

    verification.run_results   one row per model or test per invocation (history)
    verification.dbt_nodes     every model, test, seed, snapshot and source of the
                               current project, with its checksum (code version)
    verification.dbt_edges     child depends on parent, from the dbt graph

  on-run-start creates the tables, so the trust views can be built in the same run.
  on-run-end writes the rows. Partial runs (dbt test -s ...) add their results; the
  receipts read the latest result of each test.
#}

{% macro trust_setup() %}
create schema if not exists verification;
create table if not exists verification.run_results (
    invocation_id     text        not null,
    run_started_at    timestamptz not null,
    unique_id         text        not null,
    resource_type     text        not null,
    name              text        not null,
    status            text        not null,
    failures          integer,
    severity          text,
    message           text,
    execution_seconds numeric,
    primary key (invocation_id, unique_id)
);
create table if not exists verification.dbt_nodes (
    unique_id     text primary key,
    resource_type text not null,
    name          text not null,
    relation      text,
    materialized  text,
    checksum      text,
    invocation_id text not null,
    recorded_at   timestamptz not null default now()
);
create table if not exists verification.dbt_edges (
    child_id  text not null,
    parent_id text not null,
    primary key (child_id, parent_id)
);
{% endmacro %}


{% macro trust_literal(value) -%}
    {%- if value is none -%}null{%- else -%}'{{ (value | string) | replace("'", "''") }}'{%- endif -%}
{%- endmacro %}


{% macro trust_record_run(results) %}
    {%- if not execute -%}{{ return('') }}{%- endif -%}
    {%- set started = run_started_at.strftime('%Y-%m-%d %H:%M:%S.%f') ~ '+00' -%}

    {#- Results of this invocation: models and tests only -#}
    {%- set result_rows = [] -%}
    {%- for r in results -%}
        {%- set n = r.node -%}
        {%- if n.resource_type in ('model', 'test', 'seed', 'snapshot') -%}
            {%- set severity = n.config.severity if n.resource_type == 'test' else none -%}
            {%- do result_rows.append('(' ~ trust_literal(invocation_id) ~ ', ' ~ trust_literal(started)
                ~ '::timestamptz, ' ~ trust_literal(n.unique_id) ~ ', ' ~ trust_literal(n.resource_type)
                ~ ', ' ~ trust_literal(n.name) ~ ', ' ~ trust_literal((r.status | string) | lower)
                ~ ', ' ~ (r.failures if r.failures is not none else 'null')
                ~ ', ' ~ trust_literal((severity | string | lower) if severity is not none else none)
                ~ ', ' ~ trust_literal(r.message[:2000] if r.message else none)
                ~ ', ' ~ (r.execution_time | round(3)) ~ ')') -%}
        {%- endif -%}
    {%- endfor -%}

    {#- The current project graph -#}
    {%- set node_rows = [] -%}
    {%- set edge_rows = [] -%}
    {%- for n in graph.nodes.values() -%}
        {%- if n.resource_type in ('model', 'test', 'seed', 'snapshot') -%}
            {%- set relation = (n.schema ~ '.' ~ (n.alias or n.name)) if n.resource_type != 'test' else none -%}
            {%- do node_rows.append('(' ~ trust_literal(n.unique_id) ~ ', ' ~ trust_literal(n.resource_type)
                ~ ', ' ~ trust_literal(n.name) ~ ', ' ~ trust_literal(relation)
                ~ ', ' ~ trust_literal(n.config.materialized if n.resource_type == 'model' else none)
                ~ ', ' ~ trust_literal(n.checksum.checksum) ~ ', ' ~ trust_literal(invocation_id) ~ ')') -%}
            {%- for parent in n.depends_on.nodes | unique -%}
                {%- do edge_rows.append('(' ~ trust_literal(n.unique_id) ~ ', ' ~ trust_literal(parent) ~ ')') -%}
            {%- endfor -%}
        {%- endif -%}
    {%- endfor -%}
    {%- for s in graph.sources.values() -%}
        {%- do node_rows.append('(' ~ trust_literal(s.unique_id) ~ ', ' ~ trust_literal('source')
            ~ ', ' ~ trust_literal(s.source_name ~ '.' ~ s.name) ~ ', ' ~ trust_literal(s.schema ~ '.' ~ s.identifier)
            ~ ', null, null, ' ~ trust_literal(invocation_id) ~ ')') -%}
    {%- endfor %}

    {% if result_rows %}
    delete from verification.run_results where invocation_id = {{ trust_literal(invocation_id) }};
    insert into verification.run_results (invocation_id, run_started_at, unique_id, resource_type, name,
        status, failures, severity, message, execution_seconds)
    values {{ result_rows | join(',\n           ') }};
    {% endif %}
    {% if node_rows %}
    delete from verification.dbt_edges;
    delete from verification.dbt_nodes;
    insert into verification.dbt_nodes (unique_id, resource_type, name, relation, materialized, checksum, invocation_id)
    values {{ node_rows | join(',\n           ') }};
    {% endif %}
    {% if edge_rows %}
    insert into verification.dbt_edges (child_id, parent_id)
    values {{ edge_rows | join(',\n           ') }};
    {% endif %}
{% endmacro %}
