-- One row per ticket article (message). Bodies are never exported, only the facts.
with articles as (select * from {{ source('zammad', 'ticket_articles') }}),
senders as (select * from {{ source('zammad', 'ticket_article_senders') }}),
types as (select * from {{ source('zammad', 'ticket_article_types') }})
select
    a.id                                       as article_id,
    a.ticket_id,
    s.name                                     as sender_name,
    ty.name                                    as type_name,
    a.internal,
    a.created_by_id,
    {{ utc('a.created_at') }}                  as created_at
from articles a
left join senders s on s.id = a.sender_id
left join types ty on ty.id = a.type_id
