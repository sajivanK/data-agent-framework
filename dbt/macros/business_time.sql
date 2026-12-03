{#
  Business time (SLA engine, M3). Every calendar is a list of business intervals
  in dim_business_intervals, each with a running total of business seconds:

      interval     08:00-17:00 Mon   08:00-17:00 Tue   08:00-17:00 Wed ...
      cum_start_s        0              32400             64800
      cum_end_s      32400              64800             97200

  So every moment has a "position" on the calendar's business clock, and:

      business seconds between a and b  =  position(b) - position(a)
      deadline after N business seconds =  the moment whose position is position(start) + N

  24x7 is just a calendar whose intervals cover every whole day, so one code path
  serves both clocks. Daylight saving is handled because intervals are built from
  local times and converted to UTC.
#}

{# Position of a moment on a calendar's business clock, in seconds. A moment
   outside business hours sits at the start of the next interval. #}
{% macro business_position(calendar_id, ts) -%}
(
    select case when {{ ts }} < i.starts_at then i.cum_start_s
                else i.cum_start_s + extract(epoch from {{ ts }} - i.starts_at) end
    from {{ ref('dim_business_intervals') }} i
    where i.calendar_id = {{ calendar_id }} and i.ends_at > {{ ts }}
    order by i.ends_at
    limit 1
)
{%- endmacro %}

{# The moment at a business-clock position. A position exactly at the end of a day
   gives that day's closing time (17:00 stays 17:00), the same rule as the help
   desk's sla.py. #}
{% macro business_moment(calendar_id, position) -%}
(
    select i.starts_at + make_interval(secs => ({{ position }}) - i.cum_start_s)
    from {{ ref('dim_business_intervals') }} i
    where i.calendar_id = {{ calendar_id }} and i.cum_end_s >= ({{ position }})
    order by i.cum_end_s
    limit 1
)
{%- endmacro %}
