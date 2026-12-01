"""Gera 9-jobs-failures.json (dashboard "9. Falhas e jobs instáveis"), usado na revisão mensal de riscos.

Uso: python3 modules/monitoring/tools/build_jobs_dash.py modules/monitoring/dashboards/

Lê a métrica cron_job_runs do pgwatch (pgwatch/cron_job_runs.sql), que coleta as execuções dos jobs do
pg_cron da cópia public.cron_job_run_details de cada cliente (feita por um ETL, porque o pg_cron roda num
database separado). A role pgwatch precisa de SELECT nela (tools/grant-cron-monitor.sql). Junta todos os
clientes e mostra três problemas:

  Falhas recorrentes   jobs com execução que falhou no período, quantas vezes, em quantos dias e o último erro.
  Duração instável     jobs cuja maior duração passou de UNSTABLE_FACTOR x a duração típica (mediana das
                       médias por hora) e de UNSTABLE_MIN_S segundos.
  Jobs parados         jobs que não rodam há mais de 2x o intervalo típico entre execuções + 2 h, ou que
                       rodaram nos últimos 40 dias mas não no período. A cópia não tem o cron.job (agenda,
                       ativo), então um job desativado de propósito também aparece aqui.

Na tabela cron_job_runs cada hora de cada job aparece em até 3 coletas; as queries ficam só com a mais
recente (DISTINCT ON).
"""
import json, os, sys

OUT_DIR = sys.argv[1]
DS = {"name": "pgwatch-metrics"}
TZ = "America/Sao_Paulo"
UNSTABLE_FACTOR = 3   # maior duração >= 3x a típica
UNSTABLE_MIN_S = 60   # e >= 60 s (abaixo disso a variação não pesa)
MIN_HOURS = 5         # horas com execução para calcular a duração típica
ETL_WARN_H = 3        # cópia sem execução nova há 3 h: laranja (pior cliente)
ETL_LATE_H = 24       # há 24 h: vermelho

# Mesma paleta do dashboard 8 (tools/build_table_growth_dash.py): cor principal do escudo de cada clube.
# "tabela": fundo da célula; "grafico": cor da série (clubes pretos viram cinza no fundo escuro).
CLIENTS = {
    "BARCELONA PROD":  {"tabela": "#FFD100", "grafico": "#FFD100"},
    "BOTAFOGO PROD":   {"tabela": "#000000", "grafico": "#BFBFBF"},
    "FLAMENGO PROD":   {"tabela": "#C8102E", "grafico": "#C8102E"},
    "FLUMINENSE PROD": {"tabela": "#7A1F3D", "grafico": "#A3294F"},
    "SPFC PROD":       {"tabela": "#FFFFFF", "grafico": "#FFFFFF"},
    "VASCO SE PROD":   {"tabela": "#000000", "grafico": "#6E6E6E"},
    "VASCO ST PROD":   {"tabela": "#000000", "grafico": "#6E6E6E"},
}
GREEN, ORANGE, RED, GREY = "#56A64B", "#FF9830", "#E02F44", "#2C3235"


def query(sql, ref="A", fmt="table"):
    return {"kind": "PanelQuery", "spec": {"query": {"kind": "DataQuery", "group": "grafana-postgresql-datasource",
            "version": "v0", "datasource": DS, "spec": {"format": fmt, "rawQuery": True, "rawSql": sql, "editorMode": "code"}},
            "refId": ref, "hidden": False}}


def panel(pid, title, desc, queries, viz):
    return {"kind": "Panel", "spec": {"id": pid, "title": title, "description": desc, "links": [],
            "data": {"kind": "QueryGroup", "spec": {"queries": queries, "transformations": [], "queryOptions": {}}},
            "vizConfig": viz}}


def override(matcher, props, kind="byName"):
    return {"matcher": {"id": kind, "options": matcher}, "properties": [{"id": k, "value": v} for k, v in props]}


def steps(*pairs):
    return {"mode": "absolute", "steps": [{"value": v, "color": c} for v, c in pairs]}


