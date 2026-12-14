"""End-to-end smoke test for the Sentinel control loop (no LLM required).

Run with:  python tests/smoke_test.py   (or  pytest tests/smoke_test.py)
"""



from sentinel.intent.parser import load_intent
from sentinel.memory.store import MemoryStore
from sentinel.observability.store import SentinelStore
from sentinel.orchestrator import process_run
from sentinel.pipeline.faults import FaultSpec
from sentinel.pipeline.flows import run_pipeline


def test_smoke_control_loop() -> None:
    store = SentinelStore(":memory:")
    memory = MemoryStore("data/test_chroma_smoke")
    intent = load_intent("transactions")

    # Phase 1: clean baseline — should produce no incidents.
    print("=== Clean baseline runs ===")
    clean_incident_total = 0
    for day in range(6):
        manifest = run_pipeline(day, num_rows=5000)
        incidents = process_run(manifest, store, intent, memory_store=memory,
                                reporter=None, auto_resolve=False)
        clean_incident_total += len(incidents)
        print(f"  Day {day}: run_id={manifest['run_id']}, incidents={len(incidents)}")
    assert clean_incident_total == 0, f"Clean runs raised {clean_incident_total} incidents"

    # Phase 2: inject a row-drop fault — should raise a volume incident.
    print("\n=== Fault injection: row_drop 60% ===")
    fault = FaultSpec(fault_type="row_drop", target="", params={"drop_pct": 0.6}, seed=7)
    manifest = run_pipeline(6, fault_spec=fault, num_rows=5000)
    incidents = process_run(manifest, store, intent, memory_store=memory,
                            reporter=None, auto_resolve=False)
    print(f"  run_id={manifest['run_id']}, incidents={len(incidents)}")
    for inc in incidents:
        metrics = [a.metric for a in inc.anomalies]
        print(f"    incident {inc.incident_id}: status={inc.status.value}, metrics={metrics}")

    assert incidents, "Expected at least one incident from the row_drop fault"
    assert any(
        a.check_type.value == "volume"
        for inc in incidents for a in inc.anomalies
    ), "Expected a volume anomaly"

    # Incidents must be persisted and retrievable.
    persisted = store.get_open_incidents()
    assert persisted, "Incident was not persisted to the store"

    # Freshness must be observable (P0-1): stale data should exceed the SLA.
    print("\n=== Fault injection: stale_data 10 days ===")
    stale = FaultSpec(fault_type="stale_data", target="", params={"stale_days": 10}, seed=8)
    manifest = run_pipeline(4, fault_spec=stale, num_rows=5000)
    incidents = process_run(manifest, store, intent, memory_store=memory,
                            reporter=None, auto_resolve=False)
    assert any(
        a.check_type.value == "freshness"
        for inc in incidents for a in inc.anomalies
    ), "Expected a freshness anomaly from stale_data (P0-1 regression)"
    print(f"  freshness incident raised: {bool(incidents)}")

    print("\n=== All smoke checks passed! ===")


if __name__ == "__main__":
    test_smoke_control_loop()


# ── The AI report and the Slack post come after the run is saved ───────────

import json  # noqa: E402

import pytest  # noqa: E402

from sentinel import orchestrator  # noqa: E402
from sentinel.governance.approval import process_resolution  # noqa: E402
from sentinel.schemas import (  # noqa: E402
    ActionType,
    CausedBy,
    DecisionType,
    IncidentStatus,
    ReasoningOutput,
    Resolution,
    SeverityLevel,
    SuggestedAction,
)
from tests.test_store_backends import db, pg_url  # noqa: E402, F401  (the two-database fixtures)


class FakeReporter:
    """Proposes a rerun of the incident's stage; records whether a transaction was open."""

    def __init__(self, store, during=None, error=None):
        self.store, self.during, self.error = store, during, error
        self.outside_tx: list = []

    def generate_report(self, ctx):
        self.outside_tx.append(self.store._tx_depth == 0)
        if self.during:
            self.during()
        if self.error:
            raise self.error
        stage = ctx.anomaly.stage
        return ReasoningOutput(severity=SeverityLevel.high, likely_root_cause="x",
                               caused_by=CausedBy.data_source, confidence=0.7,
                               suggested_action=SuggestedAction(type=ActionType.rerun_job, target=stage)), True


