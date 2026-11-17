-- Query ranking by performance impact, computed from the pg_stat_statements metrics
-- that pgwatch stores in the sink (stat_statements table).
--
-- Apply to the sink database (done automatically by init_feng.sh on a fresh sink):
--   psql -h localhost -U pgwatch -d pgwatch_metrics -f query_impact.sql
--
-- Usage:
--   SELECT * FROM feng.query_impact('source name', now() - interval '7 days', now());
--
-- The source name is the one registered in pgwatch (dbname column in the sink, $dbname in Grafana).
--
-- Priority criteria (evaluated in this order, the first matching rule wins):
--   P1  10% or more of the total query time in the period,
--       or 1 s or more on average with 100 calls or more
--   P2  2% or more of the total query time,
--       or 500 ms or more on average,
--       or 100 MB or more written to temp files (sort/hash spilling out of work_mem),
--       or 1 GB or more read from disk (cache misses)
--   P3  100 ms or more on average (slow, but low impact on the total)
--   -   no priority
--
-- Tuning hint (first matching rule wins, only for queries with a priority):
--   maintenance/DDL command (CHECKPOINT, VACUUM...) -> check that it runs off-peak
--   slow but touches little data (< 8 MB per call)  -> waiting on locks or on something outside the database
--   100 MB or more in temp files                    -> sort/hash spilling out of work_mem
--   1 GB or more read from disk, or cache hit < 90% -> likely missing index or reading more than needed
--   10,000 rows or more per call                    -> SELECT: missing LIMIT or filter; writes: smaller batches
--   10 ms or less on average but 2% or more of time -> fast but too frequent
--   otherwise                                       -> run EXPLAIN (ANALYZE, BUFFERS)
--
-- Values are accumulated over the period. pg_stat_statements counters drop to zero when the
-- server restarts or pg_stat_statements_reset() is called; the function detects that and does
-- not produce negative numbers.
--
-- feng.table_impact (end of this file) aggregates the same ranking by table.

CREATE SCHEMA IF NOT EXISTS feng;

DROP FUNCTION IF EXISTS feng.table_impact(text, timestamptz, timestamptz);
DROP FUNCTION IF EXISTS feng.queries_impacto(text, timestamptz, timestamptz, int, boolean);
DROP FUNCTION IF EXISTS feng.query_impact(text, timestamptz, timestamptz, int, boolean);

