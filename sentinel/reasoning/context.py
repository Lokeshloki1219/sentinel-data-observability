"""
Sentinel — Reasoning Context Assembly (Section 7.5 / 8).

Assembles all signals into a single `ReasoningContext` to be sent
to the LLM reasoning engine.  The context is the *only* input the
LLM sees, so it must be complete and self-contained.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from sentinel.schemas import (
    Anomaly,
    ColumnSchema,
    IntentConfig,
    MemoryRecord,
    OperationalSignals,
    ReasoningContext,
    RunMetrics,
)

_MAX_COLUMNS = 5


def columns_by_stage(anomalies: List[Anomaly], metrics: Dict[str, RunMetrics]) -> Dict[str, str]:
    """The affected columns' summaries at each stage of *metrics* (in pipeline order), so the AI sees
    where a value changed even when the row counts didn't. Empty for a column only one stage has."""
    columns = dict.fromkeys(a.metric.partition(".")[2].removeprefix("accepted_values.") for a in anomalies)
    out: Dict[str, str] = {}
    for col in columns:
        stages = []
        for stage, m in metrics.items():
            stats, shares, empty = m.numeric_stats.get(col), m.categorical_dist.get(col), m.null_rate.get(col)
            seen = [f"median={stats.p50:.6g}"] if stats else []
            if shares:
                top = sorted(shares.items(), key=lambda kv: -kv[1])[:3]
                seen = ["top " + ", ".join(f"{str(value)[:40]} {share:.0%}" for value, share in top)]
            if empty is not None:
                seen.append(f"empty={100 * empty:.3g}%")
            if seen:
                stages.append(f"{stage}: {', '.join(seen)}")
        if len(stages) > 1 and len(out) < _MAX_COLUMNS:
            out[col] = " → ".join(stages)
    return out


def assemble_context(
    anomalies: List[Anomaly],
    intent: IntentConfig,
    recent_metrics: List[RunMetrics],
    operational: List[OperationalSignals],
    schema_current: List[ColumnSchema],
    similar_incidents: List[MemoryRecord],
    operational_history: Optional[List[OperationalSignals]] = None,
    code_version: str = "",
    stage_rows: Optional[Dict[str, int]] = None,
    columns: Optional[Dict[str, str]] = None,
) -> ReasoningContext:
    """Build a :class:`ReasoningContext` from all available signals.

    Parameters
    ----------
    anomalies:
        All anomalies of one run.  The **first** (most upstream) is the
        primary ``anomaly``; the rest go to ``related_anomalies``.
    intent:
        The ``IntentConfig`` for the dataset under inspection.
    recent_metrics:
        Historical ``RunMetrics`` for the same dataset/stage (last *N*
        runs, controlled by ``config.BASELINE_WINDOW``).
    operational:
        ``OperationalSignals`` for this run **and** upstream jobs.
    schema_current:
        Column-level schema snapshot of the current run.
    similar_incidents:
        Top-k ``MemoryRecord`` objects retrieved from the vector store
        for contextual grounding.
    operational_history:
        Previous runs' ``OperationalSignals`` for the affected stages.

    Returns
    -------
    ReasoningContext
        A fully-assembled context ready for prompt serialization.
    """
    primary_anomaly: Anomaly = anomalies[0]

    return ReasoningContext(
        anomaly=primary_anomaly,
        intent=intent,
        recent_metrics=recent_metrics,
        operational=operational,
        schema_current=schema_current,
        code_version=code_version,
        similar_incidents=similar_incidents,
        stage_rows=stage_rows or {},
        columns_by_stage=columns or {},
        related_anomalies=list(anomalies[1:]),
        operational_history=operational_history or [],
    )
