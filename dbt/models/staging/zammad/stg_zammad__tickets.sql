-- One row per Zammad ticket, cleaned: names instead of lookup ids (rule 5: map by
-- name), '' turned into NULL (Zammad stores unset text fields as ''), UTC timestamptz.
with tickets as (select * from {{ source('zammad', 'tickets') }}),
groups as (select * from {{ source('zammad', 'groups') }}),
states as (select * from {{ source('zammad', 'ticket_states') }}),
state_types as (select * from {{ source('zammad', 'ticket_state_types') }}),
priorities as (select * from {{ source('zammad', 'ticket_priorities') }})
select
    t.id                                       as ticket_id,
    t.number,
    g.name                                     as group_name,
    s.name                                     as state_name,
    st.name                                    as state_type_name,
    p.name                                     as priority_name,
    t.organization_id,
    t.customer_id,
    t.owner_id,
    nullif(t.fm_category, '')                  as fm_category,
    nullif(t.fm_building, '')                  as fm_building,
    nullif(t.fm_unit, '')                      as fm_unit,
    nullif(t.fm_agent_status, '')              as fm_agent_status,
    {{ utc('t.fm_sla_due') }}                  as fm_sla_due,
    {{ utc('t.close_at') }}                    as close_at,
    {{ utc('t.last_close_at') }}               as last_close_at,
    {{ utc('t.pending_time') }}                as pending_time,
    t.created_by_id,
    {{ utc('t.created_at') }}                  as created_at,
    {{ utc('t.updated_at') }}                  as updated_at
from tickets t
left join groups g on g.id = t.group_id
left join states s on s.id = t.state_id
left join state_types st on st.id = s.state_type_id
left join priorities p on p.id = t.priority_id
