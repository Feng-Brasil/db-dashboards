-- index_usage: idx_scan and size of every user index, for the 7. Index Usage dashboard.
-- The built-in index_stats metric only returns ~300 indexes per database (the 100 biggest with more than
-- one scan, the 100 with most block traffic and the 100 most scanned), so most unused indexes never reach
-- the sink. index_usage collects all of them, every hour (aurora and rds presets).
-- Indexes of tables locked with AccessExclusiveLock are left out of that collection: pg_relation_size
-- would wait for the lock.
-- Idempotent: applied by the pgwatch-init service on every `docker compose up`.

INSERT INTO pgwatch.metric (name, sqls, init_sql, description, node_status, gauges, is_instance_level, storage_name)
VALUES (
  'index_usage',
  jsonb_build_object('14', $sql$select /* pgwatch_generated */
  (extract(epoch from now()) * 1e9)::int8 as epoch_ns,
  quote_ident(s.schemaname) || '.' || quote_ident(s.indexrelname) as tag_index_full_name,
  quote_ident(s.schemaname) || '.' || quote_ident(s.relname) as tag_table_full_name,
  s.indexrelname::text as tag_index_name,
  coalesce(s.idx_scan, 0) as idx_scan,
  pg_relation_size(s.indexrelid) as index_size_b,
  case when i.indisprimary then 1 else 0 end as is_pk_int,
  case when i.indisunique or i.indisexclusion then 1 else 0 end as is_uq_or_exc
from pg_stat_user_indexes s
join pg_index i on i.indexrelid = s.indexrelid
where not s.schemaname like 'pg\_temp%'
  and not exists (select from pg_locks l
                  where l.relation in (s.relid, s.indexrelid) and l.mode = 'AccessExclusiveLock')$sql$),
  '',                                      -- init_sql (NULL breaks pgwatch)
  'idx_scan and size of every user index (index_stats only returns the top ~300). Used by the 7. Index Usage dashboard.',
  '',                                      -- node_status
  ARRAY['index_size_b','is_pk_int','is_uq_or_exc']::text[],
  false,
  ''                                       -- storage_name: own table, index_usage
)
ON CONFLICT (name) DO UPDATE
SET sqls = EXCLUDED.sqls, init_sql = EXCLUDED.init_sql, description = EXCLUDED.description,
    node_status = EXCLUDED.node_status, gauges = EXCLUDED.gauges,
    is_instance_level = EXCLUDED.is_instance_level, storage_name = EXCLUDED.storage_name;

UPDATE pgwatch.preset
SET metrics = metrics || '{"index_usage": 3600}'::jsonb
WHERE name IN ('aurora', 'rds') AND NOT metrics ? 'index_usage';
