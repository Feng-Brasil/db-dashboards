import json, sys

OUT = sys.argv[1]
DS = {"name": "pgwatch-metrics"}

def query(sql, ref="A", fmt="time_series"):
    return {"kind": "PanelQuery", "spec": {"query": {"kind": "DataQuery", "group": "grafana-postgresql-datasource",
            "version": "v0", "datasource": DS, "spec": {"format": fmt, "rawQuery": True, "rawSql": sql, "editorMode": "code"}},
            "refId": ref, "hidden": False}}

def panel(pid, title, desc, queries, viz, transformations=None):
    return {"kind": "Panel", "spec": {"id": pid, "title": title, "description": desc, "links": [],
            "data": {"kind": "QueryGroup", "spec": {"queries": queries, "transformations": transformations or [], "queryOptions": {}}},
            "vizConfig": viz}}

def override(name, props):
    return {"matcher": {"id": "byName", "options": name}, "properties": [{"id": k, "value": v} for k, v in props]}

# metric, title, unit, description
CURRENT = [
    ("tps", "Transactions per second", "ops", "Commits + rollbacks per second."),
    ("qps", "Queries per second", "ops", "Statements executed per second (pg_stat_statements)."),
    ("avg_query_ms", "Average query time", "ms", "Average execution time of all statements."),
    ("rollback_pct", "Rollbacks", "percent", "% of transactions rolled back."),
    ("cache_hit_pct", "Cache hit", "percent", "% of blocks found in shared buffers. Lower means more disk reads."),
    ("connections", "Connections", "short", "Open connections to the database."),
    ("active_connections", "Active connections", "short", "Connections running a query at sample time."),
    ("blocked_sessions", "Blocked sessions", "short", "Sessions blocked by another session (locks)."),
    ("longest_tx_s", "Longest open transaction", "s", "Age of the oldest open transaction at sample time."),
    ("temp_mb_per_min", "Temp files (MB/min)", "decmbytes", "MB written to temp files per minute (sorts/hashes spilling out of work_mem)."),
    ("deadlocks_per_hour", "Deadlocks per hour", "short", "Deadlocks detected, as a rate per hour."),
]

