"""The built-in demo's batch runner, shared by the Streamlit dashboard and the web app."""

from __future__ import annotations

from typing import Any, Dict, Optional

from sentinel.intent.parser import load_intent
from sentinel.orchestrator import process_run
from sentinel.pipeline.faults import FaultSpec
from sentinel.pipeline.flows import run_pipeline

DEMO_DATASET = "transactions"

# key -> (label, (fault_type, target, params) or None for a clean run)
FAULTS: Dict[str, tuple] = {
    "none": ("None (clean run)", None),
    "row_drop": ("row_drop (data: volume)", ("row_drop", "", {"drop_pct": 0.6})),
    "column_null": ("column_null (data: nulls)", ("column_null", "amount", {"null_pct": 0.3})),
    "schema_change": ("schema_change (data: schema)", ("schema_change", "oldbalanceOrg", {"action": "drop"})),
    "distribution_shift": ("distribution_shift (data: drift)", ("distribution_shift", "amount", {"factor": 10.0})),
    "stale_data": ("stale_data (data: freshness)", ("stale_data", "", {"stale_days": 7})),
    "operational_cause": ("operational_cause (pipeline → data)", (
        "operational_cause", "enriched",
        {"job_status": "failed", "downstream_fault_type": "row_drop",
         "downstream_target": "rows", "downstream_params": {"drop_pct": 0.85}})),
    "duplicate_rows": ("duplicate_rows (data: uniqueness)", ("duplicate_rows", "", {"dup_pct": 0.3})),
    "out_of_range": ("out_of_range (data: validity)", ("out_of_range", "amount", {"pct": 0.1, "value": -1.0})),
    "oom": ("oom (pipeline: out-of-memory)", ("oom", "enriched", {})),
    "timeout": ("timeout (pipeline: timeout)", ("timeout", "enriched", {})),
    "slow_job": ("slow_job (pipeline: compute)", ("slow_job", "enriched", {})),
    "retry_storm": ("retry_storm (pipeline: retries)", ("retry_storm", "cleaned_typed", {"retries": 5})),
}


def run_demo_batch(store, memory_store, fault: str, reporter: Optional[Any] = None) -> Dict[str, Any]:
    """Run the next PaySim day through the four stages with the *fault* preset (a key of FAULTS)
    and record it. Returns ``{"run_id", "day"}``."""
    intent = load_intent(DEMO_DATASET)
    day = max(600, (store.max_run_day(intent.dataset) or 0) + 1)  # from the store: unique across sessions
    preset = FAULTS[fault][1]
    fault_spec = None if preset is None else FaultSpec(fault_type=preset[0], target=preset[1],
                                                       params=preset[2], seed=day)
    manifest = run_pipeline(day=day, fault_spec=fault_spec)
    process_run(manifest, store, intent, memory_store=memory_store, reporter=reporter, auto_resolve=True)
    return {"run_id": manifest["run_id"], "day": day}
