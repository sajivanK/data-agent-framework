-- assets: one row per maintainable asset (SPEC 5.4).
-- Location: the unit if the asset belongs to one, else the building.
with assets as (
    select * from {{ source('helpdesk', 'assets') }}
),
buildings as (
    select * from {{ source('helpdesk', 'buildings') }}
),
category_map as (
    select * from {{ source('config', 'category_map') }}
)
select
    {{ canonical_key("'helpdesk'", "'assets:' || a.id") }}                  as asset_id,
    {{ canonical_key("'helpdesk'", "'client_orgs:' || b.client_org_id") }}  as client_id,
    case when a.unit_id is not null
         then {{ canonical_key("'helpdesk'", "'units:' || a.unit_id") }}
         else {{ canonical_key("'helpdesk'", "'buildings:' || a.building_id") }}
    end                                        as location_id,
    null::text                                 as asset_tag,
    a.asset_type                               as name,
    m.category,                                -- NULL if unmapped: the not_null test fails loudly
    a.category                                 as source_category,
    a.asset_type,
    a.manufacturer,
    a.model,
    a.installed_on                             as install_date,
    a.last_service_on                          as last_service_date,
    null::text                                 as status,   -- not in the source
    'helpdesk'                                 as source_system,
    'assets:' || a.id                          as source_id
from assets a
join buildings b on b.id = a.building_id
left join category_map m on m.source_value = a.category
