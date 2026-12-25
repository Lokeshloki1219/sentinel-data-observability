"""
Sentinel — Control-Loop Orchestrator (Spec §10).

Implements one full cycle of the operating loop:

    Observe → (detect) → Reason → Propose → (gate) → Remember

for a completed pipeline run.  This is the missing glue that turns the
individual layers into a working system: it runs detection **before** the
current run's metrics are persisted (so the run is never part of its own
baseline), creates and persists :class:`~sentinel.schemas.Incident` records, writes
the audit trail, evaluates the governance gate, routes high/critical
incidents to Slack, and finally runs the auto-resolution detector.

Public entry point: :func:`process_run`.
"""

from __future__ import annotations

import logging
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from sentinel.action.registry import get_action, is_blocked
from sentinel.action.rerun import rerun_unavailable
from sentinel.config import config
from sentinel.governance.audit import log_event
from sentinel.governance.policy import evaluate_gate
from sentinel.governance.resolution import check_auto_resolution
from sentinel.intent.parser import load_intent, unknown_columns
from sentinel.memory.retrieve import retrieve_similar
from sentinel.observability.detection.engine import (
    detect_operational,
    drop_suppressed,
    group_related,
    max_severity,
    run_detection,
)
from sentinel.observability.metrics import compute_metrics
from sentinel.observability.store import to_utc
from sentinel.reasoning.context import assemble_context, columns_by_stage
from sentinel.reasoning.reporter import Reporter
from sentinel.routing.slack import send_incident_to_slack
from sentinel.schemas import (
    ActionType,
    Anomaly,
    AuditEvent,
    CheckStatus,
    CheckType,
    ExternalCheck,
    Incident,
    IncidentStatus,
    IntentConfig,
    OperationalSignals,
    ReasoningOutput,
    SeverityLevel,
)

logger = logging.getLogger(__name__)

# Absolute-contract checks: a breach says nothing about the run's volume,
# null rates or distributions, so it does not keep the run out of baselines.
_CONTRACT_CHECKS = {CheckType.freshness, CheckType.validity, CheckType.uniqueness}

# Action types that never require an approval gate (no real action proposed).
_NON_ACTIONABLE = {ActionType.none, ActionType.manual}


