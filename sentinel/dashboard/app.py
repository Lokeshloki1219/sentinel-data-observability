"""
Sentinel — Streamlit Dashboard (§13).

Health timeline, incident feed, approve/reject/modify controls
with action preview. Implements the full 4-way resolution routing UI.
"""

from __future__ import annotations

import hmac
import html
import logging
import os
import re
import threading
from urllib.parse import quote
from zoneinfo import ZoneInfo

import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from plotly.subplots import make_subplots

from sentinel.action.executor import ActionExecutor
from sentinel.action.preview import preview_action
from sentinel.action.registry import ACTION_REGISTRY, get_action, is_blocked
from sentinel.action.rerun import make_rerun_fn, rerun_unavailable
from sentinel.config import config
from sentinel.dashboard.flow_graph import render_flow
from sentinel.governance.approval import (
    StaleIncident,
    execute_approved_action,
    process_resolution,
    snooze_expired,
    undo_action,
)
from sentinel.governance.audit import verify_audit_chain
from sentinel.governance.policy import confirmation_ok, confirmation_phrase, evaluate_gate
from sentinel.governance.resolution import WATCHABLE, check_auto_resolution, unreported
from sentinel.integrations.airflow import task_for
from sentinel.intent.parser import load_contract, load_intent
from sentinel.memory.store import MemoryStore
from sentinel.observability.detection.engine import max_severity
from sentinel.observability.store import SentinelStore, StoreBusy
from sentinel.orchestrator import process_run
from sentinel.pipeline.faults import FaultSpec
from sentinel.pipeline.flows import run_pipeline
from sentinel.schemas import (
    ActionType,
    DecisionType,
    GateType,
    Incident,
    IncidentStatus,
    ReasonCode,
    Resolution,
)

logger = logging.getLogger(__name__)

# Pipeline lineage (stage order + display labels) for the flow graph.
_STAGE_ORDER = ["raw_transactions", "cleaned_typed", "enriched", "fraud_scoring_features"]
_STAGE_LABELS = {
    "raw_transactions": "raw",
    "cleaned_typed": "cleaned",
    "enriched": "enriched",
    "fraud_scoring_features": "fraud_features",
}
_DATA_CHECKS = {"freshness", "volume", "null_rate", "schema", "distribution",
                "validity", "uniqueness"}


def _op_badge(a) -> str:
    """Human-readable badge for an operational anomaly (reason from metric)."""
    reason = a.metric.split(".")[-1]
    return {
        "oom": "OOM (exit 137)",
        "timeout": "timeout",
        "slow": "slow job",
        "job_failed": "job failed",
        "retry_storm": f"retry ×{a.observed}",
    }.get(reason, reason)


# ── Initialise singletons ────────────────────────────────────────────────

@st.cache_resource
def _get_memory_store() -> MemoryStore:
    return MemoryStore(str(config.CHROMA_DIR))


# ── Page config ──────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Sentinel — Pipeline Observability",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

SEVERITY_COLORS = {
    "low": "#22c55e",
    "medium": "#f59e0b",
    "high": "#f97316",
    "critical": "#ef4444",
}
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}

STATUS_COLORS = {
    "open": "#3b82f6",
    "awaiting_approval": "#f59e0b",
    "acted": "#8b5cf6",
    "resolved": "#22c55e",
    "suppressed": "#6b7280",
    "acknowledged_manual": "#06b6d4",
    "snoozed": "#a78bfa",
    "rejected": "#ef4444",
    "report_invalid": "#dc2626",
}


STATUS_LABELS = {
    "open": "Open",
    "awaiting_approval": "Awaiting approval",
    "acted": "Acted · confirming",
    "resolved": "Resolved",
    "suppressed": "Not a problem",
    "acknowledged_manual": "Manual fix",
    "snoozed": "Snoozed",
    "rejected": "Rejected",
    "report_invalid": "Report invalid",
}

_CSS = """
<style>
.block-container{padding-top:3.4rem;padding-bottom:3rem;max-width:1440px}
.sn-brand{display:flex;align-items:baseline;gap:.75rem;flex-wrap:wrap}
.sn-brand .t{font-size:1.65rem;font-weight:700;letter-spacing:-.015em;color:#f1f5f9}
.sn-brand .s{color:#94a3b8;font-size:.92rem}
.sn-kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:.7rem;margin:1rem 0 1.2rem}
.sn-kpi{background:#161b26;border:1px solid #243044;border-radius:12px;padding:.7rem .9rem}
.sn-kpi .l{color:#94a3b8;font-size:.72rem;text-transform:uppercase;letter-spacing:.07em}
.sn-kpi .v{font-size:1.55rem;font-weight:700;margin-top:.1rem;line-height:1.2}
.sn-kpi .h{color:#64748b;font-size:.74rem;margin-top:.1rem}
.sn-pill{display:inline-block;padding:.08rem .55rem;border-radius:999px;font-size:.74rem;
  font-weight:600;border:1px solid;white-space:nowrap}
.sn-meta{display:flex;flex-wrap:wrap;align-items:center;gap:.35rem 1.1rem;color:#94a3b8;
  font-size:.84rem;margin:.1rem 0 .4rem}
.sn-meta b{color:#e2e8f0;font-weight:600}
.sn-meta code{font-size:.8rem}
.sn-h{color:#94a3b8;font-size:.72rem;text-transform:uppercase;letter-spacing:.08em;
  margin:.9rem 0 .3rem;font-weight:600}
.sn-rc{font-size:1.04rem;font-weight:600;line-height:1.45;color:#f1f5f9}
.sn-dx{border-left:3px solid #334155;padding:.15rem 0 .15rem .7rem;margin:.35rem 0}
.sn-dx .c{font-weight:600;color:#e2e8f0}
.sn-dx .g{color:#94a3b8;font-size:.86rem}
.sn-dx .f{color:#a5b4fc;font-size:.86rem}
.sn-side{color:#94a3b8;font-size:.84rem;line-height:1.55}
.sn-side b{color:#e2e8f0}
@media (max-width: 900px){.sn-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
"""


def _e(x) -> str:
    """Escape anything that reaches raw HTML (incident data and LLM text are untrusted).

    Line breaks become <br>: a blank line would end the HTML block, and Markdown would then
    turn the rest of the text into live links and images."""
    return re.sub(r"\r\n|\r|\n", "<br>", html.escape(str(x), quote=True))


def _or_dash(x) -> str:
    """A limit for display: "—" only when unset, so a limit of 0 still shows."""
    return "—" if x is None else str(x)


