"""
Sentinel — Governance: Auto-Resolution Detector (§12).

Watches open incidents on each subsequent run.  An incident resolves only when
**every** anomaly it contains has cleared on the newest K runs *after* the
incident, judged by re-running the very same detection rule against the
**pre-incident** baseline — so a sustained regression can never "become" the
baseline and be declared fixed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from functools import lru_cache
from typing import List, Optional

from sentinel.config import config
from sentinel.governance.audit import log_event
from sentinel.intent.parser import unknown_columns
from sentinel.memory.embed import build_summary_text
from sentinel.observability.detection.operational import check_operational, is_limited
from sentinel.observability.detection.rules import (
    baseline_fetch_n,
    check_distribution,
    check_freshness,
    check_null_rate,
    check_schema,
    check_uniqueness,
    check_validity,
    check_volume,
    same_day_kind,
)
from sentinel.schedule import MISSING_RUN
from sentinel.schemas import (
    ActionType,
    Anomaly,
    AuditEvent,
    CheckStatus,
    CheckType,
    Incident,
    IncidentStatus,
    IntentConfig,
    MemoryRecord,
    Outcome,
    ResolutionMethod,
    RunMetrics,
)

logger = logging.getLogger(__name__)


def _as_aware(dt: datetime) -> datetime:
    """Coerce a possibly-naive datetime to timezone-aware UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


# Statuses eligible for auto-resolution checking (everything non-terminal).
WATCHABLE = {
    IncidentStatus.open,
    IncidentStatus.acted,
    IncidentStatus.awaiting_approval,
    IncidentStatus.snoozed,
    IncidentStatus.acknowledged_manual,
    IncidentStatus.report_invalid,
}


def time_to_resolution_minutes(incident: Incident, now: Optional[datetime] = None) -> Optional[float]:
    """Wall-clock minutes from first detection to *now* (both wall clock).

    ``created_at`` is the batch's synthetic business time, so it is never mixed
    with the wall clock here.
    """
    if not incident.anomalies:
        return None
    now = now or datetime.now(timezone.utc)
    first = min(_as_aware(a.detected_at) for a in incident.anomalies)
    return round(max((now - first).total_seconds(), 0.0) / 60.0, 2)


@lru_cache(maxsize=16)
def _load_intent_cached(dataset: str) -> IntentConfig:
    from sentinel.intent.parser import load_intent
    return load_intent(dataset)


def _still_anomalous(
    a: Anomaly,
    post: RunMetrics,
    before: List[RunMetrics],
    intent: IntentConfig,
    store,
) -> Optional[bool]:
    """Re-run the rule that produced *a* on one post-incident run; None when it can't be judged."""
    ct = a.check_type
    if ct in (CheckType.volume, CheckType.null_rate, CheckType.distribution):
        stat_before = same_day_kind(before, post.ts_run, intent)  # the baseline detection used
        # A statistical rule skips itself on too little same-kind history: that is no proof of recovery.
        col = a.metric.split(".", 1)[-1]  # null_rate.<col> / distribution.<col>
        statistical = (ct == CheckType.distribution or a.metric == "row_count"
                       or (ct == CheckType.null_rate and col not in intent.accepted_null_pct))
        # Mirror each rule's own skip: null rate and numeric drift need MIN_BASELINE runs that profiled
        # the column; categorical drift needs MIN_BASELINE runs and one profile of it.
        if ct == CheckType.null_rate:
            short = sum(col in h.null_rate for h in stat_before) < config.MIN_BASELINE
        elif ct == CheckType.distribution and col in post.categorical_dist:
            short = (len(stat_before) < config.MIN_BASELINE
                     or not any(col in h.categorical_dist for h in stat_before))
        elif ct == CheckType.distribution:
            short = sum(col in h.numeric_stats for h in stat_before) < config.MIN_BASELINE
        else:
            short = len(stat_before) < config.MIN_BASELINE
        if statistical and short:
            return None  # this run's own day kind can't be judged yet: neither clean nor anomalous
    before = before[: config.BASELINE_WINDOW]
    if ct == CheckType.freshness:
        found = [check_freshness(post, intent)]
    elif ct == CheckType.volume:
        found = [check_volume(post, intent, stat_before)]
    elif ct == CheckType.null_rate:
        found = check_null_rate(post, intent, stat_before)
    elif ct == CheckType.distribution:
        found = check_distribution(post, stat_before, intent.key_columns, intent.criticality)
    elif ct == CheckType.validity and a.metric == "contract.unknown_column":
        # A config typo clears when the contract is fixed, not when the data changes.
        return bool(unknown_columns(intent, store.known_columns(a.dataset)))
    elif ct == CheckType.validity:
        found = check_validity(post, intent)
    elif ct == CheckType.uniqueness:
        found = [check_uniqueness(post, intent)]
    elif ct == CheckType.schema:
        # Recovered when the schema is back to the pre-incident one.  An
        # intentional migration is accepted by a human (not_a_problem) instead.
        return not before or check_schema(post, before[0]) is not None
    else:
        return True
    return any(x is not None and x.metric == a.metric for x in found)


