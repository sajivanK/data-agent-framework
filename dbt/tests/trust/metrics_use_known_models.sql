-- Every governed metric reads a model that exists in the dbt project, and its scope has
-- coverage counts. Checked at compile time from the dbt graph, so a renamed model fails
-- here instead of producing a receipt for nothing.
{%- set models = [] -%}
{%- if execute -%}
    {%- for n in graph.nodes.values() if n.resource_type == 'model' -%}
        {%- do models.append(n.name) -%}
    {%- endfor -%}
{%- endif %}
select m.metric_id, m.model, m.scope,
       case when m.model not in (
                {%- for name in models %}'{{ name }}'{{ ', ' if not loop.last }}{% endfor -%}
                {%- if not models %}''{% endif -%})
            then 'model not in the dbt project'
            else 'no coverage counts for this scope' end as problem
from {{ source('config', 'metrics') }} m
where m.model not in (
          {%- for name in models %}'{{ name }}'{{ ', ' if not loop.last }}{% endfor -%}
          {%- if not models %}''{% endif -%})
   or m.scope not in (select scope from {{ ref('trust_coverage') }})
