"""Regression tests for the audit-remediation work (one section per phase)."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from sentinel.action.executor import ActionExecutor
from sentinel.action.preview import preview_action
from sentinel.governance.audit import log_event, verify_audit_chain
from sentinel.governance.policy import confirmation_ok, confirmation_phrase
from sentinel.observability.store import SentinelStore
from sentinel.schemas import (
    ActionType,
    AuditEvent,
    GateType,
    Incident,
)


def _store_with_batch(run_id: str = "R1", rows: int = 5) -> SentinelStore:
    s = SentinelStore(":memory:")
    s.save_batch("raw_transactions", run_id, pd.DataFrame({"a": range(rows)}))
    s.save_incident(Incident(incident_id="inc1", created_at=datetime.now(timezone.utc),
                             dataset="d", stage="raw_transactions", run_id=run_id))
    return s


# ── Phase 1: security ────────────────────────────────────────────────────

@pytest.mark.parametrize("target", [
    "incidents", "audit_log", "run_metrics",
    "raw_transactions; DROP TABLE audit_log; --", "", "../x",
])
def test_executor_rejects_non_stage_targets(target):
    s = _store_with_batch()
    res = ActionExecutor(s).execute(ActionType.quarantine_batch, target, "R1")
    assert res["success"] is False
    assert len(s.list_incidents()) == 1  # Sentinel's own records untouched
    assert s.count_batch_rows("raw_transactions", "R1") == 5


def test_quarantine_and_undo_are_atomic_roundtrip():
    s = _store_with_batch()
    ex = ActionExecutor(s)
    res = ex.execute(ActionType.quarantine_batch, "raw_transactions", "R1")
    assert res["success"] and res["rows_moved"] == 5
    assert s.count_batch_rows("raw_transactions", "R1") == 0
    assert s.count_batch_rows("raw_transactions", "R1", quarantined=True) == 5
    assert ex.undo(ActionType.quarantine_batch, "raw_transactions", "R1")["success"]
    assert s.count_batch_rows("raw_transactions", "R1") == 5


def test_quarantine_of_missing_rows_fails_instead_of_pretending():
    s = _store_with_batch()
    res = ActionExecutor(s).execute(ActionType.quarantine_batch, "raw_transactions", "NOPE")
    assert res["success"] is False


def test_quarantine_rolls_back_on_error(monkeypatch):
    s = _store_with_batch()
    real = s.con

    class Boom:
        def __getattr__(self, name):
            return getattr(real, name)

        def execute(self, sql, *a):
            if sql.startswith("DELETE"):
                raise RuntimeError("crash between insert and delete")
            return real.execute(sql, *a)

    s.con = Boom()
    with pytest.raises(RuntimeError):
        s.quarantine_rows("raw_transactions", "R1")
    s.con = real
    assert s.count_batch_rows("raw_transactions", "R1") == 5
    assert s.count_batch_rows("raw_transactions", "R1", quarantined=True) == 0


def test_quarantine_preview_names_the_later_stages_it_counts():
    # The count covers the target and every stage after it; the button must not say "in raw" alone.
    import pandas as pd

    from sentinel import IntentConfig, observe_run
    s = SentinelStore(":memory:")
    df = pd.DataFrame({"id": range(5)})
    observe_run(s, IntentConfig(dataset="d", owner="x", criticality="medium"), keep_rows=True,
                period_end=datetime(2026, 12, 1, tzinfo=timezone.utc), stages={"raw": df, "typed": df})
    p = preview_action(ActionType.quarantine_batch, "raw", "d", run_id=s.list_runs("d")[0], store=s)
    assert p.rows_affected == 10 and p.later_stages == ["typed"]


def test_rerun_without_orchestrator_hook_fails_honestly():
    s = _store_with_batch()
    res = ActionExecutor(s).execute(ActionType.rerun_job, "raw_transactions", "R1")
    assert res["success"] is False


def test_preview_is_a_real_dry_run():
    s = _store_with_batch(rows=7)
    p = preview_action(ActionType.quarantine_batch, "raw_transactions", "d", run_id="R1", store=s)
    assert p.rows_affected == 7
    p = preview_action(ActionType.quarantine_batch, "incidents; --", "d", run_id="R1", store=s)
    assert p.rows_affected == 0


def test_typed_confirmation_gate():
    iid = "abcdef123456"
    assert confirmation_ok(GateType.one_click, iid, "")
    assert not confirmation_ok(GateType.typed_confirmation, iid, "")
    assert not confirmation_ok(GateType.typed_confirmation, iid, "abcdef12x")
    assert confirmation_ok(GateType.typed_confirmation, iid, confirmation_phrase(iid))
    assert not confirmation_ok(GateType.blocked, iid, confirmation_phrase(iid))


def test_audit_chain_detects_tampering():
    s = SentinelStore(":memory:")
    for i in range(4):
        log_event(s, AuditEvent.anomaly_detected, detail={"i": i})
    assert verify_audit_chain(s) == (True, None)
    s.conn.execute("UPDATE audit_log SET detail = ? WHERE seq = 2",
                   ['{"entry_id":"x","event":"anomaly_detected","detail":{"i":99}}'])
    ok, seq = verify_audit_chain(s)
    assert not ok and seq == 2


@pytest.mark.parametrize("change", ["entry_id = 'other'", "ts = ts - INTERVAL 1 YEAR", "actor = 'human'"])
def test_audit_chain_detects_a_changed_column(change):
    s = SentinelStore(":memory:")
    for i in range(3):
        log_event(s, AuditEvent.anomaly_detected, detail={"i": i})
    s.conn.execute(f"UPDATE audit_log SET {change} WHERE seq = 2")
    assert verify_audit_chain(s) == (False, 2)


def test_audit_chain_detects_deleted_row():
    s = SentinelStore(":memory:")
    for i in range(3):
        log_event(s, AuditEvent.anomaly_detected, detail={"i": i})
    s.conn.execute("DELETE FROM audit_log WHERE seq = 2")
    assert verify_audit_chain(s)[0] is False


def test_audit_rows_from_before_the_chain_are_counted_as_unverified():
    s = SentinelStore(":memory:")
    # a row written by a pre-chain version: the migration added seq/prev_hash/hash as NULL
    s.conn.execute("INSERT INTO audit_log (entry_id, ts, incident_id, event, actor, detail) "
                   "VALUES ('old', now(), NULL, 'anomaly_detected', 'system', '{}')")
    log_event(s, AuditEvent.anomaly_detected, detail={"i": 1})
    assert verify_audit_chain(s) == (True, None)  # the chained part is intact...
    assert s.count_unchained_audit_rows() == 1    # ...and the dashboard is told one row is outside it


def test_quarantine_preview_says_downstream_rows_move_too():
    effect = preview_action(ActionType.quarantine_batch, "enriched", "transactions").estimated_effect
    assert "NOT removed" not in effect and "every stage derived from it" in effect


def test_llm_target_is_sanitized_at_trust_boundary():
    from sentinel.intent.parser import load_intent
    from sentinel.orchestrator import process_run
    from sentinel.pipeline.faults import FaultSpec
    from sentinel.pipeline.flows import run_pipeline
    from sentinel.schemas import ReasoningOutput

    class EvilReporter:
        def generate_report(self, ctx):
            return ReasoningOutput.model_validate({
                "severity": "high", "likely_root_cause": "x", "caused_by": "data_source",
                "suggested_action": {"type": "quarantine_batch", "target": "incidents"},
                "confidence": 0.9,
            }), True

    s = SentinelStore(":memory:")
    intent = load_intent("transactions")
    for day in range(6):
        process_run(run_pipeline(day, num_rows=2000), s, intent, auto_resolve=False)
    fault = FaultSpec("row_drop", "", {"drop_pct": 0.6}, seed=1)
    incs = process_run(run_pipeline(6, fault, num_rows=2000), s, intent,
                       reporter=EvilReporter(), auto_resolve=False)
    assert incs
    for inc in incs:
        assert inc.report.suggested_action.target == inc.stage


# ── Phase 2: governance correctness ──────────────────────────────────────

import logging  # noqa: E402

from sentinel.governance.approval import execute_approved_action, process_resolution, undo_action  # noqa: E402
from sentinel.governance.resolution import check_auto_resolution  # noqa: E402
from sentinel.governance.suppression import create_suppression_from_incident, rule_suppresses  # noqa: E402
from sentinel.schemas import (  # noqa: E402
    Anomaly,
    CheckType,
    DecisionType,
    IncidentStatus,
    ReasonCode,
    Resolution,
    SeverityLevel,
)

logging.disable(logging.WARNING)


def _loop(days, fault_days=None, fault=None, rows=2000, store=None, auto_resolve=False):
    """Run the real control loop over *days*; inject *fault* on *fault_days*."""
    from sentinel.intent.parser import load_intent
    from sentinel.orchestrator import process_run
    from sentinel.pipeline.flows import run_pipeline

    store = store or SentinelStore(":memory:")
    intent = load_intent("transactions")
    out = {}
    for d in days:
        f = fault if (fault_days and d in fault_days) else None
        out[d] = process_run(run_pipeline(d, f, num_rows=rows), store, intent, auto_resolve=auto_resolve)
    return store, out


def test_multiple_decisions_on_one_incident_do_not_crash():
    s = _store_with_batch()
    inc = s.get_incident("inc1")
    for decision, reason in [(DecisionType.snoozed, ReasonCode.defer),
                             (DecisionType.rejected, ReasonCode.wrong_diagnosis),
                             (DecisionType.approved, ReasonCode.none)]:
        inc = process_resolution(Resolution(incident_id="inc1", decision=decision, reason=reason,
                                            decided_by="alice"), inc, s, None)
    assert [r.decision for r in s.get_resolutions("inc1")] == [
        DecisionType.snoozed, DecisionType.rejected, DecisionType.approved]


def test_snooze_sets_expiry():
    s = _store_with_batch()
    inc = process_resolution(Resolution(incident_id="inc1", decision=DecisionType.snoozed,
                                        reason=ReasonCode.defer), s.get_incident("inc1"), s, None)
    assert inc.status == IncidentStatus.snoozed and inc.snoozed_until is not None


def test_failed_action_never_resolves_and_is_audited():
    s = _store_with_batch()
    inc = s.get_incident("inc1")
    res = execute_approved_action(inc, ActionType.quarantine_batch, "incidents", ActionExecutor(s), s, "bob")
    assert not res["success"]
    assert s.get_incident("inc1").status == IncidentStatus.open  # unchanged: never acted or resolved
    events = [r[3] for r in s.get_audit_rows()]
    assert "action_failed" in events and "action_executed" not in events


def test_successful_action_is_acted_not_resolved_and_undo_works():
    s = _store_with_batch()
    ex = ActionExecutor(s)
    inc = s.get_incident("inc1")
    assert execute_approved_action(inc, ActionType.quarantine_batch, "raw_transactions", ex, s, "bob")["success"]
    inc = s.get_incident("inc1")
    assert inc.status == IncidentStatus.acted and inc.outcome is None
    assert inc.executed_action.target == "raw_transactions"
    assert undo_action(inc, ActionType.quarantine_batch, "raw_transactions", ex, s, "bob")["success"]
    assert s.get_incident("inc1").status == IncidentStatus.awaiting_approval
    assert s.count_batch_rows("raw_transactions", "R1") == 5


def test_sustained_drop_is_not_auto_resolved():
    from sentinel.pipeline.faults import FaultSpec
    drop = FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3)
    s, out = _loop(range(10), fault_days=set(range(6, 10)), fault=drop)
    first = out[6][0]
    check_auto_resolution(s, None)
    assert s.get_incident(first.incident_id).status != IncidentStatus.resolved


def test_recovery_is_auto_resolved_without_claiming_a_fix():
    from sentinel.pipeline.faults import FaultSpec
    drop = FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3)
    s, out = _loop(range(10), fault_days={6}, fault=drop)
    first = out[6][0]
    assert first.incident_id in check_auto_resolution(s, None)
    inc = s.get_incident(first.incident_id)
    assert inc.status == IncidentStatus.resolved
    assert inc.outcome.fix_worked is None and inc.outcome.resolution_method.value == "auto"
    assert inc.outcome.time_to_resolution_minutes is not None
    assert inc.outcome.time_to_resolution_minutes < 60 * 24  # wall clock, not synthetic 2024 dates


@pytest.mark.parametrize("fault", [
    ("distribution_shift", "amount", {"factor": 10.0}),
    ("oom", "enriched", {}),
    ("out_of_range", "amount", {"pct": 0.1, "value": -1.0}),
    ("duplicate_rows", "", {"dup_pct": 0.3}),
])
def test_every_check_type_can_auto_resolve(fault):
    from sentinel.pipeline.faults import FaultSpec
    spec = FaultSpec(*fault, seed=5)
    s, out = _loop(range(10), fault_days={6}, fault=spec)
    assert out[6], f"{fault[0]} produced no incident"
    resolved = check_auto_resolution(s, None)
    for inc in out[6]:
        assert inc.incident_id in resolved, (fault[0], [a.metric for a in inc.anomalies])


def _anom(dev, metric="row_count", ct=CheckType.volume, stage="raw_transactions"):
    return Anomaly(anomaly_id="a", run_id="r", dataset="transactions", stage=stage, metric=metric,
                   check_type=ct, observed=0, expected=0, deviation=dev,
                   severity_hint=SeverityLevel.high, detected_at=datetime.now(timezone.utc))


def test_dismissing_a_surge_never_hides_a_drop():
    s = SentinelStore(":memory:")
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r", anomalies=[_anom(4.0)])
    (rule,) = create_suppression_from_incident(inc, s)
    assert rule_suppresses(rule, _anom(4.5))            # same surge pattern
    assert not rule_suppresses(rule, _anom(-9.0))       # a drop
    assert not rule_suppresses(rule, _anom(40.0))       # a much bigger surge
    assert not rule_suppresses(rule, _anom(4.0, stage="enriched"))  # other stage
    from datetime import timedelta
    assert not rule_suppresses(rule, _anom(4.0), now=datetime.now(timezone.utc) + timedelta(days=31))


def test_schema_dismissal_creates_no_blanket_rule():
    s = SentinelStore(":memory:")
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r",
                   anomalies=[_anom(1.0, "schema_hash", CheckType.schema)])
    assert create_suppression_from_incident(inc, s) == []


def test_debounce_requires_consecutive_runs():
    from datetime import timedelta

    from sentinel.intent.parser import load_intent
    from sentinel.observability.detection.engine import run_detection
    from sentinel.observability.metrics import compute_metrics
    from sentinel.pipeline.flows import reference_now_for_day, run_pipeline
    from sentinel.schemas import Criticality

    intent = load_intent("transactions").model_copy(
        update={"criticality": Criticality.low, "freshness_sla_minutes": 60})
    s = SentinelStore(":memory:")
    escalated = {}
    for day, late in [(1, True), (2, False), (3, False), (4, True), (5, True)]:
        b = run_pipeline(day, num_rows=1000)["batches"]["raw_transactions"]
        now = reference_now_for_day(day) + (timedelta(minutes=30) if late else timedelta(0))
        m = compute_metrics(f"r{day}", "transactions", "raw_transactions", b, intent.key_columns,
                            reference_now=now, intent=intent)  # the contract says `step` is event time
        escalated[day] = [a.metric for a in run_detection(m, s, intent)]
        s.save_metrics(m)
    assert escalated[4] == []                      # day 1 and 4 are not consecutive
    assert escalated[5] == ["freshness_minutes"]   # 4 → 5 are


def test_rerun_job_executes_a_real_new_run():
    from sentinel.intent.parser import load_intent
    from sentinel.orchestrator import process_run
    from sentinel.pipeline.flows import run_pipeline

    s, out = _loop(range(3))
    run_id = s.list_runs("transactions", 1)[0]

    def rerun(stage, rid):
        m = run_pipeline(s.get_run(rid)["day"], num_rows=2000)
        process_run(m, s, load_intent("transactions"), auto_resolve=False)
        return {"new_run_id": m["run_id"]}

    res = ActionExecutor(s, rerun_fn=rerun).execute(ActionType.rerun_job, "enriched", run_id)
    assert res["success"] and s.get_run(res["new_run_id"])["rerun_of"] == run_id


# ── Phase 3: detection ───────────────────────────────────────────────────

def test_clean_runs_raise_nothing_with_real_stage_timing():
    from sentinel.pipeline.flows import run_pipeline

    ops = run_pipeline(1, num_rows=500)["operational_signals"]
    assert all(0 <= o.duration_seconds < 30 for o in ops.values())  # measured, not hash()
    _, out = _loop(range(14), rows=1000)
    assert {d: [a.metric for i in incs for a in i.anomalies] for d, incs in out.items() if incs} == {}


def test_operational_cause_leaves_upstream_stages_clean():
    from sentinel.pipeline.faults import FaultSpec
    from sentinel.pipeline.flows import run_pipeline

    spec = FaultSpec("operational_cause", "enriched",
                     {"job_status": "failed", "downstream_fault_type": "row_drop",
                      "downstream_target": "rows", "downstream_params": {"drop_pct": 0.8}}, seed=1)
    clean, bad = run_pipeline(4, num_rows=1000), run_pipeline(4, spec, num_rows=1000)
    for st in ("raw_transactions", "cleaned_typed"):
        assert len(bad["batches"][st]) == len(clean["batches"][st])
    assert len(bad["batches"]["enriched"]) < 0.5 * len(clean["batches"]["enriched"])
    assert bad["operational_signals"]["enriched"].status.value == "failed"
    assert "fault_operational_signal" not in bad   # no orphan signal with a foreign run_id


def test_empty_batch_is_flagged_and_missing_timestamp_is_not_zero():
    from sentinel.intent.parser import load_intent
    from sentinel.observability.detection.rules import check_freshness
    from sentinel.observability.metrics import compute_metrics

    intent = load_intent("transactions")
    empty = compute_metrics("r", "transactions", "raw_transactions",
                            pd.DataFrame({"step": pd.Series([], dtype="int64")}), [])
    assert check_freshness(empty, intent) is not None
    no_ts = compute_metrics("r", "transactions", "raw_transactions", pd.DataFrame({"x": [1, 2]}), [])
    assert no_ts.freshness_minutes is None and check_freshness(no_ts, intent) is None


def test_save_batch_matches_columns_by_name():
    s = SentinelStore(":memory:")
    s.save_batch("raw_transactions", "r1", pd.DataFrame({"a": [1], "b": [2]}))
    s.save_batch("raw_transactions", "r2", pd.DataFrame({"b": [20], "a": [10]}))
    row = s.con.execute("SELECT * FROM raw_transactions WHERE run_id = 'r2'").fetchdf().iloc[0]
    assert (row["a"], row["b"]) == (10, 20)


def test_one_fault_is_one_incident_and_sustained_fault_stays_one():
    from sentinel.pipeline.faults import FaultSpec
    drop = FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3)
    s, out = _loop(range(10), fault_days={6, 7, 8}, fault=drop)
    assert len(out[6]) == 1                          # one root cause → one incident
    inc = out[6][0]
    assert inc.stage == "raw_transactions"           # most upstream symptom
    assert out[7] == [] and out[8] == []             # attached, not re-opened
    assert {a.run_id for a in s.get_incident(inc.incident_id).anomalies} >= {inc.run_id}
    assert len({a.run_id for a in s.get_incident(inc.incident_id).anomalies}) == 3


def test_schema_change_is_not_re_alerted_after_recovery():
    from sentinel.pipeline.faults import FaultSpec
    spec = FaultSpec("schema_change", "oldbalanceOrg", {"action": "drop"}, seed=3)
    _, out = _loop(range(9), fault_days={6}, fault=spec)
    assert out[6] and out[7] == [] and out[8] == []


def test_not_a_problem_readmits_runs_to_baseline():
    from sentinel.pipeline.faults import FaultSpec
    drop = FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3)
    s, out = _loop(range(8), fault_days={6}, fault=drop)
    inc = out[6][0]
    before = len(s.get_recent_metrics("transactions", "raw_transactions", 50, baseline_only=True))
    process_resolution(Resolution(incident_id=inc.incident_id, decision=DecisionType.rejected,
                                  reason=ReasonCode.not_a_problem, decided_by="a"), inc, s, None)
    after = len(s.get_recent_metrics("transactions", "raw_transactions", 50, baseline_only=True))
    assert after == before + 1


# ── Phase 4: reasoning + memory ──────────────────────────────────────────

def _ctx_with_symptoms():
    from sentinel.intent.parser import load_intent
    from sentinel.reasoning.context import assemble_context
    from sentinel.schemas import JobStatus, OperationalSignals

    now = datetime.now(timezone.utc)
    ops = lambda rid, d: OperationalSignals(run_id=rid, job_name="raw_transactions",  # noqa: E731
                                            status=JobStatus.success, started_at=now,
                                            ended_at=now, duration_seconds=d)
    a1 = _anom(-5.0)
    a2 = _anom(-4.0, stage="enriched")
    return assemble_context([a1, a2], load_intent("transactions"), [], [ops("r", 9.0)], [], [],
                            operational_history=[ops(f"h{i}", 2.0) for i in range(5)])


def test_digest_carries_all_symptoms_and_duration_baseline():
    import json as _json

    from sentinel.reasoning.prompts import build_user_message
    msg = _json.loads(build_user_message(_ctx_with_symptoms()))
    d = msg["signal_digest"]
    assert len(d["all_symptoms"]) == 2 and d["all_symptoms"][1].startswith("enriched")
    assert "baseline≈2.0s" in d["operational"]


class _FakeMessages:
    def __init__(self, behaviour):
        self.behaviour, self.calls = behaviour, 0

    def parse(self, **kw):
        self.calls += 1
        b = self.behaviour(self.calls)
        if isinstance(b, Exception):
            raise b
        return b


class _FakeClient:
    def __init__(self, behaviour):
        self.messages = _FakeMessages(behaviour)


def _resp(parsed=None, text="", stop="end_turn"):
    from types import SimpleNamespace
    return SimpleNamespace(stop_reason=stop, parsed_output=parsed,
                           content=[SimpleNamespace(type="text", text=text)])


def _good_report():
    from sentinel.schemas import ActionType as AT
    from sentinel.schemas import CausedBy, ReasoningOutput, SuggestedAction
    return ReasoningOutput(severity=SeverityLevel.high, likely_root_cause="x",
                           caused_by=CausedBy.data_source, confidence=0.7,
                           suggested_action=SuggestedAction(type=AT.quarantine_batch,
                                                            target="raw_transactions"))


@pytest.mark.parametrize("behaviour,valid,calls", [
    (lambda n: _resp(parsed=_good_report()), True, 1),
    (lambda n: RuntimeError("socket died"), False, 2),           # never propagates
    (lambda n: _resp(text="not json", stop="max_tokens"), False, 2),
    (lambda n: _resp(text="{bad") if n == 1 else _resp(parsed=_good_report()), True, 2),
])
def test_reporter_never_raises_and_retries_once(behaviour, valid, calls):
    from sentinel.reasoning.reporter import Reporter
    client = _FakeClient(behaviour)
    report, ok = Reporter(client=client).generate_report(_ctx_with_symptoms())
    assert ok is valid and (report is not None) is valid
    assert client.messages.calls == calls


def test_reporter_does_not_retry_an_api_error():
    """The stricter second try is for unreadable replies; a bad key fails the same way twice."""
    anthropic = pytest.importorskip("anthropic")
    import httpx

    from sentinel.reasoning.reporter import Reporter
    bad_key = anthropic.APIError("invalid x-api-key", httpx.Request("POST", "https://api.anthropic.com"), body=None)
    client = _FakeClient(lambda n: bad_key)
    reporter = Reporter(client=client)
    assert reporter.generate_report(_ctx_with_symptoms()) == (None, False)
    assert client.messages.calls == 1 and "invalid x-api-key" in reporter.last_error


def test_memory_retrieval_filters_dataset_and_distance():
    from types import SimpleNamespace

    from sentinel.memory.retrieve import retrieve_similar
    seen = {}

    def query(**kw):
        seen.update(kw)
        return {"ids": [["near", "far"]], "documents": [["d1", "d2"]],
                "metadatas": [[{"dataset": "transactions"}, {"dataset": "transactions"}]],
                "distances": [[0.4, 1.9]]}

    store = SimpleNamespace(collection=SimpleNamespace(query=query))
    out = retrieve_similar(store, _anom(-5.0), top_k=5, max_distance=1.2)
    assert seen["where"] == {"dataset": "transactions"}
    assert [r.incident_id for r in out] == ["near"]


def test_memory_finds_the_incident_it_stored(tmp_path):
    """Chroma's real embedder end to end: a tokenizers release once broke it, and the error is caught."""
    pytest.importorskip("chromadb")
    from sentinel.memory.retrieve import retrieve_similar
    from sentinel.memory.store import MemoryStore
    from sentinel.schemas import MemoryRecord
    store = MemoryStore(str(tmp_path / "chroma"))
    store.add_record(MemoryRecord(incident_id="past", dataset="transactions", check_type="volume",
                                  summary_text="row_count dropped sharply at raw_transactions"))
    assert [r.incident_id for r in retrieve_similar(store, _anom(-5.0))] == ["past"]


