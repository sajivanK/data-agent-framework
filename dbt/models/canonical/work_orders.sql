-- work_orders: one row per work order (SPEC 5.10, rules in 7.3). Source: Zammad tickets,
-- joined to the help desk through building code, organization and agent runs.
with tickets as (select * from {{ ref('stg_zammad__tickets') }}),
changes as (select * from {{ ref('stg_zammad__status_changes') }}),
articles as (select * from {{ ref('stg_zammad__articles') }}),
runs as (select * from {{ source('helpdesk', 'agent_runs') }}),
run_urgency as (select * from {{ ref('stg_helpdesk__run_urgency') }}),
run_slots as (select * from {{ ref('stg_helpdesk__run_slots') }}),
client_orgs as (select * from {{ source('helpdesk', 'client_orgs') }}),
buildings as (select * from {{ source('helpdesk', 'buildings') }}),
units as (select * from {{ source('helpdesk', 'units') }}),
contracts as (select * from {{ ref('contracts') }}),
locations as (select * from {{ ref('locations') }}),
sla_policies as (select * from {{ ref('sla_policies') }}),
approvals as (select * from {{ source('helpdesk', 'approvals') }}),
status_map as (select * from {{ source('config', 'status_map') }}),
priority_map as (select * from {{ source('config', 'priority_map') }}),
category_map as (select * from {{ source('config', 'category_map') }}),