def observe_run(
    store,
    contract,
    *,
    period_end: datetime,
    stages: Optional[Dict[str, pd.DataFrame]] = None,
    signals: Optional[List[OperationalSignals]] = None,
    checks: Optional[List[ExternalCheck]] = None,
    delivery_id: Optional[str] = None,
    probe: bool = False,
    source: Optional[Dict[str, Any]] = None,
    keep_rows: bool = False,
    code_version: str = "",
    **kwargs,
) -> List[Incident]:
    """Tell Sentinel what one pipeline run produced; returns the incidents it opened.

    Args:
        store: the :class:`~sentinel.observability.store.SentinelStore` that keeps the results.
        contract: an :class:`~sentinel.schemas.IntentConfig`, or a dataset name to load.
        period_end: timezone-aware end of the data this run covers (the run clock).
        stages: ``{stage name: DataFrame}`` in pipeline order.
        signals: one :class:`~sentinel.schemas.OperationalSignals` per job (its ``run_id`` is set here).
        checks: results of the team's own checks (:class:`~sentinel.schemas.ExternalCheck`, e.g. dbt tests).
        delivery_id: idempotency token; the same delivery for the same period is ignored.
        probe: a test or placeholder run, never counted as the period's delivery.
        source: where the run came from, e.g. ``{"kind": "demo", "day": 3}``.
        keep_rows: also store the rows (needed for quarantine); off by default.
        code_version: the version of the code that produced the run (e.g. a git SHA); the LLM
            report uses it to tell a deliberate change from an accidental one.
        **kwargs: passed to :func:`process_run` (``memory_store``, ``reporter``, ...). ``slack_webhook``
            defaults to the ``SLACK_WEBHOOK_URL`` setting; pass ``""`` to post nothing.
    """
    kwargs.setdefault("slack_webhook", config.SLACK_WEBHOOK_URL)
    if period_end.tzinfo is None:
        raise ValueError("period_end must be timezone-aware (e.g. ...+00:00)")
    if any(not isinstance(n, str) or not n.strip() for n in (stages or {})):
        raise ValueError("stage names must be non-empty strings")
    for name, df in (stages or {}).items():  # e.g. a Polars table: say so, not an AttributeError deep inside
        if not isinstance(df, pd.DataFrame):
            raise TypeError(f"stage '{name}' must be a pandas DataFrame (got {type(df).__name__}); "
                            "convert it first, e.g. Polars' .to_pandas()")
        if not df.columns.is_unique:
            raise ValueError(f"stage '{name}' has more than one column named "
                             f"{sorted(set(df.columns[df.columns.duplicated()]), key=str)}; rename or drop one")
    for what, names in (("check", [c.name for c in checks or []]), ("job", [s.job_name for s in signals or []])):
        if len(names) != len(set(names)):  # stored by name: a second one would silently replace the first
            raise ValueError(f"{what} names must be unique in a run: "
                             f"{sorted({n for n in names if names.count(n) > 1})}")
    if keep_rows:  # refuse up front: a stored-but-rowless delivery couldn't be retried
        if store.pg:
            raise ValueError("keep_rows needs a DuckDB store; on Postgres, rows stay in your own warehouse")
        for name in stages or {}:
            store._safe_table(name)
    intent = contract if isinstance(contract, IntentConfig) else load_intent(contract)
    run_id = uuid.uuid4().hex[:12]
    manifest = {
        "run_id": run_id,
        "reference_now": period_end,
        "batches": dict(stages or {}),
        "operational_signals": {s.job_name: s.model_copy(update={"run_id": run_id}) for s in signals or []},
        "checks": list(checks or []),
        "delivery_id": delivery_id,
        "probe": probe,
        "source": source,
        "keep_rows": keep_rows,
        "pipeline_version": code_version,
    }
    return process_run(manifest, store, intent, **kwargs)


def process_run(
    manifest: Dict[str, Any],
    store,
    intent: IntentConfig,
    memory_store=None,
    reporter: Optional[Reporter] = None,
    slack_webhook: str = "",
    auto_resolve: bool = True,
) -> List[Incident]:
    """Process one run in three phases (see :func:`_process_run` for the parameters):

    1. :func:`_process_run` as one transaction: a run that stops part-way leaves no metrics,
       rows, incidents or audit entries behind, so its retry starts clean. New incidents are
       saved ``open`` with no report. (Memory records already written are not undone.)
    2. With a reporter, each new incident's report is written outside any transaction (a DuckDB
       file is let go meanwhile), then stored by :func:`_apply_report`. A failed report never
       removes the saved incident.
    3. Slack posts, after the commit (also when phase 2 can't save the reports).

    Called inside an outer transaction (a rerun from an approval), nothing is released and
    phases 2-3 run inside it.
    """
    nested = store._tx_depth > 0
    with store.transaction():
        incidents, pending = _process_run(manifest, store, intent, memory_store, reporter,
                                          slack_webhook, auto_resolve)

    if reporter is not None and pending:
        try:  # the run is committed: this process must get back in, so wait longer than open() does
            with nullcontext() if nested else store.released(wait_seconds=300):
                results = [_generate(reporter, inc) for inc, _, _ in pending]
            with store.transaction():  # pending holds every new incident, in order
                incidents = [_apply_report(inc.incident_id, report, valid, store=store, intent=intent,
                                           allowed_stages=allowed, kept_stages=kept)
                             for (inc, allowed, kept), (report, valid) in zip(pending, results)]
        except Exception:  # _generate catches the reporter's errors: this is the store (reopening, saving)
            if not nested:  # nested, the outer transaction takes the incidents back
                # A retry of this delivery is "already recorded", so this is the incidents' only alert.
                logger.error("Could not save the reports; incidents %s stay saved without them; "
                             "posting Slack with the rules-only severity",
                             [inc.incident_id for inc in incidents])
                _post_to_slack(incidents, slack_webhook)
            raise

    _post_to_slack(incidents, slack_webhook)
    return incidents


