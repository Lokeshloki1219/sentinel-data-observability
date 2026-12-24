"""
Sentinel — Action Registry (Spec §7.8, §12).

Declares every known action, its risk tier, reversibility, and the
governance gate that must be passed before execution.  Blocked actions
are documented here but deliberately excluded from the executable
registry so the executor can never run them.
"""

from __future__ import annotations

from typing import Dict, Optional

from sentinel.schemas import (
    ActionDefinition,
    ActionType,
    GateType,
    RiskTier,
)

# ── Executable action registry ────────────────────────────────────────────
# Only actions listed here can ever be proposed or executed by Sentinel.

ACTION_REGISTRY: Dict[ActionType, ActionDefinition] = {
    ActionType.rerun_job: ActionDefinition(
        action_type=ActionType.rerun_job,
        risk_tier=RiskTier.safe,
        reversible=False,   # a re-run cannot be un-run; it only produces a new run
        gate=GateType.one_click,
    ),
    ActionType.quarantine_batch: ActionDefinition(
        action_type=ActionType.quarantine_batch,
        risk_tier=RiskTier.safe,
        reversible=True,
        gate=GateType.one_click,
    ),
}
# backfill is intentionally NOT registered: there is no executor for it, so it must never be
# approvable. Changing data or schemas isn't even an ActionType: Sentinel never does either.


def get_action(action_type: ActionType) -> Optional[ActionDefinition]:
    """Look up an action definition from the registry.

    Parameters
    ----------
    action_type:
        The action to look up.

    Returns
    -------
    ActionDefinition | None
        The definition if the action is registered, otherwise ``None``.
    """
    return ACTION_REGISTRY.get(action_type)


def is_blocked(action_type: ActionType) -> bool:
    """Return ``True`` if *action_type* is explicitly blocked.

    An action is considered blocked when it is not in the executable
    :data:`ACTION_REGISTRY` and is not one of the "no-op" types (``none``, ``manual``).

    That is a safety net: if a new action type is added to the
    enum but not yet registered, Sentinel treats it as blocked until an
    engineer explicitly adds it to the registry.
    """
    if action_type in (ActionType.none, ActionType.manual):
        return False  # These are "do nothing" types, not blocked.
    return action_type not in ACTION_REGISTRY
