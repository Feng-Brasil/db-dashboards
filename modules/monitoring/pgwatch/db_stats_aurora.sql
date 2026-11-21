-- Aurora PostgreSQL support for the pgwatch config database (pgwatch.metric / pgwatch.preset).
-- Aurora PostgreSQL 14 does not support pg_backup_start_time(), which the default db_stats metric
-- calls, so db_stats fails on Aurora. db_stats_aurora is the same metric without backup_duration_s,
-- stored in the same db_stats table (storage_name), so the dashboards work unchanged.
-- The aurora preset uses db_stats_aurora instead of db_stats, and stat_activity every 60 s instead of 30 s:
-- pgwatch sends the metrics due in each tick as one batch whose deadline is the tick (the GCD of the
-- intervals, 30 s with stat_activity at 30). On large databases the batch with table_stats,
-- stat_statements and index_stats took longer than 30 s and that tick was lost; with 60 s it has 60 s.
-- change_events runs every hour instead of every 5 min: its change detection queries run inside the
-- source's collection loop (not in the batch) with a fixed 60 s limit, and on large databases they took
-- ~2 min, blocking every other metric of that source meanwhile.
-- Idempotent: applied by the pgwatch-init service on every `docker compose up`.

INSERT INTO pgwatch.metric (name, sqls, init_sql, description, node_status, gauges, is_instance_level, storage_name)
VALUES (
  'db_stats_aurora',
  '{"14": "select /* pgwatch_generated */\n  (extract(epoch from now()) * 1e9)::int8 as epoch_ns,\n  numbackends,\n  xact_commit,\n  xact_rollback,\n  blks_read,\n  blks_hit,\n  tup_returned,\n  tup_fetched,\n  tup_inserted,\n  tup_updated,\n  tup_deleted,\n  conflicts,\n  temp_files,\n  temp_bytes,\n  deadlocks,\n  blk_read_time,\n  blk_write_time,\n  extract(epoch from (now() - pg_postmaster_start_time()))::int8 as postmaster_uptime_s,\n  checksum_failures,\n  extract(epoch from (now() - checksum_last_failure))::int8 as checksum_last_failure_s,\n  case when pg_is_in_recovery() then 1 else 0 end as in_recovery_int,\n  system_identifier::text as tag_sys_id,\n  session_time::int8,\n  active_time::int8,\n  idle_in_transaction_time::int8,\n  sessions,\n  sessions_abandoned,\n  sessions_fatal,\n  sessions_killed,\n  (select count(*) from pg_index i\n    where not indisvalid\n    and not exists ( /* leave out ones that are being actively rebuilt */\n      select * from pg_locks l\n      join pg_stat_activity a using (pid)\n      where l.relation = i.indexrelid\n      and a.state = ''active''\n      and a.query ~* ''concurrently''\n  )) as invalid_indexes\nfrom\n  pg_stat_database, pg_control_system()\nwhere\n  datname = current_database()", "15": "select /* pgwatch_generated */\n  (extract(epoch from now()) * 1e9)::int8 as epoch_ns,\n  numbackends,\n  xact_commit,\n  xact_rollback,\n  blks_read,\n  blks_hit,\n  tup_returned,\n  tup_fetched,\n  tup_inserted,\n  tup_updated,\n  tup_deleted,\n  conflicts,\n  temp_files,\n  temp_bytes,\n  deadlocks,\n  blk_read_time,\n  blk_write_time,\n  extract(epoch from (now() - pg_postmaster_start_time()))::int8 as postmaster_uptime_s,\n  checksum_failures,\n  extract(epoch from (now() - checksum_last_failure))::int8 as checksum_last_failure_s,\n  case when pg_is_in_recovery() then 1 else 0 end as in_recovery_int,\n  system_identifier::text as tag_sys_id,\n  session_time::int8,\n  active_time::int8,\n  idle_in_transaction_time::int8,\n  sessions,\n  sessions_abandoned,\n  sessions_fatal,\n  sessions_killed,\n  (select count(*) from pg_index i\n    where not indisvalid\n    and not exists ( /* leave out ones that are being actively rebuilt */\n      select * from pg_locks l\n      join pg_stat_activity a using (pid)\n      where l.relation = i.indexrelid\n      and a.state = ''active''\n      and a.query ~* ''concurrently''\n  )) as invalid_indexes\nfrom\n  pg_stat_database, pg_control_system()\nwhere\n  datname = current_database()", "18": "select /* pgwatch_generated */\n  (extract(epoch from now()) * 1e9)::int8 as epoch_ns,\n  numbackends,\n  xact_commit,\n  xact_rollback,\n  blks_read,\n  blks_hit,\n  tup_returned,\n  tup_fetched,\n  tup_inserted,\n  tup_updated,\n  tup_deleted,\n  conflicts,\n  temp_files,\n  temp_bytes,\n  deadlocks,\n  blk_read_time,\n  blk_write_time,\n  extract(epoch from (now() - pg_postmaster_start_time()))::int8 as postmaster_uptime_s,\n  checksum_failures,\n  extract(epoch from (now() - checksum_last_failure))::int8 as checksum_last_failure_s,\n  case when pg_is_in_recovery() then 1 else 0 end as in_recovery_int,\n  system_identifier::text as tag_sys_id,\n  session_time::int8,\n  active_time::int8,\n  idle_in_transaction_time::int8,\n  sessions,\n  sessions_abandoned,\n  sessions_fatal,\n  sessions_killed,\n  (select count(*) from pg_index i\n    where not indisvalid\n    and not exists ( /* leave out ones that are being actively rebuilt */\n      select * from pg_locks l\n      join pg_stat_activity a using (pid)\n      where l.relation = i.indexrelid\n      and a.state = ''active''\n      and a.query ~* ''concurrently''\n  )) as invalid_indexes,\n  parallel_workers_to_launch,\n  parallel_workers_launched\nfrom\n  pg_stat_database, pg_control_system()\nwhere\n  datname = current_database()"}'::jsonb,
  '',                                      -- init_sql (NULL breaks pgwatch)
  'Same as db_stats, for AWS Aurora: Aurora PostgreSQL 14 does not support pg_backup_start_time(), so backup_duration_s is not collected. Stored in the db_stats table, so the dashboards work unchanged.',
  '',                                      -- node_status
  ARRAY['numbackends','postmaster_uptime_s','backup_duration_s','backup_duration_s','checksum_last_failure_s','parallel_workers_to_launch','parallel_workers_launched']::text[],
  false,
  'db_stats'
)
ON CONFLICT (name) DO UPDATE
SET sqls = EXCLUDED.sqls, init_sql = EXCLUDED.init_sql, description = EXCLUDED.description,
    node_status = EXCLUDED.node_status, gauges = EXCLUDED.gauges,
    is_instance_level = EXCLUDED.is_instance_level, storage_name = EXCLUDED.storage_name;

UPDATE pgwatch.preset
SET metrics = (metrics - 'db_stats') || '{"db_stats_aurora": 60}'::jsonb
WHERE name = 'aurora' AND NOT metrics ? 'db_stats_aurora';

UPDATE pgwatch.preset
SET metrics = jsonb_set(metrics, '{stat_activity}', '60')
WHERE name = 'aurora' AND (metrics->>'stat_activity')::int < 60;

UPDATE pgwatch.preset
SET metrics = jsonb_set(metrics, '{change_events}', '3600')
WHERE name = 'aurora' AND (metrics->>'change_events')::int < 3600;
