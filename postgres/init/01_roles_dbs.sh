#!/bin/bash
# Runs once, when the Postgres data volume is created. Passwords come from .env.
set -e
psql -v ON_ERROR_STOP=1 --username postgres \
     -v pgwatch_pw="$PGWATCH_PASSWORD" -v grafana_pw="$GRAFANA_PG_PASSWORD" <<'SQL'
-- pgwatch: owns the config (pgwatch) and metrics (pgwatch_metrics) databases
CREATE ROLE pgwatch LOGIN PASSWORD :'pgwatch_pw' IN ROLE pg_monitor;
CREATE DATABASE pgwatch OWNER pgwatch;
CREATE DATABASE pgwatch_metrics OWNER pgwatch;

-- grafana_ro: read-only role used by the Grafana datasource
CREATE ROLE grafana_ro LOGIN PASSWORD :'grafana_pw';
GRANT CONNECT ON DATABASE pgwatch_metrics TO grafana_ro;
\c pgwatch_metrics
-- schemas and tables are created later by pgwatch and by 02_feng.sh (both as pgwatch)
ALTER DEFAULT PRIVILEGES FOR ROLE pgwatch GRANT USAGE ON SCHEMAS TO grafana_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE pgwatch GRANT SELECT ON TABLES TO grafana_ro;
GRANT USAGE ON SCHEMA public TO grafana_ro;
SQL
