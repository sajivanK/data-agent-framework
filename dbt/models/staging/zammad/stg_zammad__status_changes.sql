-- One row per state change of a ticket, with canonical statuses. Read from state
-- NAMES in value_from / value_to (never ids), through state type and status_map.
-- A merge (state 'merged', or a merged_into history row) becomes 'cancelled'.
with histories as (select * from {{ ref('stg_zammad__histories') }}),
states as (select * from {{ source('zammad', 'ticket_states') }}),
state_types as (select * from {{ source('zammad', 'ticket_state_types') }}),
status_map as (select * from {{ source('config', 'status_map') }}),
state_status as (
    select s.name as state_name, m.status
    from states s
    join state_types st on st.id = s.state_type_id
    left join status_map m on m.source_state_type = st.name
),
changes as (
    select history_id, ticket_id, created_at, created_by_id, value_from, value_to
    from histories
    where attribute = 'state' and history_type = 'updated'
    union all
    select history_id, ticket_id, created_at, created_by_id, null, 'merged'
    from histories
    where history_type = 'merged_into'
)
select
    c.history_id,
    c.ticket_id,
    c.created_at                               as occurred_at,
    c.created_by_id,
    c.value_from                               as source_from_status,
    c.value_to                                 as source_to_status,
    f.status                                   as from_status,
    t.status                                   as to_status,
    -- reopen: from completed or closed back to an active status (SPEC 5.10)
    (f.status in ('completed', 'closed') and t.status in ('new', 'in_progress', 'on_hold'))
                                               as is_reopen
from changes c
left join state_status f on f.state_name = c.value_from
left join state_status t on t.state_name = c.value_to
