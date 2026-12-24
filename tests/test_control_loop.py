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
        assert inc.status == IncidentStatus.report_invalid
        assert store.get_incident(inc.incident_id).status == IncidentStatus.report_invalid


def test_decision_during_report_is_kept(any_store):
    store, path = any_store

    def snooze_all():
        other = SentinelStore(path)  # a second session deciding while the report is written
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


def test_report_lets_another_process_write(file_store):
    """What process_run's release is for: another process (the dashboard) writes meanwhile."""
    import subprocess
    import sys
    from pathlib import Path

    from tests.test_store_open import _WRITE

    store, path = file_store

    def write_elsewhere():
        subprocess.run([sys.executable, "-c", _WRITE, path], check=True, timeout=60,
                       cwd=Path(__file__).resolve().parents[1])

    incs = _faulty(store, load_intent("transactions"), reporter=FakeReporter(store, during=write_elsewhere))
    assert incs and store.get_run("other-proc") is not None


def test_failed_reconnect_still_posts_slack(file_store, monkeypatch):
    """The run is saved before the report: if the file can't be reopened, Slack still gets the incidents."""
    from sentinel.observability.store import StoreBusy

    store, _ = file_store
    posted, waits = [], []
    monkeypatch.setattr(orchestrator, "send_incident_to_slack", lambda inc, hook: posted.append(inc.incident_id))

    def busy(connect, wait_seconds):
        waits.append(wait_seconds)
        raise StoreBusy("held")

    monkeypatch.setattr(store, "_wait_while_busy", busy)
    with pytest.raises(StoreBusy):
        _faulty(store, load_intent("transactions"), reporter=FakeReporter(store), slack_webhook="https://x")
    assert waits == [300]
    store.con = store._connect_file()  # back in, to read what phase 1 saved
    saved = [i.incident_id for i in store.get_open_incidents()]
    assert saved and sorted(posted) == sorted(saved)


def test_decision_on_copy_read_before_report_keeps_report(any_store):
    """A report that proposes no action leaves the incident open; a decision on an older copy keeps it."""
    store, _ = any_store
    intent = load_intent("transactions")
    incs = _faulty(store, intent)  # no reporter: saved open, no report
    assert incs
    copy = store.get_incident(incs[0].incident_id)  # the dashboard's copy, read before the report
    report = ReasoningOutput(severity=SeverityLevel.high, likely_root_cause="x", caused_by=CausedBy.data_source,
                             confidence=0.7, suggested_action=SuggestedAction(type=ActionType.none))
    orchestrator._apply_report(copy.incident_id, report, True, store=store, intent=intent,
                               allowed_stages=[], kept_stages=set())
    assert store.get_incident(copy.incident_id).status == IncidentStatus.open
    process_resolution(Resolution(incident_id=copy.incident_id, decision=DecisionType.snoozed), copy, store, None)
    stored = store.get_incident(copy.incident_id)
    assert stored.status == IncidentStatus.snoozed and stored.report is not None


def test_a_different_schema_break_opens_its_own_incident():
    # A second, different schema change on the next run is a new problem: it must not be filed
    # silently under the open incident of the first one. The same broken schema still attaches.
    from datetime import datetime, timedelta, timezone

    import pandas as pd

    from sentinel import IntentConfig, observe_run

    store = SentinelStore(":memory:")
    intent = IntentConfig(dataset="orders", owner="x", criticality="medium")
    day = datetime(2026, 12, 1, tzinfo=timezone.utc)
    clean = pd.DataFrame({"id": range(20), "v": [1.0] * 20, "w": [2.0] * 20})

    def run(i, df):
        return observe_run(store, intent, period_end=day + timedelta(days=i), stages={"raw": df})

    assert run(0, clean) == [] and run(1, clean) == []
    [dropped] = run(2, clean.drop(columns="w"))
    [added] = run(3, clean.assign(x=1))  # a different schema from the one the open incident saw
    assert "schema_hash" in [a.metric for a in dropped.anomalies]
    assert "schema_hash" in [a.metric for a in added.anomalies]
    assert run(4, clean.assign(x=1)) == []  # the same break again attaches to its incident


def test_the_ai_sees_every_stage_of_the_run_and_its_day():
    # A break at the second stage: without the clean first stage (and no Airflow/dbt job order) the AI
    # took a transform bug for bad source data. The period end is the midnight after the data's day.
    import json as _json
    from datetime import datetime, timedelta, timezone

    import pandas as pd

    from sentinel import IntentConfig, observe_run
    from sentinel.reasoning.prompts import build_user_message

    store = SentinelStore(":memory:")
    intent = IntentConfig(dataset="orders", owner="x", criticality="medium")
    day = datetime(2026, 12, 1, tzinfo=timezone.utc)
    clean = pd.DataFrame({"id": range(20), "v": [1.0] * 20, "w": [2.0] * 20})

    def run(i, typed):
        return observe_run(store, intent, period_end=day + timedelta(days=i), stages={"raw": clean, "typed": typed})

    assert run(0, clean) == [] and run(1, clean) == []
    [inc] = run(2, clean.drop(columns="w"))
    digest = _json.loads(build_user_message(inc.context_used))["signal_digest"]
    assert digest["rows_by_stage"] == "raw=20 → typed=20"
    assert digest["origin"].startswith("first appears at typed; upstream stages raw show no anomaly")
    assert digest["run_day"] == "2026-12-02 (Wednesday)"


@pytest.mark.parametrize("status, told", [(None, True), ("success", True), ("failed", False)])
def test_the_ai_is_told_a_rerun_repeats_a_transform_bug_unless_a_job_failed(status, told):
    # Told in the system prompt instead, the AI stopped suggesting a re-run for failed jobs too.
    import json as _json
    from datetime import datetime, timedelta, timezone

    import pandas as pd

    from sentinel import IntentConfig, OperationalSignals, observe_run
    from sentinel.reasoning.prompts import build_user_message

    store = SentinelStore(":memory:")
    intent = IntentConfig(dataset="orders", owner="x", criticality="medium")
    day = datetime(2026, 12, 1, tzinfo=timezone.utc)
    clean = pd.DataFrame({"id": range(20), "w": [2.0] * 20})
    for i, typed in enumerate((clean, clean, clean.drop(columns="w"))):
        end = day + timedelta(days=i)
        jobs = status and [OperationalSignals(job_name="raw", status="success", started_at=end),
                           OperationalSignals(job_name="typed", status=status if i == 2 else "success",
                                              started_at=end, upstream_jobs=["raw"])]
        incidents = observe_run(store, intent, period_end=end, stages={"raw": clean, "typed": typed}, signals=jobs)
    origins = [_json.loads(build_user_message(i.context_used))["signal_digest"].get("origin", "") for i in incidents]
    assert any("introduced by the typed transform" in o for o in origins)
    assert any("a re-run would repeat it" in o for o in origins) is told


def test_a_stage_that_is_not_a_pandas_table_gets_a_clear_error():
    from datetime import datetime, timezone

    from sentinel import IntentConfig, observe_run

    store = SentinelStore(":memory:")
    intent = IntentConfig(dataset="orders", owner="x", criticality="medium")
    with pytest.raises(TypeError, match=r"stage 'raw' must be a pandas DataFrame \(got list\)"):
        observe_run(store, intent, period_end=datetime(2026, 12, 1, tzinfo=timezone.utc), stages={"raw": [1, 2]})
