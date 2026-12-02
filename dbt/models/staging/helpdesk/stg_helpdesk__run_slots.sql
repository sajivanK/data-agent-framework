-- Technician slots linked to an agent run: held by the agent, or booked for it.
-- A run can have several (a second visit after a reopen).
select
    s.held_for_run_id                          as run_id,
    s.id                                       as slot_id,
    s.technician_id,
    s.starts_at,
    s.ends_at,
    s.status
from {{ source('helpdesk', 'technician_slots') }} s
where s.held_for_run_id is not null and s.status in ('held', 'booked')