def _pill(text: str, color: str) -> str:
    return (f'<span class="sn-pill" style="background:{color}1f;color:{color};'
            f'border-color:{color}55">{_e(text)}</span>')


def _sev_pill(sev: str) -> str:
    return _pill(sev.upper(), SEVERITY_COLORS.get(sev, "#94a3b8"))


def _status_pill(status: str) -> str:
    return _pill(STATUS_LABELS.get(status, status), STATUS_COLORS.get(status, "#94a3b8"))


def _severity(inc: Incident) -> str:
    return (inc.report.severity if inc.report else max_severity(inc.anomalies)).value


def _access_gate() -> bool:
    """Optional shared-password gate (SENTINEL_DASHBOARD_PASSWORD) + required operator name."""
    expected = os.getenv("SENTINEL_DASHBOARD_PASSWORD", "")
    if expected and not st.session_state.get("auth_ok"):
        _, mid, _ = st.columns([1, 1.2, 1])
        with mid, st.container(border=True):
            st.markdown('<div class="sn-brand"><span class="t">🛡️ Sentinel</span>'
                        '<span class="s">Pipeline observability</span></div>', unsafe_allow_html=True)
            with st.form("login", border=False):
                pw = st.text_input("Dashboard password", type="password", key="auth_pw")
                ok = st.form_submit_button("Sign in", type="primary", use_container_width=True)
            if ok and pw:
                if hmac.compare_digest(pw.encode(), expected.encode()):  # bytes: non-ASCII passwords work
                    st.session_state["auth_ok"] = True
                    st.session_state.pop("auth_pw", None)
                    st.rerun()
                st.error("Wrong password.")
        st.stop()
    brand, who = st.columns([4, 1.3], vertical_alignment="bottom")
    brand.markdown('<div class="sn-brand"><span class="t">🛡️ Sentinel</span>'
                   '<span class="s">Data-pipeline observability · detect → diagnose → decide</span></div>',
                   unsafe_allow_html=True)
    name = who.text_input("Operator", key="operator_name", placeholder="Your name (required to decide)",
                          help="Recorded on every decision and in the audit log.")
    st.session_state["operator"] = name.strip()[:64]
    return bool(st.session_state["operator"])


def _operator() -> str:
    return st.session_state.get("operator", "")


def _needs_attention(i: Incident) -> bool:
    return i.status in _NEEDS_ATTENTION or snooze_expired(i)


def _render_header(store: SentinelStore, incidents: list[Incident], dataset: str, elsewhere: int):
    attention = [i for i in incidents if _needs_attention(i)]
    critical = sum(1 for i in attention if _severity(i) == "critical")
    confirming = sum(1 for i in incidents if i.status == IncidentStatus.acted)
    runs = store.count_runs(dataset)
    intact, _ = verify_audit_chain(store)
    unchained = store.count_unchained_audit_rows()

    def kpi(label, value, hint, color="#f1f5f9"):
        return (f'<div class="sn-kpi"><div class="l">{_e(label)}</div>'
                f'<div class="v" style="color:{color}">{_e(value)}</div>'
                f'<div class="h">{_e(hint)}</div></div>')

    st.markdown(
        '<div class="sn-kpis">'
        + kpi("Needs attention", len(attention), "open, awaiting approval or snooze expired",
              "#f59e0b" if attention else "#22c55e")
        + kpi("Critical", critical, "among those needing attention", "#ef4444" if critical else "#f1f5f9")
        + kpi("Confirming a fix", confirming, f"waiting for {config.AUTO_RESOLVE_K} clean runs")
        + kpi("Runs observed", runs, dataset)
        + kpi("Audit log", "Intact" if intact else "BROKEN",
              f"{unchained} older entries not verifiable" if unchained else "hash chain verified on load",
              "#22c55e" if intact else "#ef4444")
        + "</div>",
        unsafe_allow_html=True,
    )
    if elsewhere:
        st.caption(f"⚠️ {elsewhere} incident(s) in other datasets need attention: pick them in the sidebar.")


def _render_sidebar(store: SentinelStore) -> str:
    """The sidebar, with the dataset the whole page shows (newest run's dataset first)."""
    with st.sidebar:
        datasets = store.datasets_by_latest_run() or store.contract_datasets() or ["transactions"]
        dataset = st.selectbox("Dataset", datasets, key="sidebar_dataset")
        intent = load_contract(store, dataset)
        st.markdown(f'<div class="sn-h">Data contract · {_e(dataset)}</div>', unsafe_allow_html=True)
        ev = intent.expected_volume
        rules = [
            ("Owner", intent.owner),
            ("Consumers", ", ".join(intent.consumers) or "—"),
            ("Criticality", intent.criticality.value),
            ("Freshness SLA", f"{intent.freshness_sla_minutes} min"),
            ("Volume", f"{ev.min_rows:,}–{ev.max_rows:,} rows" if ev else "statistical only"),
            ("Null limits", ", ".join(f"{c} ≤ {v:.0%}" for c, v in intent.accepted_null_pct.items()) or "—"),
            ("Ranges", ", ".join(f"{c} {r.min}–{r.max:,.0f}" for c, r in intent.expected_ranges.items()) or "—"),
            ("Unique key", " + ".join(intent.unique_key) or "—"),
            ("Drift watched", ", ".join(intent.key_columns) or "—"),
            ("Job limits", f"{_or_dash(intent.max_duration_seconds)} s · {_or_dash(intent.max_retries)} retries"
             + "".join(f"; {j}: {_or_dash(lim.max_duration_seconds)} s · {_or_dash(lim.max_retries)} retries"
                       for j, lim in intent.job_limits.items())),
        ]
        st.markdown('<div class="sn-side">' + "".join(
            f"<b>{_e(k)}</b> · {_e(v)}<br>" for k, v in rules) + "</div>", unsafe_allow_html=True)
        client = ([("Rule", f"{r.name} (≤ {r.max_violation_pct:.1%} rows)") for r in intent.row_rules]
                  + [("Allowed", f"{c} ∈ {{{', '.join(map(str, v))}}}") for c, v in intent.accepted_values.items()]
                  + [("Mean", f"{c} {r.min}–{r.max}") for c, r in intent.mean_ranges.items()])
        if client:
            st.markdown('<div class="sn-h">Client rules</div>', unsafe_allow_html=True)
            st.markdown('<div class="sn-side">' + "".join(
                f"<b>{_e(k)}</b> · {_e(v)}<br>" for k, v in client) + "</div>", unsafe_allow_html=True)
        st.caption("Only what this contract declares, plus statistical drift on the watched "
                   "columns, is checked. Anything not written here is not.")
        st.markdown('<div class="sn-h">Severity</div>', unsafe_allow_html=True)
        st.markdown(" ".join(_sev_pill(s) for s in SEVERITY_COLORS), unsafe_allow_html=True)
    return dataset