def _baseline(store, intent):
    for day in range(6):
        process_run(run_pipeline(day, num_rows=2000), store, intent, auto_resolve=False)


def _faulty(store, intent, **kw):
    fault = FaultSpec("row_drop", "", {"drop_pct": 0.6}, seed=1)
    return process_run(run_pipeline(6, fault, num_rows=2000), store, intent, auto_resolve=False, **kw)


def _opened(path):
    store = SentinelStore(path)
    _baseline(store, load_intent("transactions"))
    return store, path


@pytest.fixture
def file_store(tmp_path):
    """DuckDB only: what the release of the file does."""
    store, path = _opened(str(tmp_path / "sentinel.duckdb"))
    yield store, path
    store.close()


@pytest.fixture
def any_store(db):  # noqa: F811
    """A DuckDB file, and Postgres when SENTINEL_TEST_PG_URL is set."""
    store, path = _opened(db)
    yield store, path
    store.close()


def test_report_written_outside_transaction(file_store):
    store, _ = file_store
    fake = FakeReporter(store)
    incs = _faulty(store, load_intent("transactions"), reporter=fake)
    assert incs and fake.outside_tx and all(fake.outside_tx)
    for inc in incs:
        stored = store.get_incident(inc.incident_id)
        assert stored.status == IncidentStatus.awaiting_approval and stored.report is not None
        assert inc.status == IncidentStatus.awaiting_approval and inc.report is not None


def test_report_exception_marks_report_invalid(any_store):
    store, _ = any_store
    incs = _faulty(store, load_intent("transactions"), reporter=FakeReporter(store, error=RuntimeError("down")))
    assert incs
    for inc in incs:
        assert store.get_incident(inc.incident_id).status == IncidentStatus.report_invalid


def test_decision_during_report_is_kept(any_store):
    store, path = any_store

    def snooze_all():
        other = SentinelStore(path)  # the file is free while the report is written
        try:
            for inc in other.get_open_incidents():
                if inc.report is None:
                    process_resolution(Resolution(incident_id=inc.incident_id, decision=DecisionType.snoozed),
                                       inc, other, None)
        finally:
            other.close()

    incs = _faulty(store, load_intent("transactions"), reporter=FakeReporter(store, during=snooze_all))
    assert incs
    for inc in incs:
        stored = store.get_incident(inc.incident_id)
        assert stored.status == IncidentStatus.snoozed and stored.report is not None


def test_slack_posts_after_commit(file_store, monkeypatch):
    store, path = file_store
    seen = []

    def fake_slack(incident, webhook):
        fresh = SentinelStore(path)
        try:
            seen.append((store._tx_depth, fresh.get_incident(incident.incident_id) is not None))
        finally:
            fresh.close()

    monkeypatch.setattr(orchestrator, "send_incident_to_slack", fake_slack)
    incs = _faulty(store, load_intent("transactions"), reporter=FakeReporter(store), slack_webhook="https://x")
    assert incs and seen == [(0, True)] * len(incs)


def test_rerun_inside_outer_transaction_does_not_release(any_store):
    store, _ = any_store
    fake = FakeReporter(store)
    with store.transaction():
        incs = _faulty(store, load_intent("transactions"), reporter=fake)
    assert incs and fake.outside_tx == [False] * len(incs)
    for inc in incs:
        stored = store.get_incident(inc.incident_id)
        assert stored.report is not None and stored.status == IncidentStatus.awaiting_approval


def test_audit_report_generated_has_severity(any_store):
    store, _ = any_store
    incs = _faulty(store, load_intent("transactions"), reporter=FakeReporter(store))
    assert incs
    rows = [r for r in store.get_audit_chain() if r["event"] == "report_generated"]
    assert len(rows) == len(incs)
    for r in rows:
        detail = json.loads(r["detail"])["detail"]  # the column holds the whole entry
        assert detail["severity"] == "high" and detail["status_after"] == "awaiting_approval"
