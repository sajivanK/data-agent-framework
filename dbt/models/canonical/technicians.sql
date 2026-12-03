-- technicians: one row per person who performs work (SPEC 5.6). No contact details.
-- trades: the canonical categories of the person's skills (heating and ventilation
-- both become hvac, so trades can be shorter than skills).
with technicians as (
    select * from {{ source('helpdesk', 'technicians') }}
),
category_map as (
    select * from {{ source('config', 'category_map') }}
)
select
    {{ canonical_key("'helpdesk'", "'technicians:' || t.id") }}             as technician_id,
    t.name,
    null::text                                 as team_id,
    {{ setting('technicians_internal_by_default') }}::boolean                as is_internal,
    array(
        select distinct m.category
        from unnest(t.skills) as s(skill)
        join category_map m on m.source_value = s.skill
        order by 1
    )                                          as trades,
    t.skills                                   as source_trades,
    t.region                                   as home_region,
    t.home_canton                              as home_subdivision,  -- holidays the person keeps
    t.active                                   as is_active,
    'helpdesk'                                 as source_system,
    'technicians:' || t.id                     as source_id
from technicians t
