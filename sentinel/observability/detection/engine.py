"""
Sentinel — Detection Engine.

Orchestrates the full anomaly-detection pipeline for a single
:class:`~sentinel.schemas.RunMetrics` snapshot:

1. Fetch N=30 historical runs from the store.
2. Execute every rule-based check.
3. **Debounce** — low / medium anomalies require 2 consecutive
   anomalous runs before they escalate; high / critical escalate
   immediately.
4. **Suppress** — remove anomalies matching active
   :class:`~sentinel.schemas.SuppressionRule` entries.
5. **Deduplicate** — keep at most one anomaly per
   ``(dataset, metric, run_id)``.
6. Return the escalated, de-duplicated anomaly list.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from sentinel.config import config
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
from sentinel.observability.store import SentinelStore
from sentinel.schemas import (
    Anomaly,
    IntentConfig,
    OperationalSignals,
    RunMetrics,
    SeverityLevel,
    SuppressionRule,
)

logger = logging.getLogger(__name__)


# ── Public API ─────────────────────────────────────────────────────────────


def run_detection(
    metrics: RunMetrics,
    store: SentinelStore,
    intent: IntentConfig,
    op: Optional[OperationalSignals] = None,
    raw_out: Optional[List[Anomaly]] = None,
    probe: bool = False,
    backfill: bool = False,
) -> List[Anomaly]:
    """Execute the full detection pipeline for one run.

    Parameters
    ----------
    metrics : RunMetrics
        Freshly computed metrics for the current pipeline run.
    store : SentinelStore
        Persistence layer used to fetch history and suppression rules.
    intent : IntentConfig
        Dataset-level configuration (thresholds, criticality, key cols).
    op : OperationalSignals, optional
        The stage's operational signal.  When provided, operational checks
        (OOM/timeout/slow/retry) run in the *same* pass so all anomalies for
        the (dataset, stage) share one debounce/suppress/dedup cycle.
    raw_out : list, optional
        Receives the non-suppressed *raw* anomalies (before debounce).  A run
        with any is kept out of future baselines by the caller.
    probe : bool
        A test or placeholder run: it reads the debounce streaks but never changes them.
    backfill : bool
        A run of an older period than one already stored: it neither reads nor changes the streaks.

    Returns
    -------
    list[Anomaly]
        Escalated, de-duplicated anomalies ready for incident creation.
    """
    # Baselines use only earlier periods' delivered runs that raised no anomalies (no baseline
    # poisoning, and a backfilled day isn't judged by later days); this also makes the schema
    # "prev" the last known-good schema.
    recent: List[RunMetrics] = store.get_metrics_before(
        metrics.dataset, metrics.stage, metrics.ts_run, baseline_fetch_n(intent), baseline_only=True
    )
    prev_metrics = recent[0] if recent else None
    history = same_day_kind(recent, metrics.ts_run, intent)  # statistical baseline

    # ── 1. Run all checks ──────────────────────────────────────────────
    raw_anomalies: List[Anomaly] = []

    freshness_anom = check_freshness(metrics, intent)
    if freshness_anom:
        raw_anomalies.append(freshness_anom)

    volume_anom = check_volume(metrics, intent, history)
    if volume_anom:
        raw_anomalies.append(volume_anom)

    raw_anomalies.extend(check_null_rate(metrics, intent, history))

    schema_anom = check_schema(metrics, prev_metrics)
    if schema_anom:
        raw_anomalies.append(schema_anom)

    raw_anomalies.extend(
        check_distribution(metrics, history, intent.key_columns, intent.criticality)
    )

    raw_anomalies.extend(check_validity(metrics, intent))

    uniq_anom = check_uniqueness(metrics, intent)
    if uniq_anom:
        raw_anomalies.append(uniq_anom)

    # Operational checks (OOM/timeout/slow/retry) — same pass so they share the
    # stage's debounce/suppress/dedup cycle.
    if op is not None:
        ops_history = store.get_ops_history(metrics.dataset, op.job_name, metrics.ts_run,
                                            config.BASELINE_WINDOW)  # durations don't follow weekdays
        raw_anomalies.extend(
            check_operational(op, ops_history, metrics.dataset, intent)
        )
    return _escalate(raw_anomalies, history, store, metrics.dataset, metrics.stage, metrics.run_id,
                     probe, raw_out, backfill)


def detect_operational(
    op: OperationalSignals,
    period_end,
    data_stages,
    store: SentinelStore,
    intent: IntentConfig,
    probe: bool = False,
    raw_out: Optional[List[Anomaly]] = None,
    backfill: bool = False,
) -> List[Anomaly]:
    """Detection for a job that produced no data stage (a fetch, a sensor, a dbt task)."""
    history = store.get_ops_history(intent.dataset, op.job_name, period_end, config.BASELINE_WINDOW)
    raw = check_operational(op, history, intent.dataset, intent,
                            limited=is_limited(intent, op.job_name, data_stages))
    return _escalate(raw, [], store, intent.dataset, op.job_name, op.run_id, probe, raw_out, backfill)


def _escalate(raw_anomalies: List[Anomaly], history: List[RunMetrics], store: SentinelStore,
              dataset: str, stage: str, run_id: str, probe: bool,
              raw_out: Optional[List[Anomaly]], backfill: bool = False) -> List[Anomaly]:
    """Debounce, suppress and dedup one (run, stage)'s raw anomalies."""
    if not raw_anomalies:
        # A clean run breaks every streak — debounce means *consecutive* runs.
        if not (probe or backfill):
            store.clear_anomaly_streaks(dataset, stage, keep_metrics=[])
        logger.debug("No anomalies detected for %s/%s run=%s", dataset, stage, run_id)
        return []

    logger.info("Detected %d raw anomalies for %s/%s run=%s", len(raw_anomalies), dataset, stage, run_id)

    # ── 2. Debounce ────────────────────────────────────────────────────
    escalated = debounce(raw_anomalies, history, store, probe=probe, backfill=backfill)

    # ── 3. Suppress ────────────────────────────────────────────────────
    rules = store.get_active_suppressions(dataset)
    escalated = drop_suppressed(escalated, rules)
    if raw_out is not None:
        raw_out.extend(drop_suppressed(raw_anomalies, rules))

    # ── 4. Cost-control dedup ──────────────────────────────────────────
    escalated = _dedup(escalated)

    logger.info("After debounce/suppress/dedup: %d escalated anomalies for %s/%s",
                len(escalated), dataset, stage)
    return escalated