# ── Phase 7: routing ─────────────────────────────────────────────────────

@pytest.mark.parametrize("decision,reason,status", [
    (DecisionType.approved, ReasonCode.none, IncidentStatus.awaiting_approval),
    (DecisionType.modified, ReasonCode.none, IncidentStatus.awaiting_approval),
    (DecisionType.snoozed, ReasonCode.defer, IncidentStatus.snoozed),
    (DecisionType.rejected, ReasonCode.not_a_problem, IncidentStatus.suppressed),
    (DecisionType.rejected, ReasonCode.will_fix_manually, IncidentStatus.acknowledged_manual),
])
def test_resolution_routing(decision, reason, status):
    s = SentinelStore(":memory:")
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r", anomalies=[_anom(4.0)])
    s.save_incident(inc)
    out = process_resolution(Resolution(incident_id="i", decision=decision, reason=reason,
                                        decided_by="op", manual_fix_note="n"), inc, s, None)
    assert out.status == status
    assert s.get_incident("i").status == status


@pytest.mark.parametrize("reason,status", [
    (ReasonCode.will_fix_manually, IncidentStatus.acknowledged_manual),
    (ReasonCode.wrong_diagnosis, IncidentStatus.open),
])
def test_memory_error_does_not_cancel_the_decision(reason, status):
    """Memory is an extra: a broken memory folder must not undo a person's decision."""
    class BrokenMemory:
        def add_record(self, *a, **kw):
            raise RuntimeError("database is locked")

    s = SentinelStore(":memory:")
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r", anomalies=[_anom(4.0)])
    s.save_incident(inc)
    out = process_resolution(Resolution(incident_id="i", decision=DecisionType.rejected, reason=reason,
                                        decided_by="op", manual_fix_note="n"), inc, s, BrokenMemory())
    assert out.status == status
    assert s.get_incident("i").status == status
    assert [r.reason for r in s.get_resolutions("i")] == [reason]


