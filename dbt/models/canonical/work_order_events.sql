-- work_order_events: one row per change to a work order or per message (SPEC 5.11).
-- From Zammad histories (mapped by name) and articles (one event each).
-- Dropped on purpose: notification rows (delivery records) and bookkeeping attributes
-- written alongside a real change. Anything unknown is dropped AND counted by a test.
with histories as (select * from {{ ref('stg_zammad__histories') }}),
changes as (select * from {{ ref('stg_zammad__status_changes') }}),
articles as (select * from {{ ref('stg_zammad__articles') }}),
tickets as (select ticket_id, customer_id from {{ ref('stg_zammad__tickets') }}),
known_users as (select * from {{ ref('stg_zammad__known_users') }}),
priority_map as (select * from {{ source('config', 'priority_map') }} where source = 'zammad_priority'),
category_map as (select * from {{ source('config', 'category_map') }}),

history_events as (
    select
        'histories:' || h.history_id           as source_id,
        h.ticket_id,
        case
            when h.history_type = 'created'                         then 'created'
            when h.attribute = 'group'                              then 'queue_change'
            when h.attribute = 'priority'                           then 'priority_change'
            when h.attribute in ('fm_category', 'fm_building', 'fm_unit',
                                 'fm_sla_due', 'fm_agent_status')   then 'field_change'
            when h.attribute = 'tag' and h.history_type in ('added', 'removed') then 'field_change'
        end                                    as event_type,
        case when h.attribute in ('fm_category', 'fm_building', 'fm_unit',
                                  'fm_sla_due', 'fm_agent_status', 'tag')
             then h.attribute end              as field_name,
        case when h.attribute = 'priority'    then pf.priority
             when h.attribute = 'fm_category' then cf.category
             when h.attribute = 'tag'         then case when h.history_type = 'removed' then h.value_to end
             else h.value_from end             as from_value,
        case when h.attribute = 'priority'    then pt.priority
             when h.attribute = 'fm_category' then ct.category
             when h.attribute = 'tag'         then case when h.history_type = 'added' then h.value_to end
             else h.value_to end               as to_value,
        h.value_from                           as source_from_value,
        h.value_to                             as source_to_value,
        h.created_by_id,
        false                                  as is_customer_article,
        h.created_at                           as occurred_at
    from histories h
    left join priority_map pf on pf.source_value = h.value_from
    left join priority_map pt on pt.source_value = h.value_to
    left join category_map cf on cf.source_value = h.value_from
    left join category_map ct on ct.source_value = h.value_to
    where h.history_type = 'created'
       or h.attribute in ('group', 'priority', 'fm_category', 'fm_building', 'fm_unit',
                          'fm_sla_due', 'fm_agent_status')
       or (h.attribute = 'tag' and h.history_type in ('added', 'removed'))
),
status_events as (
    select
        'histories:' || c.history_id           as source_id,
        c.ticket_id,
        'status_change'                        as event_type,
        null::text                             as field_name,
        c.from_status                          as from_value,
        c.to_status                            as to_value,
        c.source_from_status                   as source_from_value,
        c.source_to_status                     as source_to_value,
        c.created_by_id,
        false                                  as is_customer_article,
        c.occurred_at
    from changes c
),
article_events as (
    select
        'ticket_articles:' || a.article_id     as source_id,
        a.ticket_id,
        case when a.sender_name = 'Customer'           then 'customer_message'
             when a.sender_name = 'Agent' and a.internal then 'internal_note'
             when a.sender_name = 'Agent'               then 'agent_message'
             when a.sender_name = 'System'              then 'system_message'
        end                                    as event_type,
        null::text, null::text, null::text, null::text, null::text,
        a.created_by_id,
        a.sender_name = 'Customer'             as is_customer_article,
        a.created_at
    from articles a
),
all_events as (
    select * from history_events
    union all select * from status_events
    union all select * from article_events
)
select
    {{ canonical_key("'zammad'", "e.source_id") }}                       as event_id,
    {{ canonical_key("'zammad'", "'tickets:' || e.ticket_id") }}         as work_order_id,
    e.event_type,
    e.field_name,
    e.from_value,
    e.to_value,
    e.source_from_value,
    e.source_to_value,
    -- Actor (SPEC 7.3, M2 decision): known users by config, the ticket's own
    -- customer_id as customer, everyone else human.
    case when e.created_by_id = sys.user_id                              then 'system'
         when e.created_by_id = agent.user_id                            then 'automation'
         when e.is_customer_article or e.created_by_id = t.customer_id   then 'customer'
         else 'human' end                      as actor_type,
    e.created_by_id::text                      as actor_id,
    e.occurred_at,
    'zammad'                                   as source_system,
    e.source_id
from all_events e
join tickets t on t.ticket_id = e.ticket_id
left join known_users sys on sys.role = 'system'
left join known_users agent on agent.role = 'service_agent'
