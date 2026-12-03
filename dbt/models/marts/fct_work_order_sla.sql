-- fct_work_order_sla: one row per work order with its SLA deadlines and outcome
-- (SPEC 9, rules from 5.9 and 7.6). This is the table every SLA answer reads.
--
--   start        created_at (receipt of the request)
--   response     first public agent message (first_response_at)
--   resolution   completed_at (fixed or made safe; after the last reopen)
--   calendar     24x7 for 24x7 policies, otherwise the calendar the CONTRACT names
--                (clause 1.2), otherwise the location's calendar
--   no pause     clock never stops for on-hold (clause 5.0; a test guards this)
--
-- Met or breached compares clock times with the deadline moment (M4.2 fix). Business
-- positions are only used to find the deadline and to measure elapsed business time.
-- Comparing positions would call a response at 18:00 "met" for a 17:00 deadline,
-- because no business time passes after closing; sla.py and common SLA tools call it
-- breached, and so do we.
--
-- Status per target, as of the snapshot time of the latest load (never the wall
-- clock, so a synthetic or old snapshot is judged at its own moment):
--   met / breached           the event happened, before or after the deadline
--   at_risk                  still open, deadline within the at-risk threshold
--   breached                 still open, deadline already passed
--   on_track                 still open, more time left than the threshold
--   excluded                 cancelled (merged duplicate): no SLA applies at all;
--                            rejected by a dispatcher (e.g. not covered): the response
--                            still counts, the resolution is excluded, because no work
--                            was promised (M3 decision)
--
--   calendar     24x7 for 24x7 policies, otherwise the CONTRACT's calendar (clause 1.2
--                canton plus Annex B overrides), otherwise the location's calendar.
--                Every ticket is judged by the contract calendar as it stands today
--                (M4 decision), also tickets from before Annex B existed.
--
-- The *_agent_calendar columns repeat the calculation on the calendar the help desk's
-- agent actually used for that ticket, as its compute_sla_deadline result reports it:
--   reported_canton_with_overrides  the reported canton plus the contract's overrides
--                                   (result says calendar_overrides > 0)
--   reported_canton                 the reported canton's legal holidays only
--   building_canton                 nothing reported: calls before 2026-12-03 used the
--                                   building's canton
-- They exist for the cross-check against fm_sla_due, and to show where today's
-- contract calendar and the agent's deadline disagree.
with work_orders as (select * from {{ ref('work_orders') }}),
policies as (select * from {{ ref('sla_policies') }}),
locations as (select * from {{ ref('locations') }}),
tickets as (select ticket_id, fm_sla_due from {{ ref('stg_zammad__tickets') }}),
runs as (select work_order_id, human_decision from {{ ref('automation_runs') }}),
calendars as (select * from {{ ref('calendars') }}),
agent_calendar as (select * from {{ ref('stg_helpdesk__ticket_sla_calendar') }}),
latest_load as (
    select snapshot_exported_at as as_of
    from {{ source('ops', 'load_runs') }}
    order by loaded_at desc
    limit 1
),
base as (
    select
        w.work_order_id,
        w.number,
        w.status,
        w.priority,
        w.priority_source,
        w.created_at                           as started_at,
        w.first_response_at,
        w.completed_at,
        p.sla_policy_id,
        p.clock,
        p.response_target_min,
        p.resolution_target_min,
        case when p.clock = '24x7' then '24x7'
             when p.calendar_id is not null then p.calendar_id
             else l.calendar_id end            as calendar_id,
        case when p.clock = '24x7' then '24x7'
             when p.calendar_id is not null then 'contract'
             else 'location' end               as calendar_basis,
        case when p.clock = '24x7' then '24x7'
             when ac.calendar_canton is null then l.calendar_id
             when coalesce(ac.calendar_overrides, 0) > 0
                  and pc.subdivision = ac.calendar_canton then p.calendar_id
             else rc.calendar_id end           as agent_calendar_id,
        case when p.clock = '24x7' then '24x7'
             when ac.calendar_canton is null then 'building_canton'
             when coalesce(ac.calendar_overrides, 0) > 0 then 'reported_canton_with_overrides'
             else 'reported_canton' end        as agent_calendar_basis,
        ac.calendar_canton                     as agent_reported_canton,
        ac.calendar_overrides                  as agent_reported_override_days,
        t.fm_sla_due                           as agent_response_due_at,
        case when w.status = 'cancelled' then 'cancelled'
             when r.human_decision = 'rejected' then 'rejected_by_dispatcher'
        end                                    as exclusion_reason,
        a.as_of,
        {{ setting('at_risk_threshold_min') }}::numeric * 60 as at_risk_threshold_s
    from work_orders w
    left join policies p on p.sla_policy_id = w.sla_policy_id
    left join locations l on l.location_id = w.location_id
    left join tickets t on 'tickets:' || t.ticket_id = w.source_id
    left join runs r on r.work_order_id = w.work_order_id
    left join agent_calendar ac on 'tickets:' || ac.zammad_ticket_id = w.source_id
    left join calendars pc on pc.calendar_id = p.calendar_id
    left join calendars rc on rc.contract_number is null and rc.calendar_id <> '24x7'
                          and rc.subdivision = ac.calendar_canton
    cross join latest_load a
),
positions as (
    select
        b.*,
        {{ business_position('b.calendar_id', 'b.started_at') }}           as start_pos,
        {{ business_position('b.calendar_id', 'b.as_of') }}                as as_of_pos,
        {{ business_position('b.calendar_id', 'b.first_response_at') }}    as response_pos,
        {{ business_position('b.calendar_id', 'b.completed_at') }}         as resolution_pos,
        {{ business_position('b.agent_calendar_id', 'b.started_at') }}     as agent_start_pos
    from base b
),
deadlines as (
    select
        p.*,
        p.start_pos + p.response_target_min * 60                         as response_due_pos,
        p.start_pos + p.resolution_target_min * 60                       as resolution_due_pos,
        {{ business_moment('p.calendar_id', 'p.start_pos + p.response_target_min * 60') }}   as response_due_at,
        {{ business_moment('p.calendar_id', 'p.start_pos + p.resolution_target_min * 60') }} as resolution_due_at,
        {{ business_moment('p.agent_calendar_id', 'p.agent_start_pos + p.response_target_min * 60') }}
                                                                         as response_due_at_agent_calendar,
        {{ business_moment('p.agent_calendar_id', 'p.agent_start_pos + p.resolution_target_min * 60') }}
                                                                         as resolution_due_at_agent_calendar
    from positions p
)
select
    d.work_order_id,
    d.number,
    d.status,
    d.priority,
    d.priority_source,
    d.sla_policy_id,
    d.clock,
    d.calendar_id,
    d.calendar_basis,
    d.started_at,
    d.as_of,
    d.exclusion_reason,

    -- Response
    d.response_target_min,
    d.response_due_at,
    d.first_response_at,
    round(((coalesce(d.response_pos, d.as_of_pos) - d.start_pos) / 60)::numeric, 1) as response_elapsed_min,
    case
        when d.sla_policy_id is null then 'not_applicable'
        when d.status = 'cancelled' then 'excluded'
        when d.first_response_at is not null
            then case when d.first_response_at <= d.response_due_at then 'met' else 'breached' end
        when d.as_of > d.response_due_at then 'breached'
        when d.response_due_pos - d.as_of_pos <= d.at_risk_threshold_s then 'at_risk'
        else 'on_track'
    end                                        as response_status,

    -- Resolution
    d.resolution_target_min,
    d.resolution_due_at,
    d.completed_at,
    round(((coalesce(d.resolution_pos, d.as_of_pos) - d.start_pos) / 60)::numeric, 1) as resolution_elapsed_min,
    case
        when d.sla_policy_id is null then 'not_applicable'
        when d.exclusion_reason is not null then 'excluded'
        when d.completed_at is not null
            then case when d.completed_at <= d.resolution_due_at then 'met' else 'breached' end
        when d.as_of > d.resolution_due_at then 'breached'
        when d.resolution_due_pos - d.as_of_pos <= d.at_risk_threshold_s then 'at_risk'
        else 'on_track'
    end                                        as resolution_status,

    -- The calendar the agent used, for the cross-check only
    d.agent_calendar_id,
    d.agent_calendar_basis,
    d.agent_reported_canton,
    d.agent_reported_override_days,
    d.response_due_at_agent_calendar,
    d.resolution_due_at_agent_calendar,
    d.agent_response_due_at
from deadlines d