@st.cache_resource
def _render_lock() -> threading.Lock:
    """One page render at a time in this process: two approvals of the same incident must not both
    see it waiting and both run its action (an Airflow clear can't be taken back)."""
    return threading.Lock()


def main():
    st.markdown(_CSS, unsafe_allow_html=True)
    _access_gate()
    # Opened per rerun, not kept: DuckDB lets one process write a file, so a held store would
    # stop Airflow tasks and scripts from recording runs while the dashboard is open.
    with _render_lock():
        try:
            store = SentinelStore.open(config.DB_URL)
        except StoreBusy:  # DuckDB's one-writer lock; any other error (e.g. a wrong password) shows
            st.info("Sentinel is recording a run. Refresh in a moment.")
            st.stop()
        try:
            _render_page(store)
        finally:
            store.close()


def _render_page(store: SentinelStore):
    memory_store = _get_memory_store()
    executor = ActionExecutor(store, rerun_fn=make_rerun_fn(store, memory_store))

    try:
        everywhere = store.list_incidents(500)
    except Exception:
        everywhere = []
    dataset = _render_sidebar(store)
    incidents = [i for i in everywhere if i.dataset == dataset]
    _render_header(store, incidents, dataset,
                   elsewhere=sum(1 for i in everywhere if i.dataset != dataset and _needs_attention(i)))

    n_att = sum(1 for i in incidents if _needs_attention(i))
    tab_incidents, tab_flow, tab_health, tab_audit = st.tabs(
        [f"🚨 Incidents ({n_att})", "🔀 Pipeline flow", "📈 Health", "📋 Audit log"]
    )

    with tab_flow:
        _render_pipeline_flow(store, memory_store, executor, dataset)

    with tab_health:
        _render_health_timeline(store, dataset)

    with tab_incidents:
        _render_incidents(incidents, store, memory_store, executor)

    with tab_audit:
        _render_audit_log(store)


# ── Pipeline Flow ──────────────────────────────────────────────────────────

# Fault presets keyed by the selectbox label.
_FAULT_PRESETS = {
    "None (clean run)": None,
    "row_drop (data: volume)": ("row_drop", "", {"drop_pct": 0.6}),
    "column_null (data: nulls)": ("column_null", "amount", {"null_pct": 0.3}),
    "schema_change (data: schema)": ("schema_change", "oldbalanceOrg", {"action": "drop"}),
    "distribution_shift (data: drift)": ("distribution_shift", "amount", {"factor": 10.0}),
    "stale_data (data: freshness)": ("stale_data", "", {"stale_days": 7}),
    "operational_cause (pipeline → data)": (
        "operational_cause", "enriched",
        {"job_status": "failed", "downstream_fault_type": "row_drop",
         "downstream_target": "rows", "downstream_params": {"drop_pct": 0.85}},
    ),
    "duplicate_rows (data: uniqueness)": ("duplicate_rows", "", {"dup_pct": 0.3}),
    "out_of_range (data: validity)": ("out_of_range", "amount", {"pct": 0.1, "value": -1.0}),
    "oom (pipeline: out-of-memory)": ("oom", "enriched", {}),
    "timeout (pipeline: timeout)": ("timeout", "enriched", {}),
    "slow_job (pipeline: compute)": ("slow_job", "enriched", {}),
    "retry_storm (pipeline: retries)": ("retry_storm", "cleaned_typed", {"retries": 5}),
}


def _run_label(store: SentinelStore, run_id: str, tz: str | None = None) -> str:
    """'period ends … · attempt N · run id' for pickers and hovers."""
    run = store.get_run(run_id) or {}
    pe = run.get("period_end")
    when = f"{pe.astimezone(ZoneInfo(tz or 'UTC')):%Y-%m-%d %H:%M %Z}" if pe else "?"
    attempt = f" · attempt {run['attempt']}" if run.get("attempt") else ""
    return f"period ends {when}{attempt} · {run_id}"


def _flow_order(store: SentinelStore, run_id: str) -> list[str]:
    """A run's jobs and data stages in the order they ran.

    shortcut: ordered by start time; a task that never started is drawn last; one row of boxes,
    draw parallel branches side by side if teams run wide DAGs."""
    order = [s.job_name for s in sorted(store.get_ops_signals(run_id), key=lambda s: s.started_at)]
    return order + [d for d in (store.run_stages(run_id) or {}).get("data", []) if d not in order]


def _render_demo_controls(store: SentinelStore, memory_store: MemoryStore):
    """Run a PaySim batch, optionally with an injected fault (the demo dataset only)."""
    intent = load_intent("transactions")

    st.caption("Run a batch through the four stages, optionally with an injected fault. "
               "Stages light up where it breaks: 🟠 data error · 🔴 pipeline error · ╌▶ caused-by.")
    c1, c2, c3 = st.columns([3, 1, 1], vertical_alignment="bottom")
    fault_label = c1.selectbox("Inject fault", list(_FAULT_PRESETS.keys()), key="flow_fault")
    use_llm = c2.checkbox("LLM report", value=False, key="flow_use_llm",
                          help="Generate an LLM root-cause report (needs a key for SENTINEL_LLM_PROVIDER: "
                               "ANTHROPIC_API_KEY for Claude, the default, or SENTINEL_LLM_API_KEY). "
                               "Off = fast, rules-only runs.")
    run_clicked = c3.button("▶ Run a batch", key="flow_run", use_container_width=True)

    if run_clicked:
        last = store.max_run_day(intent.dataset)
        day = max(600, (last or 0) + 1)  # from the store: unique across sessions/reloads
        preset = _FAULT_PRESETS[fault_label]
        fault_spec = None
        if preset is not None:
            ftype, target, params = preset
            fault_spec = FaultSpec(fault_type=ftype, target=target, params=params, seed=day)

        reporter = None
        if use_llm:
            try:
                from sentinel.reasoning.reporter import make_reporter
                reporter = make_reporter()
            except Exception as exc:
                st.warning(f"LLM disabled: {exc}")

        with st.spinner(f"Running batch ({fault_label})…"):
            manifest = run_pipeline(day=day, fault_spec=fault_spec)
            process_run(manifest, store, intent, memory_store=memory_store,
                        reporter=reporter, auto_resolve=True)
        st.session_state["flow_run_id"] = manifest["run_id"]
        # Point the (keyed) run picker at the new run so the view follows it.
        st.session_state["flow_pick_run_transactions"] = manifest["run_id"]
        st.session_state["flow_msg"] = f"Ran batch → run `{manifest['run_id']}` ({fault_label})"
        st.rerun()  # refresh the header counters with the new run
    if msg := st.session_state.pop("flow_msg", None):
        st.success(msg)