_SEVERITY_RANK: Dict[SeverityLevel, int] = {
    SeverityLevel.low: 0,
    SeverityLevel.medium: 1,
    SeverityLevel.high: 2,
    SeverityLevel.critical: 3,
}


def max_severity(anomalies: List[Anomaly]) -> SeverityLevel:
    """Highest ``severity_hint`` across *anomalies* (rules-only severity)."""
    return max((a.severity_hint for a in anomalies), key=_SEVERITY_RANK.__getitem__,
               default=SeverityLevel.low)


# ── Debounce ───────────────────────────────────────────────────────────────


def debounce(
    anomalies: List[Anomaly],
    history: List[RunMetrics],
    store: SentinelStore,
    probe: bool = False,
    backfill: bool = False,
) -> List[Anomaly]:
    """Apply debounce logic to raw anomalies (spec §11).

    *   **high / critical** → escalate immediately.
    *   **low / medium**    → escalate only after the *same metric* has been
        anomalous for ``config.DEBOUNCE_RUNS`` (default 2) consecutive runs.

    Consecutive-run state is tracked in the ``anomaly_streaks`` table rather
    than inferred from open incidents (the previous approach could never
    escalate a low/medium anomaly, because no record of a non-escalated
    anomaly was ever persisted).  Each call:

    1. increments the streak for every metric anomalous *this* run,
    2. resets the streak for metrics that were anomalous before but not now.

    All anomalies in *anomalies* are assumed to share one (dataset, stage) —
    which holds because detection runs per (run, stage).
    """
    if not anomalies:
        return []

    dataset = anomalies[0].dataset
    stage = anomalies[0].stage
    threshold = config.DEBOUNCE_RUNS

    # The streak counts consecutive periods; an older period is not next to the stored count.
    # shortcut: backfilled days never build a streak; count per period from stored history
    # if teams need medium alerts on backfills.
    # A re-run replaces its period's earlier attempt, so it is not the next period in a row.
    # shortcut: a clean earlier attempt already cleared the streak, so a failing re-run of it
    # starts at 1 (fewer alerts, never extra); keep per-period history if that matters.
    replaces = None if backfill else (store.get_run(anomalies[0].run_id) or {}).get("rerun_of")
    prior_streaks = {} if backfill else store.get_anomaly_streaks(dataset, stage, replacing=replaces)
    current_metrics = [a.metric for a in anomalies]
    write = not (probe or backfill)

    # Break streaks for metrics that recovered (anomalous before, not now). A probe or backfill only
    # reads: an off-order run must not change whether the latest run's alert fires.
    if write:
        store.clear_anomaly_streaks(dataset, stage, keep_metrics=current_metrics)

    escalated: List[Anomaly] = []
    for anomaly in anomalies:
        new_streak = prior_streaks.get(anomaly.metric, 0) + 1
        if write:
            store.set_anomaly_streak(
                dataset, stage, anomaly.metric, new_streak, anomaly.run_id
            )

        if anomaly.severity_hint in (SeverityLevel.high, SeverityLevel.critical):
            anomaly.escalated = True
            escalated.append(anomaly)
        elif new_streak >= threshold:
            anomaly.escalated = True
            escalated.append(anomaly)
        else:
            logger.debug(
                "Debounced (%s/%s streak=%d < %d): %s",
                dataset,
                stage,
                new_streak,
                threshold,
                anomaly.metric,
            )

    return escalated


