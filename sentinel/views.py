"""What the screens show, worked out once for both dashboards (Streamlit and the web app).

Reads only: nothing here writes to the store.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote

import numpy as np

from sentinel.config import config
from sentinel.governance.approval import snooze_expired
from sentinel.integrations.airflow import task_for
from sentinel.intent.parser import load_contract
from sentinel.observability.detection.operational import is_limited
from sentinel.observability.detection.rules import _Z_THRESHOLD, NOT_EVALUATED, baseline_fetch_n, same_day_kind
from sentinel.observability.detection.statistical import _ABS_SIGMA_FLOOR, _REL_SIGMA_FLOOR
from sentinel.observability.store import to_utc
from sentinel.schemas import Anomaly, Incident, IncidentStatus, IntentConfig, RunMetrics

NEEDS_ATTENTION = {IncidentStatus.open, IncidentStatus.awaiting_approval, IncidentStatus.report_invalid}
CLOSED = {IncidentStatus.resolved, IncidentStatus.suppressed, IncidentStatus.rejected}
# Fixed (by Sentinel or by hand) and waiting on clean runs before Sentinel closes it.
CONFIRMING = {IncidentStatus.acted, IncidentStatus.acknowledged_manual}
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
REPORT_WAIT = timedelta(minutes=5)  # no report this long after detection, with a provider set: it failed

# Pipeline lineage of the PaySim demo, and the short names the dashboard's flow graph has room for.
STAGE_ORDER = ["raw_transactions", "cleaned_typed", "enriched", "fraud_scoring_features"]
STAGE_LABELS = {
    "raw_transactions": "raw",
    "cleaned_typed": "cleaned",
    "enriched": "enriched",
    "fraud_scoring_features": "fraud_features",
}
DATA_CHECKS = {"freshness", "volume", "null_rate", "schema", "distribution", "validity", "uniqueness"}
NOT_OK = {"failed", "skipped", "upstream_failed"}
# Handled incidents no longer show as a live error on the flow graph.
_CLEARED = {IncidentStatus.resolved, IncidentStatus.suppressed, IncidentStatus.acknowledged_manual}


def needs_attention(i: Incident) -> bool:
    return i.status in NEEDS_ATTENTION or snooze_expired(i)


def severity(i: Incident) -> str:
    return i.severity.value


def headline(inc: Incident) -> str:
    """Short, data-derived summary for the card title (no LLM text)."""
    a = inc.anomalies[0] if inc.anomalies else None
    what = f"{a.check_type.value} · {a.metric}" if a else "no signals"
    more = f" +{len(inc.anomalies) - 1}" if len(inc.anomalies) > 1 else ""
    return what + more


def sentence(inc: Incident) -> str:
    """One plain sentence about the first anomaly, for the list and the page (no LLM text)."""
    if not inc.anomalies:
        return f"No signals recorded on {inc.stage}"
    a = inc.anomalies[0]
    stage, col = a.stage, a.metric.split(".")[-1].replace("_", " ")
    ct = a.check_type.value
    what = {
        "volume": f"{col} on {stage} is outside its normal range",
        "freshness": f"{stage} data is older than expected",
        "schema": f"The schema of {stage} changed",
        "null_rate": f"{col} on {stage} has more nulls than usual",
        "distribution": f"The values of {col} on {stage} shifted",
        "validity": f"{col} on {stage} has values outside the allowed range",
        "uniqueness": f"{stage} has duplicate rows",
        "operational": f"Job {stage} had a problem: {op_badge(a)}",
        "external": f"Check {a.metric.removeprefix('external.').replace('_', ' ')} failed on {stage}",
    }.get(ct, f"{col} on {stage} needs a look")
    if a.observed == NOT_EVALUATED:
        what = f"the {col} rule could not be checked on {stage}"
    more = f" and {len(inc.anomalies) - 1} more" if len(inc.anomalies) > 1 else ""
    return (what[0].upper() + what[1:]) + more


def detected_at(i: Incident) -> datetime:
    """Detection wall clock (``created_at`` is the batch's business date, synthetic in the demo)."""
    return i.anomalies[0].detected_at if i.anomalies else i.created_at


def report_state(incident: Incident, now: datetime,
                 provider_configured: bool) -> Literal["writing", "not_configured", "failed", "present"]:
    if incident.report:
        return "present"
    if incident.status == IncidentStatus.report_invalid:
        return "failed"
    if not provider_configured:
        return "not_configured"
    return "failed" if to_utc(now) - to_utc(detected_at(incident)) > REPORT_WAIT else "writing"


def audit_payload(raw) -> Any:
    """The stored row is the whole hashed entry; its ``detail`` payload is what was recorded."""
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return raw
    return d.get("detail", d) if isinstance(d, dict) else d


def actor_name(actor: str, payload: Any) -> str:
    """Who: the person's name on a decision or action, else ``system`` / ``human``."""
    if isinstance(payload, dict):
        return str(payload.get("decided_by") or payload.get("operator") or actor)
    return actor


def timeline(audit_rows_for_incident: list) -> List[Dict[str, Any]]:
    """``(entry_id, ts, incident_id, event, actor, detail)`` rows, newest first → oldest first."""
    rows = [(ts, event, actor, audit_payload(detail))
            for _, ts, _, event, actor, detail in reversed(audit_rows_for_incident)]
    return [{"at": ts, "event": event, "by": actor_name(actor, payload),
             **({"note": payload["note"]} if isinstance(payload, dict) and payload.get("note") else {})}
            for ts, event, actor, payload in rows]


# ── metric series (the anomaly chart) ───────────────────────────────────────

def _value(m: RunMetrics, metric: str) -> Optional[float]:
    """The number *metric* names in one run's metrics; None when the metric is not a number."""
    if metric in ("row_count", "row_count_bounds"):
        return m.row_count
    if metric == "freshness_minutes":
        return m.freshness_minutes
    if metric == "uniqueness.duplicate_rate":
        return m.duplicate_rate
    kind, _, col = metric.partition(".")
    if kind == "null_rate":
        return m.null_rate.get(col)
    if kind == "mean_range":
        return m.column_means.get(col)
    return m.rule_violations.get(metric)


def _usual_range(values: List[float]) -> Optional[Dict[str, float]]:
    """The range earlier runs make normal, as compute_zscore has it (|z| < 3, sigma floored).
    None below MIN_BASELINE."""
    if len(values) < config.MIN_BASELINE:
        return None
    mu = float(np.mean(values))
    sigma = max(float(np.std(values, ddof=1)), _REL_SIGMA_FLOOR * abs(mu), _ABS_SIGMA_FLOOR)
    return {"low": mu - _Z_THRESHOLD * sigma, "high": mu + _Z_THRESHOLD * sigma}


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def metric_series(store, incident: Incident, anomaly: Anomaly) -> Optional[Dict[str, Any]]:
    """The anomaly's metric over the stage's runs, with the detector's baseline; None when the
    metric is not a number per run (schema, drift, job and test checks)."""
    try:
        intent = load_contract(store, anomaly.dataset, anomaly.run_id)
    except Exception:  # no readable contract: the default window, no contract thresholds
        intent = None
    recent = store.get_recent_metrics(anomaly.dataset, anomaly.stage, n=60, with_replaced=True)
    run_ts = next((m.ts_run for m in recent if m.run_id == anomaly.run_id), incident.created_at)
    # The detector's window: earlier periods' delivered runs that raised nothing, of the same day kind.
    before = store.get_metrics_before(anomaly.dataset, anomaly.stage, run_ts,
                                      baseline_fetch_n(intent) if intent else config.BASELINE_WINDOW,
                                      baseline_only=True)
    history = same_day_kind(before, run_ts, intent) if intent else before[: config.BASELINE_WINDOW]
    in_baseline = {m.run_id for m in history}
    runs = {m.run_id: m for m in [*reversed(recent), *history]}  # recent wins for a run in both
    points = [{"run_id": m.run_id, "at": m.ts_run, "value": _value(m, anomaly.metric),
               "in_baseline": m.run_id in in_baseline}
              for m in sorted(runs.values(), key=lambda m: to_utc(m.ts_run))]
    if all(p["value"] is None for p in points):
        return None
    values = [v for m in history if (v := _value(m, anomaly.metric)) is not None]
    have = len(values)
    band = None
    exp = anomaly.expected
    col = anomaly.metric.partition(".")[2]
    statistical = anomaly.metric == "row_count" or (
        anomaly.metric.startswith("null_rate.") and col not in (intent.accepted_null_pct if intent else {}))
    if isinstance(exp, dict) and _number(exp.get("min")) and _number(exp.get("max")):
        band = {"low": exp["min"], "high": exp["max"]}
    elif statistical:
        band = _usual_range(values)
    elif _number(exp):  # a contract limit (freshness SLA, null or duplicate threshold)
        band = {"low": None, "high": exp}
    return {
        "points": points,
        "band": band,
        "anomaly": {"run_id": anomaly.run_id, "value": anomaly.observed},
        "forming": {"have": have, "need": config.MIN_BASELINE} if have < config.MIN_BASELINE else None,
    }


# ── run context ─────────────────────────────────────────────────────────────

def airflow_links(run: dict, stage: str, jobs, base: str) -> list[tuple[str, str]]:
    """``(label, url)`` for the run's DAG run in Airflow's UI, and the task behind *stage*."""
    src = run.get("source") or {}
    if src.get("kind") != "airflow" or not base:
        return []
    q = lambda x: quote(str(x), safe="")  # noqa: E731 - run ids hold ':' and '+'
    url = f"{base.rstrip('/')}/dags/{q(src['dag_id'])}/runs/{q(src['dag_run_id'])}"
    links = [("Open DAG run in Airflow", url)]
    if src.get("tasks") and (task := task_for(stage, set(jobs), set(src["tasks"]), src.get("dbt_task_id"))):
        links.append((f"Open task {task}", f"{url}/tasks/{q(task)}"))
    return links


def run_context(store, incident: Incident) -> Optional[Dict[str, Any]]:
    """The incident's run: its period and attempt, Airflow links, its jobs and its tests."""
    run = store.get_run(incident.run_id)
    if run is None:
        return None
    sigs = store.get_ops_signals(incident.run_id)
    sigs.sort(key=lambda s: (s.status.value == "success", s.started_at))  # what didn't succeed first
    src = run.get("source") or {}
    base = os.getenv("AIRFLOW_UI_URL") or os.getenv("AIRFLOW_API_URL", "")
    checks = store.get_check_results(incident.run_id)
    return {
        "period_end": run.get("period_end"),
        "attempt": run.get("attempt"),
        "superseded": bool(run.get("superseded")),
        "source": src.get("kind") or "unknown",
        "dbt_invocation_id": src.get("dbt_invocation_id"),
        "links": [{"label": label, "url": url} for label, url in
                  airflow_links(run, incident.stage, [s.job_name for s in sigs], base)],
        "jobs": [{"job": s.job_name, "status": s.status.value, "started_at": s.started_at,
                  "duration_seconds": s.duration_seconds, "retries": s.retries} for s in sigs],
        "checks_total": len(checks),
        "checks_not_passing": [{"test": c.name, "model": c.stage, "status": c.status.value,
                                "message": c.message} for c in checks if c.status.value != "pass"],
    }


# ── pipeline flow ───────────────────────────────────────────────────────────

def op_badge(a: Anomaly) -> str:
    """Human-readable badge for an operational anomaly (reason from metric)."""
    reason = a.metric.split(".")[-1]
    return {
        "oom": "OOM (exit 137)",
        "timeout": "timeout",
        "slow": "slow job",
        "job_failed": "job failed",
        "retry_storm": f"retry ×{a.observed}",
    }.get(reason, reason)


def flow_order(store, run_id: str) -> list[str]:
    """A run's jobs and data stages in the order they ran.

    shortcut: ordered by start time; a task that never started is drawn last; one row of boxes,
    draw parallel branches side by side if teams run wide DAGs."""
    order = [s.job_name for s in sorted(store.get_ops_signals(run_id), key=lambda s: s.started_at)]
    return order + [d for d in (store.run_stages(run_id) or {}).get("data", []) if d not in order]


def links(ops: Dict[str, List[str]], source: Optional[dict]) -> Dict[str, List[str]]:
    """Which of a run's steps feed each step, from the jobs' recorded ``upstream_jobs``. dbt records links
    between models and Airflow between tasks, so a model that no model feeds hangs from its dbt task."""
    out = {step: [u for u in dict.fromkeys(ups) if u in ops and u != step] for step, ups in ops.items()}
    src = source or {}
    if src.get("kind") == "airflow" and src.get("dbt_task_id"):
        for step, ups in out.items():
            task = task_for(step, set(ops), set(src.get("tasks") or []), src["dbt_task_id"])
            task = f"task:{task}" if f"task:{task}" in ops else task
            if not ups and task in ops and task != step:
                ups.append(task)
    return out


# A person said there was no problem here, so the step does not show one.
_NO_PROBLEM = {IncidentStatus.suppressed, IncidentStatus.rejected}


def _worst(anomalies) -> Optional[str]:
    return min((a.severity_hint.value for a in anomalies), key=SEVERITY_RANK.__getitem__, default=None)


def flow(store, run_id: str, dataset: str) -> Dict[str, Any]:
    """Each stage's state in *run_id* (healthy, data_error, pipeline_error), what feeds it, its rows and
    time, and the run's incidents."""
    order = STAGE_ORDER if dataset == "transactions" else flow_order(store, run_id)
    ops = {s.job_name: s for s in store.get_ops_signals(run_id)}
    run = store.get_run(run_id) or {}
    feeds = links({s: ops[s].upstream_jobs if s in ops else [] for s in order}, run.get("source"))
    tables = set((store.run_stages(run_id) or {}).get("data", []))
    rows = store.run_row_counts(run_id)
    # An incident may carry anomalies from later runs: select by the anomalies' run.
    incidents = store.get_incidents_with_run(run_id)
    states = []
    for stage in order:
        sig = ops.get(stage)
        ops_failed = sig is not None and sig.status.value in NOT_OK

        def here(inc):
            return [a for a in inc.anomalies if a.stage == stage and a.run_id == run_id]
        stage_incs = [inc for inc in incidents if here(inc)]
        active = [inc for inc in stage_incs if inc.status not in _CLEARED]
        anoms = [a for inc in active for a in here(inc)]
        data_badges = [f"{a.check_type.value}: {a.metric.split('.')[-1]}"
                       for a in anoms if a.check_type.value in DATA_CHECKS]
        op_anoms = [a for a in anoms if a.check_type.value == "operational"]
        if (ops_failed or op_anoms) and active:
            status, badges = "pipeline_error", [op_badge(a) for a in op_anoms] or ["job failed"]
        elif data_badges:
            status, badges = "data_error", data_badges
        else:  # had issues that are all handled, or none
            status, badges = "healthy", ["resolved"] if stage_incs else []
        states.append({"id": stage, "label": stage, "status": status,
                       "badges": sorted(set(badges))[:3], "correlated_from": None,
                       "feeds_from": feeds[stage], "kind": "table" if stage in tables or stage in rows else "job",
                       "rows": rows.get(stage), "duration_seconds": sig.duration_seconds if sig else None,
                       **_problem(stage_incs, here)})
    # Correlation: link the operational-error stage to downstream data errors.
    op_idx = next((i for i, s in enumerate(states) if s["status"] == "pipeline_error"), None)
    if op_idx is not None:
        for s in states[op_idx + 1:]:
            if s["status"] == "data_error":
                s["correlated_from"] = order[op_idx]
    return {"stages": states, "incidents": incidents, "links_recorded": any(feeds.values())}


def _problem(incidents: List[Incident], here) -> Dict[str, Any]:
    """The worst problem raised at one step: its severity, its incident, and whether it is dealt with."""
    real = [i for i in incidents if i.status not in _NO_PROBLEM]
    live = [i for i in real if i.status not in _CLEARED]
    pool = live or real
    if not pool:
        return {"severity": None, "incident_id": None, "handled": False}
    top = min(pool, key=lambda i: SEVERITY_RANK[_worst(here(i))])
    return {"severity": _worst(here(top)), "incident_id": top.incident_id, "handled": not live}


def run_history(store, dataset: str, n: int = 25) -> List[Dict[str, Any]]:
    """The dataset's newest runs: how long each took and the worst problem it raised.

    shortcut: reads the newest 500 incidents; older runs then show no problem."""
    raised: Dict[str, List[tuple]] = {}
    for inc in store.list_incidents(500):
        if inc.dataset == dataset and inc.status not in _NO_PROBLEM:
            for a in inc.anomalies:
                raised.setdefault(a.run_id, []).append((SEVERITY_RANK[a.severity_hint.value], a, inc))
    spans: Dict[str, List[Any]] = {}
    for run_id, _, _, s in store.get_recent_ops(dataset, n):
        spans.setdefault(run_id, []).append(s)
    out = []
    for run_id in store.list_runs(dataset, n):
        if (run := store.get_run(run_id)) is None:
            continue
        starts = [to_utc(s.started_at) for s in spans.get(run_id, []) if s.ended_at]
        ends = [to_utc(s.ended_at) for s in spans.get(run_id, []) if s.ended_at]
        found = raised.get(run_id, [])
        top = min(found, key=lambda f: f[0], default=None)
        inc = top and top[2]
        # where it began: the incident's own step when this run opened it, else the step flagged worst
        at = inc and (inc.stage if inc.run_id == run_id else top[1].stage)
        out.append({"run_id": run_id, "period_end": run["period_end"], "attempt": run["attempt"],
                    "superseded": bool(run["superseded"]),
                    "duration_seconds": (max(ends) - min(starts)).total_seconds() if ends else None,
                    "severity": top and top[1].severity_hint.value, "broke_at": at,
                    "incident_id": inc and inc.incident_id, "sentence": inc and sentence(inc)})
    return out


# ── health ──────────────────────────────────────────────────────────────────

def data_stages(store, dataset: str) -> list[str]:
    """The dataset's data stages, from its newest run that read any."""
    if dataset == "transactions":
        return STAGE_ORDER
    for run_id in store.list_runs(dataset, 10):
        if data := (store.run_stages(run_id) or {}).get("data"):
            return list(data)
    return []


def health(store, dataset: str, stage: Optional[str]) -> Dict[str, Any]:
    """The health tab: one stage's metrics per run, each job's duration per run, and the tests."""
    stages = data_stages(store, dataset)
    stage = stage if stage in stages else (stages[0] if stages else None)
    metrics = []
    if stage:
        flagged: Dict[str, str] = {}  # runs that raised an incident at this stage, by worst severity
        raised: Dict[str, set] = {}  # ...and the metrics that were flagged in each
        for inc in store.list_incidents(500):
            for a in inc.anomalies:
                if a.stage == stage:
                    raised.setdefault(a.run_id, set()).add(a.metric)
                if a.stage == stage and SEVERITY_RANK[a.severity_hint.value] < SEVERITY_RANK.get(
                        flagged.get(a.run_id), 9):
                    flagged[a.run_id] = a.severity_hint.value
        # Every attempt, so a failed run stays visible after its re-run; oldest first.
        for m in reversed(store.get_recent_metrics(dataset, stage, n=60, with_replaced=True)):
            metrics.append({"run_id": m.run_id, "at": m.ts_run, "row_count": m.row_count,
                            "freshness_minutes": m.freshness_minutes, "null_rate": m.null_rate,
                            "incident_severity": flagged.get(m.run_id),
                            "flagged_metrics": sorted(raised.get(m.run_id, ()))})
    jobs = [{"run_id": r, "period_end": pe, "attempt": att, "job": s.job_name, "status": s.status.value,
             "duration_seconds": s.duration_seconds} for r, pe, att, s in store.get_recent_ops(dataset, 60)]
    checks = store.get_recent_checks(dataset, 60)
    tests: Dict[str, Dict[str, Any]] = {}
    for _, _, _, c in checks:  # oldest first, so the last failure seen is the newest
        row = tests.setdefault(c.name, {"test": c.name, "model": c.stage, "pass": 0, "warn": 0, "fail": 0,
                                        "error": 0, "last_failure": ""})
        row[c.status.value] = row.get(c.status.value, 0) + 1
        if c.status.value != "pass":
            row["last_failure"] = c.message or c.status.value
    return {
        "stages": stages, "stage": stage, "metrics": metrics, "jobs": jobs,
        "tests": sorted(tests.values(), key=lambda r: -(r["fail"] + r["error"] + r["warn"])),
        "test_runs": len({r for r, *_ in checks}),
    }


_JOB_METRICS = {"operational.timeout": "duration_seconds", "operational.slow": "duration_seconds",
                "operational.retry_storm": "retries", "row_count_bounds": "row_count"}
_DUPLICATE_LIMIT = 0.01  # check_uniqueness's threshold


def _contract_limit(metric: str, intent: Optional[IntentConfig]) -> Optional[Dict[str, Optional[float]]]:
    """The limit the contract sets on *metric*, or None when it sets none."""
    if intent is None:
        return None
    kind, _, col = metric.partition(".")
    high = None
    if metric == "row_count" and (v := intent.expected_volume):
        return {"low": v.min_rows, "high": v.max_rows}
    if kind == "mean_range" and (r := intent.mean_ranges.get(col)):
        return {"low": r.min, "high": r.max}
    if metric == "freshness_minutes" and intent.freshness_sla_minutes > 0:
        high = intent.freshness_sla_minutes
    elif kind == "null_rate":
        high = intent.accepted_null_pct.get(col)
    elif metric == "uniqueness.duplicate_rate" and intent.unique_key:
        high = _DUPLICATE_LIMIT
    elif kind == "rule":
        high = next((r.max_violation_pct for r in intent.row_rules if r.name == col), None)
    elif kind == "accepted_values" and col in intent.accepted_values:
        high = 0.0
    return None if high is None else {"low": None, "high": high}


def measures(store, dataset: str, step: str, intent: Optional[IntentConfig], tables) -> List[Dict[str, Any]]:
    """Every number checked at *step*: its last 60 runs, the range it should stay in, and whether the
    newest run is inside it. What broke comes first."""
    newest = next(iter(store.list_runs(dataset, 1)), None)
    raised: Dict[str, Dict[str, tuple]] = {}  # metric -> run -> (severity, incident)
    for inc in store.list_incidents(500):
        if inc.dataset != dataset or inc.status in _NO_PROBLEM:
            continue
        for a in inc.anomalies:
            if a.stage == step:
                runs = raised.setdefault(_JOB_METRICS.get(a.metric, a.metric), {})
                if a.run_id not in runs or SEVERITY_RANK[a.severity_hint.value] < SEVERITY_RANK[runs[a.run_id][0]]:
                    runs[a.run_id] = (a.severity_hint.value, inc)
    out: List[Dict[str, Any]] = []

    def add(metric: str, points: List[Dict[str, Any]], band, forming=None):
        if all(p["value"] is None for p in points):
            return
        last, found = points[-1], raised.get(metric, {})
        hit = found.get(last["run_id"]) if last["run_id"] == newest else None
        live = hit and hit[1].status not in _CLEARED
        state = "outside" if live else "learning" if forming else "none" if band is None else "ok"
        out.append({"metric": metric, "value": last["value"], "state": state, "band": band, "forming": forming,
                    "severity": hit[0] if live else None, "incident_id": hit[1].incident_id if live else None,
                    "anomaly": {"run_id": last["run_id"], "value": last["value"]} if live else None,
                    "points": [{**p, "in_baseline": p["run_id"] not in found} for p in points]})

    recent = list(reversed(store.get_recent_metrics(dataset, step, n=60, with_replaced=True)))
    if recent:
        last = recent[-1]
        before = store.get_metrics_before(dataset, step, last.ts_run,
                                          baseline_fetch_n(intent) if intent else config.BASELINE_WINDOW,
                                          baseline_only=True)
        history = same_day_kind(before, last.ts_run, intent) if intent else before[: config.BASELINE_WINDOW]
        names = ["row_count", "freshness_minutes", *(f"null_rate.{c}" for c in last.null_rate),
                 *(f"mean_range.{c}" for c in last.column_means), *last.rule_violations]
        if intent and set(intent.unique_key) <= {c.name for c in last.schema_}:  # checked only with the whole key
            names.append("uniqueness.duplicate_rate")
        for metric in names:
            band, forming = _contract_limit(metric, intent), None
            if band is None and metric.partition(".")[0] not in ("row_count", "null_rate"):
                continue  # only these two are compared with earlier runs; the rest needs a contract
            if band is None:
                values = [v for m in history if (v := _value(m, metric)) is not None]
                band = _usual_range(values)
                forming = {"have": len(values), "need": config.MIN_BASELINE} if band is None else None
            add(metric, [{"run_id": m.run_id, "at": m.ts_run, "value": _value(m, metric)} for m in recent],
                band, forming)

    signals = [(r, pe, s) for r, pe, _, s in store.get_recent_ops(dataset, 60) if s.job_name == step]
    if signals:
        own = intent and intent.job_limits.get(step.removeprefix("task:"))
        limits = (own or intent) if intent and is_limited(intent, step, tables) else None
        for metric, limit in (("duration_seconds", "max_duration_seconds"), ("retries", "max_retries")):
            high = getattr(limits, limit, None)
            add(metric, [{"run_id": r, "at": pe, "value": getattr(s, metric)} for r, pe, s in signals],
                None if high is None else {"low": None, "high": high})
    return sorted(out, key=lambda m: SEVERITY_RANK.get(m["severity"], 9))


def overview(store, contract_of) -> List[Dict[str, Any]]:
    """One row per dataset: where its newest run broke, how much is outside, and who owns it."""
    waiting = [i for i in store.get_open_incidents() if needs_attention(i)]
    out = []
    for r in store.last_runs():
        dataset, run_id = r["dataset"], r["run_id"]
        found = flow(store, run_id, dataset)
        intent = contract_of(store, dataset)
        bad = [s for s in found["stages"] if s["severity"] and not s["handled"]]
        mine = sorted((i for i in waiting if i.dataset == dataset), key=lambda i: SEVERITY_RANK.get(severity(i), 9))
        live = [a for i in found["incidents"] if i.status not in _CLEARED | _NO_PROBLEM
                for a in i.anomalies if a.run_id == run_id]
        have = len(store.list_runs(dataset, config.MIN_BASELINE))
        out.append({
            "dataset": dataset, "last_run_id": run_id, "last_run_at": r["recorded_at"],
            "steps": len(found["stages"]), "broke_at": bad[0]["id"] if bad else None,
            "severity": min((s["severity"] for s in bad), key=SEVERITY_RANK.__getitem__, default=None),
            "outside": len({(a.stage, a.metric) for a in live}),
            "needs_attention": len(mine), "incident_id": mine[0].incident_id if mine else None,
            "owner": intent.owner if intent else None,
            "learning": {"have": have, "need": config.MIN_BASELINE} if have < config.MIN_BASELINE else None})
    return sorted(out, key=lambda d: SEVERITY_RANK.get(d["severity"], 9))
