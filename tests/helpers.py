"""Shared test helpers."""

from sentinel.orchestrator import process_run
from sentinel.pipeline.faults import FaultSpec
from sentinel.pipeline.flows import run_pipeline


def seed_incident(store, memory, intent):
    """Build baseline + inject a row_drop fault, returning the first incident."""
    for day in range(6):
        manifest = run_pipeline(day, num_rows=5000)
        process_run(manifest, store, intent, memory_store=memory, reporter=None,
                    auto_resolve=False)
    fault = FaultSpec(fault_type="row_drop", target="", params={"drop_pct": 0.6}, seed=11)
    manifest = run_pipeline(6, fault_spec=fault, num_rows=5000)
    incidents = process_run(manifest, store, intent, memory_store=memory,
                            reporter=None, auto_resolve=False)
    assert incidents, "Expected an incident from the seeded fault"
    return incidents[0], manifest["run_id"]
