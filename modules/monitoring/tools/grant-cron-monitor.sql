-- Leitura dos jobs pelo pgwatch, para o dashboard "9. Falhas e jobs instáveis".
--
-- O pg_cron fica num database separado; cada cliente tem um ETL que copia o cron.job_run_details para
-- public.cron_job_run_details no banco do cliente (o mesmo que o pgwatch monitora). A métrica
-- cron_job_runs lê essa cópia. Basta liberar a leitura para a role pgwatch, uma vez por cliente, com o
-- dono da tabela (ou o master):

GRANT SELECT ON public.cron_job_run_details TO pgwatch;

-- Conferência (deve listar as execuções da última hora):
--   SET ROLE pgwatch;
--   SELECT jobid, status, start_time FROM public.cron_job_run_details
--   WHERE start_time >= now() - interval '1 hour' ORDER BY start_time DESC LIMIT 10;
--   RESET ROLE;
