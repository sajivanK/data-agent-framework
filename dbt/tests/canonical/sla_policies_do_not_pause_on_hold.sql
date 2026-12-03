-- The SLA engine does not implement pausing the clock while on hold (clause 5.0 has
-- no such pause). If a contract ever needs it, this fails instead of the engine
-- silently counting on-hold time.
select sla_policy_id, name
from {{ ref('sla_policies') }}
where pause_on_hold