def _post_to_slack(incidents: List[Incident], slack_webhook: str) -> None:
    if slack_webhook:  # high/critical only (no-op for low severity)
        for incident in incidents:
            try:
                send_incident_to_slack(incident, slack_webhook)
            except Exception:
                logger.exception("Slack routing failed for incident %s", incident.incident_id)


def _generate(reporter: Reporter, incident: Incident) -> Tuple[Optional[ReasoningOutput], bool]:
    """The reporter's ``(report, valid)``; an exception (network, rate limit) is an invalid report."""
    try:
        return reporter.generate_report(incident.context_used)
    except Exception:
        logger.exception("Report generation failed for incident %s", incident.incident_id)
        return None, False


def _process_run(
    manifest: Dict[str, Any],
    store,
    intent: IntentConfig,
    memory_store=None,
    reporter: Optional[Reporter] = None,
    slack_webhook: str = "",
    auto_resolve: bool = True,
) -> Tuple[List[Incident], List[tuple]]:
    """Process one completed pipeline run (spec §10), up to saving its incidents.

    Parameters
    ----------
    manifest:
        The dict returned by :func:`sentinel.pipeline.flows.run_pipeline`.
    store:
        :class:`~sentinel.observability.store.SentinelStore`.
    intent:
        The dataset's :class:`~sentinel.schemas.IntentConfig`.
    memory_store:
        Optional :class:`~sentinel.memory.store.MemoryStore` for retrieval/writing.
    reporter:
        Optional :class:`~sentinel.reasoning.reporter.Reporter`, used by :func:`process_run`
        after this returns.  When ``None`` the LLM is skipped and incidents carry a
        rules-only severity with no report (useful for fast, offline evaluation).
    slack_webhook:
        Slack incoming-webhook URL; :func:`process_run` routes high/critical incidents here.
    auto_resolve:
        When ``True`` (default) the auto-resolution detector runs after the
        cycle.

    Returns
    -------
    (incidents, pending)
        The incidents created during this cycle (saved ``open``, no report), and for each one
        ``(incident, allowed_stages, kept_stages)`` for :func:`_apply_report`.
    """
    run_id: str = manifest["run_id"]
    dataset = intent.dataset
    # The run clock is the end of the data's period; a naive time is read as UTC.
    reference_now: datetime = to_utc(manifest.get("reference_now") or datetime.now(timezone.utc))
    probe = bool(manifest.get("probe"))
    signals: Dict[str, OperationalSignals] = manifest.get("operational_signals", {})
    data_stages = list(manifest["batches"])
    stage_order = _stage_order(data_stages, signals.values())  # upstream jobs before what they feed
    jobs = [j for j in stage_order if j not in data_stages]  # jobs with no data stage
    keep_rows = manifest.get("keep_rows", True) and not store.pg  # Postgres keeps no rows: no quarantine

    # ── 0. Run identity: the store alone decides attempts (one transaction with the rest) ──
    if not store.record_run(run_id, dataset, reference_now, delivery_id=manifest.get("delivery_id"),
                            probe=probe, fault_injected=bool(manifest.get("fault_injected")),
                            day=manifest.get("day"), source=manifest.get("source"),
                            stages={"data": data_stages, "signals": jobs, "kept": keep_rows}):
        logger.info("Delivery %s for %s at %s is already recorded; nothing to do",
                    manifest.get("delivery_id"), dataset, reference_now.isoformat())
        return [], []

    # A delivered run of a later period is stored: this one is a backfill (or a late day).
    backfill = not probe and store.has_period(dataset, reference_now)

    # Kept per run for its incidents' gate; a test run's contract must not replace the dataset's.
    store.save_contract(intent, run_id, latest=not probe)

    # ── 1. Observe + detect (per stage), then persist ───────────────────────
    all_anomalies: List[Anomaly] = []
    raw_all: List[Anomaly] = []  # every raw anomaly: anomalous signals stay out of baselines
    current: Dict[str, Any] = {}  # this run's metrics per stage, for the incident context
    kept: set = set()  # stages whose rows this run stored (what a quarantine can act on)
    lost: List[str] = []  # stages whose rows it was asked to keep and couldn't
    for stage_name, batch in manifest["batches"].items():
        metrics = compute_metrics(
            run_id=run_id,
            dataset=dataset,
            stage=stage_name,
            batch=batch,
            key_columns=intent.key_columns,
            reference_now=reference_now,
            unique_key=intent.unique_key,
            intent=intent,
        )

        # Detect BEFORE persisting so the current run is not part of its own
        # rolling baseline (and schema diff compares against the true prev run).
        # The stage's operational signal feeds OOM/timeout/slow/retry detection.
        op_sig = signals.get(stage_name)
        raw: List[Anomaly] = []
        anomalies = run_detection(metrics, store, intent, op=op_sig, raw_out=raw, probe=probe,
                                  backfill=backfill)
        current[stage_name] = metrics
        raw_all.extend(raw)

        # Persist metrics + raw batch rows (the latter enables quarantine).
        # Anomalous runs stay out of future baselines (no baseline poisoning).
        store.save_metrics(metrics, baseline_ok=not any(a.check_type not in _CONTRACT_CHECKS for a in raw))
        try:
            if keep_rows and not batch.empty:  # observe_run keeps none by default
                store.save_batch(stage_name, run_id, batch)
                kept.add(stage_name)
        except Exception as exc:
            # Best-effort: a schema-change fault legitimately can't append to a
            # fixed-schema warehouse table; quarantine simply won't apply there.
            logger.warning("Skipped batch persistence for stage %s: %s", stage_name, exc)
            lost.append(stage_name)

        for a in anomalies:
            log_event(
                store,
                event=AuditEvent.anomaly_detected,
                detail={"metric": a.metric, "stage": stage_name, "severity": a.severity_hint.value,
                        "run_id": a.run_id, "anomaly_id": a.anomaly_id},
            )
        all_anomalies.extend(anomalies)

    # ── 1b. Contract entries that name no real column (typos) ───────────────
    known = {c for b in manifest["batches"].values() for c in b.columns} | store.known_columns(dataset)
    typos = unknown_columns(intent, known)
    if typos and manifest["batches"]:  # a signals-only run has no stage to pin it to
        first = next(iter(manifest["batches"]))
        logger.warning("Data contract for %s names unknown columns: %s", dataset, typos)
        all_anomalies.append(Anomaly(
            anomaly_id=str(uuid.uuid4()), run_id=run_id, dataset=dataset, stage=first,
            metric="contract.unknown_column", check_type=CheckType.validity, observed=typos,
            expected="every contract column exists", deviation=float(len(typos)),
            severity_hint=SeverityLevel.high, detected_at=datetime.now(timezone.utc)))

    if keep_rows and (lost or not kept):  # asked to keep rows, stored some or none (empty or not insertable)
        store.mark_rows_not_kept(run_id, kept=bool(kept), lost=lost)

    # ── 1c. Jobs with no data stage (fetches, sensors, dbt tasks) ──────────
    for job in jobs:
        all_anomalies.extend(detect_operational(signals[job], reference_now, data_stages, store, intent,
                                                probe=probe, raw_out=raw_all, backfill=backfill))

    # ── 1d. The team's own checks: a result is a decision already, so no debounce ──
    rules = store.get_active_suppressions(dataset)
    for chk in manifest.get("checks", []):
        if chk.status == CheckStatus.not_run:
            continue
        store.save_check_result(run_id, dataset, chk)
        if chk.status != CheckStatus.pass_:
            all_anomalies.extend(drop_suppressed([_check_anomaly(chk, run_id, dataset)], rules))

    # ── 2. Persist operational signals ──────────────────────────────────────
    flagged = {a.stage for a in raw_all if a.check_type == CheckType.operational}
    for op_sig in signals.values():
        store.save_ops_signals(op_sig, dataset, baseline_ok=op_sig.job_name not in flagged)

    # ── 3. Reason + create incidents (one per run) ──────────────────────────
    open_by_key = _open_incident_index(store, dataset, run_id) if all_anomalies else {}
    incidents: List[Incident] = []
    pending: List[tuple] = []
    for group in group_related(all_anomalies, stage_order):
        # A symptom already tracked by an open incident is attached to it —
        # a sustained fault must not open a new incident (and LLM call) per run.
        group = _attach_to_open(group, open_by_key, store)
        if not group:
            continue
        incident = _build_incident(
            group, dataset, run_id, reference_now, store, intent, memory_store,
            current=current, pipeline_version=manifest.get("pipeline_version", ""),
            stage_rows={s: current[s].row_count for s in stage_order if s in current},
        )
        incidents.append(incident)
        pending.append((incident, data_stages + jobs, kept))

    # ── 4. Auto-resolution sweep ────────────────────────────────────────────
    if auto_resolve:
        try:
            resolved = check_auto_resolution(store, memory_store, intent=intent)
            if resolved:
                logger.info("Auto-resolved %d incident(s): %s", len(resolved), resolved)
        except Exception:
            logger.exception("Auto-resolution sweep failed")

    return incidents, pending


