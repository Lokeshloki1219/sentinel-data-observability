"""
Sentinel — Governance: Reason-coded Approval Routing (§7.9).

Implements all 4 resolution reason routes:
  - not_a_problem → narrow, expiring SuppressionRules + mark suppressed
  - will_fix_manually → store note to Memory + mark acknowledged_manual
  - wrong_diagnosis → keep open + negative retrieval signal to Memory
  - defer → mark snoozed until ``now + SNOOZE_HOURS``

and the approve path: :func:`execute_approved_action` runs the action and only
marks the incident ``acted`` when the executor reports success.  Nothing is ever
marked resolved here — the auto-resolution detector confirms the fix on later runs.
Every decision is appended to the resolution history, so an incident can be
decided on more than once (snooze → approve, wrong diagnosis → approve, …).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from sentinel.config import config
from sentinel.governance.audit import log_event
from sentinel.governance.suppression import create_suppression_from_incident
from sentinel.memory.embed import build_summary_text
from sentinel.schemas import (
    ActionType,
    ActorType,
    AuditEvent,
    DecisionType,
    Incident,
    IncidentStatus,
    MemoryRecord,
    ReasonCode,
    Resolution,
    SuggestedAction,
)

logger = logging.getLogger(__name__)


class StaleIncident(RuntimeError):
    """The incident changed since the caller read it: reload it before deciding."""


class _ActionFailed(Exception):
    def __init__(self, result: Dict[str, Any]):
        super().__init__(result.get("error"))
        self.result = result


def process_resolution(
    resolution: Resolution,
    incident: Incident,
    store,
    memory_store,
) -> Incident:
    """Record a human decision and route it by decision/reason code."""
    with store.transaction():  # the status read and write below must not interleave with an execution
        return _process_resolution(resolution, incident, store, memory_store)


def _process_resolution(resolution: Resolution, incident: Incident, store, memory_store) -> Incident:
    stored = store.get_incident(incident.incident_id)
    if stored is not None and stored.status != incident.status:  # e.g. another session acted on it
        raise StaleIncident(f"Incident {incident.incident_id} is now `{stored.status.value}`; "
                            f"reload it before deciding.")
    if stored is not None:  # a report stored after the caller's copy was read (status still open) stays
        incident.report = stored.report
    incident.resolution = resolution
    store.save_resolution(resolution)

    log_event(
        store,
        event=AuditEvent.resolution_recorded,
        incident_id=incident.incident_id,
        detail={
            "decision": resolution.decision.value,
            "reason": resolution.reason.value,
            "decided_by": resolution.decided_by,
            **({"note": resolution.manual_fix_note} if resolution.manual_fix_note else {}),
        },
        actor=ActorType.human,
    )

    if resolution.decision in (DecisionType.approved, DecisionType.modified):
        # Approval alone changes nothing; execute_approved_action sets `acted`.
        incident.status = IncidentStatus.awaiting_approval
    elif resolution.decision == DecisionType.rejected:
        _route_rejection(resolution, incident, store, memory_store)
    elif resolution.decision == DecisionType.snoozed:
        _snooze(incident)

    store.update_incident(incident)
    return incident


def _snooze(incident: Incident) -> None:
    incident.status = IncidentStatus.snoozed
    incident.snoozed_until = datetime.now(timezone.utc) + timedelta(hours=config.SNOOZE_HOURS)
    logger.info("Incident %s snoozed until %s", incident.incident_id, incident.snoozed_until)


def snooze_expired(incident: Incident, now=None) -> bool:
    """True when a snoozed incident should re-surface."""
    if incident.status != IncidentStatus.snoozed or incident.snoozed_until is None:
        return incident.status == IncidentStatus.snoozed
    until = incident.snoozed_until
    until = until if until.tzinfo else until.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) >= until


def execute_approved_action(
    incident: Incident,
    action_type: ActionType,
    target: str,
    executor,
    store,
    operator: str,
) -> Dict[str, Any]:
    """Run an approved action; mark ``acted`` only if it actually succeeded."""
    # One transaction: the action and the record that makes it undoable land together or not at all.
    try:
        with store.transaction():
            return _execute_approved_action(incident, action_type, target, executor, store, operator)
    except _ActionFailed as failed:  # its partial writes are rolled back; record the failure on its own
        with store.transaction():
            return _record_failure(incident.incident_id, failed.result, store, operator)


def _execute_approved_action(incident, action_type, target, executor, store, operator) -> Dict[str, Any]:
    current = store.get_incident(incident.incident_id)
    if current is not None:
        incident = current
    if incident.status in (IncidentStatus.acted, IncidentStatus.resolved):
        # A stale approval: a second action must not replace the first (and its Undo).
        result = {"success": False, "error": f"the incident is already {incident.status.value}; reload it"}
        log_event(store, AuditEvent.action_failed, incident.incident_id, {**result, "operator": operator},
                  actor=ActorType.human)
        return result
    result = executor.execute(action_type, target, incident.run_id)
    if not result.get("success"):
        raise _ActionFailed(result)
    detail = {**result, "operator": operator}
    incident = store.get_incident(incident.incident_id) or incident  # a rerun may have resolved it
    if incident.status == IncidentStatus.resolved:  # the rerun already confirmed the fix
        log_event(store, AuditEvent.action_executed, incident.incident_id, detail, actor=ActorType.human)
        return result
    incident.status = IncidentStatus.acted
    incident.executed_action = SuggestedAction(type=action_type, target=target,
                                               rationale=f"approved by {operator}")
    store.update_incident(incident)
    log_event(store, AuditEvent.action_executed, incident.incident_id, detail, actor=ActorType.human)
    return result


def _record_failure(incident_id: str, result: Dict[str, Any], store, operator: str) -> Dict[str, Any]:
    # Log only: the rollback left the incident as committed (awaiting_approval after an approval,
    # or whatever another session has decided since), so there is no status to change here.
    log_event(store, AuditEvent.action_failed, incident_id, {**result, "operator": operator},
              actor=ActorType.human)
    return result


def undo_action(
    incident: Incident,
    action_type: ActionType,
    target: str,
    executor,
    store,
    operator: str,
) -> Dict[str, Any]:
    """Reverse an executed (reversible) action and return the incident to approval."""
    # One transaction: restored rows and the incident's new status land together or not at all.
    try:
        with store.transaction():
            incident = store.get_incident(incident.incident_id) or incident
            if incident.status != IncidentStatus.acted:  # a stale Undo must not reopen a decided incident
                return {"success": False, "error": f"the incident is now {incident.status.value}; reload it"}
            result = executor.undo(action_type, target, incident.run_id)
            if not result.get("success"):
                raise _ActionFailed(result)  # roll back anything a part-way undo wrote
            incident.status = IncidentStatus.awaiting_approval
            store.update_incident(incident)
            log_event(store, AuditEvent.action_undone, incident.incident_id,
                      {**result, "operator": operator}, actor=ActorType.human)
            return result
    except _ActionFailed as failed:
        return failed.result


def _memory_record(incident: Incident, summary: str) -> MemoryRecord:
    return MemoryRecord(
        incident_id=incident.incident_id,
        dataset=incident.dataset,
        check_type=incident.anomalies[0].check_type.value if incident.anomalies else "unknown",
        summary_text=summary,
        report=incident.report,
        outcome=incident.outcome,
    )


def _remember(memory_store, incident: Incident, summary: str, **kw) -> None:
    """Best-effort: a memory error (e.g. a locked Chroma folder) must not cancel the decision."""
    if memory_store is None:
        return
    try:
        memory_store.add_record(_memory_record(incident, summary), **kw)
    except Exception:
        logger.exception("Memory write failed for %s", incident.incident_id)


def _route_rejection(
    resolution: Resolution,
    incident: Incident,
    store,
    memory_store,
) -> None:
    """Route a rejection by its reason code (§7.9)."""
    reason = resolution.reason
    # A probe (test fault, "late" placeholder) must not change how real runs are judged.
    probe = store.is_probe(incident.run_id)
    if probe:
        memory_store = None  # nor become a past example for real diagnoses

    if reason == ReasonCode.not_a_problem and probe:
        incident.status = IncidentStatus.suppressed
        logger.info("Incident %s: test run dismissed — no rules.", incident.incident_id)

    elif reason == ReasonCode.not_a_problem:
        rules = create_suppression_from_incident(incident, store)
        # The pattern is accepted as normal: let these runs back into the baseline, unless
        # another incident still holds a (non-contract) symptom on the same run and stage.
        from sentinel.orchestrator import _CONTRACT_CHECKS  # lazy: orchestrator imports governance
        held = {(a.run_id, a.stage) for run_id in {a.run_id for a in incident.anomalies}
                for other in store.get_incidents_with_run(run_id)
                if other.incident_id != incident.incident_id and other.status != IncidentStatus.suppressed
                for a in other.anomalies if a.check_type not in _CONTRACT_CHECKS}
        for run_id, stage in {(a.run_id, a.stage) for a in incident.anomalies} - held:
            store.set_baseline_ok(run_id, stage, True)
        incident.status = IncidentStatus.suppressed
        logger.info("Incident %s: not_a_problem — %d scoped rule(s).", incident.incident_id, len(rules))

    elif reason == ReasonCode.will_fix_manually:
        incident.status = IncidentStatus.acknowledged_manual
        summary = build_summary_text(incident)
        if resolution.manual_fix_note:
            summary += f"\n\nManual fix note: {resolution.manual_fix_note}"
        _remember(memory_store, incident, summary)

    elif reason == ReasonCode.wrong_diagnosis:
        incident.status = IncidentStatus.open  # keep open; a new decision can follow
        summary = build_summary_text(incident)
        summary += "\n\n[NEGATIVE SIGNAL] This diagnosis was marked as WRONG by a human reviewer."
        _remember(memory_store, incident, summary, is_negative=True)

    elif reason == ReasonCode.defer:
        _snooze(incident)

    else:
        incident.status = IncidentStatus.rejected
        logger.warning("Incident %s: unrecognized reason '%s' — marked rejected.",
                       incident.incident_id, reason.value)
