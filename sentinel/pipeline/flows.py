"""
Sentinel — Pipeline Orchestration (Sections 10, 16).

Runs the end-to-end PaySim pipeline for a single "day":

    ingest → (optional fault injection) → raw → cleaned → enriched → fraud_features

Each stage is really timed (``time.perf_counter``) and emits an :class:`~sentinel.schemas.OperationalSignals` object.
The complete run manifest is returned as a dict for downstream observability.

Stage names (per spec §16)::

    raw_transactions → cleaned_typed → enriched → fraud_scoring_features
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

from sentinel.config import config
from sentinel.pipeline.faults import FaultSpec, inject_fault
from sentinel.pipeline.ingest import generate_batch
from sentinel.pipeline.real_sources import nyc311_raw, nyc311_typed, wiki_raw, wiki_typed
from sentinel.pipeline.transform.transform import (
    stage_cleaned,
    stage_enriched,
    stage_fraud_features,
    stage_raw,
)
from sentinel.schemas import JobStatus, OperationalSignals

logger = logging.getLogger(__name__)


def reference_now_for_day(day: int) -> datetime:
    """Synthetic wall-clock for a run: the end of the logical *day*.

    A fresh batch's latest ``step`` is ``day*24 + 23``; anchoring "now" one
    hour later (``day*24 + 24``) yields ~60 min freshness for healthy data and
    large freshness once the ``stale_data`` fault shifts ``step`` backwards.
    """
    return config.STEP_EPOCH + timedelta(hours=day * 24 + 24)

# ── Stage metadata ─────────────────────────────────────────────────────────

# Ordered pipeline stages, each with (stage_name, callable, upstream_jobs)
_STAGES: list[tuple[str, Any, list[str]]] = [
    ("raw_transactions", stage_raw, []),
    ("cleaned_typed", stage_cleaned, ["raw_transactions"]),
    ("enriched", stage_enriched, ["cleaned_typed"]),
    ("fraud_scoring_features", stage_fraud_features, ["enriched"]),
]

# Every monitored dataset's stages, in order. Stage names are unique across
# datasets: they name warehouse tables and key the operational baselines.
PIPELINES: dict[str, list[tuple[str, Any, list[str]]]] = {
    "transactions": _STAGES,
    "nyc311": [("nyc311_raw", nyc311_raw, []), ("nyc311_typed", nyc311_typed, ["nyc311_raw"])],
    "wiki_rc": [("wiki_raw", wiki_raw, []), ("wiki_typed", wiki_typed, ["wiki_raw"])],
}

# Allow-list of stage (== warehouse table) names; actions may only target these.
PIPELINE_STAGES: tuple[str, ...] = tuple(n for st in PIPELINES.values() for n, _, _ in st)
PIPELINE_VERSION = "demo-pipeline-1"  # version of the *monitored* pipeline's code


def stage_names(dataset: str) -> tuple[str, ...]:
    return tuple(n for n, _, _ in PIPELINES[dataset])


def downstream_stages(stage: str) -> tuple[str, ...]:
    """*stage* and every stage derived from it, in its own pipeline's order."""
    for dataset in PIPELINES:
        names = stage_names(dataset)
        if stage in names:
            return names[names.index(stage):]
    return (stage,)


# Faults that touch ONLY the operational stream (no data corruption).
_OPERATIONAL_ONLY = {"oom", "timeout", "slow_job", "retry_storm"}


