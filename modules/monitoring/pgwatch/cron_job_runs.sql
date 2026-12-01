-- cron_job_runs: execuções dos jobs do pg_cron, para o dashboard "9. Falhas e jobs instáveis".
--
-- O pg_cron roda num database separado; cada cliente tem um ETL que copia o cron.job_run_details para
-- public.cron_job_run_details no banco do cliente. A métrica lê essa cópia (sem RLS), então a role pgwatch
-- só precisa de SELECT nela (tools/grant-cron-monitor.sql). Numa fonte sem a tabela ou sem o GRANT a
-- coleta falha e o pgwatch registra o erro no log; as outras métricas seguem normais.
--
-- Cada coleta (a cada 1 h) manda as últimas 3 horas por job: uma linha por job e hora (tag hour) e uma
-- linha "atual" por job com a última execução dos últimos 40 dias. As horas se repetem entre coletas de
-- propósito: uma coleta perdida não abre buraco, e o dashboard fica só com a mais recente.
-- As duas leituras usam o índice de start_time. O job é identificado pelo procedimento que o comando
-- chama (ex.: job.split_base_log); o comando inteiro não vai para o banco de métricas, porque pode ter
-- credenciais. O erro vai cortado em 200 caracteres.
-- Idempotente: aplicado pelo serviço pgwatch-init a cada `docker compose up`.

INSERT INTO pgwatch.metric (name, sqls, init_sql, description, node_status, gauges, is_instance_level, storage_name)
VALUES (
  'cron_job_runs',
  jsonb_build_object('14', $sql$select /* pgwatch_generated */
  (extract(epoch from now()) * 1e9)::int8 as epoch_ns,
  x.jobid::text as tag_jobid,
  x.tag_hour,
  x.jobname,
  x.runs, x.failed, x.succeeded, x.running, x.done,
  x.total_s, x.max_s, x.min_s,
  x.last_start_s, x.last_failure_s, x.last_error
from (
  with recent as (
    select d.jobid, d.status, d.return_message, d.start_time, d.end_time
    from public.cron_job_run_details d
    where d.start_time >= date_trunc('hour', now()) - interval '3 hours'
  ), per_hour as (
    select r.jobid,
           to_char(date_trunc('hour', r.start_time) at time zone 'UTC', 'YYYY-MM-DD"T"HH24":00:00Z"') as tag_hour,
           count(*) as runs,
           count(*) filter (where r.status = 'failed') as failed,
           count(*) filter (where r.status = 'succeeded') as succeeded,
           count(*) filter (where r.status not in ('failed', 'succeeded')) as running,
           count(r.end_time) as done,
           sum(extract(epoch from r.end_time - r.start_time))::float8 as total_s,
           max(extract(epoch from r.end_time - r.start_time))::float8 as max_s,
           min(extract(epoch from r.end_time - r.start_time))::float8 as min_s,
           extract(epoch from max(r.start_time))::int8 as last_start_s,
           extract(epoch from max(r.start_time) filter (where r.status = 'failed'))::int8 as last_failure_s,
           (array_agg(left(r.return_message, 200) order by r.start_time desc) filter (where r.status = 'failed'))[1] as last_error
    from recent r
    group by 1, 2
  ), jobs as (
    select d.jobid,
           extract(epoch from max(d.start_time))::int8 as last_start_s,
           (array_agg(d.command order by d.start_time desc))[1] as command
    from public.cron_job_run_details d
    where d.start_time >= now() - interval '40 days'
    group by 1
  ), named as (
    select j.jobid, j.last_start_s,
           coalesce((regexp_match(j.command, '(?:call|select|perform)\s+([A-Za-z_][\w.]*)\s*\(', 'i'))[1],
                    'job ' || j.jobid) as jobname
    from jobs j
  )
  select h.jobid, h.tag_hour, n.jobname, h.runs, h.failed, h.succeeded, h.running, h.done,
         h.total_s, h.max_s, h.min_s, h.last_start_s, h.last_failure_s, h.last_error
  from per_hour h
  join named n on n.jobid = h.jobid
  union all
  select n.jobid, 'atual', n.jobname, null, null, null, null, null,
         null, null, null, n.last_start_s, null, null
  from named n
) x$sql$),
  '',                                      -- init_sql (NULL breaks pgwatch)
  'pg_cron job runs per hour and last run of each job, read from the ETL copy public.cron_job_run_details. Used by the 9. Falhas e jobs instáveis dashboard.',
  '',                                      -- node_status
  ARRAY['runs','failed','succeeded','running','done','total_s','max_s','min_s','last_start_s','last_failure_s']::text[],
  false,
  ''                                       -- storage_name: own table, cron_job_runs
)
ON CONFLICT (name) DO UPDATE
SET sqls = EXCLUDED.sqls, init_sql = EXCLUDED.init_sql, description = EXCLUDED.description,
    node_status = EXCLUDED.node_status, gauges = EXCLUDED.gauges,
    is_instance_level = EXCLUDED.is_instance_level, storage_name = EXCLUDED.storage_name;

UPDATE pgwatch.preset
SET metrics = metrics || '{"cron_job_runs": 3600}'::jsonb
WHERE name IN ('aurora', 'rds') AND NOT metrics ? 'cron_job_runs';