def test_slack_routes_rules_only_critical_and_escapes_llm_text(monkeypatch):
    import sentinel.routing.slack as slack
    sent = []

    class R:
        status_code = 200
        text = "ok"

    monkeypatch.setattr(slack.requests, "post", lambda url, json, timeout: sent.append(json) or R())
    crit = _anom(9.0)
    crit.severity_hint = SeverityLevel.critical
    low = _anom(1.0)
    low.severity_hint = SeverityLevel.low
    mk = lambda a: Incident(incident_id="i", created_at=datetime.now(timezone.utc),  # noqa: E731
                            dataset="transactions", stage="raw_transactions", run_id="r", anomalies=[a])
    assert slack.send_incident_to_slack(mk(crit), "https://hooks.example/x")  # no LLM report
    assert not slack.send_incident_to_slack(mk(low), "https://hooks.example/x")
    inc = mk(crit)
    inc.report = _good_report()
    inc.report.likely_root_cause = "<!channel> click <http://evil|here>"
    assert slack.send_incident_to_slack(inc, "https://hooks.example/x")
    assert "<!channel>" not in str(sent[-1]) and "&lt;!channel&gt;" in str(sent[-1])
    inc.report.severity = SeverityLevel.low
    assert slack.send_incident_to_slack(inc, "https://hooks.example/x")  # an AI's "low" can't silence the rules
    assert "CRITICAL" in str(sent[-1])


