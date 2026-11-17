#!/usr/bin/env python3
"""Runs every panel query of the dashboards through the Grafana API and reports errors.

Usage: GRAFANA_URL=http://localhost:3000 GRAFANA_AUTH=admin:<senha> \
       python3 tools/check_panels.py <dbname> [grafana/dashboards/*.json ...]

Variables are replaced with simple defaults ($dbname = the given source). EMPTY is normal for
panels without data yet (e.g. baseline before the first month, replicas, stored procedures);
ERR means the SQL failed and must be fixed.
"""
import base64, glob, json, os, re, sys, urllib.request

URL = os.environ.get("GRAFANA_URL", "http://localhost:3000")
AUTH = "Basic " + base64.b64encode(os.environ.get("GRAFANA_AUTH", "admin:admin").encode()).decode()
db = sys.argv[1]
files = sys.argv[2:] or sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "grafana", "dashboards", "*.json")))
VARS = {"dbname": db, "agg_interval": "5m", "lag_interval": "1h", "top": "10", "top_limit": "10",
        "baseline_month": "2026-11", "queryid": "0", "query_filter_regex": ".*", "setting": "max_connections",
        "sproc_name": "x", "table_full_name": "public.x", "lower_than_server_version_num": "999999",
        "replicas": "show", "__all_variables": ""}


def subst(sql):
    # multi-value variable used as IN ($dbname): Grafana renders it quoted
    sql = re.sub(r"\(\s*\$\{?dbname\}?\s*\)", f"('{db}')", sql)
    return re.sub(r"\$\{?(\w+)(?::\w+)?\}?", lambda m: VARS.get(m.group(1), m.group(0)), sql)


def run(sql):
    body = {"from": "now-3h", "to": "now", "queries": [{"refId": "A", "datasource": {"uid": "pgwatch-metrics"},
            "rawSql": sql, "format": "table", "rawQuery": True, "intervalMs": 60000, "maxDataPoints": 500}]}
    req = urllib.request.Request(URL + "/api/ds/query", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": AUTH, "Content-Type": "application/json"})
    try:
        r = json.load(urllib.request.urlopen(req))["results"]["A"]
    except urllib.error.HTTPError as e:
        r = json.loads(e.read() or b"{}").get("results", {}).get("A", {"error": str(e)})
    if r.get("error"):
        return "ERR " + r["error"][:150]
    rows = sum(len((f.get("data", {}).get("values") or [[]])[0] or []) for f in r.get("frames", []))
    return "ok" if rows else "EMPTY"


errors = 0
for f in files:
    d = json.load(open(f))
    for el in d["spec"]["elements"].values():
        s = el["spec"]
        for q in s.get("data", {}).get("spec", {}).get("queries", []):
            sql = q["spec"]["query"]["spec"].get("rawSql")
            if not sql:
                continue
            res = run(subst(sql))
            if res != "ok":
                print(f"{os.path.basename(f):38} {s.get('title', '')[:45]:45} {res}")
            errors += res.startswith("ERR")
print(f"{errors} ERR")