# ---- SQL ---------------------------------------------------------------------------------------------
# snap: última versão de cada linha (cliente, job, hora) coletada no período.
# jobs: última execução de cada job (últimos 40 dias); "visto" = apareceu na última coleta do cliente.
# etl: última execução copiada por cliente, para saber se o ETL da cópia está em dia.
# hours: execuções por job e hora dentro do período.
# fail / unstable / stopped: os três problemas do dashboard.
CTE = f"""with snap as (
  select distinct on (dbname, tag_data->>'jobid', tag_data->>'hour')
         dbname, tag_data->>'jobid' as jobid, tag_data->>'hour' as hour_tag, data, time
  from cron_job_runs
  where dbname = any(array[$dbname]::text[])  -- sem cliente na lista não quebra a query
    and time >= $__timeFrom()::timestamptz - interval '4 hours'
    and time <= $__timeTo()::timestamptz + interval '10 minutes'  -- folga: o fim do período é calculado antes da query
  order by dbname, tag_data->>'jobid', tag_data->>'hour', time desc
), jobs as (
  select s.dbname, s.jobid,
         s.data->>'jobname' as job,
         to_timestamp((s.data->>'last_start_s')::float8) as last_start,
         s.time >= max(s.time) over (partition by s.dbname) - interval '2 hours' as visto
  from snap s
  where s.hour_tag = 'atual'
), hours as (
  select s.dbname, s.jobid, s.hour_tag::timestamptz as hour,
         (s.data->>'runs')::int8 as runs,
         (s.data->>'failed')::int8 as failed,
         (s.data->>'done')::int8 as done,
         (s.data->>'total_s')::float8 as total_s,
         (s.data->>'max_s')::float8 as max_s,
         to_timestamp((s.data->>'last_failure_s')::float8) as last_failure,
         s.data->>'last_error' as last_error
  from snap s
  where s.hour_tag <> 'atual'
    and s.hour_tag::timestamptz >= $__timeFrom()
    and s.hour_tag::timestamptz <  $__timeTo()
), fail as (
  select h.dbname, h.jobid,
         sum(h.failed) as failed,
         sum(h.runs) as runs,
         sum(h.done) as done,
         count(distinct (h.hour at time zone '{TZ}')::date) filter (where h.failed > 0) as fail_days,
         max(h.last_failure) as last_failure,
         (array_agg(h.last_error order by h.last_failure desc nulls last) filter (where h.failed > 0))[1] as last_error
  from hours h
  group by 1, 2
), unstable as (
  select h.dbname, h.jobid,
         percentile_cont(0.5) within group (order by h.total_s / h.done) as typical_s,
         max(h.max_s) as peak_s,
         (array_agg(h.hour order by h.max_s desc nulls last))[1] as peak_hour,
         sum(h.done) as runs
  from hours h
  where h.done > 0
  group by 1, 2
  having count(*) >= {MIN_HOURS}
     and max(h.max_s) >= {UNSTABLE_MIN_S}
     and max(h.max_s) >= {UNSTABLE_FACTOR} * percentile_cont(0.5) within group (order by h.total_s / h.done)
), gaps as (
  select h.dbname, h.jobid,
         extract(epoch from h.hour - lag(h.hour) over (partition by h.dbname, h.jobid order by h.hour)) / 3600 as gap_h
  from hours h
  where h.runs > 0
), typical_gap as (
  select dbname, jobid, percentile_cont(0.5) within group (order by gap_h) as gap_h, count(*) as n
  from gaps
  where gap_h is not null
  group by 1, 2
), last_run as (
  select dbname, jobid, max(hour) as last_hour
  from hours
  where runs > 0
  group by 1, 2
), stopped as (
  select j.dbname, j.jobid, j.job,
         greatest(j.last_start, lr.last_hour) as last_run,
         t.gap_h,
         extract(epoch from $__timeTo()::timestamptz - greatest(j.last_start, lr.last_hour)) / 3600 as idle_h,
         case when j.last_start < $__timeFrom() then 'Sem execução no período' else 'Atrasado' end as situacao
  from jobs j
  left join typical_gap t on t.dbname = j.dbname and t.jobid = j.jobid
  left join last_run lr on lr.dbname = j.dbname and lr.jobid = j.jobid
  where j.visto
    and (j.last_start < $__timeFrom()  -- última execução vem da linha "atual" (lida na origem), não do histórico coletado
         or (t.n >= 2
             and $__timeTo()::timestamptz - greatest(j.last_start, lr.last_hour) > make_interval(secs => (2 * t.gap_h + 2) * 3600)))
), etl as (
  select dbname, max(last_start) as last_copied
  from jobs
  where visto
  group by 1
), names as (
  select dbname, jobid, job from jobs
)"""

