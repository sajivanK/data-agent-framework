-- Data layers. raw_<source> schemas are created by the loader, one per source.
CREATE SCHEMA IF NOT EXISTS raw_config;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS canonical;
CREATE SCHEMA IF NOT EXISTS marts;
CREATE SCHEMA IF NOT EXISTS verification;

-- Read-only role for the agent and dashboards.
-- CREATE ROLE has no IF NOT EXISTS, so we build the statement only when
-- the role is missing, and \gexec runs whatever the SELECT returns.
SELECT format('CREATE ROLE analytics_reader LOGIN PASSWORD %L', :'reader_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analytics_reader')
\gexec

-- Guardrails on every session of this role.
ALTER ROLE analytics_reader SET default_transaction_read_only = on;
ALTER ROLE analytics_reader SET statement_timeout = '30s';
ALTER ROLE analytics_reader SET idle_in_transaction_session_timeout = '60s';

-- Nobody connects or creates objects by default; we grant explicitly.
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"dbname" TO analytics_reader;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- The reader sees only tested data.
GRANT USAGE ON SCHEMA canonical, marts, verification TO analytics_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA canonical, marts, verification TO analytics_reader;

-- Tables created LATER in these schemas are readable automatically.
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA canonical GRANT SELECT ON TABLES TO analytics_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA marts GRANT SELECT ON TABLES TO analytics_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA verification GRANT SELECT ON TABLES TO analytics_reader;