def test_a_failed_slack_post_keeps_the_webhook_address_out_of_the_log(caplog):
    from sentinel.routing.slack import send_incident_to_slack
    crit = _anom(9.0)
    crit.severity_hint = SeverityLevel.critical
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r", anomalies=[crit])
    # a real failed request: its error text holds the address
    assert send_incident_to_slack(inc, "http://127.0.0.1:9/services/T0/B0/SECRET") is False
    assert "Failed to send Slack notification" in caplog.text and "ConnectionError" in caplog.text
    assert "SECRET" not in caplog.text


def test_recurrence_after_clean_run_is_a_new_incident():
    from sentinel.pipeline.faults import FaultSpec
    drop = FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3)
    _, out = _loop(range(10), fault_days={6, 8}, fault=drop)
    assert len(out[6]) == 1 and len(out[8]) == 1          # day 7 was clean in between
    assert out[6][0].incident_id != out[8][0].incident_id


def test_surge_then_drop_is_not_merged():
    from sentinel.orchestrator import _attach_to_open, _symptom_key
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r", anomalies=[_anom(30.0)])
    s = SentinelStore(":memory:")
    s.save_incident(inc)
    index = {_symptom_key(inc.anomalies[0]): inc}
    assert _attach_to_open([_anom(-10.0)], index, s) != []   # drop → new incident
    assert _attach_to_open([_anom(25.0)], index, s) == []    # same surge → attached