def _apply_operational_fault(
    op_signals: Dict[str, "OperationalSignals"], fault_spec: "FaultSpec"
) -> None:
    """Mutate the targeted stage's OperationalSignals to simulate a job fault.

    Covers ``operational_cause`` (failed/skipped, drives a downstream data
    fault) plus the pure-operational faults: ``oom`` (exit 137), ``timeout``
    (exit 124 + long duration), ``slow_job`` (success but duration spike), and
    ``retry_storm`` (high retry count).
    """
    target = fault_spec.target
    sig = op_signals[target]
    ft = fault_spec.fault_type
    params = fault_spec.params
    base_dur = sig.duration_seconds or 3.0

    if ft == "operational_cause":
        status = (JobStatus.skipped if params.get("job_status") == "skipped"
                  else JobStatus.failed)
        upd = {"status": status,
               "exit_code": 1 if status == JobStatus.failed else None,
               "retries": 2 if status == JobStatus.failed else 0}
    elif ft == "oom":
        upd = {"status": JobStatus.failed, "exit_code": 137, "retries": 1}
    elif ft == "timeout":
        upd = {"status": JobStatus.failed, "exit_code": 124,
               "duration_seconds": float(params.get("duration_seconds", base_dur * 30 + 90))}
    elif ft == "slow_job":
        # Above baseline but kept under a typical SLA so it reads as "slow",
        # not "timeout".
        upd = {"status": JobStatus.success,
               "duration_seconds": float(params.get("duration_seconds", 24.0))}
    elif ft == "retry_storm":
        upd = {"status": JobStatus.success, "retries": int(params.get("retries", 5))}
    else:
        return

    op_signals[target] = sig.model_copy(update=upd)


def _make_op_signal(
    run_id: str,
    job_name: str,
    status: JobStatus,
    started_at: datetime,
    ended_at: datetime,
    upstream_jobs: List[str],
    retries: int = 0,
    exit_code: Optional[int] = None,
) -> OperationalSignals:
    """Create an OperationalSignals for a completed stage.

    Parameters
    ----------
    run_id : str
        Shared run identifier for all stages in this pipeline execution.
    job_name : str
        Stage / job name matching the spec §16 naming convention.
    status : JobStatus
        Final status of the job.
    started_at, ended_at : datetime
        Wall-clock timestamps.
    upstream_jobs : list[str]
        Declared upstream dependencies (lineage).
    retries : int
        Number of retry attempts.
    exit_code : int | None
        Process exit code (``0`` for success, non-zero for failure).
    """
    duration = (ended_at - started_at).total_seconds()
    return OperationalSignals(
        run_id=run_id,
        job_name=job_name,
        status=status,
        started_at=started_at,
        ended_at=ended_at,
        duration_seconds=round(duration, 3),
        retries=retries,
        exit_code=exit_code,
        upstream_jobs=upstream_jobs,
    )


def run_pipeline(
    day: int,
    fault_spec: Optional[FaultSpec] = None,
    num_rows: int = 10_000,
) -> Dict[str, Any]:
    """Execute the full PaySim pipeline for a single day.

    Parameters
    ----------
    day : int
        Logical day index passed to :func:`~sentinel.pipeline.ingest.generate_batch`.
    fault_spec : FaultSpec | None, optional
        If provided, faults are injected into the raw batch *before* the
        transform stages run (the data arrived bad: ``data_source``), or, with
        ``params["at_stage"]``, at that transform stage's output (a bug in that
        stage: ``pipeline_logic``). The ground-truth label is in the manifest.
    num_rows : int, optional
        Number of rows to generate (default ``10 000``).

    Returns
    -------
    dict
        Run manifest with the following keys:

        * ``run_id`` — unique run identifier.
        * ``day`` — input day index.
        * ``batches`` — ``Dict[str, pd.DataFrame]`` per stage name.
        * ``operational_signals`` — ``Dict[str, OperationalSignals]`` per stage.
        * ``fault_injected`` — ``bool`` indicating whether faults were applied.
        * ``fault_label`` — ground-truth label dict (or ``None``).
    """
    run_id = str(uuid.uuid4())[:12]
    logger.info("Starting pipeline run %s for day %d", run_id, day)
    batch = generate_batch(day=day, num_rows=num_rows)
    manifest = run_stages("transactions", batch, run_id, reference_now_for_day(day), day=day,
                          fault_spec=fault_spec)
    manifest["source"] = {"kind": "demo", "day": day}  # the demo re-run rebuilds this day
    return manifest