def _stage_order(data_stages: List[str], signals) -> List[str]:
    """Data stages and jobs, each after what it depends on (``upstream_jobs``), else as given.

    Unknown dependencies are ignored and a cycle is cut where it closes. Iterative, so a long
    chain of jobs can't hit Python's recursion limit.
    """
    ups = {s.job_name: s.upstream_jobs for s in signals}
    known = set(data_stages) | set(ups)
    order: List[str] = []
    done: set = set()
    for root in dict.fromkeys([*data_stages, *ups]):
        if root in done:
            continue
        stack, path = [(root, iter(ups.get(root, ())))], {root}
        while stack:
            node, deps = stack[-1]
            dep = next((d for d in deps if d in known and d not in done and d not in path), None)
            if dep is None:
                stack.pop()
                path.discard(node)
                done.add(node)
                order.append(node)
            else:
                path.add(dep)
                stack.append((dep, iter(ups.get(dep, ()))))
    return order


def _check_anomaly(chk: ExternalCheck, run_id: str, dataset: str) -> Anomaly:
    """A failed (or erroring) check alerts at high severity; a warning at low."""
    return Anomaly(
        anomaly_id=str(uuid.uuid4()), run_id=run_id, dataset=dataset, stage=chk.stage or "checks",
        metric=f"external.{chk.name}", check_type=CheckType.external,
        observed={"status": chk.status.value, "message": chk.message[:500]}, expected="pass",
        # A dismissed warning (rule 1.5) must not hide a fail (2.0); "could not run" (error) gets the
        # other sign, so a dismissed broken test never hides its real failures once repaired.
        deviation={CheckStatus.warn: 1.0, CheckStatus.fail: 2.0, CheckStatus.error: -2.0}[chk.status],
        detected_at=datetime.now(timezone.utc),
        severity_hint=SeverityLevel.low if chk.status == CheckStatus.warn else SeverityLevel.high)