CREATE FUNCTION feng.query_impact(
  p_dbname         text,
  p_from           timestamptz,
  p_to             timestamptz DEFAULT now(),
  p_limit          int         DEFAULT 50,
  p_ignore_pgwatch boolean     DEFAULT true
)
RETURNS TABLE (
  priority        text,
  reason          text,
  hint            text,
  queryid         text,
  calls           bigint,
  total_time_s    numeric,
  pct_total_time  numeric,
  avg_time_ms     numeric,
  avg_rows        numeric,
  cache_hit_pct   numeric,
  disk_read_mb    numeric,
  temp_written_mb numeric,
  tables          text,
  users           text,
  query           text
)
LANGUAGE sql STABLE AS $$
WITH samples AS (
  SELECT tag_data->>'queryid' AS queryid,
         time,
         tag_data->>'query'   AS query,
         data->>'users'       AS users,
         (data->>'calls')::numeric             AS calls,
         (data->>'total_time')::numeric        AS total_time,
         (data->>'rows')::numeric              AS rows,
         (data->>'shared_blks_hit')::numeric   AS blks_hit,
         (data->>'shared_blks_read')::numeric  AS blks_read,
         (data->>'temp_blks_written')::numeric AS temp_written
  FROM stat_statements
  WHERE dbname = p_dbname
    AND time BETWEEN p_from AND p_to
),
deltas AS (
  -- difference between consecutive samples; if a counter went down there was a reset and the
  -- current value is already the total since the reset
  SELECT queryid, time, query, users,
         CASE WHEN calls        >= lag(calls)        OVER w THEN calls        - lag(calls)        OVER w ELSE calls        END AS calls,
         CASE WHEN total_time   >= lag(total_time)   OVER w THEN total_time   - lag(total_time)   OVER w ELSE total_time   END AS total_time,
         CASE WHEN rows         >= lag(rows)         OVER w THEN rows         - lag(rows)         OVER w ELSE rows         END AS rows,
         CASE WHEN blks_hit     >= lag(blks_hit)     OVER w THEN blks_hit     - lag(blks_hit)     OVER w ELSE blks_hit     END AS blks_hit,
         CASE WHEN blks_read    >= lag(blks_read)    OVER w THEN blks_read    - lag(blks_read)    OVER w ELSE blks_read    END AS blks_read,
         CASE WHEN temp_written >= lag(temp_written) OVER w THEN temp_written - lag(temp_written) OVER w ELSE temp_written END AS temp_written,
         row_number() OVER w = 1 AS is_first
  FROM samples
  WINDOW w AS (PARTITION BY queryid ORDER BY time)
),
per_query AS (
  -- the first sample of each query is only the starting point
  SELECT queryid,
         (array_agg(query ORDER BY time DESC))[1] AS query,
         (array_agg(users ORDER BY time DESC))[1] AS users,
         sum(calls)        FILTER (WHERE NOT is_first) AS calls,
         sum(total_time)   FILTER (WHERE NOT is_first) AS total_ms,
         sum(rows)         FILTER (WHERE NOT is_first) AS rows,
         sum(blks_hit)     FILTER (WHERE NOT is_first) AS blks_hit,
         sum(blks_read)    FILTER (WHERE NOT is_first) AS blks_read,
         sum(temp_written) FILTER (WHERE NOT is_first) AS temp_written
  FROM deltas
  GROUP BY queryid
),
stats AS (
  SELECT queryid, query, users,
         calls::bigint                                     AS calls,
         total_ms,
         100 * total_ms / nullif(sum(total_ms) OVER (), 0) AS pct,
         total_ms / nullif(calls, 0)                       AS avg_ms,
         rows / nullif(calls, 0)                           AS avg_rows,
         (blks_hit + blks_read) * 8192 / 1048576.0 / nullif(calls, 0) AS mb_per_call,
         100 * blks_hit / nullif(blks_hit + blks_read, 0)  AS hit_pct,
         blks_read * 8192 / 1048576.0                      AS read_mb,
         temp_written * 8192 / 1048576.0                   AS temp_mb
  FROM per_query
  WHERE calls > 0
    AND NOT (p_ignore_pgwatch AND query ~ 'pgwatch_generated')
),
classified AS (
  SELECT s.*,
         CASE
           WHEN pct >= 10                         THEN 'P1'
           WHEN avg_ms >= 1000 AND calls >= 100   THEN 'P1'
           WHEN pct >= 2                          THEN 'P2'
           WHEN avg_ms >= 500                     THEN 'P2'
           WHEN temp_mb >= 100                    THEN 'P2'
           WHEN read_mb >= 1024                   THEN 'P2'
           WHEN avg_ms >= 100                     THEN 'P3'
           ELSE '-'
         END AS priority,
         CASE
           WHEN pct >= 10                         THEN format('%s%% of total query time', round(pct, 1))
           WHEN avg_ms >= 1000 AND calls >= 100   THEN format('slow (%s ms) and frequent (%s calls)', round(avg_ms), calls)
           WHEN pct >= 2                          THEN format('%s%% of total query time', round(pct, 1))
           WHEN avg_ms >= 500                     THEN format('slow: %s ms on average', round(avg_ms))
           WHEN temp_mb >= 100                    THEN format('%s MB written to temp files', round(temp_mb))
           WHEN read_mb >= 1024                   THEN format('%s MB read from disk', round(read_mb))
           WHEN avg_ms >= 100                     THEN format('%s ms on average, low total impact', round(avg_ms))
           ELSE ''
         END AS reason
  FROM stats s
),
hinted AS (
  SELECT c.*,
         CASE
           WHEN priority = '-'                         THEN ''
           WHEN query ~* '^\s*(checkpoint|analyze|vacuum|reindex|cluster|refresh|create|alter|drop)\M'
                                                       THEN 'Maintenance/DDL command: check that it runs at the right time (off-peak)'
           WHEN avg_ms >= 500 AND coalesce(mb_per_call, 0) < 8
                                                       THEN 'Slow but touches little data: likely waiting on locks (check blocking sessions and transaction length) or on pg_sleep/external calls'
           WHEN temp_mb >= 100                         THEN 'Spills to temp files: add an index matching ORDER BY/GROUP BY, or raise work_mem for this query'
           WHEN read_mb >= 1024 OR hit_pct < 90        THEN 'Reads a lot from disk: check for a missing index with EXPLAIN (ANALYZE, BUFFERS), or whether it reads more rows than it needs'
           WHEN avg_rows >= 10000 AND query ~* '^\s*(select|with)\M'
                                                       THEN 'Returns many rows per call: check for a missing LIMIT or filter'
           WHEN avg_rows >= 10000                      THEN 'Changes many rows per call: consider smaller batches or running it off-peak'
           WHEN avg_ms <= 10 AND pct >= 2              THEN 'Fast but very frequent: reduce calls (cache, batch) and make sure it uses an index'
           ELSE 'Run EXPLAIN (ANALYZE, BUFFERS) to find the costly step'
         END AS hint
  FROM classified c
)
SELECT priority,
       reason,
       hint,
       queryid,
       calls,
       round(total_ms / 1000, 1),
       round(pct, 1),
       round(avg_ms, 1),
       round(avg_rows, 1),
       round(hit_pct, 1),
       round(read_mb, 1),
       round(temp_mb, 1),
       -- tables named in the query text (FROM/JOIN/UPDATE/INTO), skipping function calls
       (SELECT string_agg(DISTINCT regexp_replace(lower(replace(t[1], '"', '')), '^public\.', ''), ', ')
        FROM regexp_matches(query,
               '(?:from|join|update|into)\s+(?:only\s+)?("?[a-z_][a-z0-9_$]*"?(?:\."?[a-z_][a-z0-9_$]*"?)?)\M"?(?![("])',
               'gi') AS t),
       users,
       query
