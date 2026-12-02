-- SPEC 8, cross-source: the client of the ticket's Zammad organization is the client
-- that owns the building. A mismatch means a ticket was filed under the wrong client.
select w.number, w.client_id as ticket_client, l.client_id as building_client
from {{ ref('work_orders') }} w
join {{ ref('locations') }} l on l.location_id = w.location_id
where w.client_id <> l.client_id
