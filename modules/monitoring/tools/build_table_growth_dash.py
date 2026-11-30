"""Gera 8-table-growth-anomalies.json (dashboard "8. Crescimento anormal de tabelas"), usado na revisão mensal.

Uso: python3 modules/monitoring/tools/build_table_growth_dash.py modules/monitoring/dashboards/

Junta todos os clientes e lista TODOS os casos de crescimento anormal de tabela do período (últimos 30
dias por padrão), com o cliente de cada um. Critério fixo: maior ganho em um dia >= FACTOR x o ganho
diário normal da tabela e >= MIN_JUMP_MB. Nada é gravado: o banco de métricas guarda 40 dias de table_stats.

Performance: o table_stats recebe ~280 coletas por banco por dia (uma a cada ~5 min, 300 tabelas cada).
Só a ÚLTIMA coleta de cada dia é lida: para cada banco e dia, o max(time) sai do índice (dbname, time) e
só as 300 linhas dessa coleta são buscadas. Ler todas as coletas de 30 dias de todos os clientes
(~17 milhões de linhas) levava mais de 30 s; assim leva cerca de 1 s.
"""
import json, os, sys

OUT_DIR = sys.argv[1]
DS = {"name": "pgwatch-metrics"}
TZ = "America/Sao_Paulo"
FACTOR = 3         # quantas vezes o ganho normal conta como anormal
MIN_JUMP_MB = 10   # piso fixo: abaixo disso o salto é ruído (tabelas pequenas "crescem 10x" com poucos kB)

# Cor de cada cliente (nome da fonte no pgwatch), pela cor principal do escudo.
# "tabela": fundo da célula (o Grafana escolhe texto claro ou escuro). "grafico": cor da série; clubes
# pretos ganham um cinza nos gráficos, porque preto some no fundo escuro do Grafana.
# Fonte nova que não estiver aqui aparece com a cor padrão.
CLIENTS = {
    "BARCELONA PROD":  {"tabela": "#FFD100", "grafico": "#FFD100"},   # Barcelona SC: amarelo
    "BOTAFOGO PROD":   {"tabela": "#000000", "grafico": "#BFBFBF"},   # Botafogo: preto e branco
    "FLAMENGO PROD":   {"tabela": "#C8102E", "grafico": "#C8102E"},   # Flamengo: vermelho e preto
    "FLUMINENSE PROD": {"tabela": "#7A1F3D", "grafico": "#A3294F"},   # Fluminense: grená
    "SPFC PROD":       {"tabela": "#FFFFFF", "grafico": "#FFFFFF"},   # São Paulo: escudo branco
    "VASCO SE PROD":   {"tabela": "#000000", "grafico": "#6E6E6E"},   # Vasco: preto, faixa branca
    "VASCO ST PROD":   {"tabela": "#000000", "grafico": "#6E6E6E"},
}


def query(sql, ref="A", fmt="time_series"):
    return {"kind": "PanelQuery", "spec": {"query": {"kind": "DataQuery", "group": "grafana-postgresql-datasource",
            "version": "v0", "datasource": DS, "spec": {"format": fmt, "rawQuery": True, "rawSql": sql, "editorMode": "code"}},
            "refId": ref, "hidden": False}}


def panel(pid, title, desc, queries, viz):
    return {"kind": "Panel", "spec": {"id": pid, "title": title, "description": desc, "links": [],
            "data": {"kind": "QueryGroup", "spec": {"queries": queries, "transformations": [], "queryOptions": {}}},
            "vizConfig": viz}}


def override(matcher, props, kind="byName"):
    return {"matcher": {"id": kind, "options": matcher}, "properties": [{"id": k, "value": v} for k, v in props]}


def qvar(name, label, sql, description):
    # multivalor com Todos: todos os clientes por padrão, um ou alguns quando escolhidos
    return {"kind": "QueryVariable", "spec": {"name": name, "current": {"text": ["All"], "value": ["$__all"]}, "label": label,
            "description": description, "hide": "dontHide", "refresh": "onDashboardLoad", "skipUrlSync": False,
            "query": {"kind": "DataQuery", "group": "grafana-postgresql-datasource", "version": "v0", "datasource": DS,
                      "spec": {"__legacyStringValue": sql}},
            "regex": "", "sort": "disabled", "definition": "", "options": [], "multi": True, "includeAll": True,
            "allowCustomValue": True}}