FROM hinted
ORDER BY CASE priority WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 WHEN 'P3' THEN 3 ELSE 4 END,
         total_ms DESC
LIMIT p_limit
$$;

COMMENT ON FUNCTION feng.query_impact(text, timestamptz, timestamptz, int, boolean) IS
  'Query ranking by impact (P1/P2/P3) from pgwatch stat_statements. See the header of query_impact.sql.';

-- Same ranking aggregated by table: which tables concentrate the query time.
-- A query that names several tables counts for each of them, so the percentages can add up to
-- more than 100%. Queries with no table in their text (e.g. SELECT my_function()) are left out.
--
-- Usage:
--   SELECT * FROM feng.table_impact('source name', now() - interval '7 days', now());

CREATE FUNCTION feng.table_impact(
  p_dbname text,
  p_from   timestamptz,
  p_to     timestamptz DEFAULT now()
)
RETURNS TABLE (
  table_name      text,
  worst_priority  text,
  queries         bigint,
  calls           bigint,
  total_time_s    numeric,
  pct_total_time  numeric,
  disk_read_mb    numeric,
  temp_written_mb numeric
)
LANGUAGE sql STABLE AS $$
SELECT t.table_name,
       coalesce(min(q.priority) FILTER (WHERE q.priority <> '-'), '-'),
       count(*),
       sum(q.calls)::bigint,
       sum(q.total_time_s),
       sum(q.pct_total_time),
       sum(q.disk_read_mb),
       sum(q.temp_written_mb)
FROM feng.query_impact(p_dbname, p_from, p_to, 100000) q,
     unnest(string_to_array(q.tables, ', ')) AS t(table_name)
GROUP BY t.table_name
ORDER BY sum(q.total_time_s) DESC
$$;

COMMENT ON FUNCTION feng.table_impact(text, timestamptz, timestamptz) IS
  'Query time aggregated by table, from feng.query_impact. See query_impact.sql.';