# ── Independent review findings ──────────────────────────────────────────

def test_bounds_breach_has_its_own_metric_and_escapes_a_zscore_rule():
    from sentinel.pipeline.faults import FaultSpec
    _, out = _loop(range(8), fault_days={7}, fault=FaultSpec("row_drop", "", {"drop_pct": 0.6}, seed=3))
    assert "row_count_bounds" in {a.metric for inc in out[7] for a in inc.anomalies}
    s = SentinelStore(":memory:")
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r", anomalies=[_anom(-4.0)])  # z-scale
    (rule,) = create_suppression_from_incident(inc, s)
    assert not rule_suppresses(rule, _anom(-1.0, metric="row_count_bounds"))  # a total outage


def test_auto_resolution_keeps_a_human_memory_record():
    from types import SimpleNamespace

    from sentinel.pipeline.faults import FaultSpec
    written = []
    mem = SimpleNamespace(has_record=lambda _id: True, add_record=lambda *a, **k: written.append(a))
    s, out = _loop(range(10), fault_days={6}, fault=FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3))
    assert out[6][0].incident_id in check_auto_resolution(s, mem)
    assert written == []


def test_persisting_fault_after_action_reopens_and_quarantine_is_not_credited():
    from sentinel.pipeline.faults import FaultSpec
    drop = FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3)
    s, out = _loop(range(7), fault_days={6}, fault=drop)
    inc = out[6][0]
    assert execute_approved_action(inc, ActionType.quarantine_batch, inc.stage,
                                   ActionExecutor(s), s, "bob")["success"]
    _loop([7], fault_days={7}, fault=drop, store=s)
    assert s.get_incident(inc.incident_id).status == IncidentStatus.awaiting_approval
    assert s.max_run_day("transactions") == 7

    s, out = _loop(range(7), fault_days={6}, fault=drop)
    inc = out[6][0]
    execute_approved_action(inc, ActionType.quarantine_batch, inc.stage, ActionExecutor(s), s, "bob")
    _loop(range(7, 10), store=s)
    assert inc.incident_id in check_auto_resolution(s, None)
    assert s.get_incident(inc.incident_id).outcome.fix_worked is None


def test_action_that_resolves_the_incident_is_not_reverted():
    from types import SimpleNamespace
    s = _store_with_batch()

    def execute(*_a):
        live = s.get_incident("inc1")
        live.status = IncidentStatus.resolved
        s.update_incident(live)
        return {"success": True}

    execute_approved_action(s.get_incident("inc1"), ActionType.rerun_job, "raw_transactions",
                            SimpleNamespace(execute=execute), s, "bob")
    assert s.get_incident("inc1").status == IncidentStatus.resolved


def test_permanent_contract_breach_does_not_starve_baselines():
    from sentinel.pipeline.faults import FaultSpec
    s, _ = _loop(range(8), fault_days=set(range(8)), fault=FaultSpec("stale_data", "", {"stale_days": 7}, seed=1))
    assert len(s.get_recent_metrics("transactions", "raw_transactions", 30, baseline_only=True)) >= 5


def test_one_unloadable_incident_does_not_block_the_sweep():
    from sentinel.pipeline.faults import FaultSpec
    s, out = _loop(range(10), fault_days={6}, fault=FaultSpec("row_drop", "", {"drop_pct": 0.5}, seed=3))
    s.save_incident(Incident(incident_id="ghost", created_at=datetime.now(timezone.utc), dataset="ghost",
                             stage="raw_transactions", run_id="r", anomalies=[_anom(-5.0)]))
    assert out[6][0].incident_id in check_auto_resolution(s, None)


# ── Remaining audit items ─────────────────────────────────────────────────

def test_unknown_llm_action_is_downgraded_not_discarded():
    import json as _json

    from sentinel.reasoning.reporter import _parse_response
    raw = _json.dumps({
        "likely_root_cause": "unit bug", "caused_by": "pipeline_logic", "confidence": 0.7,
        "severity": "high", "differential": [], "evidence": [],
        "suggested_action": {"type": "patch_data", "target": "raw_transactions", "rationale": "x"},
    })
    out = _parse_response(raw)
    assert out.suggested_action.type.value == "manual" and out.likely_root_cause == "unit bug"


@pytest.mark.parametrize("action", ["add", "retype"])
def test_added_and_retyped_columns_are_schema_faults(action):
    from sentinel.observability.detection.rules import check_schema
    from sentinel.observability.metrics import compute_metrics
    from sentinel.pipeline.faults import FaultSpec, inject_fault
    from sentinel.pipeline.flows import generate_batch
    clean = generate_batch(1, num_rows=500)
    bad, _ = inject_fault(clean, FaultSpec(fault_type="schema_change", target="amount",
                                           params={"action": action}))
    prev = compute_metrics("a", "t", "s", clean, [])
    cur = compute_metrics("b", "t", "s", bad, [])
    assert check_schema(cur, prev) is not None


