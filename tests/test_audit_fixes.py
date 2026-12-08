"""Regression tests for the audit-remediation work (one section per phase)."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from action.executor import ActionExecutor
from action.preview import preview_action
from governance.audit import log_event, verify_audit_chain
from governance.policy import confirmation_ok, confirmation_phrase
from observability.store import SentinelStore
from schemas import (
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


def test_audit_chain_detects_deleted_row():
    s = SentinelStore(":memory:")
    for i in range(3):
        log_event(s, AuditEvent.anomaly_detected, detail={"i": i})
    s.conn.execute("DELETE FROM audit_log WHERE seq = 2")
    assert verify_audit_chain(s)[0] is False


def test_llm_target_is_sanitized_at_trust_boundary():
    from intent.parser import load_intent
    from orchestrator import process_run
    from pipeline.faults import FaultSpec
    from pipeline.flows import run_pipeline
    from schemas import ReasoningOutput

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
