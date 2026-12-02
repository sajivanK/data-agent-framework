{#
  Helpers for the canonical model (packs/fm/SPEC.md, design rules 3 and 7).
#}

{# Surrogate key: md5(source_system || ':' || source_id). Same input, same key, every run. #}
{% macro canonical_key(source_system, source_id) -%}
  md5({{ source_system }} || ':' || {{ source_id }})
{%- endmacro %}

{# A deployment setting from raw_config.settings, as text. #}
{% macro setting(key) -%}
  (select value from {{ source('config', 'settings') }} where key = '{{ key }}')
{%- endmacro %}

{# Zammad stores UTC as timestamp without time zone; canonical times are timestamptz. #}
{% macro utc(column) -%}
  ({{ column }} at time zone 'UTC')
{%- endmacro %}