def test_context_carries_the_monitored_pipelines_version():
    from sentinel.pipeline.flows import PIPELINE_VERSION, run_pipeline
    assert run_pipeline(1, num_rows=200)["pipeline_version"] == PIPELINE_VERSION


# ── Suppression / escalation / contract typos ────────────────────────────

def _run_rows(store, day, rows):
    from sentinel.intent.parser import load_intent
    from sentinel.orchestrator import process_run
    from sentinel.pipeline.flows import run_pipeline
    return process_run(run_pipeline(day, None, num_rows=rows), store, load_intent("transactions"))


def test_dismissed_surge_does_not_hide_a_much_bigger_one():
    s = SentinelStore(":memory:")
    for d in range(8):
        assert not _run_rows(s, d, 2000)
    (inc,) = _run_rows(s, 8, 2500)                        # +25% surge → dismissed
    process_resolution(Resolution(incident_id=inc.incident_id, decision=DecisionType.rejected,
                                  reason=ReasonCode.not_a_problem, decided_by="alice"), inc, s, None)
    assert not _run_rows(s, 9, 2000)
    assert _run_rows(s, 10, 3500), "a +75% surge (3x the dismissed one) must still alert"
    assert not _run_rows(s, 11, 2000)
    assert not _run_rows(s, 12, 2600), "a surge like the dismissed one stays quiet"
    assert not _run_rows(s, 13, 2000)
    assert _run_rows(s, 14, 1000), "a drop is never hidden by a dismissed surge"


def test_a_problem_that_gets_much_worse_is_escalated_not_hidden():
    from sentinel.orchestrator import _attach_to_open, _symptom_key
    s = SentinelStore(":memory:")
    base = _anom(5.0).model_copy(update={"observed": 2500, "expected": 2000})
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="transactions",
                   stage="raw_transactions", run_id="r", anomalies=[base])
    s.save_incident(inc)
    index = {_symptom_key(base): inc}
    same = base.model_copy(update={"anomaly_id": "b", "observed": 2550})
    assert _attach_to_open([same], index, s) == []                 # sustained → attached
    huge = base.model_copy(update={"anomaly_id": "c", "observed": 2000 + 36 * 500})
    (out,) = _attach_to_open([huge], index, s)                      # 36x worse → new incident
    assert out.escalated
    assert any('"escalated_from":"i"' in str(r[5]) for r in s.get_audit_rows())


def test_escalation_end_to_end_opens_a_new_diagnosed_incident():
    s = SentinelStore(":memory:")
    for d in range(8):
        _run_rows(s, d, 2000)
    (first,) = _run_rows(s, 8, 2500)       # +25% surge
    assert not _run_rows(s, 9, 2550)       # sustained, attached
    (worse,) = _run_rows(s, 10, 20000)     # 36x worse (inside the volume bounds) → its own incident
    assert worse.incident_id != first.incident_id
    assert any(a.escalated for a in worse.anomalies)


def _typo_intent():
    from sentinel.intent.parser import load_intent
    from sentinel.schemas import RowRule
    good = load_intent("transactions")
    return good, good.model_copy(update={
        "accepted_null_pct": {**good.accepted_null_pct, "amout": 0.1},
        "row_rules": [*good.row_rules, RowRule(name="pos_amount", expr="amout > 0")]})


def test_contract_typos_are_reported_not_silently_skipped():
    from sentinel.orchestrator import process_run
    from sentinel.pipeline.flows import run_pipeline
    good, bad = _typo_intent()
    s = SentinelStore(":memory:")
    for d in range(3):
        process_run(run_pipeline(d, None, num_rows=2000), s, good)
    (inc,) = process_run(run_pipeline(3, None, num_rows=2000), s, bad)
    (a,) = [x for x in inc.anomalies if x.metric == "contract.unknown_column"]
    assert any("accepted_null_pct" in p and "amout" in p for p in a.observed)
    assert any("pos_amount" in p and "amout" in p for p in a.observed)
    # stays open while the typo is there; clears once the contract is fixed
    for d in range(4, 7):
        process_run(run_pipeline(d, None, num_rows=2000), s, bad)
    assert inc.incident_id not in check_auto_resolution(s, None, intent=bad)
    assert inc.incident_id in check_auto_resolution(s, None, intent=good)


def test_a_dropped_real_column_is_a_schema_change_not_a_typo():
    from sentinel.intent.parser import load_intent
    from sentinel.pipeline.faults import FaultSpec
    _, out = _loop(range(6), fault_days={5}, fault=FaultSpec("schema_change", "amount", {"action": "drop"}))
    metrics = {a.metric for inc in out[5] for a in inc.anomalies}
    assert "contract.unknown_column" not in metrics and any(m.startswith("schema") for m in metrics)
    assert load_intent("transactions")  # sanity: the real contract has no typos


# ── Lineage: pipeline bug vs bad source data ─────────────────────────────

def test_in_stage_bug_leaves_upstream_clean_and_is_labelled_pipeline_logic():
    from sentinel.pipeline.faults import FaultSpec
    from sentinel.pipeline.flows import run_pipeline
    clean = run_pipeline(5, None, num_rows=500)["batches"]
    bug = run_pipeline(5, FaultSpec("distribution_shift", "amount",
                                    {"factor": 10.0, "at_stage": "cleaned_typed"}), num_rows=500)
    b = bug["batches"]
    assert b["raw_transactions"]["amount"].equals(clean["raw_transactions"]["amount"])
    assert b["cleaned_typed"]["amount"].sum() == pytest.approx(10 * clean["cleaned_typed"]["amount"].sum())
    assert b["enriched"]["amount"].sum() == pytest.approx(10 * clean["enriched"]["amount"].sum())
    assert bug["fault_label"]["caused_by"] == "pipeline_logic"
    src = run_pipeline(5, FaultSpec("distribution_shift", "amount", {"factor": 10.0}), num_rows=500)
    assert src["fault_label"]["caused_by"] == "data_source"


@pytest.mark.parametrize("stage", ["nope", "raw_transactions"])
def test_at_stage_must_be_a_real_transform(stage):
    from sentinel.pipeline.faults import FaultSpec
    from sentinel.pipeline.flows import run_pipeline
    with pytest.raises(ValueError):
        run_pipeline(1, FaultSpec("duplicate_rows", "", {"dup_pct": 0.1, "at_stage": stage}), num_rows=200)


