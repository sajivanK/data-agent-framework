-- M1 Step 7: validate the loaded synthetic data, from the database itself.
--
-- The generator's own summaries check the simulation. This file checks what
-- actually landed in raw_zammad and raw_helpdesk, with plain SQL, the way M2 to
-- M5 will see it. Each block says what to expect. Clock hours here; M3 measures
-- in business hours on the contract's calendar.
--
-- Run:  Get-Content packs\fm\generator\validate_synthetic.sql |
--         docker compose exec -T analytics-db psql -U analytics -d analytics -X -q

\pset footer off

\echo
\echo '1. Provenance. Expect: synthetic = t for every table of the latest load.'
select synthetic, snapshot_exported_at, count(*) as tables, sum(row_count) as rows
from ops.load_runs
where load_run_id = (select load_run_id from ops.load_runs order by loaded_at desc limit 1)
group by 1, 2;

\echo '2. Invariants. Expect: every "problems" column is 0.'
select
  (select count(*) from raw_helpdesk.agent_runs r
     where not exists (select 1 from raw_zammad.tickets t where t.id = r.zammad_ticket_id))
    as runs_without_ticket,
  (select count(*) from raw_helpdesk.agent_runs where decision = 'escalated')
  - (select count(*) from raw_helpdesk.approvals) as escalations_without_approval,
  (select count(*) from raw_helpdesk.agent_runs r where decision = 'routine'
     and not exists (select 1 from raw_helpdesk.tool_calls c where c.run_id = r.id and c.tool = 'hold_slot'))
    as routine_without_hold,
  (select count(*) from raw_zammad.tickets where last_close_at < close_at - interval '1 second')
    as close_order_problems,
  (select count(*) from raw_zammad.tickets where fm_building = '' and fm_sla_due is not null)
    as sla_without_building;

\echo '3. Volume per month (Swiss time). Expect: about 80 a month, more from April (Basel starts).'
select to_char((created_at at time zone 'UTC') at time zone 'Europe/Zurich', 'YYYY-MM') as month,
       count(*) as tickets
from raw_zammad.tickets group by 1 order by 1;

\echo '4. Escalation per contract. Expect: basic > standard > premium (the contracts exclude more).'
select c.contract_number, c.tier, count(*) as runs,
       round(100.0 * avg((r.decision = 'escalated')::int), 1) as pct_escalated
from raw_helpdesk.agent_runs r
join raw_zammad.tickets t on t.id = r.zammad_ticket_id
join raw_helpdesk.client_orgs o on o.zammad_org_id = t.organization_id
join raw_helpdesk.contracts c on c.client_org_id = o.id
group by 1, 2 order by 4;

\echo '5. Reasons. Expect: not_covered first, then emergency; sla_at_risk and no_technician present.'
select reason, count(*) from raw_helpdesk.agent_runs, unnest(reasons) as reason
group by 1 order by 2 desc;

\echo '6. Basel pest control. Expect: every one escalated with not_covered and no_technician.'
select t.fm_building, r.reasons, coalesce(a.status, '-') as approval, count(*)
from raw_zammad.tickets t
join raw_helpdesk.agent_runs r on r.zammad_ticket_id = t.id
left join raw_helpdesk.approvals a on a.run_id = r.id
where t.fm_category = 'pest_control' and t.fm_building like 'RHP%'
group by 1, 2, 3 order by 1, 4 desc;

-- Work done = first change to "pending close". Emergencies (tag) left out.
\echo '7. Heating peak in Zentralschweiz. Expect: Oct-Nov median clearly above the other months.'
with done as (
  select h.o_id, min(h.created_at) as done_at
  from raw_zammad.histories h join raw_zammad.history_attributes a on a.id = h.history_attribute_id
  where a.name = 'state' and h.value_to = 'pending close' group by 1),
emergency as (
  select distinct h.o_id from raw_zammad.histories h
  join raw_zammad.history_attributes a on a.id = h.history_attribute_id
  where a.name = 'tag' and h.value_to = 'emergency')
select case when extract(month from t.created_at) in (10, 11) then 'Oct-Nov' else 'other months' end as period,
       count(*) as tickets,
       round(percentile_cont(0.5) within group (order by extract(epoch from d.done_at - t.created_at) / 3600)::numeric, 1)
         as median_hours
from raw_zammad.tickets t
join done d on d.o_id = t.id
join raw_helpdesk.buildings b on b.code = t.fm_building
where t.fm_category = 'heating' and b.region = 'Zentralschweiz'
  and t.id not in (select o_id from emergency)
group by 1 order by 1;

\echo '8. Elevators. Expect: RHP9 slowest, but on very few tickets (say so in any answer).'
with done as (
  select h.o_id, min(h.created_at) as done_at
  from raw_zammad.histories h join raw_zammad.history_attributes a on a.id = h.history_attribute_id
  where a.name = 'state' and h.value_to = 'pending close' group by 1)
select t.fm_building, count(*) as tickets,
       round(percentile_cont(0.5) within group (order by extract(epoch from d.done_at - t.created_at) / 3600)::numeric, 1)
         as median_hours
from raw_zammad.tickets t join done d on d.o_id = t.id
where t.fm_category = 'elevator' and t.fm_building <> ''
group by 1 order by 3 desc;

\echo '9. Reopens per finished job. Expect: plumbing_water about twice the others.'
with st as (
  select h.o_id, h.value_from, h.value_to
  from raw_zammad.histories h join raw_zammad.history_attributes a on a.id = h.history_attribute_id
  where a.name = 'state')
