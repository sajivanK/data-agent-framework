-- SPEC 8, reconciliation: ticket counts per Zammad state equal work order counts per
-- source status. Catches tickets lost or duplicated by a join.
with zammad as (
    select s.name as state, count(*) as tickets
    from {{ source('zammad', 'tickets') }} t
    join {{ source('zammad', 'ticket_states') }} s on s.id = t.state_id
    group by 1
),
canonical as (
    select source_status as state, count(*) as work_orders
    from {{ ref('work_orders') }} group by 1
)
select coalesce(z.state, c.state) as state, z.tickets, c.work_orders
from zammad z full join canonical c on c.state = z.state
where z.tickets is distinct from c.work_orders