def cte():
    """SQL comum aos painéis.

    days: cada dia local do período escolhido.
    snap: para cada cliente e dia, o horário da última coleta do dia (índice dbname, time).
    daily: tamanho total (tabela + índices + toast) de cada tabela nessa coleta.
    delta: bytes ganhos por dia; se faltam dias, o ganho é dividido pelo intervalo.
    agg: typical_b = mediana dos ganhos diários da tabela no período = o "normal" dela.
    flagged: maior ganho >= MIN_JUMP_MB e >= FACTOR x normal; pelo menos 7 dias de dados;
             todos os casos dos clientes escolhidos.
    """
    return f"""with days as (
  select d::date as day
  from generate_series(($__timeFrom()::timestamptz at time zone '{TZ}')::date,
                       ($__timeTo()::timestamptz at time zone '{TZ}')::date, interval '1 day') d
), snap as (
  select s.dbname, days.day, t.max_time
  from unnest(array[$dbname]::text[]) s(dbname)
  cross join days
  cross join lateral (
    select max(time) as max_time from table_stats
    where dbname = s.dbname
      and time >= days.day::timestamp at time zone '{TZ}'
      and time <  (days.day + 1)::timestamp at time zone '{TZ}'
  ) t
  where t.max_time is not null
), daily as (
  select st.dbname, sn.day, st.tag_data->>'table_full_name' as table_full_name,
         (st.data->>'total_relation_size_b')::int8 as size_b
  from snap sn
  join table_stats st on st.dbname = sn.dbname and st.time = sn.max_time
), delta as (
  select dbname, table_full_name, day, size_b,
         (size_b - lag(size_b) over w)::float8 / nullif(day - lag(day) over w, 0) as delta_b
  from daily
  window w as (partition by dbname, table_full_name order by day)
), agg as (
  select dbname, table_full_name,
         (array_agg(size_b order by day desc))[1] as size_now_b,
         (array_agg(size_b order by day))[1] as size_start_b,
         percentile_cont(0.5) within group (order by delta_b) as typical_b,
         max(delta_b) as jump_b,
         (array_agg(day order by delta_b desc nulls last))[1] as jump_day,
         count(delta_b) as days
  from delta
  group by 1, 2
), flagged as (
  select * from agg
  where days >= 7
    and jump_b >= {MIN_JUMP_MB} * 1048576.0
    and jump_b >= {FACTOR} * greatest(typical_b, 0)
)"""