def _render_pipeline_flow(store: SentinelStore, memory_store: MemoryStore, executor: ActionExecutor,
                          dataset: str):
    if dataset == "transactions":  # the PaySim demo: run a batch here
        _render_demo_controls(store, memory_store)
    tz = load_contract(store, dataset).weekend_baseline_tz

    # ── Run picker (revisit any run; from runs, so a run whose build never ran is listed) ──
    recent = store.list_runs(dataset, 25)
    if not recent:
        st.info("No runs yet — click **▶ Run a batch** to begin." if dataset == "transactions"
                else f"No runs of {dataset} recorded yet.")
        return
    labels = {r: _run_label(store, r, tz) for r in recent}
    default_run = st.session_state.get("flow_run_id")
    idx = recent.index(default_run) if default_run in recent else 0
    active_run = st.selectbox("Run", recent, index=idx, key=f"flow_pick_run_{dataset}",
                              format_func=labels.get)
    order = _STAGE_ORDER if dataset == "transactions" else _flow_order(store, active_run)

    # ── Build per-stage state from ops signals + incidents ─────────────
    ops = {s.job_name: s for s in store.get_ops_signals(active_run)}
    # An incident may carry anomalies from later runs (sustained fault attached
    # to it), so select by the anomalies' run, not the incident's first run.
    incidents = store.get_incidents_with_run(active_run)

    # Incidents that are handled no longer represent a live error on the graph.
    _CLEARED = {
        IncidentStatus.resolved,
        IncidentStatus.suppressed,
        IncidentStatus.acknowledged_manual,
    }

    stage_states = []
    for stage in order:
        sig = ops.get(stage)
        ops_failed = sig is not None and sig.status.value in {"failed", "skipped", "upstream_failed"}

        # One incident spans every stage a fault touched: colour by anomaly stage.
        def _here(inc):
            return [a for a in inc.anomalies if a.stage == stage and a.run_id == active_run]
        stage_incs = [inc for inc in incidents if _here(inc)]
        active_incs = [inc for inc in stage_incs if inc.status not in _CLEARED]
        active_anoms = [a for inc in active_incs for a in _here(inc)]

        data_badges = [
            f"{a.check_type.value}: {a.metric.split('.')[-1]}"
            for a in active_anoms if a.check_type.value in _DATA_CHECKS
        ]
        op_anoms = [a for a in active_anoms if a.check_type.value == "operational"]
        op_badges = [_op_badge(a) for a in op_anoms]

        if (ops_failed or op_anoms) and active_incs:
            status = "pipeline_error"
            badges = op_badges or ["job failed"]
        elif data_badges:
            status = "data_error"
            badges = data_badges
        elif stage_incs:           # had issues, but all resolved/suppressed/acknowledged
            status = "healthy"
            badges = ["✓ resolved"]
        else:
            status = "healthy"
            badges = []

        stage_states.append({
            "id": stage, "label": _STAGE_LABELS.get(stage, stage), "status": status,
            "badges": sorted(set(badges))[:3], "correlated_from": None,
        })

    # Correlation: link the operational-error stage to downstream data errors.
    op_idx = next((i for i, s in enumerate(stage_states) if s["status"] == "pipeline_error"), None)
    if op_idx is not None:
        for s in stage_states[op_idx + 1:]:
            if s["status"] == "data_error":
                s["correlated_from"] = order[op_idx]

    components.html(render_flow(stage_states, height=460), height=480, scrolling=False)

    # ── Incidents for this run (reuse the incident card) ───────────────
    st.markdown(f'<div class="sn-h">Incidents in run {_e(active_run)}</div>', unsafe_allow_html=True)
    if not incidents:
        st.success("Clean run: no incidents. ✅")
    else:
        for inc in incidents:
            _render_incident_card(inc, store, memory_store, executor, ns="flow")


# ── Health Timeline ──────────────────────────────────────────────────────

def _data_stages(store: SentinelStore, dataset: str) -> list[str]:
    """The dataset's data stages, from its newest run that read any."""
    if dataset == "transactions":
        return _STAGE_ORDER
    for run_id in store.list_runs(dataset, 10):
        if data := (store.run_stages(run_id) or {}).get("data"):
            return list(data)
    return []


def _render_health_timeline(store: SentinelStore, dataset: str):
    tz = load_contract(store, dataset).weekend_baseline_tz
    stages = _data_stages(store, dataset)
    if stages:
        c1, _ = st.columns([1.4, 3])
        stage = c1.selectbox("Stage", stages, format_func=lambda x: _STAGE_LABELS.get(x, x),
                             key=f"health_stage_{dataset}")
        _render_metric_chart(store, dataset, stage, tz)
    else:
        st.info(f"No data stages recorded for {dataset} yet.")
    _render_job_chart(store, dataset, tz)
    _render_check_strip(store, dataset)