def _open_incident_index(store, dataset: str, run_id: str) -> Dict[tuple, Incident]:
    """(stage, metric, direction) → open incident that saw it in the *previous* run.

    Only a sustained symptom (consecutive runs) is attached; the same metric
    recurring after a clean run is a new incident with its own diagnosis.
    """
    prev = store.previous_run(run_id)
    index: Dict[tuple, Incident] = {}
    if not prev:
        return index
    for inc in store.get_open_incidents():
        if inc.dataset == dataset:
            for a in inc.anomalies:
                if a.run_id == prev:
                    index.setdefault(_symptom_key(a), inc)
    return index


def _symptom_key(a: Anomaly) -> tuple:
    """Same stage, metric and direction: a surge then a drop are two problems. For a schema
    change, also the same new schema: a different break is a new problem."""
    schema = a.observed.get("hash") if a.check_type == CheckType.schema and isinstance(a.observed, dict) else None
    return (a.stage, a.metric, a.deviation > 0, schema)


def _magnitude(a: Anomaly) -> float:
    """Size of the symptom in the metric's own units when possible (z-scores drift)."""
    num = (int, float)
    if isinstance(a.observed, num) and isinstance(a.expected, num) and not isinstance(a.observed, bool):
        return abs(float(a.observed) - float(a.expected))
    return abs(float(a.deviation))