-- The ticket's agent run (one per ticket) and the urgency it decided.
ticket_run as (
    select distinct on (r.zammad_ticket_id)
        r.zammad_ticket_id as ticket_id, r.id as run_id, u.urgency
    from runs r
    left join run_urgency u on u.run_id = r.id
    order by r.zammad_ticket_id, r.started_at
),
-- Slots for the ticket's run: the first visit is the planned start, the latest
-- visit's technician is the current assignee.
slots as (
    select
        tr.ticket_id,
        min(s.starts_at)                                            as scheduled_start_at,
        (array_agg(s.technician_id order by s.starts_at desc))[1]   as technician_source_id,
        bool_or(s.status = 'held')                                  as has_held_slot
    from ticket_run tr
    join run_slots s on s.run_id = tr.run_id
    group by tr.ticket_id
),
-- Status history: last reopen, final completion, merge time, reopen count.
history as (
    select
        ticket_id,
        max(occurred_at) filter (where is_reopen)                  as last_reopen_at,
        count(*) filter (where is_reopen)                          as reopen_count,
        min(occurred_at) filter (where to_status = 'cancelled')    as cancelled_at
    from changes
    group by ticket_id
),
completion as (
    select c.ticket_id, min(c.occurred_at) as completed_at,
           -- Did the final completion pass through 'completed', or was the ticket
           -- closed straight away? (completion_kind, M5.3)
           bool_or(c.to_status = 'completed') as passed_completed
    from changes c
    left join history h on h.ticket_id = c.ticket_id
    where c.to_status in ('completed', 'closed')
      and c.occurred_at > coalesce(h.last_reopen_at, '-infinity'::timestamptz)
    group by c.ticket_id
),
-- A dispatcher rejected the agent's proposal (not covered, not our job): the ticket is
-- closed without work. Same rule as fct_work_order_sla.exclusion_reason.
rejection as (
    select tr.ticket_id, bool_or(a.status = 'rejected') as rejected
    from ticket_run tr
    join approvals a on a.run_id = tr.run_id
    group by tr.ticket_id
),
-- Response (SPEC 7.6): first public agent message, any article type.
response as (
    select ticket_id, min(created_at) as first_response_at
    from articles
    where sender_name = 'Agent' and not internal
    group by ticket_id
),
base as (
    select
        t.*,
        tr.run_id,
        tr.urgency,
        o.id                                   as client_org_id,
        b.id                                   as building_id,
        un.id                                  as unit_id,
        sm.status                              as mapped_status,
        cm.category,
        coalesce(pu.priority, pz.priority)     as priority,
        case when pu.priority is not null then 'automation'
             when pz.priority is not null then 'source_priority' end as priority_source
    from tickets t
    left join ticket_run tr on tr.ticket_id = t.ticket_id
    left join client_orgs o on o.zammad_org_id = t.organization_id
    left join buildings b on b.code = t.fm_building
    left join units un on un.building_id = b.id and un.unit_number = t.fm_unit
    left join status_map sm on sm.source_state_type = t.state_type_name
    left join category_map cm on cm.source_value = t.fm_category
    left join priority_map pu on pu.source = 'urgency' and pu.source_value = tr.urgency
    left join priority_map pz on pz.source = 'zammad_priority' and pz.source_value = t.priority_name
)
select
    {{ canonical_key("'zammad'", "'tickets:' || b.ticket_id") }}          as work_order_id,
    b.number,
    -- Derived, never free text (M2 decision): category and place.
    coalesce(b.category, 'unclassified') || ' at ' || coalesce(l.name, 'unknown location') as title,
    {{ canonical_key("'helpdesk'", "'client_orgs:' || b.client_org_id") }} as client_id,
    c.contract_id,
    l.location_id,
    null::text                                 as asset_id,     -- no asset link on tickets yet
    'reactive'                                 as work_type,
    b.category,
    b.fm_category                              as source_category,
    b.priority,
    b.priority_source,
    b.priority_name                            as source_priority,
    case when b.mapped_status = 'new' and s.has_held_slot then 'assigned'
         else b.mapped_status end              as status,
    b.state_name                               as source_status,
    b.group_name                               as queue,
    null::text                                 as assigned_team_id,
    case when s.technician_source_id is not null
         then {{ canonical_key("'helpdesk'", "'technicians:' || s.technician_source_id") }}
    end                                        as assigned_technician_id,
    p.sla_policy_id,
    null::text                                 as ppm_schedule_id,
    null::text                                 as parent_work_order_id,
    b.created_at,
    r.first_response_at,
    s.scheduled_start_at,
    null::timestamptz                          as started_at,  -- not recorded in the source
    case when b.mapped_status in ('completed', 'closed') then cp.completed_at end as completed_at,
    -- What completed_at means (M5.3): completed = work was done; closed_directly =
    -- closed without passing 'completed' (e.g. answered by message); rejected = a
    -- dispatcher turned the request down, no work. Duration metrics use 'completed' only.
    case when b.mapped_status not in ('completed', 'closed') or cp.completed_at is null then null
         when coalesce(rj.rejected, false) then 'rejected'
         when cp.passed_completed then 'completed'
         else 'closed_directly' end            as completion_kind,
    case when b.mapped_status = 'closed' then b.last_close_at end                  as closed_at,
    h.cancelled_at,
    coalesce(h.reopen_count, 0)::integer       as reopen_count,
    b.updated_at,
    b.run_id                                   as source_run_id,
    -- Zammad organization of the ticket. NULL for a sender Zammad does not know
    -- (unknown_sender): such a work order has no client, contract or SLA policy.
    b.organization_id                          as source_organization_id,
    'zammad'                                   as source_system,
    'tickets:' || b.ticket_id                  as source_id
from base b
left join locations l
       on l.source_id = case when b.unit_id is not null then 'units:' || b.unit_id
                             when b.building_id is not null then 'buildings:' || b.building_id end
left join contracts c
       on c.client_id = {{ canonical_key("'helpdesk'", "'client_orgs:' || b.client_org_id") }}
      and c.valid_from <= (b.created_at at time zone {{ setting('timezone') }})::date
      and (c.valid_to is null or c.valid_to >= (b.created_at at time zone {{ setting('timezone') }})::date)
left join sla_policies p on p.contract_id = c.contract_id and p.priority = b.priority
left join slots s on s.ticket_id = b.ticket_id
left join history h on h.ticket_id = b.ticket_id
left join completion cp on cp.ticket_id = b.ticket_id
left join rejection rj on rj.ticket_id = b.ticket_id
left join response r on r.ticket_id = b.ticket_id
