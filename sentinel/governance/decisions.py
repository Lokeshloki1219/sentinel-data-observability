"""One place that decides whether a human decision may go ahead.

The Streamlit dashboard and the web API both call these functions, so they apply the same checks
under the same lock. Each of approve, decide and undo runs under :data:`DECISION_LOCK`, re-reads the
stored incident, and refuses a caller whose view is out of date: two people approving at once run
the action once (an Airflow clear can't be taken back).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Dict, Optional

from sentinel.action.preview import PreviewResult, preview_action
from sentinel.action.registry import get_action, is_blocked
from sentinel.action.rerun import rerun_unavailable
from sentinel.governance.approval import (
    StaleIncident,
    execute_approved_action,
    process_resolution,
    undo_action,
)
from sentinel.governance.policy import confirmation_ok, confirmation_phrase, evaluate_gate
from sentinel.governance.resolution import check_auto_resolution
from sentinel.intent.parser import load_contract
from sentinel.schemas import ActionType, DecisionType, GateType, Incident, IncidentStatus, ReasonCode, Resolution

logger = logging.getLogger(__name__)

# One process, one lock: shared by every dashboard and API thread in it.
DECISION_LOCK = threading.Lock()

# Where the dashboard offers reject and snooze (an acted incident gets only Undo once its fix has run).
REJECTABLE = {IncidentStatus.open, IncidentStatus.awaiting_approval, IncidentStatus.snoozed,
              IncidentStatus.report_invalid}


class DecisionRefused(ValueError):
    """The decision may not go ahead; ``str()`` is a plain sentence a screen can show."""


@dataclass
class ApprovalCheck:
    gate: GateType
    preview: PreviewResult
    phrase: Optional[str]  # what to type; set only for typed confirmation
    contract_readable: bool = True


def check_approval(incident: Incident, action_type: ActionType, target: str, *, store, executor) -> ApprovalCheck:
    """What approving *action_type* on *target* would do and what it needs; raises
    :class:`DecisionRefused` when it can't be approved at all. Reads only."""
    action_def = get_action(action_type)
    if action_def is None or is_blocked(action_type):
        raise DecisionRefused(f"`{action_type.value}` is blocked by policy; manual intervention is required.")
    if not executor.is_valid_target(target, incident.run_id):
        raise DecisionRefused("That target is not a stage or job of this run, so it can't be approved.")
    if action_type == ActionType.rerun_job:
        unavailable = rerun_unavailable(store.get_run(incident.run_id))
        if unavailable:
            raise DecisionRefused(unavailable)
    preview = preview_action(action_type, target, incident.dataset, run_id=incident.run_id, store=store)
    if preview.rows_affected == 0:
        raise DecisionRefused(f"Sentinel holds no rows of `{target}` from this run (it kept none, or they did not fit "
                              "the table), so it can't quarantine them. Fix them where the data is stored.")
    readable = True
    try:
        gate = evaluate_gate(action_def, load_contract(store, incident.dataset, incident.run_id).criticality)
    except Exception:  # no readable contract: ask for the strongest confirmation, never a weaker one
        logger.exception("No contract for %s; asking for typed confirmation", incident.dataset)
        readable = False
        gate = GateType.blocked if action_def.gate == GateType.blocked else GateType.typed_confirmation
    if gate == GateType.blocked:
        raise DecisionRefused(f"`{action_type.value}` is blocked by policy; manual intervention is required.")
    phrase = confirmation_phrase(incident.incident_id) if gate == GateType.typed_confirmation else None
    return ApprovalCheck(gate=gate, preview=preview, phrase=phrase, contract_readable=readable)


def _load(incident_id: str, operator: str, expected_status: str, expected_decisions: Optional[int], store) -> Incident:
    """The stored incident, or a refusal / :class:`StaleIncident`. Call with the lock held.

    *expected_decisions*: how many decisions the caller's page showed. The status alone can read
    the same again after someone approved and undid; None skips the check."""
    if not (operator or "").strip():
        raise DecisionRefused("Enter your name before deciding.")
    stored = store.get_incident(incident_id)
    if stored is None:
        raise DecisionRefused("No such incident.")
    if stored.status.value != expected_status:  # another session changed it since the caller read it
        raise StaleIncident(f"Incident {incident_id} is now `{stored.status.value}`; reload it before deciding.")
    if expected_decisions is not None and len(store.get_resolutions(incident_id)) != expected_decisions:
        raise StaleIncident(f"Someone decided on incident {incident_id} in the meantime; reload it before deciding.")
    return stored


def approve(
    incident_id: str,
    action_type: ActionType,
    target: str,
    *,
    operator: str,
    expected_status: str,
    expected_decisions: Optional[int] = None,
    typed: str = "",
    modified: bool = False,
    store,
    memory_store,
    executor,
) -> Dict[str, Any]:
    """Record the approval and run the action; returns the executor's result dict."""
    with DECISION_LOCK:
        incident = _load(incident_id, operator, expected_status, expected_decisions, store)
        if incident.status not in REJECTABLE:  # an acted or closed incident gets no second fix
            raise DecisionRefused("This incident is already decided or its fix already ran, so it can't be approved.")
        check = check_approval(incident, action_type, target, store=store, executor=executor)
        if not confirmation_ok(check.gate, incident_id, typed):
            raise DecisionRefused(f"Type {check.phrase} to confirm.")
        resolution = Resolution(
            incident_id=incident_id,
            decision=DecisionType.modified if modified else DecisionType.approved,
            decided_by=operator,
            modified_action=get_action(action_type) if modified else None,
        )
        updated = process_resolution(resolution, incident, store, memory_store)
        result = execute_approved_action(updated, action_type, target, executor, store, operator)
        if result.get("success") and action_type == ActionType.rerun_job:
            check_auto_resolution(store, memory_store)  # the rerun may be the K-th clean run
        return result


def decide(
    incident_id: str,
    decision: DecisionType,
    reason: ReasonCode = ReasonCode.none,
    *,
    operator: str,
    expected_status: str,
    expected_decisions: Optional[int] = None,
    note: Optional[str] = None,
    store,
    memory_store,
) -> Incident:
    """Reject, snooze or "will fix by hand" (*note* is kept as the manual fix note)."""
    if decision in (DecisionType.approved, DecisionType.modified):  # approvals need approve()'s checks
        raise DecisionRefused("Use approve to apply a fix.")
    with DECISION_LOCK:
        incident = _load(incident_id, operator, expected_status, expected_decisions, store)
        if incident.status == IncidentStatus.acted and incident.executed_action is not None:
            raise DecisionRefused("A fix already ran on this incident, so it can't be rejected or snoozed. "
                                  "Undo the fix first.")
        if incident.status not in REJECTABLE | {IncidentStatus.acted}:
            raise DecisionRefused("This incident is already decided, so it can't be rejected or snoozed.")
        resolution = Resolution(incident_id=incident_id, decision=decision, reason=reason,
                                decided_by=operator, manual_fix_note=note)
        return process_resolution(resolution, incident, store, memory_store)


def undo(incident_id: str, *, operator: str, expected_status: str, expected_decisions: Optional[int] = None,
         store, executor) -> Dict[str, Any]:
    """Reverse the action the incident executed."""
    with DECISION_LOCK:
        incident = _load(incident_id, operator, expected_status, expected_decisions, store)
        done = incident.executed_action
        if done is None:
            raise DecisionRefused("Nothing was executed on this incident, so there is nothing to undo.")
        return undo_action(incident, done.type, done.target, executor, store, operator)