# ── Suppression ────────────────────────────────────────────────────────────


def drop_suppressed(
    anomalies: List[Anomaly],
    rules: List[SuppressionRule],
) -> List[Anomaly]:
    """Remove anomalies that an active (unexpired, in-scope) suppression rule covers.

    Matching semantics live in :func:`sentinel.governance.suppression.rule_suppresses`.
    """
    from sentinel.governance.suppression import rule_suppresses  # lazy: avoid import cycle

    if not rules:
        return anomalies
    kept: List[Anomaly] = []
    for anomaly in anomalies:
        hit = next((r for r in rules if rule_suppresses(r, anomaly)), None)
        if hit is not None:
            logger.info("Suppressed anomaly %s (%s) by rule %s", anomaly.anomaly_id, anomaly.metric, hit.rule_id)
        else:
            kept.append(anomaly)
    return kept


# ── Deduplication ──────────────────────────────────────────────────────────


def _dedup(anomalies: List[Anomaly]) -> List[Anomaly]:
    """Keep at most one anomaly per ``(dataset, metric, run_id)``.

    When duplicates exist the one with the highest severity wins.
    """
    best: Dict[Tuple[str, str, str], Anomaly] = {}
    for a in anomalies:
        key = (a.dataset, a.metric, a.run_id)
        existing = best.get(key)
        if existing is None or _SEVERITY_RANK.get(
            a.severity_hint, 0
        ) > _SEVERITY_RANK.get(existing.severity_hint, 0):
            best[key] = a
    return list(best.values())


# ── Grouping ───────────────────────────────────────────────────────────────


def group_related(
    anomalies: List[Anomaly], stage_order: Optional[List[str]] = None
) -> List[List[Anomaly]]:
    """Group anomalies by ``(dataset, run_id)`` — one incident per run.

    A single fault surfaces at every stage it flows through; splitting it per
    stage produced N incidents and N LLM calls for one root cause.  Within a
    group anomalies are ordered by *stage_order* (pipeline order), so
    ``group[0]`` is the most upstream symptom and names the incident's stage.

    Returns
    -------
    list[list[Anomaly]]
        Each inner list is a group that will become one
        :class:`~sentinel.schemas.Incident`.
    """
    groups: Dict[Tuple[str, str], List[Anomaly]] = defaultdict(list)
    for a in anomalies:
        groups[(a.dataset, a.run_id)].append(a)
    order = {s: i for i, s in enumerate(stage_order or [])}
    return [sorted(g, key=lambda a: order.get(a.stage, len(order))) for g in groups.values()]
