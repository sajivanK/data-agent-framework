-- contracts: one row per service contract (SPEC 5.7).
-- status keeps the help desk value; a test checks it is a canonical contract status.
with contracts as (
    select * from {{ source('helpdesk', 'contracts') }}
),
documents as (
    select * from {{ source('helpdesk', 'documents') }}
)
select
    {{ canonical_key("'helpdesk'", "'contracts:' || c.id") }}               as contract_id,
    {{ canonical_key("'helpdesk'", "'client_orgs:' || c.client_org_id") }}  as client_id,
    c.contract_number,
    c.tier,
    c.status,
    c.status                                   as source_status,
    c.valid_from,
    c.valid_to,
    {{ setting('currency') }}                  as currency,
    (c.cost_limit_rappen / 100.0)::numeric(12, 2)                            as job_cost_limit,
    c.after_hours_service,
    (select d.source_path from documents d
      where d.contract_id = c.id and d.doc_type = 'contract'
      order by d.valid_from desc nulls last, d.created_at desc
      limit 1)                                 as document_uri,
    'helpdesk'                                 as source_system,
    'contracts:' || c.id                       as source_id
from contracts c
