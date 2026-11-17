-- Performance baseline: what "normal" looks like for each database, month by month.
--
-- Apply to the sink database (done automatically by init_feng.sh on a fresh sink):
--   psql -h localhost -U pgwatch -d pgwatch_metrics -f baseline.sql
--
-- How it works:
--   feng.metric_series     turns the raw pgwatch metrics into one value per sample and indicator
--                          (rates per second, percentages, gauges). Both the baseline and the
--                          "current" lines of dashboard 6 use it, so they always do the same math.
--   feng.generate_baseline computes one calendar month and stores it in feng.baseline:
--                          average, p95 and number of samples for each indicator and hour of day
--                          (hour_of_day = -1 is the whole month), plus the month's growth of the
--                          database and of its 10 largest tables.
--   feng.baseline_series   returns the stored baseline laid over a time range, for the dashboard.
--   feng.refresh_baselines generates the month that just closed for every database (pg_cron).
--
-- Monthly routine: automatic. pg_cron runs feng.refresh_baselines() on day 1 at 00:30
-- (America/Sao_Paulo), which generates the month that just closed for every database (job
-- 'feng-baseline', created by init_feng.sh; runs are logged in cron.job_run_details).
-- To (re)generate one month by hand, while its raw data is still kept (40 days):
--   SELECT feng.generate_baseline('source name', date '2026-11-01');
-- Running it again for the same month replaces that month.
--
-- Hours of day and month boundaries use p_tz (default America/Sao_Paulo), so the baseline follows
-- the local daily rhythm (morning peak, quiet nights).
--
-- Indicators (metric column):
--   tps                 transactions per second (commits + rollbacks)        db_stats
--   rollback_pct        % of transactions rolled back                        db_stats
--   cache_hit_pct       % of blocks read from shared buffers                 db_stats
--   temp_mb_per_min     MB written to temp files per minute                  db_stats
--   deadlocks_per_hour  deadlocks per hour                                   db_stats
--   qps                 queries per second                                   stat_statements_calls
--   avg_query_ms        average query time in ms                             stat_statements_calls
--   connections         open connections                                     backends
--   active_connections  connections running a query                          backends
--   blocked_sessions    sessions blocked by another session (locks)          backends
--   longest_tx_s        longest open transaction in seconds                  backends
--   db_size_gb          database size in GB                                  db_size
-- Monthly only (hour_of_day = -1):
--   db_growth_mb             database growth in the month
--   table_growth_mb:<table>  growth of each of the 10 largest tables in the month
--
-- CPU, memory and IOPS of RDS instances are not collected by pgwatch: use CloudWatch.

CREATE SCHEMA IF NOT EXISTS feng;

CREATE TABLE IF NOT EXISTS feng.baseline (
  dbname       text        NOT NULL,
  month        date        NOT NULL,   -- first day of the month
  metric       text        NOT NULL,
  hour_of_day  int         NOT NULL,   -- 0..23, or -1 for the whole month
  avg          numeric,
  p95          numeric,
  samples      int         NOT NULL,
  tz           text        NOT NULL,
  generated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (dbname, month, metric, hour_of_day)
);

COMMENT ON TABLE feng.baseline IS
  'Monthly performance baseline per database, indicator and hour of day. Filled by feng.generate_baseline. See baseline.sql.';

-- Difference between two samples of a cumulative counter. A counter that went down was reset
-- (server restart, stats reset), so the current value is already the total since the reset.
CREATE OR REPLACE FUNCTION feng.counter_delta(cur numeric, prev numeric)
RETURNS numeric LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN prev IS NULL THEN NULL WHEN cur >= prev THEN cur - prev ELSE cur END
$$;

DROP FUNCTION IF EXISTS feng.refresh_baselines(text);
DROP FUNCTION IF EXISTS feng.baseline_series(text, text, text, timestamptz, timestamptz, text);
DROP FUNCTION IF EXISTS feng.generate_baseline(text, date, text);
DROP FUNCTION IF EXISTS feng.metric_series(text, timestamptz, timestamptz);