def _render_metric_chart(store: SentinelStore, dataset: str, stage: str, tz: str | None):
    # Every attempt, so a failed run stays visible after its re-run (as in the run picker).
    metrics_list = store.get_recent_metrics(dataset, stage, n=60, with_replaced=True)
    if not metrics_list:
        st.info("No metrics yet. Run a batch from the Pipeline flow tab." if dataset == "transactions"
                else f"No metrics for {stage} yet.")
        return
    metrics_list.reverse()  # oldest first; a day's attempts in the order they ran

    # Runs that raised an incident at this stage, by worst severity.
    flagged = {}
    for inc in store.list_incidents(500):
        for a in inc.anomalies:
            if a.stage == stage:
                cur = flagged.get(a.run_id)
                sev = a.severity_hint.value
                if cur is None or SEVERITY_RANK[sev] < SEVERITY_RANK[cur]:
                    flagged[a.run_id] = sev

    # Plot by run order: synthetic run dates have large gaps that squash the chart.
    x = list(range(1, len(metrics_list) + 1))
    pos = {m.run_id: i for i, m in zip(x, metrics_list)}
    hover = ([f"run {m.run_id}<br>{m.ts_run:%Y-%m-%d %H:%M}" for m in metrics_list] if dataset == "transactions"
             else [_run_label(store, m.run_id, tz).replace(" · ", "<br>") for m in metrics_list])
    null_cols = sorted({c for m in metrics_list for c in m.null_rate})[:5]
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.07,
                        subplot_titles=("Row count", "Freshness (minutes)", "Null rate"))
    fig.add_trace(go.Scatter(x=x, y=[m.row_count for m in metrics_list], mode="lines",
                             name="rows", line=dict(color="#818cf8", width=2),
                             customdata=hover, hovertemplate="%{y:,} rows<br>%{customdata}<extra></extra>"),
                  row=1, col=1)
    fig.add_trace(go.Scatter(x=x, y=[m.freshness_minutes for m in metrics_list], mode="lines",
                             name="freshness", line=dict(color="#38bdf8", width=2)), row=2, col=1)
    for i, col in enumerate(null_cols):
        fig.add_trace(go.Scatter(x=x, y=[m.null_rate.get(col) for m in metrics_list], mode="lines",
                                 name=col, line=dict(width=1.6),
                                 legendgroup="nulls", showlegend=True), row=3, col=1)
    bad = [m for m in metrics_list if m.run_id in flagged]
    if bad:
        fig.add_trace(go.Scatter(
            x=[pos[m.run_id] for m in bad], y=[m.row_count for m in bad], mode="markers", name="incident",
            marker=dict(size=11, symbol="circle-open", line=dict(width=2.5),
                        color=[SEVERITY_COLORS[flagged[m.run_id]] for m in bad]),
            text=[f"{flagged[m.run_id]} incident · run {m.run_id}" for m in bad],
            hoverinfo="text"), row=1, col=1)
    fig.update_layout(height=620, template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", margin=dict(l=10, r=10, t=40, b=10),
                      legend=dict(orientation="h", y=-0.08), hovermode="x unified")
    fig.update_yaxes(gridcolor="#1f2937", zeroline=False)
    fig.update_yaxes(tickformat=".1%", row=3, col=1)
    fig.update_xaxes(gridcolor="#1f2937")
    fig.update_xaxes(title_text="run (oldest → newest)", row=3, col=1)
    st.plotly_chart(fig, use_container_width=True)
    st.caption(f"{len(metrics_list)} runs · circles mark runs that raised an incident at this stage, "
               "coloured by severity.")


_NOT_OK = {"failed", "skipped", "upstream_failed"}


def _render_job_chart(store: SentinelStore, dataset: str, tz: str | None):
    """Each job's duration over the dataset's recent runs; runs where it didn't succeed in red."""
    ops = store.get_recent_ops(dataset, 60)
    if not ops:
        return
    runs = list(dict.fromkeys(r for r, *_ in ops))  # oldest first
    pos = {r: i for i, r in enumerate(runs, 1)}
    hover = {r: _run_label(store, r, tz).replace(" · ", "<br>") for r in runs}
    fig = go.Figure()
    for job in dict.fromkeys(s.job_name for *_, s in ops):
        mine = [(r, s) for r, _, _, s in ops if s.job_name == job]
        fig.add_trace(go.Scatter(
            x=[pos[r] for r, _ in mine], y=[s.duration_seconds for _, s in mine], mode="lines+markers",
            name=job, line=dict(width=1.6), marker=dict(size=4), customdata=[hover[r] for r, _ in mine],
            hovertemplate=f"{job}: %{{y:.1f}} s<br>%{{customdata}}<extra></extra>"))
    bad = [(r, s) for r, _, _, s in ops if s.status.value in _NOT_OK]
    if bad:
        fig.add_trace(go.Scatter(
            x=[pos[r] for r, _ in bad], y=[s.duration_seconds or 0 for _, s in bad], mode="markers",
            name="didn't succeed", marker=dict(size=11, symbol="x", color="#ef4444"),
            text=[f"{s.job_name} {s.status.value}<br>{hover[r]}" for r, s in bad], hoverinfo="text"))
    fig.update_layout(height=360, template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", margin=dict(l=10, r=10, t=40, b=10),
                      title="Jobs: duration (s)", legend=dict(orientation="h", y=-0.32))
    fig.update_yaxes(gridcolor="#1f2937", zeroline=False)
    fig.update_xaxes(gridcolor="#1f2937", title_text="run (oldest → newest)")
    st.plotly_chart(fig, use_container_width=True)


def _render_check_strip(store: SentinelStore, dataset: str):
    """Each reported check (dbt test) over the dataset's recent runs."""
    checks = store.get_recent_checks(dataset, 60)
    if not checks:
        return
    import pandas as pd
    rows = {}
    for _, _, _, c in checks:  # oldest first, so the last failure seen is the newest
        row = rows.setdefault(c.name, {"Test": c.name, "Model": c.stage or "—",
                                       "pass": 0, "warn": 0, "fail": 0, "error": 0, "Last failure": ""})
        row[c.status.value] = row.get(c.status.value, 0) + 1
        if c.status.value != "pass":
            row["Last failure"] = c.message or c.status.value
    table = sorted(rows.values(), key=lambda r: -(r["fail"] + r["error"] + r["warn"]))
    st.markdown(f'<div class="sn-h">Tests over the last {len({r for r, *_ in checks})} runs</div>',
                unsafe_allow_html=True)
    st.dataframe(pd.DataFrame(table), hide_index=True, use_container_width=True,
                 height=min(38 + 35 * len(table), 360))


# ── Incidents ────────────────────────────────────────────────────────────

_NEEDS_ATTENTION = {IncidentStatus.open, IncidentStatus.awaiting_approval, IncidentStatus.report_invalid}
_CLOSED = {IncidentStatus.resolved, IncidentStatus.suppressed, IncidentStatus.rejected,
           IncidentStatus.acknowledged_manual}
_VIEWS = {
    "Needs attention": lambda i: i.status in _NEEDS_ATTENTION or snooze_expired(i),
    "Confirming": lambda i: i.status == IncidentStatus.acted,
    "Snoozed": lambda i: i.status == IncidentStatus.snoozed and not snooze_expired(i),
    "Closed": lambda i: i.status in _CLOSED,
    "All": lambda i: True,
}