SQL_STATS = CTE + """
select (select count(*) from jobs where visto) as monitored,
       (select count(*) from fail where failed > 0) as jobs_failed,
       (select coalesce(sum(failed), 0) from fail) as failed_runs,
       (select round(100 * (1 - sum(failed)::numeric / nullif(sum(done), 0)), 2) from fail) as success_pct,
       (select count(*) from unstable) as jobs_unstable,
       (select count(*) from stopped) as jobs_stopped,
       (select round((extract(epoch from $__timeTo()::timestamptz - min(last_copied)) / 3600)::numeric, 1) from etl) as etl_lag_h"""

SQL_FAILED = CTE + """
select f.dbname as client,
       coalesce(n.job, 'job ' || f.jobid) as job,
       f.failed,
       f.runs,
       round(100.0 * f.failed / nullif(f.done, 0), 1) as fail_pct,
       f.fail_days,
       f.last_failure,
       f.last_error
from fail f
left join names n on n.dbname = f.dbname and n.jobid = f.jobid
where f.failed > 0
order by f.fail_days desc, f.failed desc"""

SQL_FAILED_DAILY = CTE + f"""
select ((h.hour at time zone '{TZ}')::date::timestamp at time zone '{TZ}') as time,
       h.dbname as metric,
       sum(h.failed) as value
from hours h
where h.failed > 0
group by 1, 2
order by 1"""

SQL_UNSTABLE = CTE + """
select u.dbname as client,
       coalesce(n.job, 'job ' || u.jobid) as job,
       u.typical_s,
       u.peak_s,
       round((u.peak_s / nullif(u.typical_s, 0))::numeric, 1) as times_typical,
       u.peak_hour,
       u.runs
from unstable u
left join names n on n.dbname = u.dbname and n.jobid = u.jobid
order by u.peak_s / nullif(u.typical_s, 0) desc nulls first"""

SQL_UNSTABLE_SERIES = CTE + """
select h.hour as time,
       h.dbname || ' · ' || coalesce(n.job, 'job ' || h.jobid) as metric,
       h.max_s as value
from hours h
join unstable u on u.dbname = h.dbname and u.jobid = h.jobid
left join names n on n.dbname = h.dbname and n.jobid = h.jobid
where h.done > 0
order by 1"""

SQL_STOPPED = CTE + """
select s.dbname as client,
       coalesce(s.job, 'job ' || s.jobid) as job,
       s.situacao,
       s.last_run,
       round(s.gap_h::numeric, 1) as gap_h,
       round(s.idle_h::numeric, 1) as idle_h
from stopped s
order by s.situacao, s.idle_h desc nulls first"""

# ---- visual ------------------------------------------------------------------------------------------
client_mappings = [{"type": "value", "options": {name: {"color": c["tabela"], "index": i}
                                                 for i, (name, c) in enumerate(CLIENTS.items())}}]
client_col = override("client", [("displayName", "Cliente"), ("custom.width", 160), ("mappings", client_mappings),
                                  ("custom.cellOptions", {"type": "color-background", "mode": "basic", "applyToRow": False})])
job_col = override("job", [("displayName", "Job"), ("custom.minWidth", 220), ("custom.inspect", True)])


def table_viz(overrides, empty):
    return {"kind": "VizConfig", "group": "table", "version": "12.3.4", "spec": {
        "options": {"cellHeight": "md", "showHeader": True, "enablePagination": False,
                    "footer": {"show": False, "reducer": ["sum"], "countRows": False, "fields": ""}},
        "fieldConfig": {"defaults": {"noValue": empty, "decimals": 1,
                                     "custom": {"align": "auto", "cellOptions": {"type": "auto"}, "inspect": False, "filterable": True}},
                        "overrides": [client_col, job_col] + overrides}}}


def ts_viz(bars, overrides, unit, empty):
    return {"kind": "VizConfig", "group": "timeseries", "version": "12.3.4", "spec": {
        "options": {"legend": {"calcs": [], "displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc", "hideZeros": True}},
        "fieldConfig": {"defaults": {"unit": unit, "noValue": empty, "color": {"mode": "palette-classic-by-name"},
                                     "custom": {"drawStyle": "bars" if bars else "line", "lineInterpolation": "smooth",
                                                "lineWidth": 1 if bars else 2, "fillOpacity": 85 if bars else 8,
                                                "gradientMode": "none" if bars else "opacity", "barAlignment": 0,
                                                "showPoints": "never" if bars else "auto", "spanNulls": False,
                                                "stacking": {"mode": "normal" if bars else "none", "group": "A"},
                                                "axisPlacement": "auto", "axisSoftMin": 0,
                                                "axisBorderShow": False, "axisGridShow": True}},
                        "overrides": overrides}}}


