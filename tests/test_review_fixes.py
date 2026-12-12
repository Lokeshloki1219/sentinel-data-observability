"""Regressions for the PR #1 review findings (governance, detection, audit)."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from sentinel.action.executor import ActionExecutor
from sentinel.governance.approval import (
    StaleIncident,
    _route_rejection,
    execute_approved_action,
    process_resolution,
    undo_action,
)
from sentinel.governance.audit import log_event, verify_audit_chain
from sentinel.governance.suppression import create_suppression_from_incident, rule_suppresses
from sentinel.observability.detection.statistical import compute_psi
from sentinel.observability.store import SentinelStore
from sentinel.schemas import (
    ActionType,
    Anomaly,
    AuditEvent,
    CheckType,
    DecisionType,
    Incident,
    IncidentStatus,
    JobStatus,
    OperationalSignals,
    ReasonCode,
    Resolution,
    SeverityLevel,
    SuggestedAction,
)

NOW = datetime.now(timezone.utc)


def _anom(run_id="r", stage="raw_transactions", ct=CheckType.volume, metric="row_count",
          observed=0, expected=0, dev=4.0):
    return Anomaly(anomaly_id=f"a-{run_id}-{metric}", run_id=run_id, dataset="transactions", stage=stage,
                   metric=metric, check_type=ct, observed=observed, expected=expected, deviation=dev,
                   severity_hint=SeverityLevel.high, detected_at=NOW)


def _incident(iid, anomalies, status=IncidentStatus.open):
    return Incident(incident_id=iid, created_at=NOW, dataset="transactions", stage="raw_transactions",
                    run_id=anomalies[0].run_id, anomalies=anomalies, status=status)


def test_audit_chain_catches_an_edited_event_or_actor_column():
    s = SentinelStore(":memory:")
    for i in range(3):
        log_event(s, AuditEvent.anomaly_detected, detail={"i": i})
    s.conn.execute("UPDATE audit_log SET actor = 'human' WHERE seq = 2")
    assert verify_audit_chain(s) == (False, 2)


def test_psi_ignores_categories_swapping_across_the_top_cutoff():
    base = {f"c{i}": 201 / 10_050 for i in range(48)} | {"A": 201 / 10_050, "__other__": 0.0198}
    cur = {f"c{i}": 201 / 10_050 for i in range(48)} | {"B": 201 / 10_050, "__other__": 0.0198}
    assert compute_psi(cur, base) < 0.01  # A and B only traded places in "other"
    flood = {f"c{i}": 0.5 / 48 for i in range(48)} | {"NEW": 0.45, "__other__": 0.05}
    assert compute_psi(flood, base) > 0.2  # a new large category still shows up


def test_psi_still_sees_a_dominant_category_being_renamed():
    fixed = {f"c{i}": 0.01 for i in range(48)}
    before = fixed | {"OLD": 0.45, "__other__": 0.07}
    after = fixed | {"NEW": 0.45, "__other__": 0.07}
    assert compute_psi(after, before) > 0.2
    assert compute_psi({"B": 0.5, "x": 0.4, "__other__": 0.1}, {"A": 0.5, "x": 0.4, "__other__": 0.1}) > 0.2


def test_dismissed_mean_surge_does_not_hide_a_drop_below_the_range():
    bounds = {"min": 0.01, "max": 0.05}
    surge = _anom(ct=CheckType.validity, metric="mean_range.isFraud", observed=0.06, expected=bounds, dev=0.25)
    (rule,) = create_suppression_from_incident(_incident("i", [surge]), SentinelStore(":memory:"))
    near = _anom(ct=CheckType.validity, metric="mean_range.isFraud", observed=0.061, expected=bounds, dev=0.27)
    drop = _anom(ct=CheckType.validity, metric="mean_range.isFraud", observed=0.0, expected=bounds, dev=0.25)
    assert rule_suppresses(rule, near)
    assert not rule_suppresses(rule, drop)


def test_dismissed_low_range_breach_does_not_hide_a_high_one():
    bounds = {"min": 0.0, "max": 100.0}

    def rng(lo, hi, dev):
        return _anom(ct=CheckType.validity, metric="range.amount", observed={"min": lo, "max": hi},
                     expected=bounds, dev=dev)
    (rule,) = create_suppression_from_incident(_incident("i", [rng(-10.0, 50.0, 0.1)]), SentinelStore(":memory:"))
    assert rule_suppresses(rule, rng(-11.0, 50.0, 0.11))      # the same low-side breach
    assert not rule_suppresses(rule, rng(0.0, 110.0, 0.1))    # same size, other side
    assert not rule_suppresses(rule, rng(-5.0, 105.0, 0.05))  # both sides crossed


def test_a_stale_failed_approval_does_not_undo_a_successful_one():
    s = SentinelStore(":memory:")
    inc = _incident("i", [_anom()], status=IncidentStatus.acted)
    s.save_incident(inc)
    no_rows = SimpleNamespace(execute=lambda *a: {"success": False, "error": "no rows left"})
    execute_approved_action(inc, ActionType.quarantine_batch, "raw_transactions", no_rows, s, "bob")
    assert s.get_incident("i").status == IncidentStatus.acted  # Undo stays available


def test_not_a_problem_keeps_runs_another_incident_still_excludes():
    s = SentinelStore(":memory:")
    a = _incident("A", [_anom("R6"), _anom("R7")])
    b = _incident("B", [_anom("R7", ct=CheckType.null_rate, metric="null_rate.x")])
    s.save_incident(a)
    s.save_incident(b)
    readmitted = []
    s.set_baseline_ok = lambda run_id, stage, ok: readmitted.append(run_id)
    _route_rejection(SimpleNamespace(reason=ReasonCode.not_a_problem), a, s, None)
    assert readmitted == ["R6"]  # R7 stays out while B is open


def test_operational_baseline_is_read_by_period_not_cut_off_by_newer_signals():
    s = SentinelStore(":memory:")

    def run(rid, hours):  # a recorded run whose period ends *hours* from NOW, with one signal
        s.record_run(rid, "transactions", NOW + timedelta(hours=hours))
        s.save_ops_signals(OperationalSignals(run_id=rid, job_name="raw_transactions", status=JobStatus.success,
                                              started_at=NOW, ended_at=NOW, duration_seconds=2.0), "transactions")
    for i in range(70):
        run(f"later{i}", i + 1)        # later periods (e.g. a backfill), processed first
    for i in range(30):
        run(f"ok{i}", -i - 1)          # earlier periods: the baseline
    history = s.get_ops_history("transactions", "raw_transactions", NOW, 30)
    assert sorted(h.run_id for h in history) == sorted(f"ok{i}" for i in range(30))


def test_flow_graph_finds_an_old_incident_that_a_later_run_attached_to():
    s = SentinelStore(":memory:")
    s.save_incident(_incident("old", [_anom("R1"), _anom("R9")]))
    assert [i.incident_id for i in s.get_incidents_with_run("R9")] == ["old"]


def test_a_stale_approval_form_keeps_a_done_quarantine_undoable():
    s = SentinelStore(":memory:")
    done = _incident("i", [_anom()], status=IncidentStatus.acted)
    done.executed_action = SuggestedAction(type=ActionType.quarantine_batch, target="raw_transactions",
                                           rationale="approved by ann")
    s.save_incident(done)
    stale = _incident("i", [_anom()])  # a second tab still shows it open
    for decision in (DecisionType.approved, DecisionType.snoozed, DecisionType.rejected):
        res = Resolution(incident_id="i", decision=decision, decided_by="bob")
        with pytest.raises(StaleIncident, match="reload"):
            process_resolution(res, stale, s, None)
    after = s.get_incident("i")
    assert after.status == IncidentStatus.acted and after.executed_action is not None


def test_a_second_action_never_replaces_a_completed_one():
    s = _store_with_rows()
    execute_approved_action(s.get_incident("i"), ActionType.quarantine_batch, "raw_transactions",
                            ActionExecutor(s), s, "ann")
    ran = []
    rerun = SimpleNamespace(execute=lambda *a: ran.append(a) or {"success": True})
    res = execute_approved_action(s.get_incident("i"), ActionType.rerun_job, "raw_transactions", rerun, s, "bob")
    assert not res["success"] and ran == []  # refused before running
    assert s.get_incident("i").executed_action.type == ActionType.quarantine_batch  # Undo still there


def test_a_failed_action_leaves_none_of_its_writes():
    s = _store_with_rows()

    def half_done(*a):  # e.g. a rerun whose second stage fails after the first was saved
        try:
            with s.transaction():
                s.save_batch("enriched", "r", pd.DataFrame({"a": [1]}))
                raise MemoryError("stage 2")
        except MemoryError as exc:
            return {"success": False, "error": str(exc)}
    res = execute_approved_action(s.get_incident("i"), ActionType.rerun_job, "raw_transactions",
                                  SimpleNamespace(execute=half_done), s, "bob")
    assert not res["success"]
    assert s.count_batch_rows("enriched", "r") == 0
    assert s.get_incident("i").status == IncidentStatus.awaiting_approval


def test_psi_ignores_many_categories_crossing_the_cutoff_together():
    n = 49 * 105 + 49 * 95
    before = {f"A{i}": 105 / n for i in range(49)} | {"__other__": 49 * 95 / n}  # B's folded
    after = {f"B{i}": 105 / n for i in range(49)} | {"__other__": 49 * 95 / n}   # A's folded
    assert compute_psi(after, before) < 0.02  # the full distributions give ~0.0099


def _store_with_rows():
    s = SentinelStore(":memory:")
    s.save_batch("raw_transactions", "r", pd.DataFrame({"a": range(5)}))
    s.save_incident(_incident("i", [_anom()], status=IncidentStatus.awaiting_approval))
    return s


def test_a_quarantine_that_cannot_be_recorded_is_rolled_back():
    s = _store_with_rows()

    def broken(_):
        raise RuntimeError("disk full")
    s.update_incident = broken
    with pytest.raises(RuntimeError):
        execute_approved_action(s.get_incident("i"), ActionType.quarantine_batch, "raw_transactions",
                                ActionExecutor(s), s, "bob")
    assert s.count_batch_rows("raw_transactions", "r") == 5  # nothing quarantined without its Undo record
    assert s.count_batch_rows("raw_transactions", "r", quarantined=True) == 0


def test_a_concurrent_stale_approval_cannot_overwrite_an_execution():
    s = _store_with_rows()
    stale = s.get_incident("i")
    real_get, paused = s.get_incident, []
    b_read, a_done = threading.Event(), threading.Event()

    def get_incident(iid):  # B pauses between reading the status and writing it back
        inc = real_get(iid)
        if threading.current_thread().name == "B" and not paused:
            paused.append(1)
            b_read.set()
            a_done.wait(1)
        return inc
    s.get_incident = get_incident

    def approve_b():
        res = Resolution(incident_id="i", decision=DecisionType.approved, decided_by="bob")
        updated = process_resolution(res, stale, s, None)
        execute_approved_action(updated, ActionType.quarantine_batch, "raw_transactions", ActionExecutor(s), s, "bob")

    b = threading.Thread(target=approve_b, name="B")
    b.start()
    assert b_read.wait(5)
    execute_approved_action(real_get("i"), ActionType.quarantine_batch, "raw_transactions",
                            ActionExecutor(s), s, "ann")
    a_done.set()
    b.join(5)
    after = real_get("i")
    assert after.status == IncidentStatus.acted and after.executed_action is not None


def test_a_rejected_optional_insert_does_not_abort_the_run_transaction():
    s = SentinelStore(":memory:")
    s.save_batch("fraud_scoring_features", "r1", pd.DataFrame({"isFraud": [0, 1]}))
    with s.transaction():
        with pytest.raises(ValueError, match="don't fit"):
            s.save_batch("fraud_scoring_features", "r2", pd.DataFrame({"isFraud": [1e20]}))
        log_event(s, AuditEvent.anomaly_detected, detail={"still": "working"})
    assert verify_audit_chain(s)[0]


def _psi_case(cur, runs):
    from sentinel.observability.detection.rules import check_distribution
    m = lambda d: SimpleNamespace(run_id="r", dataset="nyc311", stage="nyc311_typed",  # noqa: E731
                                  numeric_stats={}, categorical_dist={"complaint_type": d})
    return check_distribution(m(cur), [m(r) for r in runs], ["complaint_type"])


def test_psi_ignores_a_near_tie_swapping_across_the_cutoff():
    n = 48 * 201 + 202 + 198
    fixed = {f"c{i}": 201 / n for i in range(48)}
    before = fixed | {"A": 202 / n, "__other__": 198 / n}
    after = fixed | {"B": 202 / n, "__other__": 198 / n}
    assert compute_psi(after, before) < 0.01


def test_psi_baseline_averaging_does_not_halve_fringe_categories():
    n = 1082
    stable = {f"s{i}": 21 / n for i in range(47)}
    r1 = stable | {"A": 20 / n, "B": 20 / n, "__other__": 55 / n}   # C19 D18 E18 folded
    r2 = stable | {"A": 20 / n, "E": 20 / n, "__other__": 55 / n}   # B18 C19 D18 folded
    cur = stable | {"C": 20 / n, "D": 20 / n, "__other__": 55 / n}  # A19 B18 E18 folded
    assert _psi_case(cur, [r1, r2] * 15) == []
    renamed = {f"s{i}": 0.01 for i in range(47)} | {"NEW": 0.45, "x": 0.01, "__other__": 0.06}
    usual = {f"s{i}": 0.01 for i in range(47)} | {"OLD": 0.45, "x": 0.01, "__other__": 0.06}
    assert _psi_case(renamed, [usual] * 30)  # a real change still alerts


def test_a_slowdown_is_not_cleared_without_enough_history_to_judge_it():
    from sentinel.governance.resolution import _anomaly_cleared
    from sentinel.intent.parser import load_intent

    s = SentinelStore(":memory:")
    s.record_run("inc", "transactions", NOW)
    for i in range(1, 4):  # three later runs, but no pre-incident durations to compare with
        s.record_run(f"post{i}", "transactions", NOW + timedelta(hours=i))
        s.save_ops_signals(OperationalSignals(run_id=f"post{i}", job_name="raw_transactions",
                                              status=JobStatus.success, started_at=NOW, ended_at=NOW,
                                              duration_seconds=2.0), "transactions")
    slow = _anom(ct=CheckType.operational, metric="operational.slow")
    incident = SimpleNamespace(run_id="inc", created_at=NOW)
    assert _anomaly_cleared(slow, incident, load_intent("transactions"), s, 3) is False


def test_a_quarantine_failing_part_way_through_its_cascade_hides_no_rows():
    s = _store_with_rows()
    s.save_batch("cleaned_typed", "r", pd.DataFrame({"a": range(5)}))
    real, checked = s._has_table, []

    def has_table(table):  # the second stage of the cascade fails after the first was moved
        checked.append(table)
        if len(checked) == 2:
            raise RuntimeError("disk full")
        return real(table)
    s._has_table = has_table
    res = execute_approved_action(s.get_incident("i"), ActionType.quarantine_batch, "raw_transactions",
                                  ActionExecutor(s), s, "bob")
    assert not res["success"] and len(checked) == 2
    assert s.count_batch_rows("raw_transactions", "r") == 5  # the first stage's move was rolled back
    assert s.count_batch_rows("raw_transactions", "r", quarantined=True) == 0


def test_recording_a_failure_keeps_a_decision_made_meanwhile():
    from sentinel.governance.approval import _record_failure
    s = _store_with_rows()
    inc = s.get_incident("i")
    inc.status = IncidentStatus.snoozed  # another session snoozed it while the action rolled back
    s.update_incident(inc)
    _record_failure("i", {"success": False, "error": "boom"}, s, "bob")
    assert s.get_incident("i").status == IncidentStatus.snoozed


def test_an_undo_that_cannot_be_recorded_restores_nothing():
    s = _store_with_rows()
    ex = ActionExecutor(s)
    execute_approved_action(s.get_incident("i"), ActionType.quarantine_batch, "raw_transactions", ex, s, "ann")

    def broken(_):
        raise RuntimeError("disk full")
    real_update, s.update_incident = s.update_incident, broken
    with pytest.raises(RuntimeError):
        undo_action(s.get_incident("i"), ActionType.quarantine_batch, "raw_transactions", ex, s, "ann")
    s.update_incident = real_update
    assert s.count_batch_rows("raw_transactions", "r") == 0  # rows stay quarantined, matching `acted`
    assert s.get_incident("i").status == IncidentStatus.acted
    assert undo_action(s.get_incident("i"), ActionType.quarantine_batch, "raw_transactions", ex, s, "ann")["success"]
    assert s.count_batch_rows("raw_transactions", "r") == 5  # Undo still works afterwards


def test_a_stale_undo_does_not_reopen_a_resolved_incident():
    s = _store_with_rows()
    ex = ActionExecutor(s)
    execute_approved_action(s.get_incident("i"), ActionType.quarantine_batch, "raw_transactions", ex, s, "ann")
    stale = s.get_incident("i")  # the dashboard's copy, still `acted`
    resolved = s.get_incident("i")
    resolved.status = IncidentStatus.resolved  # auto-resolution ran meanwhile
    s.update_incident(resolved)
    res = undo_action(stale, ActionType.quarantine_batch, "raw_transactions", ex, s, "ann")
    assert not res["success"] and "resolved" in res["error"]
    assert s.get_incident("i").status == IncidentStatus.resolved
    assert s.count_batch_rows("raw_transactions", "r") == 0  # rows stay quarantined