def _render_incidents(all_incidents: list[Incident], store: SentinelStore,
                      memory_store: MemoryStore, executor: ActionExecutor):
    if not all_incidents:
        st.info("No incidents yet. Run a batch with a fault from the Pipeline flow tab.")
        return

    c1, c2, c3 = st.columns([2.4, 1.6, 1.6])
    counts = {v: sum(1 for i in all_incidents if f(i)) for v, f in _VIEWS.items()}
    view = c1.segmented_control("View", list(_VIEWS), default="Needs attention",
                                format_func=lambda v: f"{v} · {counts[v]}", key="inc_view") or "All"
    sevs = c2.multiselect("Severity", list(SEVERITY_COLORS), key="inc_sev",
                          placeholder="Any severity")
    q = c3.text_input("Search", key="inc_q", placeholder="stage, metric, run or id").strip().lower()

    shown = [i for i in all_incidents if _VIEWS[view](i)]
    if sevs:
        shown = [i for i in shown if _severity(i) in sevs]
    if q:
        def hay(i):
            return " ".join([i.incident_id, i.run_id, i.stage, i.dataset]
                            + [a.metric for a in i.anomalies]).lower()
        shown = [i for i in shown if q in hay(i)]
    if view == "Needs attention":
        shown.sort(key=lambda i: SEVERITY_RANK.get(_severity(i), 9))

    if not shown:
        st.success("Nothing here. ✅" if view == "Needs attention" else "No incidents match.")
        return
    limit = 40
    if len(shown) > limit:
        st.caption(f"Showing {limit} of {len(shown)}. Narrow with the filters above.")
    for incident in shown[:limit]:
        _render_incident_card(incident, store, memory_store, executor, ns="inc")


def _fmt(v) -> str:
    if isinstance(v, dict):
        return ", ".join(f"{k}={x}" for k, x in v.items())
    if isinstance(v, float):
        return f"{v:,.4g}"
    return str(v)


def _headline(inc: Incident) -> str:
    """Short, data-derived summary for the card title (no LLM text)."""
    a = inc.anomalies[0] if inc.anomalies else None
    what = f"{a.check_type.value} · {a.metric}" if a else "no signals"
    more = f" +{len(inc.anomalies) - 1}" if len(inc.anomalies) > 1 else ""
    return what + more


def _render_incident_card(
    incident: Incident,
    store: SentinelStore,
    memory_store: MemoryStore,
    executor: ActionExecutor,
    ns: str = "inc",
):
    severity = _severity(incident)
    sev_emoji = {"low": "🟢", "medium": "🟡", "high": "🟠", "critical": "🔴"}.get(severity, "⚪")
    label = STATUS_LABELS.get(incident.status.value, incident.status.value)

    with st.expander(
        f"{sev_emoji} **{severity.upper()}** · {_STAGE_LABELS.get(incident.stage, incident.stage)} · "
        f"{_headline(incident)} — {label} · `#{incident.incident_id[:8]}`",
        expanded=(ns == "flow") or (incident.status in _NEEDS_ATTENTION or snooze_expired(incident)),
    ):
        # Detection wall-clock (created_at is the batch's synthetic business date).
        det_ts = incident.anomalies[0].detected_at if incident.anomalies else incident.created_at
        st.markdown(
            '<div class="sn-meta">' + _sev_pill(severity) + _status_pill(incident.status.value)
            + f"<span>Stage <b>{_e(incident.stage)}</b></span>"
            + f"<span>Run <code>{_e(incident.run_id)}</code></span>"
            + f"<span>Detected <b>{det_ts:%Y-%m-%d %H:%M} UTC</b></span>"
            + f"<span>Incident <code>{_e(incident.incident_id[:8])}</code></span></div>",
            unsafe_allow_html=True,
        )

        report = incident.report
        if report:
            left, right = st.columns([3, 2], gap="large")
            with left:
                st.markdown('<div class="sn-h">Diagnosis</div>', unsafe_allow_html=True)
                st.markdown(f'<div class="sn-rc">{_e(report.likely_root_cause)}</div>',
                            unsafe_allow_html=True)
                st.markdown(
                    '<div class="sn-meta" style="margin-top:.45rem">'
                    + _pill(report.caused_by.value.replace("_", " "), "#818cf8")
                    + f"<span>Confidence <b>{report.confidence:.0%}</b></span></div>",
                    unsafe_allow_html=True)
                if report.differential:
                    st.markdown('<div class="sn-h">Candidate causes</div>', unsafe_allow_html=True)
                    lc = {"high": "#ef4444", "medium": "#f59e0b", "low": "#64748b"}
                    st.markdown("".join(
                        f'<div class="sn-dx" style="border-color:{lc.get(dc.likelihood.value, "#334155")}">'
                        f'<div class="c">{_e(dc.cause)} '
                        f'<span class="g">· {_e(dc.likelihood.value)}</span></div>'
                        + (f'<div class="g">{_e(dc.signal)}</div>' if dc.signal else "")
                        + (f'<div class="f">Fix: {_e(dc.fix)}</div>' if dc.fix else "")
                        + "</div>" for dc in report.differential), unsafe_allow_html=True)
            with right:
                act = report.suggested_action
                with st.container(border=True):
                    st.markdown('<div class="sn-h" style="margin-top:0">Suggested action</div>',
                                unsafe_allow_html=True)
                    st.markdown(f"<div><b>{_e(act.type.value.replace('_', ' '))}</b>"
                                + (f" → <code>{_e(act.target)}</code>" if act.target else "") + "</div>"
                                + (f"<div class='sn-side'>{_e(act.rationale)}</div>" if act.rationale else ""),
                                unsafe_allow_html=True)  # LLM text: never rendered as Markdown
                if report.evidence:
                    st.markdown('<div class="sn-h">Evidence</div>', unsafe_allow_html=True)
                    st.markdown("".join(f"<div class='sn-side'>• {_e(ev)}</div>" for ev in report.evidence),
                                unsafe_allow_html=True)
        else:
            st.caption("Rules-only incident: no LLM diagnosis was generated for this run.")

        _render_run_context(incident, store, ns)

        if incident.anomalies:
            import pandas as pd
            st.markdown(f'<div class="sn-h">Signals ({len(incident.anomalies)})</div>',
                        unsafe_allow_html=True)
            st.dataframe(
                pd.DataFrame([{
                    "Stage": _STAGE_LABELS.get(a.stage, a.stage), "Check": a.check_type.value,
                    "Metric": a.metric, "Observed": _fmt(a.observed), "Expected": _fmt(a.expected),
                    "Deviation": round(a.deviation, 3), "Severity": a.severity_hint.value,
                    "Detected": a.detected_at.strftime("%H:%M:%S"),
                } for a in incident.anomalies]),
                hide_index=True, use_container_width=True,
                height=min(38 + 35 * len(incident.anomalies), 320),
            )
            if incident.status in WATCHABLE and (missing := unreported(incident, store)):
                st.warning(f"No later run reported {', '.join(missing)} (checked the last "
                           f"{config.AUTO_RESOLVE_K}+ runs), so this incident can't close on its own. "
                           "If it was renamed or removed, close the incident by hand.")

        if incident.status in _DECIDABLE:
            st.markdown('<div class="sn-h">Decision</div>', unsafe_allow_html=True)
            if incident.status == IncidentStatus.snoozed and incident.snoozed_until is not None:
                st.caption(f"💤 Snoozed until {incident.snoozed_until:%Y-%m-%d %H:%M} UTC")
            _render_resolution_controls(incident, store, memory_store, executor, ns=ns)

        if incident.outcome:
            o = incident.outcome
            ttr = (f"{o.time_to_resolution_minutes:.0f} min"
                   if o.time_to_resolution_minutes is not None else "n/a")
            worked = {True: "yes", False: "no", None: "not credited"}[o.fix_worked]
            st.markdown('<div class="sn-h">Outcome</div>', unsafe_allow_html=True)
            st.markdown(
                '<div class="sn-meta">'
                + _pill("Resolved" if o.resolved else "Unresolved", "#22c55e" if o.resolved else "#ef4444")
                + f"<span>Method <b>{_e(o.resolution_method.value)}</b></span>"
                + f"<span>Fix worked <b>{_e(worked)}</b></span>"
                + f"<span>Time to resolve <b>{_e(ttr)}</b></span></div>",
                unsafe_allow_html=True)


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


