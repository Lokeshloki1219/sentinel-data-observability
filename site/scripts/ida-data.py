# Builds site/src/data/ida-2021.json from a fresh `sentinel try nyc311 --from 2021-07-25 --to 2021-09-08` store.
# Usage: python scripts/ida-data.py <that store>.duckdb src/data/ida-2021.json   (needs duckdb and numpy)
# The range per day is Sentinel's own volume baseline (rules.check_volume): up to 30 earlier runs of the same
# day kind that stayed in the baseline, mean +/- 3 sample sd (floored at 1% of the mean), once 5 exist.
import json
import sys
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

import duckdb
import numpy as np

con = duckdb.connect(sys.argv[1], read_only=True)
rows = con.execute("select ts_run, json_extract(data,'$.row_count')::INT, baseline_ok from run_metrics "
                   "where stage='nyc311_raw' order by ts_run").fetchall()
tz = ZoneInfo("America/New_York")


def wk(t):
    return (t.replace(tzinfo=timezone.utc).astimezone(tz) - timedelta(seconds=1)).weekday() >= 5


RANK = ["low", "medium", "high", "critical"]
KIND = {"volume": "count", "distribution": "mix", "validity": "rule"}
alerts = {}  # run day -> (severity, first day of its incident) for the row-count anomalies raised
incidents = []  # one per alert: the day it opened, its highest severity and what it checked
run_day = {r: str(t)[:10] for r, t in con.execute(
    "select run_id, ts_run from run_metrics where stage='nyc311_raw'").fetchall()}
for (data,) in con.execute("select data from incidents").fetchall():
    raw = [a for a in json.loads(data)["anomalies"] if a["stage"] == "nyc311_raw" and a.get("escalated")]
    first = min(run_day[a["run_id"]] for a in raw)
    incidents.append({"date": first, "severity": max((a["severity_hint"] for a in raw), key=RANK.index),
                      "check": KIND[raw[0]["check_type"]]})
    for a in raw:
        if a["metric"] == "row_count":
            alerts[run_day[a["run_id"]]] = (a["severity_hint"], first)
days = []
for i, (t, c, _) in enumerate(rows):
    hist = [h[1] for h in rows[:i][::-1] if h[2] and wk(h[0]) == wk(t)][:30]
    d = {"date": str(t)[:10], "requests": c, "weekend": wk(t)}
    if len(hist) >= 5:
        a = np.array(hist, float)
        mu = a.mean()
        sd = max(a.std(ddof=1), 0.01 * mu)
        d.update(expected=round(mu), low=round(mu - 3 * sd), high=round(mu + 3 * sd), z=round((c - mu) / sd, 2))
    if d["date"] in alerts:
        d["alert"], first = alerts[d["date"]]
        if first != d["date"]:
            d["joined"] = first  # part of the alert opened that day
    days.append(d)
SOURCE = ("NYC Open Data, 311 Service Requests, replayed with "
          "`sentinel try nyc311 --from 2021-07-25 --to 2021-09-08`")
json.dump({"source": SOURCE,
           "alerts": sorted(incidents, key=lambda i: i["date"]), "days": days}, open(sys.argv[2], "w"), indent=1)
print(len(days), [(d["date"], d.get("alert"), d.get("z")) for d in days if abs(d.get("z", 0)) >= 3])
