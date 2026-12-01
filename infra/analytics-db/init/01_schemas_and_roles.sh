#!/usr/bin/env bash
# Runs once, on the first start with an empty volume.
# To run it again: docker compose down -v && docker compose up -d analytics-db
set -eo pipefail

psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v owner="$POSTGRES_USER" \
     -v dbname="$POSTGRES_DB" \
     -v reader_password="$ANALYTICS_READER_PASSWORD" \
     -f /docker-entrypoint-initdb.d/sql/schemas_and_roles.sql