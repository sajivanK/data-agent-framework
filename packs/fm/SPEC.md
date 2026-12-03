# FM Canonical Data Model v0.3

Pack: `packs/fm`
Status: draft for review
First deployment: `local-alpstein` (Zammad 7.2.3 + Service Desk Agent database)
Designed to also accept: Maximo, Planon, ServiceNow FSM, Excel exports

Changes from v0.2 (based on contract AFS-2026-001 and the ticket #77 history export, 2026-12-01):
- Response is defined by the contract: first public agent article. Section 7.6 resolved.
- The business-hours calendar is defined by the contract (clause 1.2), so SLA policies carry a calendar again. The location calendar is only a fallback.
- SLA clocks do not pause in on-hold states unless the contract says so (`pause_on_hold`). Zammad's own `ignore_escalation` is not used.
- Reopens are detected and counted (`reopen_count`). `completed_at` is the final completion after the last reopen.
- `close_at` in Zammad means first close, not "is closed". `closed_at` comes from `last_close_at` and the current state.
- Event mapping drops `notification` rows and timestamp bookkeeping attributes; actor type is derived from the user.
- Generator rules now copy the exact Zammad behaviour seen in ticket #77 (section 12).

Changes from v0.1 (based on the 2026-11-29 context report):
- SLA policies come from the help desk (`sla_rules`), not Zammad (`slas` is empty).
- Calendars belong to locations (holidays differ per canton), SLA policies only say which clock to use.
- Priority comes from the agent's urgency (4 levels), not Zammad priority (3 levels).
- Zammad groups are triage queues, not technician teams. New `queue` column and `queue_change` event.
- Technician assignment comes from held technician slots, not Zammad owner.
- Contracts and structured contract terms are mapped in phase 1, because they already exist.
- New optional table `automation_runs` for the AI dispatch agent.
- Full Zammad and help desk mapping in section 7.

---

## 1. Purpose

This model is the contract between messy source systems and everything above them (metrics, ontology, agent, dashboards). Every FM source is mapped into these tables. Nothing above this layer reads source tables directly.

If a second client arrives on Maximo, only the mapping changes. Metrics, golden questions, ontology and dashboards stay the same.

## 2. Terminology

| Term | Meaning |
|---|---|
| Deployment | One installation of the framework for one FM company (the tenant). Demo: Alpstein Facility Services AG (fictional). |
| Client | A customer of that FM company (a property owner whose buildings they maintain). |
| Occupant | A person living or working in a unit who reports problems. Not a client. |
| Source system | Where data comes from: `zammad`, `helpdesk`, `maximo`, `planon`, `servicenow`, `excel`, `synthetic`. |

Tenant isolation happens per deployment. Client is a dimension inside one deployment. In the help desk code, "tenants" means occupants; in this framework the word tenant is reserved for the deployment.

## 3. Design rules

1. **Source-agnostic.** No column exists because one source has it. Every column must make sense for Zammad and at least one CAFM system.
2. **Explicit grain.** Every table states what one row is.
3. **Lineage on every row.** `source_system` and `source_id` on every table. Canonical keys are surrogates: `md5(source_system || ':' || source_id)`.
4. **Canonical values plus source values.** Enums are normalized and the original value is kept (`source_status`, `source_priority`). Mappings are deployment config, not code.
5. **Map by name, never by id.** Lookup ids (state ids, history attribute ids) differ between instances. Mappings join on names.
6. **Nullable by capability.** If a source cannot provide something, the column is null and a capability flag says so. Metrics that need it return "not available", never a guess.
7. **UTC timestamps.** All canonical timestamps are `timestamptz` in UTC. Zammad stores `timestamp without time zone` in UTC, so mappings apply `AT TIME ZONE 'UTC'`.
8. **Money has a currency.** Amounts are `numeric(12,2)` with an ISO 4217 `currency` column. Rappen are converted to francs in the mapping.
9. **No free-text PII in phase 1.** Ticket bodies and occupant contact details are not copied into the canonical layer. The agent answers from structured data and contract clauses only.
10. **Read-only.** The framework never writes to source systems. Actions (phase 3) go through the help desk's MCP tools with human approval.

## 4. Entity overview

```mermaid
erDiagram
  CLIENTS ||--o{ CONTRACTS : has
  CONTRACTS ||--o{ CONTRACT_TERMS : contains
  CONTRACTS ||--o{ SLA_POLICIES : defines
  CLIENTS ||--o{ LOCATIONS : owns
  LOCATIONS ||--o{ LOCATIONS : parent_of
  LOCATIONS }o--|| CALENDARS : uses
  LOCATIONS ||--o{ ASSETS : contains
  WORK_ORDERS }o--|| CLIENTS : for
  WORK_ORDERS }o--o| LOCATIONS : at
  WORK_ORDERS }o--o| ASSETS : on
  WORK_ORDERS }o--o| SLA_POLICIES : governed_by
  WORK_ORDERS }o--o| TECHNICIANS : assigned_to
  WORK_ORDERS ||--o{ WORK_ORDER_EVENTS : has
  WORK_ORDERS ||--o{ AUTOMATION_RUNS : processed_by
  WORK_ORDERS ||--o{ TIME_ENTRIES : has
  WORK_ORDERS ||--o{ COSTS : has
```

Phase 1 builds: `clients`, `calendars`, `locations`, `assets`, `technicians`, `contracts`, `contract_terms`, `sla_policies`, `work_orders`, `work_order_events`, `automation_runs`.
Defined, empty for this deployment: `teams`, `time_entries`, `ppm_schedules`, `costs`.

## 5. Tables

Notation: `PK` primary key, `FK` foreign key, `req` required, `cap` capability-dependent (may be null).
Every table also has `source_system text req` and `source_id text req`, not repeated below.

### 5.1 clients

Grain: one row per customer of the FM company.

| Column | Type | Notes |
|---|---|---|
| client_id | text PK req | |
| code | text cap | short code used by the FM company |
| name | text req | |
| is_active | boolean req | |

### 5.2 calendars

Grain: one row per business-hours calendar.

| Column | Type | Notes |
|---|---|---|
| calendar_id | text PK req | e.g. `ch-zh`, `24x7`, `contract:AFS-2026-002` |
| name | text req | |
| timezone | text req | IANA, e.g. `Europe/Zurich` |
| business_hours | jsonb req | `{"mon":[["08:00","17:00"]], ...}`; `24x7` has every day `[["00:00","24:00"]]` |
| holidays | jsonb req | list of ISO dates, may be empty |
| base_calendar_id | text req | the canton calendar a contract calendar starts from; itself otherwise |
| subdivision | text opt | canton |
| contract_number | text opt | set for contract calendars |
| override_days | integer req | override rows of the contract (0 for canton calendars) |

Two kinds (M4): **canton calendars** generated from config and the `holidays` package (names in `calendars.language`), and one **contract calendar** per contract: the canton's legal holidays plus the help desk's `contract_calendar_overrides` (true adds a day off, false removes one). That is what Annex B of contract v1.4 lists and what `sla.py` uses since 2026-12-03.

### 5.3 locations

Grain: one row per physical place at any level.

| Column | Type | Notes |
|---|---|---|
| location_id | text PK req | |
| client_id | text FK req | |
| parent_location_id | text FK cap | |
| location_type | text req | `site` \| `building` \| `floor` \| `space` \| `other` |
| source_location_type | text cap | e.g. help desk `unit_type` |
| code | text cap | |
| name | text req | |
| floor | integer cap | for spaces, when the source has a floor number instead of floor rows |
| address | text cap | |
| region | text cap | e.g. canton |
| country | text cap | ISO 3166 alpha-2 |
| calendar_id | text FK cap | business-hours calendar for work at this location; inherited from parent if null |
| floor_area_m2 | numeric cap | |

Calendars sit on locations because public holidays depend on where the work happens (Swiss cantons, US states, UK nations). Maximo and Planon also attach calendars to sites.

### 5.4 assets

Grain: one row per maintainable asset.

| Column | Type | Notes |
|---|---|---|
| asset_id | text PK req | |
| client_id | text FK req | |
| location_id | text FK cap | most specific known location |
| asset_tag | text cap | |
| name | text req | |
| category | text req | canonical category (section 6) |
| source_category | text cap | |
| asset_type | text cap | e.g. "heat pump" |
| manufacturer, model | text cap | |
| install_date | date cap | |
| last_service_date | date cap | |
| status | text cap | `active` \| `inactive` \| `disposed` |

### 5.5 teams

Grain: one row per crew or subcontractor company. Columns: `team_id` PK, `name`, `is_internal` boolean. Empty for `local-alpstein`.

### 5.6 technicians

Grain: one row per person who performs work.

| Column | Type | Notes |
|---|---|---|
| technician_id | text PK req | |
| name | text req | |
| team_id | text FK cap | |
| is_internal | boolean req | |
| trades | text[] req | canonical categories the person is qualified for |
| home_subdivision | text opt | canton whose public holidays the person keeps (M4) |
| source_trades | text[] cap | the source's skills, kept because several map to one canonical category (M2) |
| home_region | text cap | |
| is_active | boolean req | |

No email, phone or address.

### 5.7 contracts

Grain: one row per service contract between the FM company and a client.

| Column | Type | Notes |
|---|---|---|
| contract_id | text PK req | |
| client_id | text FK req | |
| contract_number | text req | |
| tier | text cap | |
| status | text req | `draft` \| `active` \| `suspended` \| `expired` \| `terminated` (`suspended` added in M2) |
| source_status | text cap | |
| valid_from | date req | |
| valid_to | date cap | null means open-ended |
| currency | text req | |
| job_cost_limit | numeric(12,2) cap | spend above this needs client approval |
| after_hours_service | boolean cap | |
| document_uri | text cap | |

### 5.8 contract_terms

Grain: one row per machine-readable term of a contract.

| Column | Notes |
|---|---|
| term_id, contract_id | |
| term_type | `sla_target` \| `scope_included` \| `scope_excluded` \| `cost_limit` \| `penalty` \| `other` |
| category | canonical category, for scope terms |
| source_category | the source category, for scope terms. Needed because several source categories can map to one canonical category, and a contract can include one and exclude another (M2, see 11) |
| source_priority | the source urgency, for SLA terms |
| priority | canonical priority, for SLA terms |
| metric | e.g. `response_hours`, `resolution_hours` |
| threshold_value, unit | |
| penalty_pct, penalty_cap_pct | for penalty terms |
| clause_ref | e.g. `4.2` |
| source_quote | exact clause text, when extracted from a document |
| origin | `structured_source` (seeded in a database) \| `extracted` (read from a document by a model) |
| extraction_confidence | null for `structured_source` |
| verified_by, verified_at | extracted terms are never used in money answers until verified |

### 5.9 sla_policies

Grain: one row per set of SLA targets that applies to some work orders.

| Column | Type | Notes |
|---|---|---|
| sla_policy_id | text PK req | |
| contract_id | text FK cap | |
| name | text req | |
| priority | text cap | canonical priority this policy targets |
| clock | text req | `business_hours` \| `24x7` |
| calendar_id | text FK cap | business-hours calendar named by the contract |
| calendar_clause_ref | text cap | clause defining business hours, e.g. `1.2` |
| pause_on_hold | boolean req | whether the clock stops while the work order is `on_hold` |
| response_target_min | integer cap | |
| update_target_min | integer cap | |
| resolution_target_min | integer cap | |
| response_definition | text cap | contract wording of what counts as response |
| resolution_definition | text cap | contract wording of what counts as resolution |
| clause_ref | text cap | |

Effective calendar for a work order:
1. `clock = '24x7'`: calendar `24x7`.
2. `clock = 'business_hours'` and the policy has a `calendar_id`: that calendar. The contract decides, because it is what the client signed.
3. Otherwise the calendar of the work order's location, inherited upwards.

The definitions are stored so that trust receipts can show the user exactly what was measured ("response = first message to the client confirming the request, clause 5.0").

### 5.10 work_orders (core table)

Grain: one row per work order (reactive request, planned job, inspection).

| Column | Type | Notes |
|---|---|---|
| work_order_id | text PK req | |
| number | text req | |
| title | text req | derived, never free text: canonical category and location, e.g. `plumbing at SEE12 4B` (M2 decision, rule 9) |
| client_id | text FK req | |
| contract_id | text FK cap | contract valid at `created_at` |
| location_id | text FK cap | most specific known location |
| asset_id | text FK cap | |
| work_type | text req | `reactive` \| `planned` \| `inspection` \| `project` \| `other` |
| category | text cap | canonical category |
| source_category | text cap | |
| priority | text req | canonical `p1`..`p5` |
| priority_source | text req | where priority came from: `source_field` \| `automation` \| `source_priority` |
| source_priority | text req | |
| status | text req | `new` \| `assigned` \| `in_progress` \| `on_hold` \| `completed` \| `closed` \| `cancelled` |
| source_status | text req | |
| queue | text cap | triage queue or dispatch group, e.g. `Inbox`, `Dispatch`, `Needs Review` |
| assigned_team_id | text FK cap | |
| assigned_technician_id | text FK cap | |
| sla_policy_id | text FK cap | |
| ppm_schedule_id | text FK cap | |
| parent_work_order_id | text FK cap | |
| created_at | timestamptz req | |
| first_response_at | timestamptz cap | per the response definition of the SLA policy |
| scheduled_start_at | timestamptz cap | planned visit |
| started_at | timestamptz cap | work began |
| completed_at | timestamptz cap | final completion: first entry into `completed` or `closed` after the last reopen |
| closed_at | timestamptz cap | latest close; null unless status is `closed` |
| cancelled_at | timestamptz cap | |
| reopen_count | integer req | number of transitions from `completed` or `closed` back to an active status |
| updated_at | timestamptz req | |

No `description` column in phase 1 (rule 9).

### 5.11 work_order_events

Grain: one row per change to a work order or per message.

| Column | Type | Notes |
|---|---|---|
| event_id | text PK req | |
| work_order_id | text FK req | |
| event_type | text req | `created` \| `status_change` \| `queue_change` \| `priority_change` \| `assignment_change` \| `field_change` \| `customer_message` \| `agent_message` \| `internal_note` \| `system_message` |
| field_name | text cap | for `field_change`, e.g. `fm_category` |
| from_value, to_value | text cap | canonical where mappable |
| source_from_value, source_to_value | text cap | |
| actor_type | text cap | `human` \| `automation` \| `customer` \| `system` |
| actor_id | text cap | |
| occurred_at | timestamptz req | |

### 5.12 automation_runs (optional)

Grain: one row per run of an automation (AI agent, rule engine) on a work order.

| Column | Type | Notes |
|---|---|---|
| run_id | text PK req | |
| work_order_id | text FK req | |
| automation_name | text req | e.g. `dispatch_agent` |
| automation_version | text cap | role card version |
| status | text req | |
| decision | text cap | e.g. `routine`, `escalated` |
| reasons | text[] cap | |
| model_calls | integer cap | |
| tool_calls | integer cap | |
| models_used | text[] cap | |
| cost | numeric(12,6) cap | |
| cost_currency | text cap | |
| needed_human | boolean cap | |
| human_decision | text cap | approval outcome |
| human_decided_at | timestamptz cap | |
| human_decided_by_id | text cap | the deciding user, same id space as `work_order_events.actor_id` (M4) |
| started_at | timestamptz req | |
| finished_at | timestamptz cap | |

Many FM companies won't have this table. Those that do get questions like "what share of requests did the agent dispatch without a human, and what did it cost?"

### 5.13 Defined, empty for this deployment

`time_entries` (Zammad time accounting is unused), `ppm_schedules`, `costs`. Definitions unchanged from v0.1.

## 6. Canonical categories and priorities

Categories: `hvac`, `electrical`, `plumbing`, `fire_safety`, `lifts`, `building_fabric`, `security`, `cleaning`, `grounds`, `pest_control`, `it`, `other` (`pest_control` added in v0.3, seen on ticket #77). The help desk's 11 `fm_category` values are mapped one by one in deployment config. An unmapped value is a warning on raw data and becomes a hard failure in the canonical model (M2). The lists live in `packs/fm/pack.yaml`.

Priorities: `p1` emergency, `p2` high, `p3` normal, `p4` low, `p5` planned / no target.

## 7. Mapping for `local-alpstein` (Zammad + help desk)

### 7.1 Sources and access

| Source | Database | Reach from analytics stack | Raw schema in analytics DB |
|---|---|---|---|
| `zammad` | `zammad_production` on `zammad-zammad-postgresql-1` | Docker network `zammad_default` (port not published) | `raw_zammad` |
| `helpdesk` | `servicedesk` on `servicedesk-db` | `host.docker.internal:5433` | `raw_helpdesk` |

Both get a read-only login role `analytics_reader` with `SELECT` on the needed tables. Extraction copies tables into the raw schemas (incremental on `updated_at` where it exists, full copy for small lookup tables). Postgres cannot join across databases, and copying keeps the sources untouched.

### 7.2 Join keys between the two databases

| From | To |
|---|---|
| `helpdesk.client_orgs.zammad_org_id` | `zammad.organizations.id` |
| `zammad.tickets.fm_building` (text) | `helpdesk.buildings.code` |
| `zammad.tickets.fm_unit` (text) | `helpdesk.units.unit_number` within that building |
| `helpdesk.agent_runs.zammad_ticket_id` | `zammad.tickets.id` |
| `helpdesk.agent_runs.zammad_article_id` | `zammad.ticket_articles.id` |

### 7.3 Table by table

**clients**: `client_orgs` joined to Zammad `organizations` (name, active). `source_system = 'helpdesk'`, `code = client_orgs.code`. Zammad organizations without a `client_orgs` row are excluded and reported by a test.

**calendars**: generated, not read. The help desk computes business hours in code (`sla.py`: Mon to Fri 08:00 to 17:00 Europe/Zurich, cantonal holidays via the `holidays` package), and each contract names its canton in clause 1.2 (AFS-2026-001: Lucerne, AFS-2026-002: Zug, AFS-2026-003: Basel-Stadt). A script generates one calendar per canton named by a contract or used by a building (`ch-<canton>`) for the previous, current and next year with the same `holidays` version as the help desk, plus `24x7`. It is loaded into `raw_config.calendars`. A verification test checks it against `sla.py` (section 8). Zammad's own calendar (America/Los_Angeles, 09:00 to 17:00) is ignored.

**locations**: `buildings` become `building` rows (address from street, postal code, city; `region = canton`; `country = 'CH'`; `calendar_id = 'ch-' || lower(canton)`). `units` become `space` rows with `parent_location_id` = building, `floor` from units, `source_location_type` = `unit_type`, `name` = building code and unit number.

**assets**: `assets`. `location_id` = unit if `unit_id` is set, else building. `client_id` through the building. `name = asset_type`. `last_service_date = last_service_on`. `status` null (not in source).

**technicians**: `technicians`. `trades` = `skills` mapped to canonical categories, `home_region = region`, `is_internal = true` (deployment config), `is_active = active`.

**contracts**: `contracts`. `currency = 'CHF'`, `job_cost_limit = cost_limit_rappen / 100.0`, `contract_number`, `tier`, `status`, `valid_from`, `valid_to`, `after_hours_service`. `document_uri` from `documents` where `doc_type` is the contract type.

**contract_terms**: `origin = 'structured_source'`.
- `sla_rules`: two rows per rule, `metric = 'response_hours'` and `'resolution_hours'`, `priority` from `urgency`, `clause_ref`.
- `contract_coverage`: one row per category, `term_type = scope_included` or `scope_excluded` from `covered`, `clause_ref`, notes kept.
- `contracts.cost_limit_rappen`: one `cost_limit` row.

**sla_policies**: one row per `sla_rules` row. `sla_policy_id` from `contract_id || ':' || urgency`. `response_target_min = response_hours * 60`, `resolution_target_min = resolution_hours * 60`, `clock = business_hours` if `business_hours_only` else `24x7`. `calendar_id` and `calendar_clause_ref` from deployment config (contract number to canton, read from each contract's clause 1.2). `pause_on_hold = false`: clause 5.0 pauses the clock only outside business hours. `response_definition` and `resolution_definition` from clause 5.0.

Note: Zammad marks `pending reminder` and `pending close` with `ignore_escalation = true`, so Zammad's own SLA module would pause there. The contract does not, and the contract wins.

**work_orders**: from Zammad `tickets`.

| Canonical | Rule |
|---|---|
| number | `tickets.number` |
| title | derived from category and location. `tickets.title` is not exported (M2 decision) |
| client_id | `organization_id` through `client_orgs.zammad_org_id` |
| location_id | unit matched by `fm_building` + `fm_unit`; else building matched by `fm_building`; else null and counted by a test |
| contract_id | contract of the client with `valid_from <= created day` and (`valid_to` null or `valid_to >= created day`), the day in Swiss time. `valid_to` is the last day of the contract, so it is inclusive (changed in M2 from `>`) |
| asset_id | null (tickets have no asset link yet) |
| work_type | `reactive` for all Zammad tickets |
| category / source_category | `fm_category` mapped / raw |
| priority, priority_source | 1) `fm_urgency` custom field if present, `source_field`; 2) urgency the agent used for the SLA calculation in this ticket's run, `automation`; 3) Zammad priority map, `source_priority` |
| source_priority | priority name, e.g. `3 high` |
| status | from state type name (table below) |
| queue | `groups.name` |
| assigned_technician_id | technician of the latest slot held or booked for this ticket's agent run (a reopen can add a second visit) |
| sla_policy_id | `contract_id` + canonical priority |
| created_at | `created_at AT TIME ZONE 'UTC'` |
| first_response_at | earliest `ticket_articles.created_at` with sender `Agent` and `internal = false`, any article type (section 7.6). Zammad's own `first_response_at` is not used: it ignores public notes |
| scheduled_start_at | `starts_at` of the first slot held or booked for the run |
| completed_at | first status event into canonical `completed` or `closed` after the last reopen; null if the current status is active |
| closed_at | `last_close_at` if the current status is `closed`, else null. `close_at` is the first close only and is never cleared, so it is not used |
| cancelled_at | time of the merge event |
| reopen_count | number of status events from `completed` or `closed` to `new`, `in_progress` or `on_hold` |
| updated_at | `updated_at AT TIME ZONE 'UTC'` |

Worked example, ticket #77: created 2026-11-24 03:55:14, first response 2026-12-01 15:26:21 (public note, article 155), closed 15:31:56, reopened 15:36:15, pending close 15:37:42, auto-closed 15:44:45. Result: `completed_at` 15:37:42, `closed_at` 15:44:45, `reopen_count` 1.

Status mapping by state type name:

| Zammad state (type) | Canonical | Note |
|---|---|---|
| new (new) | `new`, or `assigned` if a technician slot is held | |
| open (open) | `in_progress` | |
| pending reminder (pending reminder) | `on_hold` | |
| pending close (pending action) | `completed` | work done, waiting for the auto-close window |
| closed (closed) | `closed` | |
| merged (merged) | `cancelled` | duplicate |

**work_order_events**: Zammad `histories` joined to `history_objects` (`name = 'Ticket'`), `history_types` and `history_attributes`, all by name, `o_id` = ticket id.

| History | Canonical event |
|---|---|
| type `created` | `created` |
| attribute `state` | `status_change` (values mapped through the status table) |
| attribute `group` | `queue_change` |
| attribute `priority` | `priority_change` |
| attributes `fm_category`, `fm_building`, `fm_unit`, `fm_sla_due`, `fm_agent_status` | `field_change` with `field_name` |
| types `added` / `removed`, attribute `tag` | `field_change`, `field_name = 'tag'`, value in `to_value` (added) or `from_value` (removed) |
| type `merged_into` | `status_change` to `cancelled` |
| type `notification` | dropped (delivery records, not ticket changes) |
| attributes `last_contact_at`, `last_contact_customer_at`, `last_owner_update_at`, `pending_time`, `close_at`, `last_close_at` | dropped (bookkeeping written alongside the real change) |
| anything else | dropped and counted by a test, so new attributes are noticed |

Status events read `value_from` / `value_to` (state names), never `id_from` / `id_to`. Reopen is not a separate Zammad event; it is a status change away from `closed` or `pending close` to an active state.

Plus one event per `ticket_articles` row: sender Customer gives `customer_message`, sender Agent with `internal = true` gives `internal_note`, sender Agent public gives `agent_message`, sender System gives `system_message`.

Actor type, from the Zammad user who wrote the history row or article (logins in deployment config):

| User | actor_type |
|---|---|
| system user `-` (id 1) | `system` (scheduler, e.g. auto-close) |
| service agent login | `automation` |
| article sender `Customer`, or the ticket's own `customer_id` | `customer` |
| any other user | `human` |

Decided in M2: the ticket's `customer_id` identifies the customer, so Zammad users and roles are not exported. Edge case: a customer acting on someone else's ticket would be typed `human`; this does not happen in this setup.

**automation_runs**: `agent_runs` with aggregates from `extractions` (models, model calls, `cost_microusd / 1e6` in USD), `tool_calls` (count) and `approvals` (needed human, status, decided at). `automation_name = 'dispatch_agent'`, `automation_version = role_card_version`.

**time_entries**: `ticket_time_accountings` (0 rows today). Capability false.

### 7.4 Source quirks to handle

- Zammad SLA columns (`*_escalation_at`, `close_in_min`) are empty because Zammad SLAs are not configured. They are not used.
- `fm_sla_due` is written by the agent and holds the response deadline. It is not copied into the canonical model; it is used as an independent cross-check (section 8).
- `fm_category` is free text in Zammad but an enum in the help desk. Values outside the enum fail a test.
- Owner on Zammad tickets is not a technician. Real assignment is the held technician slot.
- Safety rules can force urgency to emergency after the model's extraction, so the extraction output is not the final urgency. Priority uses the urgency passed to the SLA calculation, or `fm_urgency` once it exists.
- `close_at` is set at the first close and never cleared, even after a reopen. `close_at IS NOT NULL` does not mean closed; use the state.
- Zammad's `*_in_min` duration fields stay empty without Zammad SLAs. All durations are calculated by the framework.
- Articles never appear in `histories`; messages come only from `ticket_articles`.
- Test scripts create tickets with the admin account's API token, so in live data the admin user appears as creator of tickets and customer articles. The real customer is only `tickets.customer_id`. Customer articles are typed by sender, not by creator, so this does not break actor typing, but creation events by the admin user are scripted, not human.
- The Zammad UI shows times in the browser's time zone (Asia/Colombo during development); the database is UTC. Hand-entered times in the UI must be read with that in mind.

### 7.5 Proposed help desk changes (small, improve data quality, all deferred to M7)

1. Agent writes the final urgency to a new Zammad custom field `fm_urgency`. Then Zammad holds the true priority and the framework no longer reads it from tool-call arguments.
2. Later: agent writes the matched asset to `fm_asset_id`, when the asset is identifiable.
3. Set Zammad's calendar to Europe/Zurich 08:00 to 17:00. Not used by the framework, but avoids wrong times in Zammad's own UI.
4. Test scripts use a dedicated user (e.g. `scenario.bot`) instead of the admin token, so scripted activity can be told apart from human work.
5. Optional: a "made safe" marker (custom field or tag) for emergencies. Clause 5.1 allows resolution by making safe; without the marker, emergency resolution is measured to completion, which can overstate breaches.

### 7.6 Resolved: what counts as "response"

Clause 5.0 of AFS-2026-001: response is the time from receipt of a Service Request until the Provider confirms the request and names the next step. That is a message to the client, so:
- start = `created_at` (receipt)
- response = first article with sender `Agent` and `internal = false`, any type (email, phone, web, public note)
- internal notes never count, including the agent's triage note

Resolution (same clause) = defect fixed or made safe = `completed_at`.

Times counted in business hours pause outside business hours only (no pause in on-hold states).

## 8. Validation tests (input to the verification engine)

Structural (every source):
- keys unique and not null, foreign keys resolve
- `completed_at`, `closed_at`, `first_response_at` not before `created_at`
- every work order has a client
- enums contain only allowed values; unknown source values fail instead of mapping to `other`

Behavioural (where events exist):
- events per work order are time-ordered, the last status event matches `work_orders.status`
- `closed_at` is null exactly when status is not `closed`
- `completed_at` is after the last reopen, if any
- `reopen_count` equals the number of reopen transitions in the events
- `assigned` work orders have a technician or team
- history attributes outside the mapped and dropped lists are counted (catches new Zammad fields)

Cross-source (this deployment):
- every Zammad organization used by a ticket has a `client_orgs` row
- the ticket's organization client equals the building's client
- every `fm_building` matches a building code; every `fm_unit` matches a unit in that building
- every work order has exactly one contract valid at `created_at`
- the canton named in the contract's business-hours clause equals the canton of the work order's building; a mismatch is a warning, because holidays would differ between the contract and the location
- every work order with an SLA policy has a priority from `source_field` or `automation`; `source_priority` fallbacks are counted

Reconciliation (two independent implementations must agree):
- **SLA cross-check**: our response target from `fct_work_order_sla` equals the agent's `fm_sla_due` within 1 minute. The agent computes it in Python (`sla.py`), we compute it in SQL from contracts and calendars. Disagreement means one of them is wrong, and the test names the tickets.
- generated canton calendars match `sla.py` for every date in range
- ticket counts per state in Zammad equal work order counts per source status

Results are stored with timestamps. Trust receipts read the latest results for the tables an answer used.

### 8.1 Trust receipts (M4.2)

Every governed metric (`packs/fm/metrics.yaml`, loaded into `raw_config.metrics`) has a receipt in `verification.trust_receipts`. Answers quote its `summary` line, and the details on request.

| Part | Where it comes from |
|---|---|
| what is measured | metric `definition` (or the contract wording from a deployment setting), `formula`, `version`, and the model's code checksum |
| data | latest load: `data_as_of`, synthetic or real, `freshness` (stale after `freshness_max_age_hours`) |
| checks | every test whose tested tables all feed the metric, found by walking the dbt graph from the metric's model; latest result of each (`trust_metric_tests` lists them) |
| limits | `trust_coverage`: records resting on missing or guessed inputs (unknown senders, deleted agent runs, outcomes that differ from the help desk's deadline), plus the metric's fixed caveats |

**Status:**
- `blocked`: a guarding check failed, errored, was skipped or never ran; checks or tables have not been rebuilt since the latest load; or the metric's model or coverage is missing. The number must not be stated as fact.
- `caveats`: the number stands, with the summary (synthetic or stale data, warnings, limits).
- `ok`: nothing to add.

**How results get into the database:** dbt project hooks (`macros/trust_hooks.sql`) write every model and test result (`verification.run_results`, history) and the project graph (`verification.dbt_nodes`, `verification.dbt_edges`) on every run.

**Why the receipt survives a failed run:** dbt drops a rebuilt table or view with CASCADE. The receipt view therefore reads only objects dbt never drops: config, `ops.load_runs`, the hook tables, and `trust_coverage`, which is incremental (emptied and refilled). Each coverage row names its load, so counts left from an older load block the receipt.

## 9. Derived models

`fct_work_order_sla` (definition as in v0.1, using the effective calendar from 5.9), `dim_business_intervals`, `dim_date`, `fct_work_orders_daily`, `fct_status_durations`, `fct_queue_durations` (time in Inbox, Dispatch, Needs Review).

### 9.1 Semantic layer (M5)

Questions are answered by **governed metrics**, never by SQL a model writes. The model calls `get_metric(metric, filters, period, group_by)`; `core/semantic` checks every part against the catalog, resolves the user's words to values in the data, assembles SQL from reviewed parts only and returns the numbers with the metric's trust receipt.

| Part | Where |
|---|---|
| metric tables | `marts.metric_work_orders`, `marts.metric_automation_runs`: one row per work order or agent run with every dimension already joined. All joins live in dbt, under tests; the engine never joins. |
| metric SQL parts | `packs/fm/metrics.yaml`: per metric a `population` (which records the number rests on), and a `numerator` (ratio) or a `value`. Per table the dimensions and the limits counted inside each selection. |
| vocabulary | `packs/fm/vocabulary.yaml` (pack words in English and German: categories, priorities, metric names), `deployments/<name>/vocabulary.yaml` (client nicknames, keyed by client code) |
| periods | absolute (2026, 2026-Q3, 2026-10, 2026-W14, ranges) or relative (last_month, last_quarter, ...), counted from the data's as-of date, never the wall clock |
| golden questions | `deployments/<name>/golden.yaml`, run by `python -m core.cli golden`: each case is checked against an independent oracle query on the canonical tables |

Rules:
- Only catalog parts (relations, columns, expressions from the reviewed YAML) and time grains enter SQL text. Filter values and dates are always query parameters.
- A snapshot metric (open requests, at risk) takes no period. A flow metric counts records by the table's time column (creation time for work orders), in Swiss time.
- Every answer states the resolved filters and period, the count it rests on (`based_on`), a small-sample flag below `min_sample` (20), and the limits inside its own selection (for example guessed priorities among exactly these requests).
- A blocked receipt withholds the values. A metric version in `metrics.yaml` that differs from the loaded config is refused (reload and rebuild).

## 10. Capability flags for `local-alpstein`

```yaml
deployment: local-alpstein
source_systems: [zammad, helpdesk]
capabilities:
  has_event_history: true
  has_first_response: true         # first public agent article, 7.6
  has_completed_vs_closed: true    # via pending close
  has_locations: true
  has_assets: true
  has_asset_link_on_work_orders: false
  has_contracts: true
  has_structured_contract_terms: true
  has_time_entries: false
  has_costs: false
  has_ppm: false
  has_automation_runs: true
  has_floor_area: false
priority_map_from_urgency:
  emergency: p1
  high: p2
  normal: p3
  low: p4
priority_map_from_zammad:
  "3 high": p2
  "2 normal": p3
  "1 low": p4
service_agent_zammad_login: service.agent@example.com
system_zammad_login: "-"
currency: CHF
at_risk_threshold_min: 120
contract_calendars:              # from each contract's clause 1.2
  AFS-2026-001: {calendar_id: ch-lu, clause_ref: "1.2"}
  AFS-2026-002: {calendar_id: ch-zg, clause_ref: "1.2"}
  AFS-2026-003: {calendar_id: ch-bs, clause_ref: "1.2"}
```

## 11. Decisions

Agreed 2026-11-29: priorities `p1`..`p5`; currency CHF; at-risk threshold 120 business minutes; technicians are people only, subcontractors go in `teams`.

Changed in v0.2: instead of adding a custom "completed" state in Zammad, use the existing **pending close** state as completed. It already means "work done, waiting for confirmation", and it auto-closes after the pending time, which models client sign-off. The synthetic source uses this rule; the live confirmation is part of M7.

Agreed 2026-12-01: response = first public agent article (7.6).

Agreed 2026-12-02 (M2):
- **Titles**: `tickets.title` is free text and is no longer exported; `work_orders.title` is derived from category and location. The ticket title is also removed from tool results (`set_triage_fields`). Two privacy tests guard this.
- **Actors**: typed with the ticket's `customer_id`, no export of Zammad users (7.3).
- **Contract status** `suspended` added to the canonical list.
- **Coarse canonical categories**: several help desk categories map to one canonical category (heating and ventilation to `hvac`, doors_locks and structural to `building_fabric`, appliances and other to `other`). Contracts AFS-2026-001 and 002 include doors_locks but exclude structural, and 001 includes appliances but excludes other. So "is building fabric covered?" has no single answer. Coverage answers must use `source_category`; the warning test `contract_scope_conflicts` lists every such case. Technicians keep `source_trades` for the same reason.
- **SLA definitions** (clause 5.0) and `pause_on_hold` live in deployment settings, not in SQL.
- **Priority source**: the urgency the agent passed to `compute_sla_deadline`, or to `set_triage_fields` when the building was not resolved (no SLA call). Both are allowlisted tool arguments.
- **Contract validity** is inclusive of `valid_to`, in Swiss time.
- **Automation cost** is the sum of extraction costs in USD.

Agreed 2026-12-03 (M3, SLA engine):
- **Calendar**: 24x7 policies use the `24x7` calendar; business-hours policies use the calendar the contract names (clause 1.2), else the location's. The engine also computes the help desk's way (building canton), only for the cross-check and to list where the two disagree.
- **As-of time**: open work orders are judged at the snapshot time of the latest load, never the wall clock.
- **Rejected requests** (an escalation the dispatcher rejected, e.g. not covered): the response counts, the resolution is `excluded`, because no work was promised.
- **At risk**: still open and the deadline is within `at_risk_threshold_min` business minutes on the effective calendar.
- **Cross-check result**: on synthetic data, our SQL deadlines equal the agent's `fm_sla_due` (Python `sla.py`) on every ticket, largest difference under 1 second. It understates retries, because the help desk logs a failed model call without cost (M7 list).

Agreed 2026-12-03 (M4.1, after the help desk's dispatch-workflow and calendar-and-slot-events work):
- **Contract calendars**: SLA policies use the contract's own calendar (`contract:<number>`): the canton of clause 1.2 plus Annex B overrides from the help desk. `deployment.yaml contract_calendars` must name the same canton as the help desk's `contracts.business_hours_canton`; the test `contract_calendars_match_source` fails otherwise.
- **Judge by today's contract, cross-check by the agent's calendar**: every ticket is judged by the contract calendar as it stands today, also tickets from before Annex B existed. The cross-check repeats the calculation on the calendar the agent reported for that ticket (`calendar_canton`, plus overrides when `calendar_overrides > 0`), or the building's canton for calls from before 2026-12-03. Where the two disagree, `sla_contract_calendar_moves_deadline` lists it; trust receipts (M4.2) count "deadline differs" and "outcome differs" separately.
- **Holiday names** are fixed to German (`calendars.language: de`), as in Annex B. Dates never depended on the locale.
- **Slot history** (`slot_events`) starts on 2026-12-03 on live data (help desk migration 008). Dispatch-speed metrics (hold to confirm) cover only tickets from then on; answers must say so.
- **Approval decider**: `automation_runs.human_decided_by_id` is the Zammad user id from `approvals.decided_by_zammad_user_id`, in the same id space as `work_order_events.actor_id`. NULL for decisions before 2026-12-03.
- **Override history**: `contract_calendar_overrides.created_at` dates additions only (help desk migration 009); a changed or removed day leaves no record.
- **Unknown senders** (first live export with 38 tickets): a ticket with no Zammad organization has no client, contract or SLA policy; its SLA status is `not_applicable`. Client, contract and SLA policy are required only when the ticket has an organization (`work_orders.source_organization_id`); the warning `work_orders_without_client` lists the rest. The generator never produced this case (generator sync).
- **Cross-check needs the same urgency**: `sla_engine_matches_agent_sla_py` compares only work orders whose priority comes from the agent's run. Without the run (deleted by a demo reset), the priority falls back to Zammad's, which has no emergency; live tickets 54074, 54084, 54087, 54091 and 54098 were emergencies judged as p2. They are listed by the warning `sla_fallback_priority_disagrees_with_agent`, and their SLA results count as uncertain in trust receipts (M4.2).

Agreed 2026-12-03 (M4.2, trust receipts):
- **Met or breached by clock time** (fix to M3): a response or completion counts as met when it happens at or before the deadline moment. M3 compared business-time positions, which called a response at 18:00 "met" for a 17:00 deadline, because no business time passes after closing. Synthetic data had no such case (the generator acts inside business hours), but live dispatchers answer in the evening. SLA metrics went to version 1.1.0; the test `sla_met_means_by_the_deadline` guards the rule.
- **Which checks guard a metric**: a test counts for a metric only when every table it tests feeds the metric (from the dbt graph). A broken contract canton blocks the SLA and work order metrics, not the automation metrics.
- **Deadline differs vs outcome differs**: a deadline that moved without changing met or breached is context; a changed outcome is a limit shown on the receipt.
- **Metric versions**: minor version for a formula change, major for a change of meaning; never reused.

Agreed 2026-12-03 (M5.1, semantic layer):
- **Governed metrics, not model-written SQL**: the model chooses a metric, filters, a period and a grouping; tested SQL parts compute the number. Free SQL may come later as a separate tier, labelled as unverified.
- **Populations**: each metric names the records it rests on, so its count and the limits are counted on exactly those records.
- **Categories**: `category` is the canonical, coarse one (hvac); `subcategory` is the help desk's detailed one (heating).
- **Vocabulary keyed by codes**: client nicknames attach to client codes (BERGTAL, RHEINPARK, SEEBLICK), not names, so the same file works on real and synthetic data; the golden run fails on a code that is not in the data.
- **No silent zeros**: a golden case whose oracle finds no records fails (0 = 0 proves nothing), and a vocabulary word pointing at a value the data does not have is refused instead of answered with 0. Found by the first run on real codes.

Agreed 2026-12-03 (M5.2, MCP server):
- **Seven read-only tools** (`core/mcp_server`): list_metrics, describe_metric, list_values, get_metric, list_records, get_work_order, get_receipt. Server instructions tell the model to quote the count, the resolved period and filters, small samples, limits and the receipt summary, and never to give a number from a blocked receipt.
- **Drill-down**: ratio metrics name a row `condition`; `list_records` shows the population rows where it holds or not (e.g. the breached requests behind an SLA rate), codes and states only.
- **Read-only by three layers**: the `analytics_reader` role (database), a read-only session with a 30 s timeout (`connect_reader`), and tools that only call the engine. Raw tables are out of reach.
- **Errors the model can fix come back as results** with the valid options; anything else returns a generic internal_error and is logged to stderr, never shown to the model.
- **Runs on the host, not in the tools container**: Claude Desktop starts `scripts/mcp_server.py` from a venv over stdio; the server reads `.env` itself, so no password is copied into Claude's config. MCP Python SDK 2.x (`MCPServer`).
- **Formula text is read by models, so it must not be ambiguous**: the first Claude Desktop answer read "clock time, also outside business hours" as a stricter deadline. The SLA formulas now say plainly that the deadline is counted in the contract's business hours and the actual reply or completion time is compared with it. Wording only; the computation and versions are unchanged.
- **Keep the analytics database running**: when the container is down, every tool fails with ConnectionTimeout. The server logs a startup check (process, sandbox, TCP, login) to its log, and `scripts/mcp_server.py --check` prints the same from a terminal.

Agreed 2026-12-03 (M5.3 part 1, from the first Claude Desktop answers):
- **completion_kind** on canonical work_orders: `completed` (passed through completed), `closed_directly` (closed without passing completed) or `rejected` (a dispatcher rejected the agent's proposal; same decision as `fct_work_order_sla.exclusion_reason`). `completed_at` keeps its meaning (first entry into completed or closed after the last reopen); duration metrics must count only `completed`. Exposed as the dimension `completion`, in list_records and get_work_order. Tests: accepted values, set exactly when completed_at is, and agreement with the SLA exclusion.
- **Exclusion filters**: `{"category": {"not": [...]}}` in get_metric and list_records. Records without a value are kept (they are not one of the excluded values). Golden cases escalation_by_contract_in_scope and rejected_2026.
- **Derived numbers**: the server instructions allow simple arithmetic on returned numbers, labelled "derived" with its inputs, and tell the model to check first whether a filter or grouping answers directly.
- **ChatGPT**: Developer mode (custom MCP connectors) is listed for Business and Enterprise/Edu only, so ChatGPT Go cannot connect. GPT is evaluated through the API instead; the HTTP server with OAuth follows in part 2 and is tested with Claude's custom connector.
- **Real-model evaluation** (`python -m core.evaluation`): a model gets the server's instructions and its 7 tools over stdio (local, read-only) and answers each golden question in plain words. Deterministic grading, no model as judge: the right tool and metric, the oracle's value (80% of group values when grouped), the count it rests on, "synthetic" when the receipt says so, every number found in a tool result or labelled derived, and refusals for unanswerable questions. `--scripted` makes the golden call itself and must pass everything; it tests the harness. Reports (answers and tool calls) go to `deployments/<name>/eval-runs/`, git-ignored.

Agreed 2026-12-03 (M5.3 part 2, remote access):
- **Streamable HTTP with built-in OAuth** (`scripts/mcp_server.py --http --public-url ...`): the same server and tools, on 127.0.0.1 behind a tunnel. Remote clients accept only OAuth or no authentication; no authentication is ruled out.
- **One owner, one password** (`MCP_OWNER_PASSWORD`, at least 12 characters): the MCP SDK's authorization server handlers (metadata, dynamic client registration, PKCE, tokens, revocation) with our provider; /authorize leads to a login page that names the client and its return address. Five wrong passwords lock the login for 15 minutes.
- **Tokens in memory**: access 1 hour, refresh 30 days, rotated on use, codes single use. A restart signs clients out, which suits quick tunnels, whose address changes on every start anyway.
- **Host allowlist**: only the public host (and 127.0.0.1 for local tests) may address the server.
- **Test**: `python -m core.mcp_server.http_smoke --url <public url>` runs the whole flow, including the refusals (no token, wrong password, wrong PKCE verifier, reused code, reused refresh token).

## 12. Demo data (M1)

The live Zammad holds 9 tickets, all `new`. Analytics needs months of history.

Approach: a **Zammad-shaped synthetic source**. A generator writes tables with exactly Zammad's columns (`tickets`, `ticket_articles`, `histories` and lookups) and the help desk's shapes (`agent_runs`, `extractions`, `tool_calls`, `technician_slots`) as a snapshot (`deployments/<name>/snapshot-synthetic/`, manifest marked `"synthetic": true`), with backdated timestamps. The normal loader loads it into `raw_zammad` and `raw_helpdesk` with `--snapshot-dir`, so the same mappings run on it unchanged. This tests the real mapping without writing into the live Zammad database, which would bypass Zammad's own logic.

Realism rules for the generator:
- clients, buildings, units, contracts, SLA rules and technicians come from the real help desk seed, so cross-source joins are real
- ticket volume follows weekday and seasonal patterns (heating faults in winter)
- urgency mix roughly 5% emergency, 20% high, 55% normal, 20% low
- state paths follow real Zammad behaviour, including reopens, merges and pending periods
- a realistic share of SLA breaches, concentrated in some buildings and categories, so questions have interesting answers
- `fm_sla_due` is computed by importing the help desk's `sla.py`, so the SLA cross-check test is meaningful

Exact Zammad behaviour to reproduce (observed on ticket #77, Zammad 7.2.3):

| Event | Rows written at the same timestamp |
|---|---|
| ticket created | `created`; `updated`/`last_contact_at`; `updated`/`last_contact_customer_at` (customer article timestamp) |
| agent triage (about 8 s after creation) | five `updated`/`fm_*` rows in one timestamp; then one `added`/`tag` row per tag, tens of ms apart; then `updated`/`group` with ids and names |
| state to open | `updated`/`state` (ids and names); `updated`/`last_owner_update_at` set |
| state to pending close | `updated`/`state`; `updated`/`last_owner_update_at` cleared; `updated`/`pending_time` set |
| first close | `updated`/`state`; `updated`/`close_at` set; `updated`/`last_close_at` set; `updated`/`pending_time` cleared |
| later close (after reopen) | `updated`/`state`; `updated`/`last_close_at` old to new; `updated`/`pending_time` cleared; no `close_at` row |
| reopen | `updated`/`state` closed to open; `updated`/`last_owner_update_at` set |
| scheduler auto-close | as a close, by the system user, about 1 to 6 minutes after `pending_time` |
| any change | `notification` rows a few seconds later, by the acting user |
| public agent message | article only, no history row; does not set Zammad's `first_response_at` for type `note` |

Ticket row after the sequence: `close_at` = first close, `last_close_at` = latest close, `pending_time` null, all `*_in_min` null, `first_response_at` null unless an email/phone reply was sent, `last_contact_customer_at` = customer article time.

The generator uses distinct users for scripted creation, customers, human dispatchers, the service agent and the system user, so actor typing is clean in synthetic data.

### Simulated parts

The agent's behaviour is copied from the live system (`packs/fm/generator/agent_facts.py`, every fact with its source). The human side is **simulated** from the rates in `synthetic.yaml` (decided 2026-12-02). Since 2026-12-03 the help desk records approvals and slot changes itself, so those rows now have a live counterpart with the same shape:

| Simulated | Live since 2026-12-03 | Still to do |
|---|---|---|
| Approvals decided: `approved`, `edited`, `rejected` with `decided_at` and `decided_by_zammad_user_id` | `scripts/dispatch.py` and the facility tools record decisions | generator sync: rates from live decisions once there are enough |
| Held slots confirmed (`held` to `booked`); free slots booked by a dispatcher; slots released when unused; every change in `slot_events` (agent hold, dispatcher with a user id) | `confirm_slot`, `book_slot`, `release_slot`; trigger-written `slot_events` | rates from live data once there are enough |

Generator sync (M4.3, 2026-12-03): the generator follows the help desk as of 2026-12-03.
- **Unknown senders** get a ticket without organization (Zammad creates them as new customers without one, live 54106), so they have no client, contract or SLA.
- **Technician slots** skip the public holidays of each technician's `home_canton` (help desk migration 008), for the whole period.
- **Agent behaviour switch** (`agent.current_behaviour_from`, set to 2026-03-01): from then on the agent computes deadlines on the contract's canton plus its Annex B overrides, its `compute_sla_deadline` result names `calendar_canton`, `building_canton` and `calendar_overrides`, and failed model calls keep tokens and cost. Before, the building's canton and no cost. The real switch was 2026-12-03, after the period; it is moved into it so the data has both behaviours and every path downstream (cross-check on the reported calendar and on the building fallback) is exercised. `calendar_source` is left out until its live values are known. The failed-call token and cost ranges are assumptions until a live sample exists.
- The new random draws use their own stream, so every request generated before stays the same.
| Emergencies handled by an on-call technician, and work without a free slot by an external firm (no slot) | not recorded | decide how to record them |
| Dispatcher replies, state changes, merges, reopens | done by hand in Zammad | real data replaces it |

Everything after the snapshot time (midnight after the period ends, Swiss time) is cut, so the snapshot has open tickets, pending approvals and future slots, like a real export.

The live Zammad remains the end-to-end demo: new tickets flow through the real agent and appear in analytics after the next load.

## 13. Phase 1 milestones

Development runs on the synthetic source first. The live Zammad and help desk are connected last, so there is no dependency on them while building. (Order agreed 2026-11-29.)

| # | Milestone | Done when |
|---|---|---|
| M0 | Repo scaffold, analytics Postgres, dbt, static snapshot of help desk seed data (clients, buildings, units, contracts, SLA rules, technicians) | `docker compose up` gives an analytics DB with the seed loaded |
| M1 | Synthetic Zammad-shaped generator | about 900 requests over 11 months (2026-01-01 to 2026-11-30), realistic paths and breaches, all source tests pass on the synthetic snapshot |
| M2 | Mappings in dbt + structural and cross-source tests | all phase 1 tables populated, tests pass |
| M3 | SLA engine + SLA cross-check | our targets match `fm_sla_due` from `sla.py` |
| M4 | Verification engine v0 + trust receipts | every answer shows freshness, tests passed, metric version |
| M5 | Auto Ontology over canonical tables, MCP to Claude, golden set + eval runner | 30 golden questions answered, accuracy reported per run |
| M6 | Daily dashboard with fixed queries + commentary | runs on schedule |
| M7 | Connect live Zammad and help desk (`analytics_reader` roles, Docker network, help desk changes from 7.5) | same mappings run on live data, tests pass or name real gaps |

Inputs for M1 received 2026-12-01 (clause 5.0 and the ticket #77 export). Contract cantons confirmed 2026-12-01: AFS-2026-001 Lucerne (LU), AFS-2026-002 Zug (ZG), AFS-2026-003 Basel-Stadt (BS). Ticket #77 (RHP7, contract 003, normal urgency) has `fm_sla_due` exactly 48 Basel business hours after receipt, matching clause 5.3 of AFS-2026-003. Still needed for M1: the help desk's `sla.py` so the generator can compute `fm_sla_due` the same way.
