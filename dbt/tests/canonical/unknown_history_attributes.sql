{{ config(severity = 'warn') }}
-- SPEC 8: history attributes outside the mapped and dropped lists are counted, so a
-- new Zammad field is noticed instead of silently ignored.
select attribute, history_type, count(*) as rows
from {{ ref('stg_zammad__histories') }}
where attribute is not null
  and attribute not in (
      -- mapped to events
      'state', 'group', 'priority', 'tag',
      'fm_category', 'fm_building', 'fm_unit', 'fm_sla_due', 'fm_agent_status',
      -- dropped on purpose: bookkeeping written alongside a real change
      'last_contact_at', 'last_contact_customer_at', 'last_contact_agent_at',
      'last_owner_update_at', 'pending_time', 'close_at', 'last_close_at',
      'first_response_at', 'owner')
group by 1, 2
