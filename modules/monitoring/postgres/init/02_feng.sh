#!/bin/bash
# Creates the feng schema (query analysis and baseline functions) in the metrics database and
# schedules the monthly baseline. Runs once, after 01_roles_dbs.sh.
# check_function_bodies=off because the metric tables are only created by pgwatch once the first
# measurements arrive.
set -e

for f in /feng/*.sql; do
  PGOPTIONS='-c check_function_bodies=off -c client_min_messages=warning' \
    psql -v ON_ERROR_STOP=1 --username pgwatch --dbname pgwatch_metrics -f "$f"
done

# Monthly baseline: on day 1 at 00:30 (America/Sao_Paulo, cron.timezone) generates the month that
# just closed for every source. The job runs as pgwatch.
psql -v ON_ERROR_STOP=1 --username postgres --dbname pgwatch_metrics <<'SQL'
CREATE EXTENSION IF NOT EXISTS pg_cron;
SELECT cron.schedule_in_database('feng-baseline', '30 0 1 * *',
       'SELECT feng.refresh_baselines()', 'pgwatch_metrics', 'pgwatch');
SQL
