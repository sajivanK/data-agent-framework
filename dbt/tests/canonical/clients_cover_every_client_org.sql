-- Every help desk client has a canonical client. A client_org whose Zammad
-- organization is missing would silently drop out of the inner join in clients.sql.
select c.id as client_org_id, c.code
from {{ source('helpdesk', 'client_orgs') }} c
where not exists (
    select 1 from {{ ref('clients') }} k where k.source_id = 'client_orgs:' || c.id
)