series_by_client = [override(name, [("color", {"mode": "fixed", "fixedColor": c["grafico"]})]) for name, c in CLIENTS.items()]
series_by_client_prefix = [override(f"^{name} · .*", [("color", {"mode": "fixed", "fixedColor": c["grafico"]})], "byRegexp")
                           for name, c in CLIENTS.items()]

# Cada card é um painel: sem dado (coleta parada, métrica ainda não criada) cada um mostra "—" em cinza,
# em vez de o Grafana juntar tudo num card só. O nome fica no título, que aparece mesmo sem dado. Verde só quando a consulta rodou e voltou 0.
def stat_viz(field, thresholds, unit="short", decimals=0):
    return {"kind": "VizConfig", "group": "stat", "version": "12.3.4", "spec": {
        "options": {"reduceOptions": {"values": False, "calcs": ["lastNotNull"], "fields": f"/^{field}$/"},
                    "orientation": "auto", "textMode": "value", "wideLayout": True,
                    "colorMode": "background_solid", "graphMode": "none", "justifyMode": "center", "showPercentChange": False},
        "fieldConfig": {"defaults": {"decimals": decimals, "unit": unit, "noValue": "—",
                                     "color": {"mode": "thresholds"}, "thresholds": thresholds},
                        "overrides": []}}}


ok_when_zero = steps((None, GREY), (0, GREEN), (1, RED))
STATS = [  # (campo, nome, thresholds, unidade, casas, largura)
    ("monitored", "Jobs monitorados", steps((None, GREY)), "short", 0, 4),
    ("jobs_failed", "Jobs com falha", ok_when_zero, "short", 0, 3),
    ("failed_runs", "Execuções com falha", ok_when_zero, "short", 0, 4),
    ("success_pct", "Taxa de sucesso", steps((None, GREY), (0, RED), (95, ORANGE), (99.5, GREEN)), "percent", 2, 3),
    ("jobs_unstable", "Duração instável", steps((None, GREY), (0, GREEN), (1, ORANGE)), "short", 0, 3),
    ("jobs_stopped", "Jobs parados", ok_when_zero, "short", 0, 3),
    ("etl_lag_h", "Cópia do ETL atualizada há", steps((None, GREY), (0, GREEN), (ETL_WARN_H, ORANGE), (ETL_LATE_H, RED)), "h", 1, 4),
]
STAT_DESC = {
    "monitored": "Jobs vistos na última coleta de cada cliente.",
    "jobs_failed": "Jobs com pelo menos uma execução failed no período.",
    "failed_runs": "Total de execuções com status failed no período.",
    "success_pct": "Execuções concluídas com sucesso sobre o total concluído no período.",
    "jobs_unstable": f"Jobs cuja maior duração passou de {UNSTABLE_FACTOR}× a típica (e de {UNSTABLE_MIN_S} s).",
    "jobs_stopped": "Jobs atrasados ou sem execução no período.",
    "etl_lag_h": "Horas desde a execução mais recente copiada, no cliente mais atrasado.",
}

EMPTY = "Sem dados no período"

failed_viz = table_viz([
    override("failed", [("displayName", "Falhas"), ("decimals", 0), ("custom.width", 90),
                        ("custom.cellOptions", {"type": "color-text"}), ("color", {"mode": "fixed", "fixedColor": RED})]),
    override("runs", [("displayName", "Execuções"), ("decimals", 0), ("custom.width", 100)]),
    override("fail_pct", [("displayName", "% de falha"), ("unit", "percent"), ("min", 0), ("max", 100), ("custom.width", 170),
                          ("color", {"mode": "continuous-YlRd"}),
                          ("custom.cellOptions", {"type": "gauge", "mode": "gradient", "valueDisplayMode": "text"})]),
    override("fail_days", [("displayName", "Dias com falha"), ("decimals", 0), ("custom.width", 120),
                           ("custom.cellOptions", {"type": "color-background", "mode": "basic"}),
                           ("color", {"mode": "thresholds"}), ("thresholds", steps((None, ORANGE), (3, RED)))]),
    override("last_failure", [("displayName", "Última falha"), ("unit", "dateTimeFromNow"), ("custom.width", 130)]),
    override("last_error", [("displayName", "Último erro"), ("custom.minWidth", 260), ("custom.inspect", True)]),
], EMPTY)

