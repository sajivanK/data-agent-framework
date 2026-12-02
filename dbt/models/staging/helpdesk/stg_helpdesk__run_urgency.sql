-- The urgency the agent decided for each run: the urgency it passed to
-- compute_sla_deadline, or else (building not resolved, no SLA call) the priority
-- it passed to set_triage_fields. Safety rules can raise urgency after the model,
-- so the extraction output is NOT the final urgency (SPEC 7.4).
with calls as (select * from {{ source('helpdesk', 'tool_calls') }})
select
    run_id,
    coalesce(
        max(arguments ->> 'urgency') filter (where tool = 'compute_sla_deadline'),
        max(arguments ->> 'priority') filter (where tool = 'set_triage_fields')
    )                                          as urgency
from calls
where tool in ('compute_sla_deadline', 'set_triage_fields')
group by run_id
