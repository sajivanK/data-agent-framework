-- SPEC 8: an assigned work order has a technician or a team.
select number, status
from {{ ref('work_orders') }}
where status = 'assigned' and assigned_technician_id is null and assigned_team_id is null