def _later_results(a: Anomaly, incident: Incident, store, limit: int) -> Optional[list]:
    """A check's results or a job's signals in the runs after the incident; None for data symptoms."""
    if a.check_type == CheckType.external:
        return store.get_checks_after_run(a.dataset, a.metric.removeprefix("external."), incident.run_id,
                                          incident.created_at, limit=limit)
    if a.check_type == CheckType.operational:
        return store.get_ops_after_run(a.dataset, a.stage, incident.run_id, incident.created_at, limit=limit)
    return None


def _anomaly_cleared(a: Anomaly, incident: Incident, intent: IntentConfig, store, k: int) -> Optional[bool]:
    """True = cleared on the newest k post runs, False = still anomalous, None = not enough runs yet."""
    if a.metric == f"external.{MISSING_RUN}":  # over with the first run of the newest period, not after k
        return store.last_delivery(a.dataset)["seq"] > store.get_run(incident.run_id)["seq"] or None
    if a.check_type == CheckType.external:  # only a later "pass" confirms; not_run is never stored
        checks = _later_results(a, incident, store, k)
        return None if len(checks) < k else all(c.status == CheckStatus.pass_ for c in checks)
    if a.check_type == CheckType.operational:  # judged on the job's later signals, table or not
        ops = _later_results(a, incident, store, k)
        if len(ops) < k:
            return None
        # A duration symptom (slow, or a timeout measured in seconds rather than by exit code)
        # clears only on runs that report a duration: no duration is no evidence of speed.
        by_duration = a.metric == "operational.slow" or (
            a.metric == "operational.timeout" and not isinstance(a.observed, dict))
        if by_duration and any(op.duration_seconds is None for op in ops):
            return None
        history = store.get_ops_history(a.dataset, a.stage, incident.created_at, config.BASELINE_WINDOW)
        if a.metric == "operational.slow" and sum(
                h.duration_seconds is not None for h in history) < config.MIN_BASELINE:
            return False  # too little pre-incident history to judge speed: recovery unconfirmed
        recorded = store.run_stages(incident.run_id)  # unknown stages: keep every limit, never clear early
        limited = recorded is None or is_limited(intent, a.stage, recorded["data"])
        return not any(x.metric == a.metric for op in ops
                       for x in check_operational(op, history, a.dataset, intent, limited))
    # Newest first, bounded: a week's worth of k-windows reaches past unjudgeable weekdays.
    # shortcut: with sub-daily runs the newest k*7 can all be unjudgeable weekdays, so the incident
    # waits for its own day kind to come round (never closes early); page further back if that delay matters.
    post = store.get_metrics_after_run(a.dataset, a.stage, incident.run_id, incident.created_at, limit=k * 7)
    if len(post) < k:
        return None
    before = store.get_metrics_before(a.dataset, a.stage, incident.created_at, baseline_fetch_n(intent),
                                      baseline_only=True)
    # A backfilled older day processed after the incident is a post run: it is not its own baseline.
    post_ids = {m.run_id for m in post}
    before = [m for m in before if m.run_id not in post_ids]
    # Judge the newest k runs that can be judged: a weekend incident with too few earlier weekdays
    # is closed by weekend runs, not held open by every weekday in a three-day window.
    judged: List[bool] = []
    for m in post:
        verdict = _still_anomalous(a, m, before, intent, store)
        if verdict is not None:
            judged.append(verdict)
            if len(judged) == k:
                return not any(judged)
    return None


