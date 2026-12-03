-- The calendar the agent used for each ticket's SLA deadline, as its compute_sla_deadline
-- result reports it (the latest call per ticket, if a ticket had several runs).
--
-- Since dispatch-workflow (2026-12-03) the result says which canton it used
-- (calendar_canton, normally the contract's business_hours_canton) and, since
-- calendar-and-slot-events, how many override days the contract has
-- (calendar_overrides). Calls made before carry neither: the agent then used the
-- building's canton and no overrides. Both columns are NULL for those calls.
with calls as (select * from {{ source('helpdesk', 'tool_calls') }}),
runs as (select * from {{ source('helpdesk', 'agent_runs') }}),
sla_calls as (
    select
        r.zammad_ticket_id,
        c.run_id,
        c.created_at,
        nullif(c.result ->> 'calendar_canton', '')              as calendar_canton,
        nullif(c.result ->> 'calendar_source', '')              as calendar_source,
        nullif(c.result ->> 'building_canton', '')              as building_canton,
        (c.result ->> 'calendar_overrides')::integer            as calendar_overrides,
        row_number() over (partition by r.zammad_ticket_id
                           order by c.created_at desc, c.id desc) as recency
    from calls c
    join runs r on r.id = c.run_id
    where c.tool = 'compute_sla_deadline'
      and (c.result ->> 'ok')::boolean is not false
)
select zammad_ticket_id, run_id, created_at, calendar_canton, calendar_source,
       building_canton, calendar_overrides
from sla_calls
where recency = 1