CREATE FUNCTION feng.metric_series(
  p_dbname text,
  p_from   timestamptz,
  p_to     timestamptz DEFAULT now()
)
RETURNS TABLE (ts timestamptz, metric text, value numeric)
LANGUAGE sql STABLE AS $$
WITH dbs AS (
  SELECT time,
         extract(epoch FROM time - lag(time) OVER w) AS secs,
         feng.counter_delta((data->>'xact_commit')::numeric,   lag((data->>'xact_commit')::numeric)   OVER w) AS commits,
         feng.counter_delta((data->>'xact_rollback')::numeric, lag((data->>'xact_rollback')::numeric) OVER w) AS rollbacks,
         feng.counter_delta((data->>'blks_hit')::numeric,      lag((data->>'blks_hit')::numeric)      OVER w) AS hit,
         feng.counter_delta((data->>'blks_read')::numeric,     lag((data->>'blks_read')::numeric)     OVER w) AS rd,
         feng.counter_delta((data->>'temp_bytes')::numeric,    lag((data->>'temp_bytes')::numeric)    OVER w) AS temp_b,
         feng.counter_delta((data->>'deadlocks')::numeric,     lag((data->>'deadlocks')::numeric)     OVER w) AS deadlocks
  FROM db_stats
  WHERE dbname = p_dbname AND time BETWEEN p_from AND p_to
  WINDOW w AS (ORDER BY time)
),
calls AS (
  SELECT time,
         extract(epoch FROM time - lag(time) OVER w) AS secs,
         feng.counter_delta((data->>'calls')::numeric,      lag((data->>'calls')::numeric)      OVER w) AS calls,
         feng.counter_delta((data->>'total_time')::numeric, lag((data->>'total_time')::numeric) OVER w) AS total_ms
  FROM stat_statements_calls
  WHERE dbname = p_dbname AND time BETWEEN p_from AND p_to
  WINDOW w AS (ORDER BY time)
)
SELECT d.time, m.metric, m.value
FROM dbs d,
     LATERAL (VALUES
       ('tps',                (d.commits + d.rollbacks) / d.secs),
       ('rollback_pct',       100 * d.rollbacks / nullif(d.commits + d.rollbacks, 0)),
       ('cache_hit_pct',      100 * d.hit / nullif(d.hit + d.rd, 0)),
       ('temp_mb_per_min',    d.temp_b / 1048576 / d.secs * 60),
       ('deadlocks_per_hour', d.deadlocks / d.secs * 3600)
     ) AS m(metric, value)
WHERE d.secs > 0 AND m.value IS NOT NULL
UNION ALL
SELECT c.time, m.metric, m.value
FROM calls c,
     LATERAL (VALUES
       ('qps',          c.calls / c.secs),
       ('avg_query_ms', c.total_ms / nullif(c.calls, 0))
     ) AS m(metric, value)
WHERE c.secs > 0 AND m.value IS NOT NULL
UNION ALL
SELECT b.time, m.metric, m.value
FROM backends b,
     LATERAL (VALUES
       ('connections',        (b.data->>'total')::numeric),
       ('active_connections', (b.data->>'active')::numeric),
       ('blocked_sessions',   (b.data->>'blocked')::numeric),
       ('longest_tx_s',       coalesce((b.data->>'longest_tx_seconds')::numeric, 0))
     ) AS m(metric, value)
WHERE b.dbname = p_dbname AND b.time BETWEEN p_from AND p_to AND m.value IS NOT NULL
UNION ALL
SELECT s.time, 'db_size_gb', (s.data->>'size_b')::numeric / 1073741824
FROM db_size s
WHERE s.dbname = p_dbname AND s.time BETWEEN p_from AND p_to
$$;

COMMENT ON FUNCTION feng.metric_series(text, timestamptz, timestamptz) IS
  'Baseline indicators per sample (rates, percentages, gauges) from the pgwatch metrics. See baseline.sql.';

CREATE FUNCTION feng.generate_baseline(
  p_dbname text,
  p_month  date,
  p_tz     text DEFAULT 'America/Sao_Paulo'
)
RETURNS int
LANGUAGE plpgsql AS $$
DECLARE
  v_month date        := date_trunc('month', p_month)::date;
  v_from  timestamptz := v_month::timestamp AT TIME ZONE p_tz;
  v_to    timestamptz := (v_month + interval '1 month')::timestamp AT TIME ZONE p_tz;
  v_rows  int;
