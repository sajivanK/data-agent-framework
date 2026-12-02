-- One row per ticket history entry, with type and attribute names. The connector
-- already keeps Ticket history only and blanks values outside its allowlist.
with histories as (select * from {{ source('zammad', 'histories') }}),
types as (select * from {{ source('zammad', 'history_types') }}),
attributes as (select * from {{ source('zammad', 'history_attributes') }})
select
    h.id                                       as history_id,
    h.o_id                                     as ticket_id,
    ty.name                                    as history_type,
    a.name                                     as attribute,
    h.value_from,
    h.value_to,
    h.id_from,
    h.id_to,
    h.created_by_id,
    {{ utc('h.created_at') }}                  as created_at
from histories h
left join types ty on ty.id = h.history_type_id
left join attributes a on a.id = h.history_attribute_id