select t.fm_category,
       count(distinct st.o_id) filter (where st.value_to = 'pending close') as jobs_done,
       count(distinct st.o_id) filter (where st.value_from = 'closed' and st.value_to = 'open') as reopened,
       round(100.0 * count(distinct st.o_id) filter (where st.value_from = 'closed' and st.value_to = 'open')
             / nullif(count(distinct st.o_id) filter (where st.value_to = 'pending close'), 0), 1) as pct
from raw_zammad.tickets t join st on st.o_id = t.id
group by 1 order by 4 desc;

\echo '10. Response: first public agent reply vs fm_sla_due. Expect: above 90% met, misses on short 24x7 rules.'
with reply as (
  select a.ticket_id, min(a.created_at) as at
  from raw_zammad.ticket_articles a
  join raw_zammad.ticket_article_senders s on s.id = a.sender_id
  where s.name = 'Agent' and not a.internal group by 1)
select c.tier, count(*) as tickets,
       count(*) filter (where r.at <= t.fm_sla_due) as met,
       round(100.0 * avg((r.at <= t.fm_sla_due)::int), 1) as pct_met
from raw_zammad.tickets t
join reply r on r.ticket_id = t.id
join raw_helpdesk.client_orgs o on o.zammad_org_id = t.organization_id
join raw_helpdesk.contracts c on c.client_org_id = o.id
where t.fm_sla_due is not null
group by 1 order by 1;

\echo '11. SEE5 is in Nidwalden, its contract (clause 1.2) says Lucerne. fm_sla_due uses NW.'
\echo '    Days where the two calendars differ, and SEE5 tickets whose response window crosses one.'
\echo '    Expect: a few tickets for M3 to flag. Zero is possible: then M3 shows the calendar gap only.'
with diff as (
  select holiday_date, string_agg(calendar_id, ', ') as holiday_in
  from raw_config.calendar_holidays
  where calendar_id in ('ch-nw', 'ch-lu') and extract(isodow from holiday_date) < 6
    and holiday_date between '2026-01-01' and '2026-11-30'
  group by 1 having count(*) = 1)
select d.holiday_date, d.holiday_in, count(t.id) as see5_tickets_crossing,
       string_agg(t.number, ', ') as tickets
from diff d
left join raw_zammad.tickets t
  on t.fm_building = 'SEE5' and t.fm_sla_due is not null
 and t.created_at::date <= d.holiday_date and t.fm_sla_due::date >= d.holiday_date
group by 1, 2 order by 1;

\echo '12. Technician slots at the snapshot. Expect: booked in the past, a few held, the rest free.'
select status, count(*),
       count(*) filter (where starts_at < (select max(snapshot_exported_at) from ops.load_runs)) as in_the_past
from raw_helpdesk.technician_slots group by 1 order by 1;

\echo '13. Slot history (slot_events) replays to the slot table, and approvals name a decider.'
\echo '    Expect: mismatched_slots = 0, agent rows only holds, undecided_with_user = 0.'
with last_event as (
  select distinct on (slot_id) slot_id, to_status
  from raw_helpdesk.slot_events order by slot_id, id desc)
select
  (select count(*) from raw_helpdesk.technician_slots s join last_event e on e.slot_id = s.id
    where e.to_status <> s.status)                                          as mismatched_slots,
  (select count(*) from raw_helpdesk.technician_slots s
    where s.status <> 'free' and not exists
      (select 1 from raw_helpdesk.slot_events e where e.slot_id = s.id))    as changed_without_event,
  (select string_agg(distinct actor || ':' || from_status || '->' || to_status, ', ')
     from raw_helpdesk.slot_events)                                         as transitions,
  (select count(*) from raw_helpdesk.approvals
    where status = 'pending' and decided_by_zammad_user_id is not null)     as undecided_with_user,
  (select count(*) from raw_helpdesk.approvals
    where status <> 'pending' and decided_by_zammad_user_id is null)        as decided_without_user;

\echo '14. Help desk as of 2026-12-03 (M4.3). Expect: slots_on_home_holiday = 0; unknown senders'
\echo '    without organization; failed model calls with cost only from agent.current_behaviour_from;'
\echo '    SLA results naming their calendar only from then on.'
select
  (select count(*) from raw_helpdesk.technician_slots s
     join raw_helpdesk.technicians t on t.id = s.technician_id
     join raw_config.calendar_holidays h on h.calendar_id = 'ch-' || lower(t.home_canton)
      and h.holiday_date = (s.starts_at at time zone 'Europe/Zurich')::date)        as slots_on_home_holiday,
  (select count(*) from raw_helpdesk.agent_runs r join raw_zammad.tickets t on t.id = r.zammad_ticket_id
    where 'unknown_sender' = any(r.reasons) and t.organization_id is not null)      as unknown_sender_with_org,
  (select min(r.started_at)::date from raw_helpdesk.extractions e
     join raw_helpdesk.agent_runs r on r.id = e.run_id
    where e.validation_error_count > 0 and e.cost_microusd is not null)             as first_failed_call_with_cost,
  (select max(r.started_at)::date from raw_helpdesk.extractions e
     join raw_helpdesk.agent_runs r on r.id = e.run_id
    where e.validation_error_count > 0 and e.cost_microusd is null)                 as last_failed_call_without_cost,
  (select min(c.created_at)::date from raw_helpdesk.tool_calls c
    where c.tool = 'compute_sla_deadline' and c.result ? 'calendar_canton')          as first_sla_naming_calendar;