def _worsened(a: Anomaly, inc: Incident) -> Optional[float]:
    """How many times worse *a* is than the incident's worst matching symptom, if materially."""
    seen = [x for x in inc.anomalies if _symptom_key(x) == _symptom_key(a)]
    if not seen:
        return None
    worst = max(seen, key=_magnitude)
    factor = _magnitude(a) / max(_magnitude(worst), 1e-9)
    more_severe = max_severity([worst, a]) != max_severity([worst])
    return round(factor, 2) if factor >= config.ESCALATION_FACTOR or more_severe else None


def _attach_to_open(group: List[Anomaly], index: Dict[tuple, Incident], store) -> List[Anomaly]:
    """Attach already-tracked anomalies to their open incident; return the rest.

    A symptom that got materially worse (``ESCALATION_FACTOR`` × or a higher
    severity) is not hidden in the old incident: it opens a new one, with a fresh
    diagnosis and alert, marked ``escalated``.
    """
    fresh: List[Anomaly] = []
    for a in group:
        inc = index.get(_symptom_key(a))
        if inc is None:
            fresh.append(a)
            continue
        factor = _worsened(a, inc)
        if factor is not None:
            a.escalated = True
            fresh.append(a)
            log_event(store, event=AuditEvent.anomaly_detected, incident_id=inc.incident_id,
                      detail={"metric": a.metric, "stage": a.stage, "run_id": a.run_id,
                              "anomaly_id": a.anomaly_id, "escalated_from": inc.incident_id,
                              "factor": factor})
            continue
        inc.anomalies.append(a)
        reopened = inc.status == IncidentStatus.acted
        if reopened:  # the executed action did not stop the fault
            inc.status = IncidentStatus.awaiting_approval
        store.update_incident(inc)
        log_event(store, event=AuditEvent.anomaly_attached, incident_id=inc.incident_id,
                  detail={"metric": a.metric, "stage": a.stage, "run_id": a.run_id,
                          "reopened": reopened})
    return fresh


def _build_incident(
    group: List[Anomaly],
    dataset: str,
    run_id: str,
    reference_now: datetime,
    store,
    intent: IntentConfig,
    memory_store,
    current: Optional[Dict[str, Any]] = None,
    pipeline_version: str = "",
    stage_rows: Optional[Dict[str, int]] = None,
) -> Incident:
    """Assemble context and persist one incident, ``open`` with no report (spec §10)."""
    primary = group[0]
    stage = primary.stage

    # Retrieve similar past incidents (memory-augmented reasoning).
    similar = []
    if memory_store is not None:
        try:
            similar = retrieve_similar(memory_store, primary, top_k=config.MEMORY_TOP_K)
        except Exception:
            logger.exception("Memory retrieval failed for anomaly %s", primary.anomaly_id)

    # This run first, then the eligible runs of earlier periods (a re-run shares its period
    # with the attempt it replaced, so "newest by time" can't tell them apart).
    now = [current[stage]] if current and stage in current else []
    recent = now + store.get_metrics_before(dataset, stage, reference_now, config.BASELINE_WINDOW - len(now))
    ops = store.get_ops_signals(run_id)
    schema_current = recent[0].schema_ if recent else []
    ops_history = [o for st in dict.fromkeys(a.stage for a in group)
                   for o in store.get_ops_history(dataset, st, reference_now, config.MIN_BASELINE * 2)]

    ctx = assemble_context(
        anomalies=group,
        intent=intent,
        recent_metrics=recent,
        operational=ops,
        schema_current=schema_current,
        similar_incidents=similar,
        operational_history=ops_history,
        code_version=pipeline_version,
        stage_rows=stage_rows,
        columns=columns_by_stage(group, {s: current[s] for s in stage_rows or {}}),
    )

    incident = Incident(
        incident_id=uuid.uuid4().hex[:12],
        created_at=reference_now,
        dataset=dataset,
        stage=stage,
        run_id=run_id,
        anomalies=group,
        context_used=ctx,
        status=IncidentStatus.open,
    )
    store.save_incident(incident)
    log_event(
        store,
        event=AuditEvent.incident_created,
        incident_id=incident.incident_id,
        detail={
            "anomaly_count": len(group),
            "anomaly_ids": [a.anomaly_id for a in group],
            "severity": max_severity(group).value,
            "status": incident.status.value,
        },
    )
    return incident