@pytest.mark.parametrize("params,expected", [
    ({"factor": 10.0, "at_stage": "cleaned_typed"}, "first appears at cleaned_typed"),
    ({"factor": 10.0}, "present from the first stage (raw_transactions)"),
])
def test_digest_tells_the_model_where_the_symptom_starts(params, expected):
    import json as _json

    from sentinel.intent.parser import load_intent
    from sentinel.orchestrator import process_run
    from sentinel.pipeline.faults import FaultSpec
    from sentinel.pipeline.flows import run_pipeline
    from sentinel.reasoning.prompts import build_user_message

    seen = {}

    class Spy:
        _model = "spy"

        def generate_report(self, ctx):
            seen["msg"] = build_user_message(ctx)
            return None, False

    s, intent = SentinelStore(":memory:"), load_intent("transactions")
    for d in range(6):
        process_run(run_pipeline(d, None, num_rows=2000), s, intent)
    process_run(run_pipeline(6, FaultSpec("distribution_shift", "amount", params), num_rows=2000),
                s, intent, reporter=Spy())
    origin = _json.loads(seen["msg"])["signal_digest"]["origin"]
    assert expected in origin, origin


def test_contract_columns_match_whatever_their_case():
    # Snowflake names every column in capitals; a contract in lowercase used to check nothing there.
    from sentinel.intent.parser import unknown_columns
    from sentinel.observability.metrics import compute_metrics
    from sentinel.schemas import IntentConfig, RowRule
    contract = IntentConfig(
        dataset="d", owner="x", criticality="high", key_columns=["amount", "channel"], unique_key=["id"],
        accepted_null_pct={"channel": 0.01}, expected_ranges={"tax": {"min": 0, "max": 100}},
        accepted_values={"channel": ["web", "app"]}, mean_ranges={"tax": {"min": 0, "max": 5}},
        event_time_column="at",
        row_rules=[RowRule(name="adds_up", expr="total == amount + tax", where="channel == 'web'")])
    good = pd.DataFrame({"id": range(100), "amount": [10.0] * 100, "tax": [2.0] * 100, "total": [12.0] * 100,
                         "channel": ["web", "app"] * 50, "at": pd.Timestamp("2026-12-01T10:00Z")})
    bad = good.assign(id=1, tax=-50.0, channel=["web", None] * 50)

    def metrics(batch):
        return compute_metrics("r", "d", "s", batch, contract.key_columns, unique_key=contract.unique_key,
                               intent=contract, reference_now=datetime(2026, 12, 2, tzinfo=timezone.utc))

    for batch in (good, bad):
        low, up = metrics(batch), metrics(batch.rename(columns=str.upper))
        skip = {"schema_", "schema_hash"}  # the table's own names, as they are
        assert up.model_dump(exclude=skip) == low.model_dump(exclude=skip)
        assert [c.name for c in up.schema_] == [c.upper() for c in batch.columns]
    assert low.rule_violations["rule.adds_up"] == 1.0 and low.null_rate["channel"] == 0.5

    assert unknown_columns(contract, {c.upper() for c in good.columns}) == []
    # a real typo, and a name two columns could match, are still reported
    assert unknown_columns(contract, {c.upper() for c in good.columns} - {"TAX"} | {"TAXX"})
    assert unknown_columns(contract, set(good.columns) - {"tax"} | {"TAX", "Tax"})


# ── Audit for 0.1.4: checks that hid a problem or raised a false alarm ─────

def _c(**kw):
    from sentinel.schemas import IntentConfig
    return IntentConfig(dataset="orders", owner="t", freshness_sla_minutes=0, **kw)


def _observe(store, contract, frame, day=0, **kw):
    from datetime import timedelta

    from sentinel.orchestrator import observe_run
    stages = frame if isinstance(frame, dict) else {"orders": frame}
    return observe_run(store, contract, period_end=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=day),
                       stages=stages, **kw)


def _metrics_of(incidents):
    return [(a.stage, a.metric) for i in incidents for a in i.anomalies]


_AMOUNT = {"expected_ranges": {"amount": {"min": 0, "max": 100}}}
_BAD = pd.DataFrame({"id": [1, 2], "amount": [-5.0, 3.0]})


class _Report:
    """A reporter that always answers, with *cause* as the root cause."""
    def __init__(self, cause="late file"):
        self.cause = cause

    def generate_report(self, ctx):
        from sentinel.schemas import ReasoningOutput
        return ReasoningOutput(severity="high", likely_root_cause=self.cause, caused_by="data_source",
                               evidence=["e" * 900] * 5, suggested_action={"type": "none"}, confidence=0.5), True


@pytest.fixture
def slack(monkeypatch):
    """Every incident that would be posted to Slack, as (incident id, webhook)."""
    import sentinel.orchestrator as orchestrator
    sent = []
    monkeypatch.setattr(orchestrator, "send_incident_to_slack", lambda i, hook: sent.append((i.incident_id, hook)))
    return sent


def test_observe_run_posts_to_the_slack_webhook_in_the_settings(monkeypatch, slack):
    import sentinel.orchestrator as orchestrator
    monkeypatch.setattr(orchestrator.config, "SLACK_WEBHOOK_URL", "https://hooks.example.test/x")
    (inc,) = _observe(SentinelStore(":memory:"), _c(**_AMOUNT), _BAD)
    assert slack == [(inc.incident_id, "https://hooks.example.test/x")]
    _observe(SentinelStore(":memory:"), _c(**_AMOUNT), _BAD, slack_webhook="")  # "" keeps one run quiet
    assert len(slack) == 1


def test_a_report_that_cannot_be_saved_still_alerts(monkeypatch, slack):
    import sentinel.orchestrator as orchestrator

    def lost(*a, **kw):
        raise ConnectionError("server closed the connection")
    monkeypatch.setattr(orchestrator, "_apply_report", lost)
    s = SentinelStore(":memory:")
    with pytest.raises(ConnectionError):
        _observe(s, _c(**_AMOUNT), _BAD, reporter=_Report(), slack_webhook="https://hooks.example.test/x")
    assert [i for i, _ in slack] == [i.incident_id for i in s.get_open_incidents()] and len(slack) == 1


@pytest.mark.parametrize("dtype", ["Int64", "Float64", "float64"])
def test_a_row_rule_runs_on_a_column_with_an_empty_value(dtype):
    frame = pd.DataFrame({"kind": ["a", "a", "b"], "amount": pd.array([5, 7, None], dtype=dtype)})
    rule = {"name": "ok", "expr": "amount >= 0"}
    (inc,) = _observe(SentinelStore(":memory:"), _c(row_rules=[rule]), frame)
    assert inc.anomalies[0].observed == {"violating_rows_pct": 0.3333}  # empty is not >= 0
    assert _observe(SentinelStore(":memory:"), _c(row_rules=[{**rule, "where": "amount > 1"}]), frame) == []


def test_a_row_rule_on_the_whole_batch_still_works():
    rule = {"name": "total", "expr": "amount.sum() > 0"}
    frame = pd.DataFrame({"amount": [1, 2]})
    assert _observe(SentinelStore(":memory:"), _c(row_rules=[rule]), frame) == []
    assert len(_observe(SentinelStore(":memory:"), _c(row_rules=[rule]), -frame)) == 1


@pytest.mark.parametrize("allowed", [[1, 2], ["1", "2"], [1, 2, "other"]])
def test_accepted_whole_numbers_match_a_column_with_an_empty_value(allowed):
    c = _c(accepted_values={"code": allowed})
    assert _observe(SentinelStore(":memory:"), c, pd.DataFrame({"code": [1, 2, None]})) == []
    (inc,) = _observe(SentinelStore(":memory:"), c, pd.DataFrame({"code": [1, 3, None]}))
    assert inc.anomalies[0].observed == {"violating_rows_pct": 0.5}


