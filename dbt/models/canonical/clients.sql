-- clients: one row per customer of the FM company (SPEC 5.1).
-- A client is a help desk client_org; its name and active flag live in Zammad.
with client_orgs as (
    select * from {{ source('helpdesk', 'client_orgs') }}
),
organizations as (
    select * from {{ source('zammad', 'organizations') }}
)
select
    {{ canonical_key("'helpdesk'", "'client_orgs:' || c.id") }} as client_id,
    c.code,
    o.name,
    o.active                                   as is_active,
    'helpdesk'                                 as source_system,
    'client_orgs:' || c.id                     as source_id
from client_orgs c
join organizations o on o.id = c.zammad_org_id
