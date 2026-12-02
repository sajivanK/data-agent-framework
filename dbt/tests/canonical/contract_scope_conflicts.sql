{{ config(severity = 'warn') }}
-- WARNING, not an error: a contract both includes and excludes the same canonical
-- category, because two help desk categories map to it (doors_locks and structural
-- both become building_fabric). Answers about coverage must then use the source
-- category, never the canonical one alone. Lists each case so the agent knows.
select
    c.contract_number,
    t.category,
    string_agg(t.source_category || '=' || t.term_type, ', ' order by t.source_category) as terms
from {{ ref('contract_terms') }} t
join {{ ref('contracts') }} c on c.contract_id = t.contract_id
where t.term_type in ('scope_included', 'scope_excluded')
group by c.contract_number, t.category
having count(distinct t.term_type) > 1
