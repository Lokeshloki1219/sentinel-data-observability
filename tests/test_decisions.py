"""The decision service: every check lives here, so every caller enforces it the same way."""

import json
import threading
import time

import pytest

from sentinel.action.executor import ActionExecutor
from sentinel.governance.approval import StaleIncident
from sentinel.governance.decisions import DecisionRefused, approve, check_approval, decide, undo
from sentinel.governance.policy import confirmation_phrase
from sentinel.intent.parser import load_intent
from sentinel.memory.store import MemoryStore
from sentinel.observability.store import SentinelStore
from sentinel.schemas import ActionType, DecisionType, GateType, IncidentStatus, ReasonCode
from tests.helpers import seed_incident

TARGET = "raw_transactions"


class CountingExecutor(ActionExecutor):
    count = 0

    def execute(self, action_type, target, run_id):
        self.count += 1
        time.sleep(0.2)  # let a second approval overlap this one
        return super().execute(action_type, target, run_id)


@pytest.fixture(scope="module")
def memory():
    return MemoryStore("data/test_chroma_ext")


@pytest.fixture
def seeded(memory):
    store = SentinelStore(":memory:")
    incident, run_id = seed_incident(store, memory, load_intent("transactions"))
    return store, memory, incident, run_id, CountingExecutor(store)


def _approve(seeded, **kw):
    store, memory, incident, _, executor = seeded
    args = dict(operator="alice", expected_status=store.get_incident(incident.incident_id).status.value,
                typed=confirmation_phrase(incident.incident_id), store=store, memory_store=memory,
                executor=executor)
    args.update(kw)
    return approve(incident.incident_id, args.pop("action_type", ActionType.quarantine_batch),
                   args.pop("target", TARGET), **args)


def _nothing_happened(seeded):
    store, _, incident, _, executor = seeded
    assert executor.count == 0
    assert store.get_resolutions(incident.incident_id) == []


def test_refuses_blocked_action(seeded):
    with pytest.raises(DecisionRefused, match="blocked"):
        _approve(seeded, action_type=ActionType.backfill)
    _nothing_happened(seeded)


def test_refuses_target_outside_run(seeded):
    with pytest.raises(DecisionRefused, match="not a stage or job"):
        _approve(seeded, target="not_a_stage")
    _nothing_happened(seeded)


def test_refuses_rerun_without_airflow(seeded, monkeypatch):
    store = seeded[0]
    monkeypatch.delenv("AIRFLOW_API_URL", raising=False)
    monkeypatch.setattr(store, "get_run", lambda run_id: {"source": {"kind": "airflow"}})
    with pytest.raises(DecisionRefused, match="AIRFLOW_API_URL"):
        _approve(seeded, action_type=ActionType.rerun_job)
    _nothing_happened(seeded)


def test_refuses_zero_row_preview(seeded):
    store, _, _, run_id, executor = seeded
    assert ActionExecutor(store).execute(ActionType.quarantine_batch, TARGET, run_id)["success"]
    with pytest.raises(DecisionRefused, match="no rows"):
        _approve(seeded)
    assert executor.count == 0
    assert store.get_resolutions(seeded[2].incident_id) == []


def test_refuses_wrong_phrase(seeded, monkeypatch):
    store, _, incident, _, executor = seeded
    monkeypatch.setattr("sentinel.governance.decisions.evaluate_gate", lambda *_: GateType.typed_confirmation)
    phrase = confirmation_phrase(incident.incident_id)
    with pytest.raises(DecisionRefused, match=f"Type {phrase} to confirm"):
        _approve(seeded, typed="wrong")
    _nothing_happened(seeded)


def test_refuses_empty_operator(seeded):
    with pytest.raises(DecisionRefused, match="Enter your name"):
        _approve(seeded, operator="  ")
    _nothing_happened(seeded)


def test_unreadable_contract_asks_typed(seeded):
    store, _, incident, _, executor = seeded
    store._execute("DELETE FROM contract_versions")
    store._execute("DELETE FROM contracts")
    unreadable = incident.model_copy(update={"dataset": "no_such_dataset"})  # no built-in fallback either
    check = check_approval(unreadable, ActionType.quarantine_batch, TARGET, store=store, executor=executor)
    assert check.phrase == confirmation_phrase(incident.incident_id)
    assert check.gate == GateType.typed_confirmation
    assert not check.contract_readable