def _render_run_context(incident: Incident, store: SentinelStore, ns: str):
    """The incident's run: its period and attempt, Airflow links, its jobs and its dbt tests."""
    import pandas as pd
    run = store.get_run(incident.run_id)
    if run is None:
        return
    sigs = store.get_ops_signals(incident.run_id)
    src = run.get("source") or {}
    later = run.get("superseded")
    st.markdown('<div class="sn-h">Run</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="sn-meta">'
        + (f"<span>Period ends <b>{run['period_end']:%Y-%m-%d %H:%M} UTC</b></span>" if run.get("period_end") else "")
        + (f"<span>Attempt <b>{_e(run['attempt'])}</b>{' (a later attempt replaced it)' if later else ''}</span>"
           if run.get("attempt") else "")
        + f"<span>From <b>{_e(src.get('kind') or 'unknown')}</b></span>"
        + (f"<span>dbt build <code>{_e(src['dbt_invocation_id'])}</code></span>"
           if src.get("dbt_invocation_id") else "")
        + "</div>", unsafe_allow_html=True)
    base = os.getenv("AIRFLOW_UI_URL") or os.getenv("AIRFLOW_API_URL", "")
    links = airflow_links(run, incident.stage, [s.job_name for s in sigs], base)
    for col, (label, url) in zip(st.columns(max(len(links), 1)), links):
        col.link_button(label, url, key=f"{ns}_{incident.incident_id}_link_{label}")
    if sigs:
        sigs.sort(key=lambda s: (s.status.value == "success", s.started_at))  # what didn't succeed first
        st.dataframe(pd.DataFrame([{
            "Job": s.job_name, "Status": s.status.value, "Started": f"{s.started_at:%Y-%m-%d %H:%M:%S}",
            "Duration (s)": None if s.duration_seconds is None else round(s.duration_seconds, 1),
            "Retries": s.retries,
        } for s in sigs]), hide_index=True, use_container_width=True, height=min(38 + 35 * len(sigs), 320))
    checks = store.get_check_results(incident.run_id)
    bad = [c for c in checks if c.status.value != "pass"]
    if bad:
        st.markdown(f'<div class="sn-h">Tests not passing ({len(bad)} of {len(checks)})</div>',
                    unsafe_allow_html=True)
        st.dataframe(pd.DataFrame([{"Test": c.name, "Model": c.stage or "—", "Status": c.status.value,
                                    "Message": c.message} for c in bad]),
                     hide_index=True, use_container_width=True, height=min(38 + 35 * len(bad), 280))
    elif checks:
        st.caption(f"All {len(checks)} tests passed in this run.")


_DECIDABLE = {
    IncidentStatus.open,
    IncidentStatus.awaiting_approval,
    IncidentStatus.snoozed,
    IncidentStatus.acted,
    IncidentStatus.report_invalid,
}


def _decide(incident, store, memory_store, decision, reason=ReasonCode.none, **extra) -> Incident:
    resolution = Resolution(incident_id=incident.incident_id, decision=decision, reason=reason,
                            decided_by=_operator(), **extra)
    try:
        return process_resolution(resolution, incident, store, memory_store)
    except StaleIncident as exc:  # another session changed it since this page was drawn
        st.warning(str(exc))
        st.stop()


def _render_approval(incident, action_type, target, store, memory_store, executor, key, modified=False):
    """Preview + gate + approve button for one concrete (action, target)."""
    action_def = get_action(action_type)
    if action_def is None or is_blocked(action_type):
        st.warning(f"`{action_type.value}` is blocked by policy — manual intervention required.")
        return
    if not executor.is_valid_target(target, incident.run_id):
        st.error(f"Target `{target}` is not a stage or job of this run — cannot be approved.")
        return
    unavailable = rerun_unavailable(store.get_run(incident.run_id)) if action_type == ActionType.rerun_job \
        else None
    if unavailable:
        st.button("✅ Approve & execute", key=f"{key}_approve", disabled=True, help=unavailable)
        st.caption(unavailable)
        return

    preview = preview_action(action_type, target, incident.dataset, run_id=incident.run_id, store=store)
    rows_line = (f" | Rows that would move: **{preview.rows_affected}**"
                 if preview.rows_affected is not None else "")
    st.info(
        f"**Preview:** {preview.description}\n\n"
        f"Risk: `{preview.risk_tier.value}` | Reversible: `{preview.reversible}`{rows_line} | "
        f"Effect: {preview.estimated_effect}"
    )
    try:
        gate = evaluate_gate(action_def, load_contract(store, incident.dataset, incident.run_id).criticality)
    except Exception:  # no readable contract: ask for the strongest confirmation, never a weaker one
        logger.exception("No contract for %s; asking for typed confirmation", incident.dataset)
        st.warning(f"No readable contract for `{incident.dataset}`, so this action needs typed confirmation.")
        gate = GateType.blocked if action_def.gate == GateType.blocked else GateType.typed_confirmation

    typed = ""
    if gate == GateType.typed_confirmation:
        typed = st.text_input(f"Type `{confirmation_phrase(incident.incident_id)}` to confirm",
                              key=f"{key}_confirm")
    approve_ok = (bool(_operator()) and preview.rows_affected != 0
                  and confirmation_ok(gate, incident.incident_id, typed))
    if st.button("✅ Approve & execute", key=f"{key}_approve", disabled=not approve_ok):
        extra = {"modified_action": action_def} if modified else {}
        updated = _decide(incident, store, memory_store,
                          DecisionType.modified if modified else DecisionType.approved, **extra)
        result = execute_approved_action(updated, action_type, target, executor, store, _operator())
        if result.get("success") and action_type == ActionType.rerun_job:
            check_auto_resolution(store, memory_store)  # the rerun may be the K-th clean run
        if result.get("success"):
            st.success(f"{result.get('description', 'Done')} — incident is `acted`; it resolves "
                       f"once {config.AUTO_RESOLVE_K} later runs are clean.")
        else:
            st.error(f"Action failed, incident NOT resolved: {result.get('error')}")
        st.rerun()


