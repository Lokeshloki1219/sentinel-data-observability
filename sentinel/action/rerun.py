"""rerun_job handlers, chosen by where a run came from (``runs.source.kind``).

``demo`` regenerates a PaySim day; ``airflow`` clears the failed task in the run's DAG run, so
Airflow runs it again. Runs from anywhere else are re-run where they came from; the web app
shows why the button is unavailable.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, Optional


def _rerun_demo(store, run: dict, memory_store, stage: str) -> Dict[str, Any]:
    from sentinel.intent.parser import load_contract
    from sentinel.orchestrator import process_run
    from sentinel.pipeline.flows import run_pipeline

    # Same period, so the store records it as the next attempt of the run's day.
    manifest = run_pipeline(day=int(run["source"]["day"]))
    intent = load_contract(store, run["dataset"])
    # No sweep here: approval must first record the executed rerun (fix credit), then sweeps.
    incs = process_run(manifest, store, intent, memory_store=memory_store, reporter=None, auto_resolve=False)
    return {"new_run_id": manifest["run_id"], "new_incidents": len(incs)}


def _rerun_airflow(store, run: dict, memory_store, stage: str) -> Dict[str, Any]:
    from sentinel.integrations.airflow import rerun
    return rerun(run, stage, jobs={s.job_name for s in store.get_ops_signals(run["run_id"])})


HANDLERS: Dict[str, Callable[..., Dict[str, Any]]] = {"demo": _rerun_demo, "airflow": _rerun_airflow}


def rerun_unavailable(run: Optional[dict]) -> Optional[str]:
    """Why *run* can't be re-run from here, or None when it can."""
    if run is None:
        return "This run is not recorded, so it can't be re-run"
    source = run.get("source") or {}
    kind = source.get("kind") or "unknown"
    if kind not in HANDLERS:
        how = {"sample": "run `sentinel try` again", "dbt": "build it again with dbt"}.get(
            kind, "run your pipeline again")
        return f"Sentinel can re-run only Airflow runs and the demo; for this one, {how}"
    if kind == "demo" and source.get("day") is None:
        return "This demo run has no recorded day, so it can't be rebuilt"
    if kind == "airflow" and not os.getenv("AIRFLOW_API_URL"):
        return "Set AIRFLOW_API_URL, AIRFLOW_USERNAME and AIRFLOW_PASSWORD so Sentinel can clear the task in Airflow"
    return None


def make_rerun_fn(store, memory_store=None) -> Callable[[str, str], Dict[str, Any]]:
    """The executor's ``rerun_fn``: re-run *run_id* with the handler for its source."""
    def rerun(stage: str, run_id: str) -> Dict[str, Any]:
        run = store.get_run(run_id)
        reason = rerun_unavailable(run)
        if reason:
            raise RuntimeError(reason)
        return HANDLERS[run["source"]["kind"]](store, run, memory_store, stage)
    return rerun