def ts_panel(pid, metric, title, unit, desc):
    q_cur = (f"select $__timeGroupAlias(ts, $__interval), avg(value) as \"Current\"\n"
             f"from feng.metric_series('$dbname', $__timeFrom(), $__timeTo())\n"
             f"where metric = '{metric}'\ngroup by 1\norder by 1")
    q_base = (f"select ts as time, avg as \"Baseline avg\", p95 as \"Baseline p95\"\n"
              f"from feng.baseline_series('$dbname', '$baseline_month', '{metric}', $__timeFrom(), $__timeTo())\norder by 1")
    viz = {"kind": "VizConfig", "group": "timeseries", "version": "12.3.4", "spec": {
        "options": {"legend": {"calcs": ["mean", "max"], "displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "none", "hideZeros": False}},
        "fieldConfig": {"defaults": {"unit": unit, "min": 0, "color": {"mode": "palette-classic"},
                                     "custom": {"drawStyle": "line", "lineInterpolation": "linear", "lineWidth": 2,
                                                "fillOpacity": 10, "showPoints": "never", "spanNulls": False,
                                                "axisPlacement": "auto", "gradientMode": "none"}},
                        "overrides": [
                            override("Current", [("color", {"mode": "fixed", "fixedColor": "blue"})]),
                            override("Baseline avg", [("color", {"mode": "fixed", "fixedColor": "orange"}),
                                                      ("custom.lineStyle", {"fill": "dash", "dash": [10, 6]}),
                                                      ("custom.lineInterpolation", "stepAfter"),
                                                      ("custom.fillOpacity", 0)]),
                            override("Baseline p95", [("color", {"mode": "fixed", "fixedColor": "#808080"}),
                                                      ("custom.lineStyle", {"fill": "dot", "dash": [0, 6]}),
                                                      ("custom.lineInterpolation", "stepAfter"),
                                                      ("custom.lineWidth", 1),
                                                      ("custom.fillOpacity", 0)]),
                        ]}}}
    return panel(pid, title, desc + " Dashed: baseline average for the same hour of day. Dotted: baseline p95.",
                 [query(q_cur, "A"), query(q_base, "B")], viz)

LABELS = ",\n  ".join(f"('{m}', '{t}', {i})" for i, (m, t, *_ ) in enumerate(CURRENT + [("db_size_gb", "Database size (GB)"), ("db_growth_mb", "Database growth in the month (MB)")]))

elements, items = {}, {}

about = ("**How to read:** the solid line is the database now; the **dashed** line is the baseline average for the same "
         "hour of day, and the **dotted** line is the baseline p95 (values above it are unusual). "
         "The baseline is one calendar month, chosen in *Baseline month* (latest by default).\n\n"
         "**Monthly update:** automatic, on day 1 at 00:30 (pg_cron in the metrics database generates the month that just closed). "
         "To regenerate a month: `SELECT feng.generate_baseline('<database>', date 'YYYY-MM-01');`. "
         "CPU, memory and IOPS of RDS instances come from CloudWatch.")
elements["panel-1"] = panel(1, "", "", [], {"kind": "VizConfig", "group": "text", "version": "12.3.4", "spec": {
    "options": {"mode": "markdown", "content": about, "code": {"language": "plaintext", "showLineNumbers": False, "showMiniMap": False}},
    "fieldConfig": {"defaults": {}, "overrides": []}}})

row1 = [("panel-1", 0, 0, 24, 4)]
for i, (m, t, u, d) in enumerate(CURRENT):
    pid = 10 + i
    elements[f"panel-{pid}"] = ts_panel(pid, m, t, u, d)
    row1.append((f"panel-{pid}", (i % 3) * 8, 4 + (i // 3) * 8, 8, 8))

# --- month over month
mom_sql = f"""with labels(metric, label, ord) as (values
  {LABELS}
),
sel as (
  select coalesce(to_date(nullif('$baseline_month', ''), 'YYYY-MM'),
                  (select max(month) from feng.baseline where dbname = '$dbname')) as month
)
select l.label as "Indicator",
       to_char(sel.month, 'YYYY-MM') as "Month",
       cur.avg as "Average",
       cur.p95 as "p95",
       prev.avg as "Previous month",
       round(100 * (cur.avg - prev.avg) / nullif(prev.avg, 0), 1) as "Change %"
from labels l
cross join sel
join feng.baseline cur on cur.dbname = '$dbname' and cur.month = sel.month and cur.metric = l.metric and cur.hour_of_day = -1
left join feng.baseline prev on prev.dbname = '$dbname' and prev.month = (sel.month - interval '1 month')::date
                             and prev.metric = l.metric and prev.hour_of_day = -1
order by l.ord"""
table_viz = lambda overrides: {"kind": "VizConfig", "group": "table", "version": "12.3.4", "spec": {
    "options": {"cellHeight": "sm", "showHeader": True},
    "fieldConfig": {"defaults": {"decimals": 2, "custom": {"align": "auto", "cellOptions": {"type": "auto"}, "inspect": False}},
                    "overrides": overrides}}}
elements["panel-40"] = panel(40, "Baseline month vs previous month",
    "Monthly averages of the selected baseline month compared with the month before it.",
    [query(mom_sql, "A", "table")],
    table_viz([override("Indicator", [("custom.width", 320)]),
               override("Change %", [("unit", "percent"), ("decimals", 1),
                                     ("custom.cellOptions", {"type": "color-text"}),
                                     ("thresholds", {"mode": "absolute", "steps": [
                                         {"value": None, "color": "orange"}, {"value": -20, "color": "text"}, {"value": 20, "color": "orange"}]})])]))

BARS = [("tps", "Transactions per second", "ops"), ("qps", "Queries per second", "ops"),
        ("avg_query_ms", "Average query time", "ms"), ("connections", "Connections", "short"),
        ("cache_hit_pct", "Cache hit", "percent"), ("db_growth_mb", "Database growth per month", "decmbytes")]
row2 = [("panel-40", 0, 0, 24, 16)]
for i, (m, t, u) in enumerate(BARS):
    pid = 41 + i
    sql = (f"select to_char(month, 'YYYY-MM') as \"Month\", avg as \"Average\"" + (", p95 as \"p95\"" if m != "db_growth_mb" else "") +
           f"\nfrom feng.baseline\nwhere dbname = '$dbname' and metric = '{m}' and hour_of_day = -1\n"
           f"  and month > (current_date - interval '13 months')\norder by month")
    viz = {"kind": "VizConfig", "group": "barchart", "version": "12.3.4", "spec": {
        "options": {"xField": "Month", "orientation": "vertical", "showValue": "auto", "stacking": "none", "groupWidth": 0.7,
                    "barWidth": 0.9, "barRadius": 0, "xTickLabelRotation": 0, "xTickLabelSpacing": 0,
                    "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True, "calcs": []},
                    "tooltip": {"mode": "multi", "sort": "none", "hideZeros": False}},
        "fieldConfig": {"defaults": {"unit": u, "decimals": 1, "color": {"mode": "palette-classic"},
                                     "custom": {"fillOpacity": 80, "lineWidth": 1, "gradientMode": "none", "axisPlacement": "auto"}},
                        "overrides": [override("Average", [("color", {"mode": "fixed", "fixedColor": "blue"})]),
                                      override("p95", [("color", {"mode": "fixed", "fixedColor": "#808080"})])]}}}
    elements[f"panel-{pid}"] = panel(pid, t + " (monthly)", "Baseline of each month (last 12 months).", [query(sql, "A", "table")], viz)
    row2.append((f"panel-{pid}", (i % 3) * 8, 16 + (i // 3) * 8, 8, 8))

growth_sql = """select to_char(month, 'YYYY-MM') as "Month",
       replace(metric, 'table_growth_mb:', '') as "Table",
       avg as "Growth"
from feng.baseline
where dbname = '$dbname' and metric like 'table_growth_mb:%' and hour_of_day = -1
  and month > (current_date - interval '13 months')
order by month desc, avg desc"""
elements["panel-50"] = panel(50, "Growth of the largest tables per month",
    "Size growth in the month of the 10 largest tables (at the end of each month).",
    [query(growth_sql, "A", "table")],
    table_viz([override("Growth", [("unit", "decmbytes"), ("decimals", 1)])]))
row2.append(("panel-50", 0, 32, 24, 10))

def grid(items):
    return {"kind": "GridLayout", "spec": {"items": [
        {"kind": "GridLayoutItem", "spec": {"x": x, "y": y, "width": w, "height": h, "element": {"kind": "ElementReference", "name": n}}}
        for n, x, y, w, h in items]}}

def qvar(name, label, sql):
    return {"kind": "QueryVariable", "spec": {"name": name, "current": {"text": "", "value": ""}, "label": label,
            "hide": "dontHide", "refresh": "onDashboardLoad", "skipUrlSync": False,
            "query": {"kind": "DataQuery", "group": "grafana-postgresql-datasource", "version": "v0", "datasource": DS,
                      "spec": {"__legacyStringValue": sql}},
            "regex": "", "sort": "disabled", "definition": "", "options": [], "multi": False, "includeAll": False,
            "allowCustomValue": True}}

dash = {"apiVersion": "dashboard.grafana.app/v2", "kind": "Dashboard", "metadata": {"name": "baseline"},
  "spec": {
    "annotations": [{"kind": "AnnotationQuery", "spec": {"query": {"kind": "DataQuery", "group": "datasource", "version": "v0",
                     "datasource": {"name": "grafana"}, "spec": {}}, "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
                     "name": "Annotations & Alerts", "builtIn": True, "legacyOptions": {"type": "dashboard"}}}],
    "cursorSync": "Crosshair",
    "description": "Current database behaviour against its monthly performance baseline (feng.baseline), and the evolution of the baseline month over month",
    "editable": True, "links": [], "liveNow": False, "preload": False, "tags": ["pgwatch"],
    "timeSettings": {"timezone": "browser", "from": "now-24h", "to": "now", "autoRefresh": "",
                     "autoRefreshIntervals": ["5s", "10s", "30s", "1m", "5m", "15m", "30m", "1h", "2h", "1d"],
                     "hideTimepicker": False, "fiscalYearStartMonth": 0},
    "title": "6. Baseline",
    "variables": [
        qvar("dbname", "Database", "SELECT DISTINCT dbname FROM admin.all_distinct_dbname_metrics WHERE metric = 'db_stats' ORDER BY 1;"),
        qvar("baseline_month", "Baseline month",
             "SELECT to_char(month, 'YYYY-MM') FROM feng.baseline WHERE dbname = '$dbname' GROUP BY month ORDER BY month DESC;"),
    ],
    "elements": elements,
    "layout": {"kind": "RowsLayout", "spec": {"rows": [
        {"kind": "RowsLayoutRow", "spec": {"title": "Current vs baseline", "collapse": False, "layout": grid(row1)}},
        {"kind": "RowsLayoutRow", "spec": {"title": "Month over month", "collapse": False, "layout": grid(row2)}},
    ]}}}}

with open(OUT, "w") as f:
    f.write(json.dumps(dash, indent=2, ensure_ascii=False) + "\n")
print("ok", len(elements), "panels")