def _render_resolution_controls(
    incident: Incident,
    store: SentinelStore,
    memory_store: MemoryStore,
    executor: ActionExecutor,
    ns: str = "inc",
):
    """Approve / modify / undo / reject / snooze controls."""
    # Namespace widget keys by render context (tab); the same incident can be
    # shown in multiple tabs, and Streamlit executes every tab each run.
    key_prefix = f"{ns}_{incident.incident_id[:8]}"
    op_missing = not _operator()

    if incident.status == IncidentStatus.acted and incident.executed_action is not None:
        ea = incident.executed_action
        st.info(f"Executed `{ea.type.value}` on `{ea.target}` — waiting for "
                f"{config.AUTO_RESOLVE_K} clean runs to confirm the fix.")
        if get_action(ea.type) is not None and get_action(ea.type).reversible:
            if st.button("↩️ Undo", key=f"{key_prefix}_undo", disabled=op_missing):
                res = undo_action(incident, ea.type, ea.target, executor, store, _operator())
                (st.success if res.get("success") else st.error)(
                    res.get("description") or res.get("error"))
                st.rerun()
        return

    suggested = incident.report.suggested_action if incident.report else None
    if suggested is not None and suggested.type not in {ActionType.none, ActionType.manual}:
        _render_approval(incident, suggested.type, suggested.target, store, memory_store,
                         executor, key=f"{key_prefix}_sug")
    else:
        st.caption("No automated action suggested.")

    with st.expander("✏️ Modify action"):
        types = list(ACTION_REGISTRY.keys())
        m_type = st.selectbox("Action", types, format_func=lambda t: t.value, key=f"{key_prefix}_mtype")
        stages = sorted(executor.allowed(incident.run_id), key=lambda s: (s != incident.stage, s))
        m_target = st.selectbox("Stage", stages,
                                index=stages.index(incident.stage) if incident.stage in stages else 0,
                                key=f"{key_prefix}_mtarget")
        _render_approval(incident, m_type, m_target, store, memory_store, executor,
                         key=f"{key_prefix}_mod", modified=True)

    if op_missing:
        st.caption("Enter your name under **Operator** (top right) to make a decision.")
    col1, col2, col3, col4 = st.columns(4)
    if col1.button("🔇 Not a Problem", key=f"{key_prefix}_not_problem", disabled=op_missing):
        _decide(incident, store, memory_store, DecisionType.rejected, ReasonCode.not_a_problem)
        st.success("Marked not a problem — narrow, expiring suppression rule(s) created.")
        st.rerun()
    if col2.button("🔧 Fix Manually", key=f"{key_prefix}_fix_manual", disabled=op_missing):
        st.session_state[f"{key_prefix}_show_manual"] = True
    if col3.button("💤 Snooze", key=f"{key_prefix}_snooze", disabled=op_missing):
        _decide(incident, store, memory_store, DecisionType.snoozed, ReasonCode.defer)
        st.rerun()
    if col4.button("❌ Wrong Diagnosis", key=f"{key_prefix}_wrong", disabled=op_missing):
        _decide(incident, store, memory_store, DecisionType.rejected, ReasonCode.wrong_diagnosis)
        st.warning("Marked as wrong diagnosis. Negative signal recorded.")
        st.rerun()

    if st.session_state.get(f"{key_prefix}_show_manual"):
        note = st.text_area("Describe how you'll fix this:", key=f"{key_prefix}_note")
        if st.button("Submit Fix Note", key=f"{key_prefix}_submit_note", disabled=op_missing):
            _decide(incident, store, memory_store, DecisionType.rejected, ReasonCode.will_fix_manually,
                    manual_fix_note=note[:2000])
            st.session_state.pop(f"{key_prefix}_show_manual", None)
            st.rerun()


# ── Audit Log ────────────────────────────────────────────────────────────

def _audit_detail(raw) -> str:
    """The stored row is the whole hashed entry; show only its ``detail`` payload."""
    import json
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        d = d.get("detail", d) if isinstance(d, dict) else d
        if isinstance(d, dict):
            return " · ".join(f"{k}: {v}" for k, v in d.items() if v not in (None, "", [], {}))
        return str(d)
    except (ValueError, TypeError):
        return str(raw)


def _render_audit_log(store: SentinelStore):
    try:
        rows = store.get_audit_rows(300)
    except Exception:
        rows = []

    intact, broken_at = verify_audit_chain(store)
    if intact:
        st.success("Hash chain intact: no chained entry has been edited or removed.", icon="🔒")
    else:
        st.error(f"Hash chain BROKEN at entry #{broken_at}: the log was modified.", icon="🚨")
    if unchained := store.count_unchained_audit_rows():
        st.warning(f"{unchained} older entries were written before the hash chain existed; "
                   "they can't be verified.", icon="⚠️")

    if not rows:
        st.info("No audit entries yet.")
        return

    import pandas as pd
    df = pd.DataFrame(rows, columns=["Entry", "Time", "Incident", "Event", "Actor", "Detail"])
    c1, c2 = st.columns([2, 1])
    events = c1.multiselect("Events", sorted(df["Event"].unique()), key="audit_events",
                            placeholder="All events")
    actor = c2.segmented_control("Actor", ["system", "human"], key="audit_actor")
    if events:
        df = df[df["Event"].isin(events)]
    if actor:
        df = df[df["Actor"] == actor]
    df["Incident"] = df["Incident"].map(lambda v: v[:8] if isinstance(v, str) else "")
    df["Detail"] = df["Detail"].map(_audit_detail)
    st.dataframe(df.drop(columns=["Entry"]), use_container_width=True, hide_index=True, height=520,
                 column_config={"Time": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm:ss"),
                                "Detail": st.column_config.TextColumn(width="large")})
    st.caption(f"Newest first · {len(df)} of the latest {len(rows)} entries.")


if __name__ == "__main__":
    main()