@pytest.mark.parametrize("extra, named", [
    ("expected_range: {amount: {min: 0}}", "expected_range"),
    ("expected_ranges: {amount: {min: 0, max: 9, maximum: 5}}", "expected_ranges.amount.maximum"),
    ("row_rules: [{name: a, expr: 'x > 0', when: 'y'}]", "row_rules.0.when"),
    ("job_limits: {load: {retries: 1}}", "job_limits.load.retries"),
])
def test_a_misspelled_contract_setting_is_refused(tmp_path, extra, named):
    from sentinel.intent.parser import load_intent
    path = tmp_path / "orders.yaml"
    path.write_text(f"dataset: orders\nowner: t\n{extra}\n")
    with pytest.raises(ValueError, match=f"unknown settings.*{named}"):
        load_intent(str(path))


@pytest.mark.parametrize("text", ["", "- a\n- b\n"])
def test_a_contract_file_without_settings_says_so(tmp_path, text):
    from sentinel.intent.parser import load_intent
    path = tmp_path / "orders.yaml"
    path.write_text(text)
    with pytest.raises(ValueError, match="orders.yaml.*no settings"):
        load_intent(str(path))


def test_the_range_check_reads_numbers_kept_as_text_or_decimal():
    from decimal import Decimal
    for bad in (["-999", "5"], [Decimal("-999"), Decimal("5")]):
        (inc,) = _observe(SentinelStore(":memory:"), _c(**_AMOUNT), pd.DataFrame({"amount": bad}))
        assert _metrics_of([inc]) == [("orders", "validity.amount")]
    # as a key column too: one drift check, on the numbers
    s = SentinelStore(":memory:")
    _observe(s, _c(key_columns=["amount"], **_AMOUNT), pd.DataFrame({"amount": ["4", "5"]}))
    (m,) = s.get_recent_metrics("orders", "orders", n=1)
    assert m.numeric_stats["amount"].max == 5 and m.categorical_dist == {}


def test_a_range_that_cannot_be_checked_is_reported_on_the_second_run():
    s, c = SentinelStore(":memory:"), _c(**_AMOUNT)
    text = pd.DataFrame({"amount": ["n/a", "$5"]})
    assert _observe(s, c, text) == []
    (inc,) = _observe(s, c, text, day=1)
    assert _metrics_of([inc]) == [("orders", "validity.amount")] and inc.severity.value == "medium"
    assert _observe(SentinelStore(":memory:"), c, pd.DataFrame({"amount": [None, None]})) == []  # nothing to check


def test_a_unique_key_is_checked_only_where_all_its_columns_are():
    lines = pd.DataFrame({"order_id": [1, 1], "line": [1, 2]})
    c = _c(unique_key=["order_id", "line"])
    assert _observe(SentinelStore(":memory:"), c, {"lines": lines, "totals": lines[["order_id"]]}) == []
    twice = pd.concat([lines, lines])
    assert _metrics_of(_observe(SentinelStore(":memory:"), c, twice)) == [("orders", "uniqueness.duplicate_rate")]


def _retyped(*columns):
    """The columns called retyped when one column holds each of *columns* on consecutive days."""
    s, out = SentinelStore(":memory:"), []
    for d, values in enumerate(columns):
        frame = values if isinstance(values, pd.DataFrame) else pd.DataFrame({"x": values})
        out += [a.observed["retyped"] for i in _observe(s, _c(), frame, day=d) for a in i.anomalies]
    return out


def test_an_empty_value_is_not_a_schema_change():
    assert _retyped([1, 2], [1, None], [1, 2]) == []
    assert _retyped([True, False], [True, None], [True, False]) == []
    assert _retyped([1.5, 2], [1, None], [1.5, 2]) == []      # decimals that happen to be whole
    assert _retyped([1, 2], pd.DataFrame(columns=["x"]), [1, 2]) == []  # an empty day


def test_a_real_type_change_still_alerts():
    assert _retyped([1, 2], [1.5, 2]) == [["x"]]
    assert _retyped([1, 2], [1.5, None]) == [["x"]]
    assert _retyped([1, 2], ["a", None]) == [["x"]]
    assert _retyped([1, 2], [1.0, 2.0]) == [["x"]]
    assert _retyped([1, 2], [None, None]) == [["x"]]  # every value vanished


def test_a_gap_after_a_real_schema_change_counts_as_recovered():
    s, c = SentinelStore(":memory:"), _c()
    _observe(s, c, pd.DataFrame({"x": [1, 2]}))
    (inc,) = _observe(s, c, pd.DataFrame({"x": ["a", "b"]}), day=1)
    for d in (2, 3, 4):
        _observe(s, c, pd.DataFrame({"x": [1, None]}), day=d)
    assert s.get_incident(inc.incident_id).status.value == "resolved"


def test_a_runs_sweep_reads_only_its_own_dataset(monkeypatch):
    import sentinel.governance.resolution as resolution
    s = SentinelStore(":memory:")
    for name in ("orders", "billing"):
        _observe(s, _c(**_AMOUNT).model_copy(update={"dataset": name}), _BAD)
    judged = []
    monkeypatch.setattr(resolution, "_anomaly_cleared", lambda a, inc, *rest: judged.append(inc.dataset))
    _observe(s, _c(**_AMOUNT), _BAD, day=1)
    assert set(judged) == {"orders"}
    resolution.check_auto_resolution(s)  # after a decision: every dataset
    assert set(judged) == {"orders", "billing"}


def _slack_texts(incident):
    from sentinel.routing.slack import _build_blocks
    return [b["text"]["text"] for b in _build_blocks(incident) if b["type"] == "section" and "text" in b]


def test_a_slack_alert_without_an_ai_report_says_what_broke():
    (inc,) = _observe(SentinelStore(":memory:"), _c(**_AMOUNT), _BAD)
    assert _slack_texts(inc)[0] == "*What happened:*\nAmount on orders has values outside the allowed range"
    rule = _c(row_rules=[{"name": "ok_total", "expr": "amount.nope() > 0"}])
    (inc,) = _observe(SentinelStore(":memory:"), rule, _BAD)
    assert _slack_texts(inc)[0] == "*What happened:*\nThe ok total rule could not be checked on orders"


def test_slack_texts_stay_under_slacks_limit():
    (inc,) = _observe(SentinelStore(":memory:"), _c(**_AMOUNT), _BAD, reporter=_Report("x" * 4000))
    assert max(map(len, _slack_texts(inc))) == 3000


def test_a_repeated_column_name_is_named_in_the_error():
    frame = pd.DataFrame([[1, 2, 3]], columns=["id", "amount", "id"])
    with pytest.raises(ValueError, match=r"stage 'orders' has more than one column named \['id'\]"):
        _observe(SentinelStore(":memory:"), _c(), frame)
