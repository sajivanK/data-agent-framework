-- locations: one row per physical place (SPEC 5.3).
-- Buildings become 'building' rows, units become 'space' rows under their building.
-- Region, country and calendar are copied down to spaces, so a work order at a
-- unit never has to walk up the tree to find its calendar.
with buildings as (
    select * from {{ source('helpdesk', 'buildings') }}
),
units as (
    select * from {{ source('helpdesk', 'units') }}
),
calendars as (
    select * from {{ source('config', 'calendars') }}
),
building_rows as (
    select
        {{ canonical_key("'helpdesk'", "'buildings:' || b.id") }}           as location_id,
        {{ canonical_key("'helpdesk'", "'client_orgs:' || b.client_org_id") }} as client_id,
        null::text                                 as parent_location_id,
        'building'                                 as location_type,
        null::text                                 as source_location_type,
        b.code,
        b.name,
        null::integer                              as floor,
        concat_ws(', ', b.street, concat_ws(' ', b.postal_code, b.city)) as address,
        b.canton                                   as region,
        cal.country,
        cal.calendar_id,
        null::numeric                              as floor_area_m2,
        'helpdesk'                                 as source_system,
        'buildings:' || b.id                       as source_id
    from buildings b
    left join calendars cal on cal.subdivision = b.canton
),
unit_rows as (
    select
        {{ canonical_key("'helpdesk'", "'units:' || u.id") }}               as location_id,
        p.client_id,
        p.location_id                              as parent_location_id,
        'space'                                    as location_type,
        u.type                                     as source_location_type,
        u.unit_number                              as code,
        p.code || ' ' || u.unit_number             as name,
        u.floor,
        null::text                                 as address,
        p.region,
        p.country,
        p.calendar_id,
        null::numeric                              as floor_area_m2,
        'helpdesk'                                 as source_system,
        'units:' || u.id                           as source_id
    from units u
    join building_rows p on p.source_id = 'buildings:' || u.building_id
)
select * from building_rows
union all
select * from unit_rows