unstable_viz = table_viz([
    override("typical_s", [("displayName", "Duração típica"), ("unit", "s"), ("custom.width", 130)]),
    override("peak_s", [("displayName", "Maior duração"), ("unit", "s"), ("custom.width", 130),
                        ("custom.cellOptions", {"type": "color-text"}), ("color", {"mode": "fixed", "fixedColor": ORANGE})]),
    override("times_typical", [("displayName", "Vezes a típica"), ("unit", "suffix:×"), ("custom.width", 130),
                               ("custom.cellOptions", {"type": "color-text"}), ("color", {"mode": "thresholds"}),
                               ("thresholds", steps((None, ORANGE), (10, RED)))]),
    override("peak_hour", [("displayName", "Quando"), ("unit", "dateTimeFromNow"), ("custom.width", 130)]),
    override("runs", [("displayName", "Execuções"), ("decimals", 0), ("custom.width", 100)]),
], EMPTY)

stopped_viz = table_viz([
    override("situacao", [("displayName", "Situação"), ("custom.width", 200),
                          ("mappings", [{"type": "value", "options": {
                              "Atrasado": {"color": RED, "index": 0},
                              "Sem execução no período": {"color": ORANGE, "index": 1}}}]),
                          ("custom.cellOptions", {"type": "color-background", "mode": "basic"})]),
    override("last_run", [("displayName", "Última execução"), ("unit", "dateTimeFromNow"), ("custom.width", 150),
                          ("noValue", "—")]),
    override("gap_h", [("displayName", "Costuma rodar a cada"), ("unit", "h"), ("custom.width", 170), ("noValue", "—")]),
    override("idle_h", [("displayName", "Sem rodar há"), ("unit", "h"), ("custom.width", 130), ("noValue", "—"),
                        ("custom.cellOptions", {"type": "color-text"}), ("color", {"mode": "fixed", "fixedColor": RED})]),
], EMPTY)

about = ("**O que mostra:** os jobs do `pg_cron` de todos os clientes que falharam, que demoraram muito mais que o normal "
         "ou que pararam de rodar no período (últimos 30 dias por padrão). Verde nos cards = nada a olhar; cinza com \"—\" = sem dados (coleta parada ou cliente sem a métrica).\n\n"
         "**Falhas recorrentes:** jobs com pelo menos uma execução com status *failed*. *Dias com falha* mostra se é algo "
         "pontual (1 dia) ou recorrente (3 dias ou mais, em vermelho). Passe o mouse em *Último erro* para ver a mensagem inteira.\n\n"
         f"**Duração instável:** a duração típica é a mediana das durações médias por hora. O job aparece quando a maior "
         f"duração passou de {UNSTABLE_FACTOR}× a típica e de {UNSTABLE_MIN_S} s. Precisa de pelo menos {MIN_HOURS} horas com execução.\n\n"
         "**Jobs parados:** jobs que não rodam há mais de 2× o intervalo de costume + 2 h (*Atrasado*), ou que rodaram nos "
         "últimos 40 dias mas não no período (*Sem execução no período*; jobs mensais podem aparecer aqui). Um job desativado de "
         "propósito também aparece, porque a cópia não tem o `cron.job`.\n\n"
         "**Cópia do ETL atualizada há:** horas desde a execução mais recente copiada, no cliente mais atrasado. Se estiver "
         "vermelho, o problema pode ser o ETL e não os jobs.\n\n"
         "**Job:** nome do procedimento que o comando chama (ex.: `job.split_base_log`); o comando inteiro não é guardado.\n\n"
         "Dados: métrica `cron_job_runs` do pgwatch, coletada a cada 1 h da cópia `public.cron_job_run_details` de cada cliente "
         "(o pg_cron roda num database separado). A role `pgwatch` precisa de SELECT nela (`tools/grant-cron-monitor.sql`); "
         "cliente sem a tabela ou sem o GRANT não aparece.")
text_viz = {"kind": "VizConfig", "group": "text", "version": "12.3.4", "spec": {
    "options": {"mode": "markdown", "content": about, "code": {"language": "plaintext", "showLineNumbers": False, "showMiniMap": False}},
    "fieldConfig": {"defaults": {}, "overrides": []}}}

