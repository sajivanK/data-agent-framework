# Data Agent Framework

A reusable framework that lets facility management (and later e-commerce)
companies ask questions about their operational data in Claude or ChatGPT,
and get a verified daily dashboard. Every answer comes with proof: which data,
how fresh, which tests passed, which contract definition was used.

- **Core**: industry-agnostic code (loading, calendars, later verification and the agent)
- **Packs**: one per industry (canonical model, metrics, golden questions). Design: `packs/fm/SPEC.md`
- **Connectors**: one per source system type (Zammad, Service Desk Agent)
- **Deployments**: one per company, configuration only

Rule: a new client means a new folder under `deployments/`, never a code change.

## Status

| Milestone | State |
|---|---|
| M0 Analytics DB, snapshot export, loader, calendars, source tests | done |
| M1 Synthetic Zammad-shaped data generator | next |

## Run it (Windows PowerShell)

Requirements: Docker Desktop, Python 3.10+ with `pyyaml==6.0.4` on the host (export only).

```powershell
Copy-Item .env.example .env              # then set both passwords
docker compose up -d analytics-db
docker compose build tools

# 1. Export a snapshot (Zammad and help desk containers must be running)
py scripts\export_snapshot.py --deployment local-alpstein

# 2. Load it (all or nothing)
docker compose run --rm tools python -m core.cli load --deployment local-alpstein

# 3. Test it
docker compose run --rm tools dbt build --project-dir dbt
```

Expected after step 3: `PASS=107 WARN=0 ERROR=0`.

## Database layers

| Schema | Content | Written by |
|---|---|---|
| `raw_<source>` | exact copies of source tables | loader |
| `raw_config` | deployment config, pack values, calendars | loader |
| `ops` | `load_runs`: one row per table per load | loader |
| `staging`, `canonical`, `marts` | cleaned, canonical, metric tables | dbt (M2+) |
| `verification` | failing rows of every test | dbt |

`analytics_reader` (agent, dashboards) can read only `canonical`, `marts` and
`verification`, in read-only sessions with a 30 s statement timeout.

## Useful commands

```powershell
# Preview one canton's holidays (no database needed)
docker compose run --rm --no-deps tools python -m core.cli calendars --deployment local-alpstein --subdivision LU --year 2026

# Open the database (or use DBeaver: localhost:5434)
docker compose exec analytics-db psql -U analytics -d analytics
```

## Notes

- **dbt version**: pinned to dbt Core 1.12.7 (stable v1 line). dbt v2 (Fusion engine)
  is the new default, but keep v1 until its maturity and license are reviewed.
  Keep the project free of deprecation warnings so the later move is easy.
- **holidays version**: pinned to 0.109 here and in the Service Desk Agent.
  They must match, or SLA deadlines can differ between the two systems.
- **Client data**: `deployments/*/snapshot/` is git-ignored. Never commit snapshots.
- **Changed `infra/analytics-db/init`**: it only runs on an empty volume.
  `docker compose down -v` recreates the database (deletes analytics data, then reload).