BEGIN
  DELETE FROM feng.baseline WHERE dbname = p_dbname AND month = v_month;

  INSERT INTO feng.baseline (dbname, month, metric, hour_of_day, avg, p95, samples, tz)
  -- average and p95 per indicator, per hour of day (0..23) and for the whole month (-1)
  SELECT p_dbname, v_month, s.metric,
         coalesce(extract(hour FROM s.ts AT TIME ZONE p_tz)::int, -1),
         avg(s.value),
         percentile_cont(0.95) WITHIN GROUP (ORDER BY s.value),
         count(*),
         p_tz
  FROM feng.metric_series(p_dbname, v_from, v_to) s
  WHERE s.ts < v_to
  GROUP BY GROUPING SETS ((s.metric, extract(hour FROM s.ts AT TIME ZONE p_tz)), (s.metric))
  UNION ALL
  -- growth of the database in the month (last size - first size)
  SELECT p_dbname, v_month, 'db_growth_mb', -1,
         ((array_agg((data->>'size_b')::numeric ORDER BY time DESC))[1]
          - (array_agg((data->>'size_b')::numeric ORDER BY time))[1]) / 1048576,
         NULL, count(*), p_tz
  FROM db_size
  WHERE dbname = p_dbname AND time >= v_from AND time < v_to
  HAVING count(*) > 0
  UNION ALL
  -- growth of the 10 largest tables (by size at the end of the month)
  SELECT p_dbname, v_month, 'table_growth_mb:' || t.table_name, -1,
         (t.last_b - t.first_b) / 1048576, NULL, t.samples, p_tz
  FROM (
    SELECT tag_data->>'table_full_name' AS table_name,
           (array_agg((data->>'total_relation_size_b')::numeric ORDER BY time))[1]      AS first_b,
           (array_agg((data->>'total_relation_size_b')::numeric ORDER BY time DESC))[1] AS last_b,
           count(*) AS samples
    FROM table_stats
    WHERE dbname = p_dbname AND time >= v_from AND time < v_to
    GROUP BY 1
    ORDER BY last_b DESC
    LIMIT 10
  ) t;

  GET DIAGNOSTICS v_rows = ROW_COUNT;
  RETURN v_rows;
END
$$;

COMMENT ON FUNCTION feng.generate_baseline(text, date, text) IS
  'Computes the baseline of one calendar month into feng.baseline (replaces it if it exists). See baseline.sql.';

-- Stored baseline laid over a time range, for the dashed lines of dashboard 6: each point gets the
-- baseline of its hour of day.
-- p_month is 'YYYY-MM'; NULL or '' uses the latest month generated for the database.
CREATE FUNCTION feng.baseline_series(
  p_dbname text,
  p_month  text,
  p_metric text,
  p_from   timestamptz,
  p_to     timestamptz,
  p_tz     text DEFAULT 'America/Sao_Paulo'
)
RETURNS TABLE (ts timestamptz, avg numeric, p95 numeric)
LANGUAGE sql STABLE AS $$
SELECT h.t, b.avg, b.p95
-- about 500 points over the range (at least 5 min apart), so the line reaches the end of the range
FROM generate_series(date_trunc('hour', p_from), p_to,
                     greatest(interval '5 minutes', (p_to - p_from) / 500)) AS h(t)
JOIN feng.baseline b
  ON b.dbname = p_dbname
 AND b.metric = p_metric
 AND b.hour_of_day = extract(hour FROM h.t AT TIME ZONE p_tz)::int
 AND b.month = coalesce(
       to_date(nullif(p_month, ''), 'YYYY-MM'),
       (SELECT max(month) FROM feng.baseline WHERE dbname = p_dbname))
ORDER BY 1
$$;

COMMENT ON FUNCTION feng.baseline_series(text, text, text, timestamptz, timestamptz, text) IS
  'Baseline average and p95 for each hour of a time range, from feng.baseline. See baseline.sql.';

-- Generates the baseline of the month that just closed for every database with data in it.
-- Scheduled with pg_cron by init_feng.sh (day 1, 00:30). Returns how many databases were done.
CREATE FUNCTION feng.refresh_baselines(p_tz text DEFAULT 'America/Sao_Paulo')
RETURNS int
LANGUAGE plpgsql AS $$
DECLARE
  v_month date        := (date_trunc('month', now() AT TIME ZONE p_tz) - interval '1 month')::date;
  v_from  timestamptz := v_month::timestamp AT TIME ZONE p_tz;
  v_to    timestamptz := (v_month + interval '1 month')::timestamp AT TIME ZONE p_tz;
  v_db    text;
  v_count int := 0;
BEGIN
  FOR v_db IN SELECT DISTINCT dbname FROM db_stats WHERE time >= v_from AND time < v_to LOOP
    PERFORM feng.generate_baseline(v_db, v_month, p_tz);
    v_count := v_count + 1;
  END LOOP;
  RETURN v_count;
END
$$;

COMMENT ON FUNCTION feng.refresh_baselines(text) IS
  'Generates the baseline of the previous month for every database (run monthly by pg_cron). See baseline.sql.';
