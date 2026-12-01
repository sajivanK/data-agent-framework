{#
  Generic tests used across the framework. Written here instead of pulling in
  dbt_utils, so the project has no external package dependency.
#}

{# Rows where the combination of columns is not unique. #}
{% test unique_combination_of_columns(model, combination_of_columns) %}
select {{ combination_of_columns | join(', ') }}, count(*) as n
from {{ model }}
group by {{ combination_of_columns | join(', ') }}
having count(*) > 1
{% endtest %}


{# Rows where a boolean SQL expression is false. #}
{% test expression_is_true(model, expression) %}
select *
from {{ model }}
where not ({{ expression }})
{% endtest %}


{#
  Values in this column that have no row in a mapping table.
  Example: every source enum value must have a canonical mapping.
  `to_where` filters the mapping table (relationships cannot do that).
#}
{% test has_mapping(model, column_name, to, field, to_where='true') %}
select distinct c.{{ column_name }} as unmapped_value
-- Extra subquery: with a `where` config dbt renders {{ model }} as an aliased
-- subquery itself, so it cannot take another alias directly.
from (select * from {{ model }}) as c
where c.{{ column_name }} is not null
  and not exists (
    select 1 from {{ to }} m
    where m.{{ field }} = c.{{ column_name }}
      and ({{ to_where }})
  )
{% endtest %}