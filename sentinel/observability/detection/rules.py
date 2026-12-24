"""
Sentinel — Rule-Based Anomaly Detection.

Each ``check_*`` function evaluates one category of data-quality invariant
and returns either a single :class:`~sentinel.schemas.Anomaly` (or ``None``) or a
list of anomalies.  The detection engine (:mod:`engine`) calls every check
on each run and aggregates the results.

Severity hints are derived from ``deviation × criticality`` so that low-
criticality datasets can drift further before triggering high-severity
alerts.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np

from sentinel.config import config
from sentinel.observability.detection.statistical import (
    align_profiles,
    compute_psi,
    compute_zscore,
)
from sentinel.schemas import (
    Anomaly,
    CheckType,
    Criticality,
    IntentConfig,
    RunMetrics,
    SeverityLevel,
)


def baseline_fetch_n(intent: IntentConfig) -> int:
    """Runs to read so the same-kind filter still leaves about ``BASELINE_WINDOW`` (weekends are 2 in 7)."""
    return config.BASELINE_WINDOW * (4 if intent.weekend_baseline_tz else 1)


def same_day_kind(history: List[RunMetrics], ts: datetime, intent: IntentConfig) -> List[RunMetrics]:
    """The newest ``BASELINE_WINDOW`` runs of *history*; with ``weekend_baseline_tz``, only runs whose
    day is of the same kind (weekend or weekday) as the day ending at *ts*."""
    if not intent.weekend_baseline_tz:
        return history[: config.BASELINE_WINDOW]
    tz = ZoneInfo(intent.weekend_baseline_tz)

    def weekend(t: datetime) -> bool:
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        return (t.astimezone(tz) - timedelta(seconds=1)).weekday() >= 5  # ts = midnight after the day

    kind = weekend(ts)
    return [h for h in history if weekend(h.ts_run) == kind][: config.BASELINE_WINDOW]


logger = logging.getLogger(__name__)

# ── Severity mapping helpers ──────────────────────────────────────────────

# Criticality multiplier: higher criticality → the same breach maps to a
# higher severity.
_CRIT_MULT: Dict[Criticality, float] = {
    Criticality.low: 0.75,
    Criticality.medium: 1.0,
    Criticality.high: 1.25,
    Criticality.critical: 1.5,
}

# Cap for ratio-style deviations (e.g. a null rate against a 0% tolerance).
_MAX_RATIO = 100.0
_FUTURE_TOLERANCE_MIN = 60  # event times this far past 'now' are wrong, not fresh


def _severity_from_deviation(
    ratio: float,
    criticality: Criticality,
) -> SeverityLevel:
    """Map a *threshold-relative* breach ratio × criticality to a severity.

    ``ratio`` is ``|deviation| / detection_threshold`` — 1.0 means "just over
    the line" (e.g. z = 3 for z-checks, exactly at the SLA for SLA checks), so
    a marginal breach stays low/medium and is debounced, while large breaches
    escalate immediately.

    ==============  ===================
    ratio × mult    Severity
    ==============  ===================
    < 1.0           low
    1.0 – 1.5       medium
    1.5 – 2.5       high
    ≥ 2.5           critical
    ==============  ===================
    """
    score = abs(ratio) * _CRIT_MULT.get(criticality, 1.0)
    if score >= 2.5:
        return SeverityLevel.critical
    if score >= 1.5:
        return SeverityLevel.high
    if score >= 1.0:
        return SeverityLevel.medium
    return SeverityLevel.low


_Z_THRESHOLD = 3.0
# Below this many earlier runs a median z-score is shaky (2.5% of clean runs reach 3σ at 5 runs,
# 0.5% at 30), so median drift is held at medium: the debounce then needs a second run.
_SHORT_BASELINE = 10
_PSI_THRESHOLD = 0.20


def _make_anomaly(
    run_id: str,
    dataset: str,
    stage: str,
    metric: str,
    check_type: CheckType,
    observed: object,
    expected: object,
    deviation: float,
    severity: SeverityLevel,
) -> Anomaly:
    """Helper to construct an Anomaly with a fresh UUID and timestamp."""
    return Anomaly(
        anomaly_id=uuid.uuid4().hex[:16],
        run_id=run_id,
        dataset=dataset,
        stage=stage,
        metric=metric,
        check_type=check_type,
        observed=observed,
        expected=expected,
        deviation=deviation,
        severity_hint=severity,
        detected_at=datetime.now(tz=timezone.utc),
    )


# ── Individual check functions ────────────────────────────────────────────


def check_freshness(
    metrics: RunMetrics,
    intent: IntentConfig,
) -> Optional[Anomaly]:
    """Check whether data freshness exceeds the SLA.

    Returns an :class:`Anomaly` if ``metrics.freshness_minutes`` exceeds
    ``intent.freshness_sla_minutes``, otherwise ``None``.
    """
    sla = intent.freshness_sla_minutes
    if sla <= 0:
        return None
    if metrics.row_count == 0:
        # No data at all is the stalest possible outcome — never "fresh".
        return _make_anomaly(
            run_id=metrics.run_id, dataset=metrics.dataset, stage=metrics.stage,
            metric="freshness_minutes", check_type=CheckType.freshness,
            observed="no rows", expected=sla, deviation=_MAX_RATIO,
            severity=_severity_from_deviation(_MAX_RATIO, intent.criticality),
        )
    if metrics.freshness_minutes is None:
        logger.debug("No event-time column in %s/%s — freshness not measurable", metrics.dataset, metrics.stage)
        return None
    if metrics.freshness_minutes < -_FUTURE_TOLERANCE_MIN:
        # Events "from the future": clock skew or a bad unit/timezone conversion.
        return _make_anomaly(
            run_id=metrics.run_id, dataset=metrics.dataset, stage=metrics.stage,
            metric="event_time_in_future", check_type=CheckType.freshness,
            observed=round(metrics.freshness_minutes, 2), expected=f">= -{_FUTURE_TOLERANCE_MIN} min",
            deviation=round(min(-metrics.freshness_minutes / sla, _MAX_RATIO), 4),
            severity=SeverityLevel.high,
        )
    if metrics.freshness_minutes <= sla:
        return None

    deviation = metrics.freshness_minutes / sla  # ratio ≥ 1
    severity = _severity_from_deviation(deviation, intent.criticality)

    return _make_anomaly(
        run_id=metrics.run_id,
        dataset=metrics.dataset,
        stage=metrics.stage,
        metric="freshness_minutes",
        check_type=CheckType.freshness,
        observed=round(metrics.freshness_minutes, 2),
        expected=sla,
        deviation=round(deviation, 4),
        severity=severity,
    )


def check_volume(
    metrics: RunMetrics,
    intent: IntentConfig,
    history: List[RunMetrics],
) -> Optional[Anomaly]:
    """Detect abnormal row-count swings.

    Uses either the explicit ``intent.expected_volume`` bounds or a
    rolling z-score computed from *history*.
    """
    # Absolute bounds check (spec §11: anomaly if row_count outside bounds).
    ev = intent.expected_volume
    if ev is not None:
        if metrics.row_count < ev.min_rows or metrics.row_count > ev.max_rows:
            if metrics.row_count < ev.min_rows:  # negative = too few rows (sign carries direction)
                deviation = -(ev.min_rows - metrics.row_count) / max(ev.min_rows, 1)
                ratio = ev.min_rows / max(metrics.row_count, 1)
            else:
                deviation = (metrics.row_count - ev.max_rows) / max(ev.max_rows, 1)
                ratio = metrics.row_count / max(ev.max_rows, 1)
            severity = _severity_from_deviation(min(ratio, _MAX_RATIO), intent.criticality)
            return _make_anomaly(
                run_id=metrics.run_id,
                dataset=metrics.dataset,
                stage=metrics.stage,
                metric="row_count_bounds",  # fraction-of-bound scale, not a z
                check_type=CheckType.volume,
                observed=metrics.row_count,
                expected={"min": ev.min_rows, "max": ev.max_rows},
                deviation=round(deviation, 4),
                severity=severity,
            )

    # Statistical z-score check against history (spec §11: OR |z| ≥ 3).
    # Runs even when bounds are configured, so a large relative swing that
    # stays within the absolute bounds is still caught.
    if len(history) < config.MIN_BASELINE:
        return None

    hist_counts = [float(h.row_count) for h in history]
    z = compute_zscore(float(metrics.row_count), hist_counts)

    if abs(z) < _Z_THRESHOLD:  # spec §11: anomaly if |z| ≥ 3
        return None

    severity = _severity_from_deviation(z / _Z_THRESHOLD, intent.criticality)
    return _make_anomaly(
        run_id=metrics.run_id,
        dataset=metrics.dataset,
        stage=metrics.stage,
        metric="row_count",
        check_type=CheckType.volume,
        observed=metrics.row_count,
        expected=round(float(np.mean(hist_counts)), 2),
        deviation=round(z, 4),
        severity=severity,
    )


def check_null_rate(
    metrics: RunMetrics,
    intent: IntentConfig,
    history: List[RunMetrics],
) -> List[Anomaly]:
    """Detect null-rate spikes in key columns.

    For each column, first checks the explicit ``accepted_null_pct``
    threshold from intent; if none is set, falls back to a rolling
    z-score against *history*.
    """
    anomalies: List[Anomaly] = []

    for col, rate in metrics.null_rate.items():
        # Explicit threshold
        threshold = intent.accepted_null_pct.get(col)
        if threshold is not None:
            if rate > threshold:
                # Ratio against the tolerance; a 0% tolerance uses a 0.1% floor and is capped.
                deviation = min(rate / max(threshold, 0.001), _MAX_RATIO)
                severity = _severity_from_deviation(deviation, intent.criticality)
                anomalies.append(
                    _make_anomaly(
                        run_id=metrics.run_id,
                        dataset=metrics.dataset,
                        stage=metrics.stage,
                        metric=f"null_rate.{col}",
                        check_type=CheckType.null_rate,
                        observed=round(rate, 4),
                        expected=threshold,
                        deviation=round(deviation, 4),
                        severity=severity,
                    )
                )
            continue

        # Statistical fallback
        hist_rates = [
            h.null_rate.get(col, 0.0) for h in history if col in h.null_rate
        ]
        if len(hist_rates) < config.MIN_BASELINE:
            continue
        z = compute_zscore(rate, hist_rates)
        if abs(z) < _Z_THRESHOLD:  # spec §11: anomaly if |z| ≥ 3
            continue
        severity = _severity_from_deviation(z / _Z_THRESHOLD, intent.criticality)
        anomalies.append(
            _make_anomaly(
                run_id=metrics.run_id,
                dataset=metrics.dataset,
                stage=metrics.stage,
                metric=f"null_rate.{col}",
                check_type=CheckType.null_rate,
                observed=round(rate, 4),
                expected=round(float(np.mean(hist_rates)), 4),
                deviation=round(z, 4),
                severity=severity,
            )
        )

    return anomalies


def check_schema(
    metrics: RunMetrics,
    prev_metrics: Optional[RunMetrics],
) -> Optional[Anomaly]:
    """Detect schema drift against the previous run.

    Returns an anomaly if a column was added, removed or retyped.  Always
    ``high`` severity because silent schema changes can cascade unpredictably.
    """
    if prev_metrics is None:
        return None
    if metrics.schema_hash == prev_metrics.schema_hash:
        return None

    current_cols = {c.name for c in metrics.schema_}
    prev_cols = {c.name for c in prev_metrics.schema_}
    added = sorted(current_cols - prev_cols)
    removed = sorted(prev_cols - current_cols)
    prev_types = {c.name: c for c in prev_metrics.schema_}
    retyped = sorted(c.name for c in metrics.schema_
                     if c.name in prev_types and c.retyped_from(prev_types[c.name]))
    if not (added or removed or retyped):  # only empty values changed how pandas keeps a column
        return None

    return _make_anomaly(
        run_id=metrics.run_id,
        dataset=metrics.dataset,
        stage=metrics.stage,
        metric="schema_hash",
        check_type=CheckType.schema,
        observed={"hash": metrics.schema_hash, "added": added, "removed": removed, "retyped": retyped},
        expected={"hash": prev_metrics.schema_hash},
        deviation=1.0,
        severity=SeverityLevel.high,
    )


def check_distribution(
    metrics: RunMetrics,
    history: List[RunMetrics],
    key_columns: List[str],
    criticality: Criticality = Criticality.medium,
) -> List[Anomaly]:
    """Detect distribution shifts in numeric and categorical key columns.

    Numeric columns: compares the median (p50) with the baseline medians
    (relative shift + z-score).
    Categorical columns: uses PSI against the averaged baseline
    distribution.
    """
    anomalies: List[Anomaly] = []

    if len(history) < config.MIN_BASELINE:
        return anomalies

    # ── Numeric distribution shift via z-score on the MEDIAN ───────────
    # The median (p50) is used instead of the mean because key numeric
    # columns here (balances, amount) are heavy-tailed log-normal; their
    # batch mean is noisy run-to-run and produces false positives, whereas
    # the median is stable and still moves under a real distribution shift.
    for col in key_columns:
        cur_stats = metrics.numeric_stats.get(col)
        if cur_stats is None:
            continue

        hist_medians = [
            h.numeric_stats[col].p50
            for h in history
            if col in h.numeric_stats
        ]
        if len(hist_medians) < config.MIN_BASELINE:
            continue

        z = compute_zscore(cur_stats.p50, hist_medians)
        if abs(z) < _Z_THRESHOLD:  # spec §11: treat a ≥3σ median shift as drift
            continue

        severity = _severity_from_deviation(z / _Z_THRESHOLD, criticality)
        if len(hist_medians) < _SHORT_BASELINE and severity in (SeverityLevel.high, SeverityLevel.critical):
            severity = SeverityLevel.medium
        anomalies.append(
            _make_anomaly(
                run_id=metrics.run_id,
                dataset=metrics.dataset,
                stage=metrics.stage,
                metric=f"distribution.{col}",
                check_type=CheckType.distribution,
                observed=round(cur_stats.p50, 4),
                expected=round(float(np.median(hist_medians)), 4),
                deviation=round(z, 4),
                severity=severity,
            )
        )

    # ── Categorical distribution shift via PSI ─────────────────────────
    for col in key_columns:
        cur_dist = metrics.categorical_dist.get(col)
        if cur_dist is None:
            continue

        # Build an averaged baseline from history, aligned first: averaging truncated
        # profiles would halve a category listed in only half the runs.
        hdists = [h.categorical_dist[col] for h in history if col in h.categorical_dist]
        if not hdists:
            continue
        aligned_cur, *hdists = align_profiles([cur_dist, *hdists])
        baseline: Dict[str, float] = {}
        for hdist in hdists:
            for k, v in hdist.items():
                baseline[k] = baseline.get(k, 0.0) + v / len(hdists)

        psi = compute_psi(aligned_cur, baseline)
        if psi < _PSI_THRESHOLD:  # spec §11: anomaly if PSI ≥ 0.2
            continue

        severity = _severity_from_deviation(psi / _PSI_THRESHOLD, criticality)
        anomalies.append(
            _make_anomaly(
                run_id=metrics.run_id,
                dataset=metrics.dataset,
                stage=metrics.stage,
                metric=f"distribution.{col}",
                check_type=CheckType.distribution,
                observed=cur_dist,
                expected=baseline,
                deviation=round(psi, 4),
                severity=severity,
            )
        )

    return anomalies


# ── Validity / range check ────────────────────────────────────────────────


def check_validity(
    metrics: RunMetrics,
    intent: IntentConfig,
) -> List[Anomaly]:
    """Detect values outside their configured plausible range (spec extension).

    For each column in ``intent.expected_ranges``, fire if the batch's observed
    min/max (from ``numeric_stats``) falls outside ``[min, max]`` — catching
    impossible readings (negative amounts, sensor spikes, unit errors).
    Only fires for columns that have an explicit range, so clean data with no
    configured ranges never triggers it.
    """
    anomalies: List[Anomaly] = []
    for col, rng in intent.expected_ranges.items():
        stats = metrics.numeric_stats.get(col)
        if stats is None:
            continue
        below = stats.min < rng.min
        above = stats.max > rng.max
        if not (below or above):
            continue
        # Deviation = how far the worst breach is, scaled by the range width.
        width = max(rng.max - rng.min, 1e-9)
        breach = max(rng.min - stats.min, stats.max - rng.max, 0.0)
        deviation = breach / width
        # An impossible value is never just "medium": floor at high.
        severity = _severity_from_deviation(1.0 + deviation, intent.criticality)
        if severity in (SeverityLevel.low, SeverityLevel.medium):
            severity = SeverityLevel.high
        anomalies.append(
            _make_anomaly(
                run_id=metrics.run_id,
                dataset=metrics.dataset,
                stage=metrics.stage,
                metric=f"validity.{col}",
                check_type=CheckType.validity,
                observed={"min": round(stats.min, 2), "max": round(stats.max, 2)},
                expected={"min": rng.min, "max": rng.max},
                deviation=round(deviation, 4),
                severity=severity,
            )
        )
    anomalies.extend(_check_contract_rules(metrics, intent))
    return anomalies


NOT_EVALUATED = "rule could not be evaluated"


def _contract_severity(deviation: float, intent: IntentConfig) -> SeverityLevel:
    # A broken client rule is never just "medium": floor at high.
    sev = _severity_from_deviation(1.0 + deviation, intent.criticality)
    return SeverityLevel.high if sev in (SeverityLevel.low, SeverityLevel.medium) else sev


def _check_contract_rules(metrics: RunMetrics, intent: IntentConfig) -> List[Anomaly]:
    """Client rules from the data contract: row rules, accepted values, mean ranges."""
    out: List[Anomaly] = []
    limits = {f"rule.{r.name}": (r.max_violation_pct, r.expr if not r.where else f"{r.expr}  WHERE {r.where}")
              for r in intent.row_rules}
    limits.update({f"accepted_values.{c}": (0.0, f"{c} in {v}") for c, v in intent.accepted_values.items()})
    limits.update({f"validity.{c}": (0.0, f"{c} between {r.min} and {r.max}")
                   for c, r in intent.expected_ranges.items()})
    for key, frac in metrics.rule_violations.items():
        if key not in limits:
            continue
        allowed, text = limits[key]
        if frac is None:  # the rule could not run: a blind spot is a finding
            out.append(_make_anomaly(
                run_id=metrics.run_id, dataset=metrics.dataset, stage=metrics.stage, metric=key,
                check_type=CheckType.validity, observed=NOT_EVALUATED, expected={"rule": text}, deviation=1.0,
                # A raw stage may keep numbers as "$5" on purpose: show it when it lasts, don't page anyone.
                severity=SeverityLevel.medium if key.startswith("validity.") else SeverityLevel.high))
            continue
        if frac <= allowed:
            continue
        deviation = min(frac / max(allowed, 0.001), _MAX_RATIO)
        out.append(_make_anomaly(
            run_id=metrics.run_id, dataset=metrics.dataset, stage=metrics.stage, metric=key,
            check_type=CheckType.validity, observed={"violating_rows_pct": round(frac, 4)},
            expected={"rule": text, "max_violation_pct": allowed},
            deviation=round(deviation, 4), severity=_contract_severity(deviation, intent)))
    for col, rng in intent.mean_ranges.items():
        mean = metrics.column_means.get(col)
        if mean is None or rng.min <= mean <= rng.max:
            continue
        width = max(rng.max - rng.min, 1e-9)
        deviation = min(max(rng.min - mean, mean - rng.max) / width, _MAX_RATIO)
        out.append(_make_anomaly(
            run_id=metrics.run_id, dataset=metrics.dataset, stage=metrics.stage,
            metric=f"mean_range.{col}", check_type=CheckType.validity,
            observed=round(mean, 6), expected={"min": rng.min, "max": rng.max},
            deviation=round(deviation, 4), severity=_contract_severity(deviation, intent)))
    return out


# ── Uniqueness / duplicate-row check ──────────────────────────────────────


def check_uniqueness(
    metrics: RunMetrics,
    intent: IntentConfig,
    threshold: float = 0.01,
) -> Optional[Anomaly]:
    """Detect duplicate rows on the configured uniqueness key (spec extension).

    Fires only when ``intent.unique_key`` is set and ``metrics.duplicate_rate``
    exceeds *threshold* — catching non-idempotent retries / blind-append
    duplication.  No key configured → never fires.
    """
    if not intent.unique_key:
        return None
    if metrics.duplicate_rate <= threshold:
        return None

    deviation = min(metrics.duplicate_rate / max(threshold, 1e-9), _MAX_RATIO)
    severity = _severity_from_deviation(deviation, intent.criticality)
    return _make_anomaly(
        run_id=metrics.run_id,
        dataset=metrics.dataset,
        stage=metrics.stage,
        metric="uniqueness.duplicate_rate",
        check_type=CheckType.uniqueness,
        observed=round(metrics.duplicate_rate, 4),
        expected=threshold,
        deviation=round(deviation, 4),
        severity=severity,
    )
