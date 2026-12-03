-- One source of truth for a contract's canton. deployment.yaml contract_calendars says
-- which canton's holidays a contract uses (clause 1.2); since dispatch-workflow the help
-- desk stores the same fact in contracts.business_hours_canton and computes deadlines
-- with it. If the two disagree, our SLA engine and the agent judge by different calendars.
-- Fails on: a different canton, a contract the config misses, or a config entry for a
-- contract the source does not have.
with config as (select * from {{ source('config', 'contract_calendars') }}),
contracts as (select * from {{ source('helpdesk', 'contracts') }})
select coalesce(c.contract_number, k.contract_number) as contract_number,
       c.subdivision            as config_canton,
       k.business_hours_canton  as source_canton,
       case when c.contract_number is null then 'missing in deployment.yaml contract_calendars'
            when k.contract_number is null then 'contract not in the source'
            else 'canton differs' end as problem
from config c
full join contracts k on k.contract_number = c.contract_number
where c.contract_number is null
   or k.contract_number is null
   or k.business_hours_canton is distinct from c.subdivision
