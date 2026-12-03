-- Every override row of the help desk shows up in the contract's calendar: a day with
-- is_holiday true is a day off, a day with false is not. Also fails for an override
-- of a contract that has no contract calendar (config missing), because it would be
-- silently ignored.
with overrides as (
    select c.contract_number, o.day, o.is_holiday, o.name
    from {{ source('helpdesk', 'contract_calendar_overrides') }} o
    join {{ source('helpdesk', 'contracts') }} c on c.id = o.contract_id
),
cals as (select * from {{ ref('calendars') }})
select o.contract_number, o.day, o.is_holiday, o.name,
       case when k.calendar_id is null then 'contract has no calendar'
            when o.is_holiday then 'day off missing from the calendar'
            else 'working day still listed as a day off' end as problem
from overrides o
left join cals k on k.calendar_id = 'contract:' || o.contract_number
where k.calendar_id is null
   or (k.holidays ? to_char(o.day, 'YYYY-MM-DD')) <> o.is_holiday