def unreported(incident: Incident, store, k: Optional[int] = None) -> List[str]:
    """The incident's check and job symptoms with no result in the latest k later runs.

    Only a later result can confirm their recovery, so a renamed or removed check or job keeps
    its incident open: the web app says so instead of leaving it waiting in silence.
    """
    k = k or config.AUTO_RESOLVE_K
    latest = store.get_runs_after_run(incident.dataset, incident.run_id, incident.created_at, limit=k)
    if len(latest) < k:
        return []
    # A sustained symptom is attached once per run: ask once per distinct symptom.
    distinct = {(a.check_type, a.stage, a.metric): a for a in incident.anomalies
                if a.check_type in (CheckType.external, CheckType.operational)}
    return sorted({a.metric if a.check_type == CheckType.external else f"job {a.stage}"
                   for a in distinct.values() if not (
                       store.has_result_in(latest, check=a.metric.removeprefix("external."))
                       if a.check_type == CheckType.external else store.has_result_in(latest, job=a.stage))})


def check_auto_resolution(
    store,
    memory_store=None,
    intent: Optional[IntentConfig] = None,
    k: Optional[int] = None,
) -> List[str]:
    """Resolve every watchable incident whose anomalies have all cleared.

    Args:
        store: SentinelStore.
        memory_store: optional MemoryStore; resolved incidents are written to memory.
        intent: the contract of the one dataset to sweep; every dataset, each with its own, when omitted.
        k: post-incident runs that must all be clean (default ``AUTO_RESOLVE_K``).

    Returns:
        IDs of the incidents resolved in this sweep.
    """
    k = k or config.AUTO_RESOLVE_K
    resolved_ids: List[str] = []

    for incident in store.get_open_incidents():
        if incident.status not in WATCHABLE or not incident.anomalies:
            continue
        if intent and incident.dataset != intent.dataset:  # a run brings news of its own dataset only
            continue
        try:  # one bad incident (e.g. no intent yaml) must not block the sweep
            inc_intent = intent or store.get_contract(incident.dataset) or _load_intent_cached(incident.dataset)
            # A sustained symptom is attached once per run: judge each (stage, check, metric) once.
            symptoms = {(a.stage, a.check_type, a.metric): a for a in incident.anomalies}
            verdicts = [_anomaly_cleared(a, incident, inc_intent, store, k)
                        for a in symptoms.values()]
        except Exception:
            logger.exception("Auto-resolution check failed for %s", incident.incident_id)
            continue
        if not all(v is True for v in verdicts):
            continue

        acted = incident.status == IncidentStatus.acted
        # Clean runs *after* a rerun prove the rerun; after a quarantine they only
        # show the source recovered, which the quarantine did not cause.
        credited = acted and incident.executed_action is not None \
            and incident.executed_action.type == ActionType.rerun_job
        outcome = Outcome(
            incident_id=incident.incident_id,
            resolved=True,
            resolved_at=datetime.now(timezone.utc),
            time_to_resolution_minutes=time_to_resolution_minutes(incident),
            resolution_method=ResolutionMethod.action if acted else ResolutionMethod.auto,
            # Only an executed action can be credited; organic recovery is unknown.
            fix_worked=True if credited else None,
        )
        incident.status = IncidentStatus.resolved
        incident.outcome = outcome
        store.save_outcome(outcome)
        store.update_incident(incident)

        # A human-written record (wrong diagnosis, manual-fix note) wins; a test run is no example.
        if memory_store is not None:
            try:  # best-effort: a memory error must not block the audit entry or later incidents
                if not store.is_probe(incident.run_id) and not memory_store.has_record(incident.incident_id):
                    memory_store.add_record(MemoryRecord(
                        incident_id=incident.incident_id,
                        dataset=incident.dataset,
                        check_type=incident.anomalies[0].check_type.value,
                        summary_text=build_summary_text(incident),
                        report=incident.report,
                        outcome=outcome,
                    ))
            except Exception:
                logger.exception("Memory write failed for %s", incident.incident_id)

        log_event(
            store,
            event=AuditEvent.outcome_recorded,
            incident_id=incident.incident_id,
            detail={
                "resolved": True,
                "resolution_method": outcome.resolution_method.value,
                "fix_worked": outcome.fix_worked,
                "time_to_resolution_minutes": outcome.time_to_resolution_minutes,
                "clean_runs_required": k,
            },
        )
        resolved_ids.append(incident.incident_id)
        logger.info("Auto-resolved incident %s after %d clean runs (method=%s)",
                    incident.incident_id, k, outcome.resolution_method.value)

    return resolved_ids