elements = {
    "panel-2": panel(2, "Jobs que falharam", "Jobs com pelo menos uma execução com status failed no período, dos mais recorrentes para os menos.",
                     [query(SQL_FAILED)], failed_viz),
    "panel-3": panel(3, "Falhas por dia", "Execuções com falha por dia, empilhadas por cliente.",
                     [query(SQL_FAILED_DAILY, fmt="time_series")],
                     ts_viz(True, series_by_client, "short", EMPTY)),
    "panel-4": panel(4, "Jobs com duração fora do normal",
                     f"Maior duração acima de {UNSTABLE_FACTOR}× a duração típica do próprio job (e de {UNSTABLE_MIN_S} s).",
                     [query(SQL_UNSTABLE)], unstable_viz),
    "panel-5": panel(5, "Maior duração por hora", "Maior duração de cada hora, só dos jobs com duração fora do normal (cliente · job).",
                     [query(SQL_UNSTABLE_SERIES, fmt="time_series")],
                     ts_viz(False, series_by_client_prefix, "s", EMPTY)),
    "panel-6": panel(6, "Jobs que pararam de rodar",
                     "Jobs atrasados em relação ao próprio intervalo de execução, ou sem nenhuma execução no período.",
                     [query(SQL_STOPPED)], stopped_viz),
    "panel-7": panel(7, "", "", [], text_viz),
}
stat_items, x = [], 0
for i, (field, name, th, unit, dec, w) in enumerate(STATS):
    key = f"panel-{11 + i}"
    elements[key] = panel(11 + i, name, STAT_DESC[field], [query(SQL_STATS)], stat_viz(field, th, unit, dec))
    stat_items.append((key, x, 0, w, 5))
    x += w
assert x == 24


def grid(items):
    return {"kind": "GridLayout", "spec": {"items": [
        {"kind": "GridLayoutItem", "spec": {"x": x, "y": y, "width": w, "height": h, "element": {"kind": "ElementReference", "name": n}}}
        for n, x, y, w, h in items]}}


def row(title, items, collapse=False):
    return {"kind": "RowsLayoutRow", "spec": {"title": title, "collapse": collapse, "layout": grid(items)}}


dash = {"apiVersion": "dashboard.grafana.app/v2", "kind": "Dashboard", "metadata": {"name": "jobs-failures"},
  "spec": {
    "annotations": [{"kind": "AnnotationQuery", "spec": {"query": {"kind": "DataQuery", "group": "datasource", "version": "v0",
                     "datasource": {"name": "grafana"}, "spec": {}}, "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
                     "name": "Annotations & Alerts", "builtIn": True, "legacyOptions": {"type": "dashboard"}}}],
    "cursorSync": "Crosshair",
    "description": "Jobs do pg_cron de todos os clientes que falharam, que demoraram muito mais que o normal ou que pararam de rodar. Métrica cron_job_runs do pgwatch.",
    "editable": True, "links": [], "liveNow": False, "preload": False, "tags": ["pgwatch", "feng"],
    "timeSettings": {"timezone": "browser", "from": "now-30d", "to": "now", "autoRefresh": "",
                     "autoRefreshIntervals": ["1h", "6h", "1d"], "hideTimepicker": False, "fiscalYearStartMonth": 0},
    "title": "9. Falhas e jobs instáveis",
    "variables": [{"kind": "QueryVariable", "spec": {
        "name": "dbname", "current": {"text": ["All"], "value": ["$__all"]}, "label": "Cliente",
        "description": "Clientes incluídos (todos por padrão). Só aparecem clientes com a cópia public.cron_job_run_details liberada para o pgwatch.",
        "hide": "dontHide", "refresh": "onDashboardLoad", "skipUrlSync": False,
        "query": {"kind": "DataQuery", "group": "grafana-postgresql-datasource", "version": "v0", "datasource": DS,
                  "spec": {"__legacyStringValue": "SELECT DISTINCT dbname FROM admin.all_distinct_dbname_metrics WHERE metric = 'cron_job_runs' ORDER BY 1;"}},
        "regex": "", "sort": "disabled", "definition": "", "options": [], "multi": True, "includeAll": True, "allowCustomValue": True}}],
    "elements": elements,
    "layout": {"kind": "RowsLayout", "spec": {"rows": [
        row("Visão geral", stat_items),
        row("Falhas recorrentes", [("panel-2", 0, 0, 24, 8), ("panel-3", 0, 8, 24, 7)]),
        row("Duração instável", [("panel-4", 0, 0, 24, 7), ("panel-5", 0, 7, 24, 7)]),
        row("Jobs parados", [("panel-6", 0, 0, 24, 8)]),
        row("Como ler", [("panel-7", 0, 0, 24, 8)], collapse=True),
    ]}}}}

NAME = "9-jobs-failures.json"
with open(os.path.join(OUT_DIR, NAME), "w", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps(dash, indent=2, ensure_ascii=False) + "\n")
print("ok", NAME)
