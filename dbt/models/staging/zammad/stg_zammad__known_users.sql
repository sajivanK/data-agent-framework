-- The Zammad users the deployment names (system user, service agent), with their
-- ids in THIS Zammad instance. Everyone else is typed by rule (see work_order_events).
select z.role, u.id as user_id
from {{ source('config', 'zammad_users') }} z
join {{ source('zammad', 'users') }} u on u.login = z.login