def run_stages(
    dataset: str,
    batch: pd.DataFrame,
    run_id: str,
    reference_now: datetime,
    day: Optional[int] = None,
    fault_spec: Optional[FaultSpec] = None,
) -> Dict[str, Any]:
    """Run *batch* through *dataset*'s stages and return the run manifest.

    Same fault semantics as :func:`run_pipeline`: a fault without ``at_stage``
    is injected into the arriving batch (``data_source``); with ``at_stage`` it
    is injected at that transform's output (``pipeline_logic``).
    """
    stages = PIPELINES[dataset]
    names = stage_names(dataset)

    # ── 2. Fault injection (optional) ──────────────────────────────────
    fault_label: Optional[Dict[str, Any]] = None
    # operational_cause corrupts the failed stage's OUTPUT, and so does a data
    # fault with params["at_stage"] (a transform bug); both are applied in the loop.
    in_stage_bug = fault_spec is not None and "at_stage" in fault_spec.params
    deferred_to_stage = (
        fault_spec.target if fault_spec is not None and fault_spec.fault_type == "operational_cause"
        else fault_spec.params["at_stage"] if in_stage_bug
        else None
    )
    if deferred_to_stage is not None and deferred_to_stage not in names:
        raise ValueError(f"fault stage must be one of {names}, got {deferred_to_stage!r}")
    if in_stage_bug and deferred_to_stage == names[0]:
        raise ValueError(f"at_stage must be a transform after ingest (one of {names[1:]}); "
                         "inject without it for source faults")

    if fault_spec is not None and deferred_to_stage is None:
        if fault_spec.fault_type in _OPERATIONAL_ONLY:
            # Pure operational faults (OOM/timeout/slow/retry) don't corrupt data;
            # they only mutate the target stage's operational signal (below).
            fault_label = {
                "fault_type": fault_spec.fault_type,
                "target": fault_spec.target,
                "params": fault_spec.params,
                "caused_by": "infrastructure",
            }
        else:
            batch, fault_label = inject_fault(batch, fault_spec)
            if fault_label.get("caused_by") == "pipeline_logic":
                # injected before the pipeline ran: the data *arrived* this way
                fault_label["caused_by"] = "data_source"
        logger.info("Fault injected: %s", fault_label)

    # ── 3. Transform stages ────────────────────────────────────────────
    batches: Dict[str, pd.DataFrame] = {}
    op_signals: Dict[str, OperationalSignals] = {}
    current_batch = batch

    for stage_name, stage_fn, upstream_jobs in stages:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()

        try:
            current_batch = stage_fn(current_batch)
            status = JobStatus.success
            exit_code = 0
        except Exception as exc:
            logger.error(
                "Stage '%s' failed in run %s: %s", stage_name, run_id, exc
            )
            status = JobStatus.failed
            exit_code = 1
            # On failure, keep whatever batch we had from the previous stage
            current_batch = current_batch

        ended_at = started_at + timedelta(seconds=time.perf_counter() - t0)

        if stage_name == deferred_to_stage:
            current_batch, fault_label = inject_fault(current_batch, fault_spec)
            if in_stage_bug:  # corrupted by this stage's own code, upstream is clean
                fault_label["caused_by"] = "pipeline_logic"
                fault_label["at_stage"] = stage_name
            logger.info("Fault injected at %s output: %s", stage_name, fault_label)

        batches[stage_name] = current_batch.copy()
        op_signals[stage_name] = _make_op_signal(
            run_id=run_id,
            job_name=stage_name,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            upstream_jobs=upstream_jobs,
            exit_code=exit_code,
        )

    # ── 3b. Operational faults: mutate the targeted stage's signal ─────────
    # Make the operational failure visible on THIS run's ops stream (same
    # pipeline run_id) so detection + the flow graph see it at the right node.
    if fault_spec is not None and fault_spec.target in op_signals:
        _apply_operational_fault(op_signals, fault_spec)

    # ── 4. Assemble manifest ───────────────────────────────────────────
    manifest: Dict[str, Any] = {
        "run_id": run_id,
        "day": day,
        "reference_now": reference_now,
        "batches": batches,
        "operational_signals": op_signals,
        "fault_injected": fault_spec is not None,
        "fault_label": fault_label,
        "pipeline_version": PIPELINE_VERSION,
    }

    logger.info(
        "Pipeline run %s complete: %d stages, fault_injected=%s",
        run_id,
        len(batches),
        fault_spec is not None,
    )
    return manifest
