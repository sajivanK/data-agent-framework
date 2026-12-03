-- Unit tests for the business clock (macros/business_time.sql on dim_business_intervals).
-- Each case was worked out by hand and checked against the help desk's sla.py; the
-- Zug contract case is the help desk's own published example (report of 2026-12-03).
-- Business hours Mon-Fri 08:00-17:00 Swiss time. 2026: DST starts Sun 29 March,
-- ends Sun 25 October. Good Friday 3 April, Easter Monday 6 April.
--
-- deadline cases: start + hours of business time = expected moment
-- elapsed cases:  business seconds between two moments = expected seconds
-- A returned row is a case that failed. Cases on a calendar this deployment does
-- not have are reported too (calendar missing), never skipped.
with deadline_cases (case_name, calendar_id, start_local, hours, expected_local) as (
    values
    ('start exactly at closing: next opening',      'ch-lu', '2026-03-27 17:00:00', 1,  '2026-03-30 09:00:00'),
    ('one second before closing, across DST start', 'ch-lu', '2026-03-27 16:59:59', 1,  '2026-03-30 08:59:59'),
    ('a full day ends at 17:00, not next morning',  'ch-lu', '2026-03-30 08:00:00', 9,  '2026-03-30 17:00:00'),
    ('ends exactly at closing',                     'ch-lu', '2026-03-30 16:00:00', 1,  '2026-03-30 17:00:00'),
    ('start on a holiday, Easter Monday skipped',   'ch-lu', '2026-04-03 10:00:00', 2,  '2026-04-07 10:00:00'),
    ('start on a Saturday',                         'ch-lu', '2026-03-28 12:00:00', 2,  '2026-03-30 10:00:00'),
    ('across DST end',                              'ch-lu', '2026-10-23 16:00:00', 2,  '2026-10-26 09:00:00'),
    ('24x7 across DST start: 24 real hours',        '24x7',  '2026-03-28 12:00:00', 24, '2026-03-29 13:00:00'),
    ('24x7 across DST end: 24 real hours',          '24x7',  '2026-10-24 12:00:00', 24, '2026-10-25 11:00:00'),
    ('Zug legal list: Easter Monday is a workday',  'ch-zg', '2027-03-25 10:00:00', 24, '2027-03-30 16:00:00'),
    ('Zug contract: Annex B adds Easter Monday',    'contract:AFS-2026-002',
                                                             '2027-03-25 10:00:00', 24, '2027-03-31 16:00:00')
),
elapsed_cases (case_name, calendar_id, from_local, to_local, expected_seconds) as (
    values
    ('Fri 16:00 to Mon 09:00 is two business hours', 'ch-lu', '2026-03-27 16:00:00', '2026-03-30 09:00:00', 7200),
    ('inside a holiday weekend nothing counts',      'ch-lu', '2026-04-03 10:00:00', '2026-04-06 15:00:00', 0),
    ('a whole business day is nine hours',           'ch-lu', '2026-03-30 00:00:00', '2026-03-31 00:00:00', 32400),
    ('24x7 DST start day has 23 hours',              '24x7',  '2026-03-29 00:00:00', '2026-03-30 00:00:00', 82800)
),
deadlines as (
    select c.*,
           (c.start_local::timestamp at time zone 'Europe/Zurich')    as start_at,
           (c.expected_local::timestamp at time zone 'Europe/Zurich') as expected_at
    from deadline_cases c
),
deadline_results as (
    select d.case_name, d.calendar_id, d.start_local, d.expected_local,
           {{ business_moment('d.calendar_id',
                business_position('d.calendar_id', 'd.start_at') ~ ' + d.hours * 3600') }} as actual_at,
           d.expected_at
    from deadlines d
),
elapsed_results as (
    select e.case_name, e.calendar_id, e.from_local, e.to_local, e.expected_seconds,
           {{ business_position('e.calendar_id', "(e.to_local::timestamp at time zone 'Europe/Zurich')") }}
         - {{ business_position('e.calendar_id', "(e.from_local::timestamp at time zone 'Europe/Zurich')") }}
             as actual_seconds
    from elapsed_cases e
)
select case_name, calendar_id,
       expected_local                                                    as expected,
       to_char(actual_at at time zone 'Europe/Zurich', 'YYYY-MM-DD HH24:MI:SS') as actual
from deadline_results
where actual_at is null or actual_at <> expected_at
union all
select case_name, calendar_id, expected_seconds::text, actual_seconds::text
from elapsed_results
where actual_seconds is null or actual_seconds <> expected_seconds