def test_stale_expected_status(seeded):
    store, memory, incident, _, executor = seeded
    status = store.get_incident(incident.incident_id).status.value
    decide(incident.incident_id, DecisionType.snoozed, ReasonCode.defer, operator="alice",
           expected_status=status, store=store, memory_store=memory)
    with pytest.raises(StaleIncident):
        _approve(seeded, expected_status=status)
    assert executor.count == 0


def test_two_approvals_at_once_execute_once(seeded):
    store, _, incident, _, executor = seeded
    status = store.get_incident(incident.incident_id).status.value
    outcomes = []
    barrier = threading.Barrier(2)

    def go():
        barrier.wait()  # both threads enter approve together
        try:
            outcomes.append(_approve(seeded, expected_status=status))
        except StaleIncident as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert executor.count == 1
    wins = [o for o in outcomes if isinstance(o, dict) and o.get("success")]
    assert len(wins) == 1 and len(outcomes) == 2
    assert all(isinstance(o, StaleIncident) or not o.get("success") for o in outcomes if o not in wins)


@pytest.mark.parametrize("decision", [DecisionType.approved, DecisionType.modified])
def test_decide_cannot_approve(seeded, decision):
    store, memory, incident, _, _ = seeded
    status = store.get_incident(incident.incident_id).status.value
    with pytest.raises(DecisionRefused, match="Use approve"):
        decide(incident.incident_id, decision, operator="alice", expected_status=status,
               store=store, memory_store=memory)
    assert store.get_resolutions(incident.incident_id) == []


CLOSED = [IncidentStatus.resolved, IncidentStatus.suppressed, IncidentStatus.acknowledged_manual,
          IncidentStatus.rejected]
REJECT_OR_SNOOZE = [(DecisionType.rejected, ReasonCode.not_a_problem),
                    (DecisionType.rejected, ReasonCode.wrong_diagnosis),
                    (DecisionType.rejected, ReasonCode.will_fix_manually),
                    (DecisionType.snoozed, ReasonCode.defer)]


@pytest.mark.parametrize("status", CLOSED)
@pytest.mark.parametrize("decision,reason", REJECT_OR_SNOOZE)
def test_decide_refuses_a_decided_incident(seeded, status, decision, reason):
    store, memory, incident, _, _ = seeded
    store.update_incident(store.get_incident(incident.incident_id).model_copy(update={"status": status}))
    with pytest.raises(DecisionRefused, match="can't be rejected or snoozed"):
        decide(incident.incident_id, decision, reason, operator="alice", expected_status=status.value,
               store=store, memory_store=memory)
    assert store.get_resolutions(incident.incident_id) == []
    assert store.get_incident(incident.incident_id).status == status


@pytest.mark.parametrize("decision,reason", REJECT_OR_SNOOZE)
def test_decide_refuses_an_executed_fix(seeded, decision, reason):
    store, memory, incident, _, _ = seeded  # the dashboard offers only Undo once a fix has run
    assert _approve(seeded)["success"]
    before = len(store.get_resolutions(incident.incident_id))
    with pytest.raises(DecisionRefused, match="can't be rejected or snoozed"):
        decide(incident.incident_id, decision, reason, operator="alice", expected_status="acted",
               store=store, memory_store=memory)
    assert len(store.get_resolutions(incident.incident_id)) == before
    assert store.get_incident(incident.incident_id).status == IncidentStatus.acted


def test_operator_is_recorded(seeded):
    store, _, incident, _, _ = seeded
    assert _approve(seeded, operator="bob")["success"]
    assert store.get_resolutions(incident.incident_id)[-1].decided_by == "bob"
    audit = [r for r in store.get_audit_rows() if r[3] == "action_executed"]
    assert audit and json.loads(audit[0][5])["detail"]["operator"] == "bob"


def test_undo_restores_and_needs_an_executed_action(seeded):
    store, _, incident, run_id, executor = seeded
    status = store.get_incident(incident.incident_id).status.value
    with pytest.raises(DecisionRefused, match="nothing to undo"):
        undo(incident.incident_id, operator="alice", expected_status=status, store=store, executor=executor)
    assert _approve(seeded)["success"]
    assert undo(incident.incident_id, operator="alice", expected_status="acted", store=store,
                executor=executor)["success"]