def _apply_report(
    incident_id: str,
    report: Optional[ReasoningOutput],
    valid: bool,
    *,
    store,
    intent: IntentConfig,
    allowed_stages: List[str],
    kept_stages,
) -> Incident:
    """Store one incident's report. Its status and gate change only while it is still ``open``
    with no report: a decision made while the report was being written stands."""
    incident = store.get_incident(incident_id)
    undecided = incident.status == IncidentStatus.open and incident.report is None
    stage = incident.stage
    target_rewrite: Optional[Dict[str, str]] = None

    if valid and report is not None:
        # Trust boundary: the LLM's free-text target later names a warehouse
        # table, so only a known pipeline stage may survive.
        allowed = set(allowed_stages)
        action = report.suggested_action
        if action.type not in _NON_ACTIONABLE and action.target not in allowed:
            # A check's stage need not be one of the run's: then no action can target it.
            to = stage if stage in allowed else None
            target_rewrite = {"from": action.target[:200], "to": to or "manual"}
            action.target = stage
            if to is None:
                action.type = ActionType.manual
            logger.warning("LLM action target %r not a pipeline stage; using %r",
                           target_rewrite["from"], target_rewrite["to"])

    if report is not None:
        incident.report = report
    if undecided and not valid:
        # Spec §7.6/§9: invalid LLM output → report_invalid + rules-only severity.
        incident.status = IncidentStatus.report_invalid
        logger.warning("Incident for %s/%s marked report_invalid", incident.dataset, stage)
    elif undecided and report is not None:  # gate evaluation
        action = report.suggested_action
        # The target's rows weren't stored (none kept, empty, or not insertable): a quarantine
        # has nothing to act on, so it stays a diagnosis.
        no_rows = action.type == ActionType.quarantine_batch and action.target not in kept_stages
        # A re-run Sentinel can't start (dbt, plain Python): the advice stays, but nobody can approve it.
        no_rerun = action.type == ActionType.rerun_job and rerun_unavailable(store.get_run(incident.run_id))
        if action.type not in _NON_ACTIONABLE and not is_blocked(action.type) and not no_rows and not no_rerun:
            action_def = get_action(action.type)
            if action_def is not None:
                gate = evaluate_gate(action_def, intent.criticality)
                log_event(
                    store,
                    event=AuditEvent.gate_evaluated,
                    detail={"action": action.type.value, "gate": gate.value},
                )
                incident.status = IncidentStatus.awaiting_approval
        # otherwise report-only: no action proposed, it stays open

    store.update_incident(incident)
    if report is not None:
        log_event(
            store,
            event=AuditEvent.report_generated,
            incident_id=incident.incident_id,
            detail={
                "caused_by": report.caused_by.value,
                "confidence": report.confidence,
                "severity": report.severity.value,
                "status_after": incident.status.value,
                **({"llm_target_rewritten": target_rewrite} if target_rewrite else {}),
            },
        )
    return incident
