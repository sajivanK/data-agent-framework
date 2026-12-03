{{ config(
    post_hook=[
      "create index if not exists dim_business_intervals_end on {{ this }} (calendar_id, ends_at)",
      "create index if not exists dim_business_intervals_cum on {{ this }} (calendar_id, cum_end_s)"
    ]
) }}
-- dim_business_intervals: every business interval of every calendar (SPEC 9).
-- One row per opening window per day, holidays removed, in UTC, with the running
-- total of business seconds (see macros/business_time.sql for how it is used).
-- Range: whole years covered by the generated holidays (deployment config years).
with calendars as (
    select * from {{ ref('calendars') }}
),
bounds as (
    select date_trunc('year', min(holiday_date))::date                             as first_day,
           (date_trunc('year', max(holiday_date)) + interval '1 year - 1 day')::date as last_day
    from {{ source('config', 'calendar_holidays') }}
),
days as (
    select generate_series(first_day, last_day, interval '1 day')::date as day from bounds
),
windows as (
    select
        c.calendar_id,
        d.day,
        ((d.day + (w ->> 0)::time) at time zone c.timezone) as starts_at,
        ((d.day + (w ->> 1)::time) at time zone c.timezone) as ends_at
    from calendars c
    cross join days d
    cross join lateral jsonb_array_elements(c.business_hours -> to_char(d.day, 'dy')) as w
    where not c.holidays ? to_char(d.day, 'YYYY-MM-DD')
)
select
    calendar_id,
    day,
    starts_at,
    ends_at,
    extract(epoch from ends_at - starts_at)                               as seconds,
    sum(extract(epoch from ends_at - starts_at))
        over (partition by calendar_id order by starts_at rows unbounded preceding)
      - extract(epoch from ends_at - starts_at)                           as cum_start_s,
    sum(extract(epoch from ends_at - starts_at))
        over (partition by calendar_id order by starts_at rows unbounded preceding) as cum_end_s
from windows