def test_a_page_from_before_someone_elses_decision_is_refused_though_the_status_is_the_same_again(seeded):
    store, memory, incident, run_id, executor = seeded
    iid = incident.incident_id
    store.update_incident(incident.model_copy(update={"status": IncidentStatus.awaiting_approval}))
    drawn = dict(expected_status="awaiting_approval", expected_decisions=0)  # what B's page shows
    assert _approve(seeded, **drawn)["success"]
    assert undo(iid, operator="alice", expected_status="acted", expected_decisions=1, store=store,
                executor=executor)["success"]
    with pytest.raises(StaleIncident, match="reload"):
        _approve(seeded, operator="bob", **drawn)
    with pytest.raises(StaleIncident, match="reload"):
        decide(iid, DecisionType.snoozed, ReasonCode.defer, operator="bob", store=store, memory_store=memory, **drawn)
    assert store.count_batch_rows(TARGET, run_id, quarantined=True) == 0
    assert _approve(seeded, operator="bob", expected_decisions=1)["success"]  # a reloaded page works


def test_quarantine_is_refused_when_the_targets_own_rows_were_not_kept():
    # A new column doesn't fit the kept table: that stage's rows are skipped, a later stage's are kept.
    from datetime import datetime, timedelta, timezone

    import pandas as pd

    from sentinel import IntentConfig, observe_run
    store = SentinelStore(":memory:")
    contract = IntentConfig(dataset="d", owner="x", criticality="medium")
    raw, summary = pd.DataFrame({"id": range(50)}), pd.DataFrame({"n": range(5)})
    for day in range(3):
        new = raw.assign(battery=1) if day == 2 else raw
        incidents = observe_run(store, contract, stages={"raw": new, "summary": summary}, keep_rows=True,
                                period_end=datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(days=day))
    (inc,), executor = incidents, ActionExecutor(store)
    with pytest.raises(DecisionRefused, match="no rows of `raw`"):
        check_approval(inc, ActionType.quarantine_batch, "raw", store=store, executor=executor)
    assert not executor.execute(ActionType.quarantine_batch, "raw", inc.run_id)["success"]
    assert store.count_batch_rows("summary", inc.run_id) == 5
    assert check_approval(inc, ActionType.quarantine_batch, "summary", store=store, executor=executor)
    assert store.run_stages(inc.run_id) == {"data": ["raw", "summary"], "signals": [], "kept": True, "lost": ["raw"]}


def test_a_suggested_rerun_that_is_always_refused_does_not_wait_for_approval():
    from datetime import datetime, timezone

    from sentinel import IntentConfig, OperationalSignals, observe_run
    from sentinel.schemas import CausedBy, ReasoningOutput, SuggestedAction
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)

    class Reporter:
        def generate_report(self, ctx):
            return ReasoningOutput(severity="high", likely_root_cause="x", caused_by=CausedBy.upstream_job,
                                   confidence=0.9, suggested_action=SuggestedAction(
                                       type=ActionType.rerun_job, target="load")), True

    store = SentinelStore(":memory:")
    (inc,) = observe_run(store, IntentConfig(dataset="d", owner="x", criticality="high"), period_end=now,
                         signals=[OperationalSignals(job_name="load", status="failed", started_at=now)],
                         source={"kind": "dbt"}, reporter=Reporter())
    assert inc.report.suggested_action.type == ActionType.rerun_job  # the advice stays
    assert inc.status == IncidentStatus.open


def test_a_note_for_a_fix_by_hand_is_remembered_once(seeded, monkeypatch):
    store, memory, incident, _, _ = seeded
    kept = []
    monkeypatch.setattr(memory, "add_record", lambda record, **kw: kept.append(record.summary_text))
    decide(incident.incident_id, DecisionType.rejected, ReasonCode.will_fix_manually, operator="alice",
           expected_status=incident.status.value, note="PATCH-THE-EXPORT", store=store, memory_store=memory)
    assert kept[0].count("PATCH-THE-EXPORT") == 1
