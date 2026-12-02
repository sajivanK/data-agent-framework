-- Every skill of every technician maps to a canonical category. Otherwise the
-- skill would silently disappear from trades.
select t.id as technician_id, s.skill
from {{ source('helpdesk', 'technicians') }} t
cross join lateral unnest(t.skills) as s(skill)
where not exists (
    select 1 from {{ source('config', 'category_map') }} m where m.source_value = s.skill
)
