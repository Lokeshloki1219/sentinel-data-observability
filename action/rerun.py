"""rerun_job handlers, chosen by where a run came from (``runs.source.kind``).

``demo`` regenerates a PaySim day. Runs from anywhere else are re-run where they came
from; the dashboard shows why the button is unavailable.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional


def _rerun_demo(store, run: dict, memory_store) -> Dict[str, Any]:
    from intent.parser import load_intent
    from orchestrator import process_run
    from pipeline.flows import run_pipeline

    # Same period, so the store records it as the next attempt of the run's day.
    manifest = run_pipeline(day=int(run["source"]["day"]))
    intent = store.get_contract(run["dataset"]) or load_intent(run["dataset"])
    # No sweep here: approval must first record the executed rerun (fix credit), then sweeps.
    incs = process_run(manifest, store, intent, memory_store=memory_store, reporter=None, auto_resolve=False)
    return {"new_run_id": manifest["run_id"], "new_incidents": len(incs)}


HANDLERS: Dict[str, Callable[..., Dict[str, Any]]] = {"demo": _rerun_demo}


def rerun_unavailable(run: Optional[dict]) -> Optional[str]:
    """Why *run* can't be re-run from here, or None when it can."""
    if run is None:
        return "This run is not recorded, so it can't be re-run"
    source = run.get("source") or {}
    kind = source.get("kind") or "unknown"
    if kind not in HANDLERS:
        return (f"Re-run works only for the demo pipeline here; runs from '{kind}' are re-run where "
                "they came from (scripts/live.py for the real-data samples)")
    if kind == "demo" and source.get("day") is None:
        return "This demo run has no recorded day, so it can't be rebuilt"
    return None


def make_rerun_fn(store, memory_store=None) -> Callable[[str, str], Dict[str, Any]]:
    """The executor's ``rerun_fn``: re-run *run_id* with the handler for its source."""
    def rerun(stage: str, run_id: str) -> Dict[str, Any]:
        run = store.get_run(run_id)
        reason = rerun_unavailable(run)
        if reason:
            raise RuntimeError(reason)
        return HANDLERS[run["source"]["kind"]](store, run, memory_store)
    return rerun