def build():
    CTE = cte()

    sql_stats = CTE + """
select count(*) as cases,
       count(distinct dbname) as clients,
       max(jump_b) as biggest_jump
from flagged"""

    sql_table = CTE + """
select dbname as client,
       table_full_name,
       jump_b as biggest_daily_jump,
       typical_b as typical_daily_growth,
       round((jump_b / nullif(greatest(typical_b, 0), 0))::numeric, 1) as times_normal,
       to_char(jump_day, 'DD/MM') as jump_day,
       size_now_b - size_start_b as growth,
       round((100.0 * (size_now_b - size_start_b) / nullif(size_start_b, 0))::numeric, 1) as growth_pct,
       size_now_b as total_relation_size
from flagged
order by jump_b desc"""

    sql_daily = CTE + f"""
select (d.day::timestamp at time zone '{TZ}') as time, d.dbname as metric, sum(d.delta_b) as value
from delta d
join flagged f on f.dbname = d.dbname and f.table_full_name = d.table_full_name
where d.delta_b is not null
group by 1, 2
order by 1"""

    sql_size = CTE + f"""
select (d.day::timestamp at time zone '{TZ}') as time,
       d.dbname || ' · ' || d.table_full_name as metric, d.size_b as value
from daily d
join flagged f on f.dbname = d.dbname and f.table_full_name = d.table_full_name
order by 1"""

    client_mappings = [{"type": "value", "options": {name: {"color": c["tabela"], "index": i}
                                                     for i, (name, c) in enumerate(CLIENTS.items())}}]
    series_by_client = [override(name, [("color", {"mode": "fixed", "fixedColor": c["grafico"]})]) for name, c in CLIENTS.items()]
    series_by_client_prefix = [override(f"^{name} · .*", [("color", {"mode": "fixed", "fixedColor": c["grafico"]})], "byRegexp")
                               for name, c in CLIENTS.items()]

    stats_viz = {"kind": "VizConfig", "group": "stat", "version": "12.3.4", "spec": {
        "options": {"reduceOptions": {"values": False, "calcs": ["lastNotNull"], "fields": ""},
                    "orientation": "vertical", "textMode": "value_and_name", "wideLayout": True,
                    "colorMode": "background_solid", "graphMode": "none", "justifyMode": "center",
                    "showPercentChange": False},
        "fieldConfig": {"defaults": {"color": {"mode": "fixed", "fixedColor": "#2C3235"}, "decimals": 0},
                        "overrides": [
            override("cases", [("displayName", "Casos encontrados"), ("unit", "short"),
                               ("color", {"mode": "thresholds"}),
                               ("thresholds", {"mode": "absolute", "steps": [{"value": None, "color": "#2C3235"},
                                                                              {"value": 1, "color": "#FF9830"}]})]),
            override("clients", [("displayName", "Clientes afetados"), ("unit", "short")]),
            override("biggest_jump", [("displayName", "Maior ganho em um dia"), ("unit", "bytes"), ("decimals", 1)]),
        ]}}}

    table_viz = {"kind": "VizConfig", "group": "table", "version": "12.3.4", "spec": {
        "options": {"cellHeight": "md", "showHeader": True, "enablePagination": False,
                    "footer": {"show": False, "reducer": ["sum"], "countRows": False, "fields": ""}},
        "fieldConfig": {"defaults": {"decimals": 1, "custom": {"align": "auto", "cellOptions": {"type": "auto"}, "inspect": False,
                                                                "filterable": True}},
                        "overrides": [
            override("client", [("displayName", "Cliente"), ("custom.width", 170),
                                ("mappings", client_mappings),
                                ("custom.cellOptions", {"type": "color-background", "mode": "basic", "applyToRow": False})]),
            override("table_full_name", [
                ("displayName", "Tabela"), ("custom.inspect", True), ("custom.minWidth", 240),
                ("links", [{"targetBlank": False, "title": "Abrir detalhes da tabela",
                            "url": "/d/table-details/table-details?orgId=1&var-dbname=${__data.fields.client}&var-table_full_name=${__data.fields.table_full_name}"}])]),
            override("biggest_daily_jump", [("displayName", "Maior ganho em um dia"), ("unit", "bytes"), ("custom.width", 230),
                                            ("color", {"mode": "continuous-YlRd"}), ("min", 0), ("fieldMinMax", True),
                                            ("custom.cellOptions", {"type": "gauge", "mode": "gradient", "valueDisplayMode": "text"})]),
            override("typical_daily_growth", [("displayName", "Ganho diário normal"), ("unit", "bytes"), ("custom.width", 185)]),
            override("times_normal", [("displayName", "Vezes o normal diário"), ("unit", "suffix:×"), ("custom.width", 190),
                                      ("mappings", [{"type": "special", "options": {"match": "null", "result": {"text": "sem aumento", "index": 0}}}]),
                                      ("custom.cellOptions", {"type": "color-text"}),
                                      ("thresholds", {"mode": "absolute", "steps": [{"value": None, "color": "#FF9830"},
                                                                                     {"value": 10, "color": "#E02F44"}]})]),
            override("jump_day", [("displayName", "Dia"), ("custom.width", 80)]),
            override("growth", [("displayName", "Crescimento no período"), ("unit", "bytes"), ("custom.width", 205)]),
            override("growth_pct", [("displayName", "Crescimento %"), ("unit", "percent"), ("custom.width", 130)]),
            override("total_relation_size", [("displayName", "Tamanho atual"), ("unit", "bytes"), ("custom.width", 130)]),
        ]}}}

    def ts_viz(bars, overrides):
        return {"kind": "VizConfig", "group": "timeseries", "version": "12.3.4", "spec": {
            "options": {"legend": {"calcs": [], "displayMode": "list", "placement": "bottom", "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "desc", "hideZeros": True}},
            "fieldConfig": {"defaults": {"unit": "bytes", "color": {"mode": "palette-classic-by-name"},
                                         "custom": {"drawStyle": "bars" if bars else "line", "lineInterpolation": "smooth",
                                                    "lineWidth": 1 if bars else 2, "fillOpacity": 85 if bars else 8,
                                                    "gradientMode": "opacity" if not bars else "none",
                                                    "barAlignment": 0, "showPoints": "never",
                                                    "spanNulls": True,
                                                    "stacking": {"mode": "normal" if bars else "none", "group": "A"},
                                                    "axisPlacement": "auto", "axisSoftMin": 0,
                                                    "axisBorderShow": False, "axisGridShow": True}},
                            "overrides": overrides}}}

    about = (("**O que mostra:** todos os casos de crescimento anormal de tabela entre todos os clientes, com o cliente de cada caso. "
              "Dados: `table_stats` do pgwatch, última coleta de cada dia (horário de Brasília), tamanho total (tabela + índices + toast). "
              "Nada é gravado; o banco de métricas guarda 40 dias, então o período não pode passar disso.\n\n")
             + "**Ganho normal:** a mediana dos ganhos de cada dia da tabela no período.\n\n"
             f"**Critério:** a tabela aparece quando o maior ganho dela é pelo menos {FACTOR} vezes o ganho normal. Todos os casos do período são listados, do maior salto para o menor. "
             f"Saltos menores que {MIN_JUMP_MB} MB são sempre ignorados (ruído de tabelas pequenas). "
             "*sem aumento* quer dizer que o ganho normal é zero: na maioria das vezes a tabela não cresceu (o Postgres reaproveita "
             "o espaço livre de linhas apagadas), então qualquer salto é anormal.\n\n"
             "Cada cliente tem sua própria infraestrutura: compare uma tabela com o próprio histórico, não com outros clientes. "
             + "Tabelas com menos de 7 dias de dados ficam de fora. "
             + "Redução de tamanho (VACUUM FULL, repack) não conta como crescimento. "
             "As cores dos clientes ficam em `tools/build_table_growth_dash.py`.")
    text_viz = {"kind": "VizConfig", "group": "text", "version": "12.3.4", "spec": {
        "options": {"mode": "markdown", "content": about,
                    "code": {"language": "plaintext", "showLineNumbers": False, "showMiniMap": False}},
        "fieldConfig": {"defaults": {}, "overrides": []}}}

    elements = {
        "panel-1": panel(1, "", "", [query(sql_stats, "A", "table")], stats_viz),
        "panel-2": panel(2, "Crescimento anormal: todos os casos",
                         "Tabelas cujo maior ganho em um dia ficou bem acima do ganho normal delas, em todos os clientes. "
                         "Clique na tabela para abrir os detalhes.",
                         [query(sql_table, "A", "table")], table_viz),
        "panel-3": panel(3, "Ganho diário por cliente",
                         "Bytes ganhos por dia pelas tabelas listadas, empilhados por cliente. Os picos são os momentos sinalizados.",
                         [query(sql_daily, "A")], ts_viz(True, series_by_client)),
        "panel-4": panel(4, "Tamanho das tabelas listadas",
                         "Tamanho total no fim de cada dia (cliente · tabela).",
                         [query(sql_size, "A")], ts_viz(False, series_by_client_prefix)),
        "panel-5": panel(5, "", "", [], text_viz),
    }

    def grid(items):
        return {"kind": "GridLayout", "spec": {"items": [
            {"kind": "GridLayoutItem", "spec": {"x": x, "y": y, "width": w, "height": h, "element": {"kind": "ElementReference", "name": n}}}
            for n, x, y, w, h in items]}}

    def row(title, items, collapse=False):
        return {"kind": "RowsLayoutRow", "spec": {"title": title, "collapse": collapse, "layout": grid(items)}}

    variables = [qvar("dbname", "Cliente", "SELECT DISTINCT dbname FROM admin.all_distinct_dbname_metrics WHERE metric = 'table_stats' ORDER BY 1;",
                      "Clientes incluídos (todos por padrão)")]
    uid, title = "table-growth-anomalies", "8. Crescimento anormal de tabelas"
    desc = ("Todos os casos de crescimento anormal de tabela em todos os clientes (até 40 dias), comparando cada tabela com o "
            "próprio crescimento diário. Lê só a última coleta do table_stats de cada dia; nada é gravado.")
    time_from = "now-30d"

    return {"apiVersion": "dashboard.grafana.app/v2", "kind": "Dashboard", "metadata": {"name": uid},
      "spec": {
        "annotations": [{"kind": "AnnotationQuery", "spec": {"query": {"kind": "DataQuery", "group": "datasource", "version": "v0",
                         "datasource": {"name": "grafana"}, "spec": {}}, "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
                         "name": "Annotations & Alerts", "builtIn": True, "legacyOptions": {"type": "dashboard"}}}],
        "cursorSync": "Crosshair",
        "description": desc,
        "editable": True, "links": [], "liveNow": False, "preload": False, "tags": ["pgwatch"],
        "timeSettings": {"timezone": "browser", "from": time_from, "to": "now", "autoRefresh": "",
                         "autoRefreshIntervals": ["1h", "6h", "1d"], "hideTimepicker": False, "fiscalYearStartMonth": 0},
        "title": title,
        "variables": variables,
        "elements": elements,
        "layout": {"kind": "RowsLayout", "spec": {"rows": [
            row("Visão geral", [("panel-1", 0, 0, 24, 4), ("panel-2", 0, 4, 24, 13)]),
            row("Tendência", [("panel-3", 0, 0, 12, 10), ("panel-4", 12, 0, 12, 10)]),
            row("Como ler", [("panel-5", 0, 0, 24, 9)], collapse=True),
        ]}}}}


NAME = "8-table-growth-anomalies.json"
with open(os.path.join(OUT_DIR, NAME), "w", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps(build(), indent=2, ensure_ascii=False) + "\n")
print("ok", NAME)
