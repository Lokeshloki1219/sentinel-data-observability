"""
Sentinel — Action Preview / Dry-Run (Spec §7.8, §12).

Generates a human-readable preview of what an action *would* do before
any approval or execution takes place.  The preview includes the risk
tier, reversibility, and an estimated effect description so the human
approver can make an informed decision.

Design rule from the spec: "Preview before acting.  Always show what
the action will do (a diff / dry-run / predicted effect) before approval.
Never approve a black box."
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from sentinel.action.registry import get_action
from sentinel.schemas import ActionType, RiskTier


@dataclass
class PreviewResult:
    """Human-readable preview of a proposed action.

    Attributes
    ----------
    action_type:
        The kind of action being previewed.
    target:
        The target entity (job name, batch ID, etc.).
    description:
        A plain-English explanation of what the action will do.
    estimated_effect:
        A short summary of the expected outcome.
    reversible:
        Whether the action can be undone.
    risk_tier:
        The action's risk classification from the registry.
    """

    action_type: ActionType
    target: str
    description: str
    estimated_effect: str
    reversible: bool
    risk_tier: RiskTier
    rows_affected: Optional[int] = None   # real dry-run count (quarantine), when known
    later_stages: List[str] = field(default_factory=list)  # stages after the target that rows_affected includes


# ── Preview generators (one per action type) ──────────────────────────────

def _preview_rerun_job(target: str, dataset: str) -> PreviewResult:
    """Preview a job re-run."""
    return PreviewResult(
        action_type=ActionType.rerun_job,
        target=target,
        description=(
            f"Re-run the pipeline for the same logical day as this run "
            f"(dataset '{dataset}', failing stage '{target}').  The re-run is "
            f"a new run and goes through detection like any other."
        ),
        estimated_effect=(
            "A new run is produced.  If the original failure was transient, "
            "its metrics return to baseline and the incident auto-resolves; "
            "the original run's rows are not removed (quarantine them separately)."
        ),
        reversible=False,
        risk_tier=RiskTier.safe,
    )


def _preview_quarantine_batch(target: str, dataset: str) -> PreviewResult:
    """Preview quarantining a batch."""
    return PreviewResult(
        action_type=ActionType.quarantine_batch,
        target=target,
        description=(
            f"Move this run's rows of stage table '{target}' (dataset "
            f"'{dataset}') to '{target}_quarantine' in one transaction."
        ),
        estimated_effect=(
            f"Consumers of '{target}' and of every stage derived from it no "
            f"longer see this run's rows: they move to each stage's quarantine "
            f"table, are preserved, and can be restored with Undo."
        ),
        reversible=True,
        risk_tier=RiskTier.safe,
    )


def _preview_backfill(target: str, dataset: str) -> PreviewResult:
    """Preview a backfill operation."""
    return PreviewResult(
        action_type=ActionType.backfill,
        target=target,
        description=(
            f"Backfill the window '{target}' for dataset '{dataset}' by "
            f"re-ingesting from the data source.  This will overwrite the "
            f"existing batch for the specified window."
        ),
        estimated_effect=(
            "Data for the backfill window will be re-fetched and "
            "re-processed.  If the source data has been corrected, the "
            "anomaly should resolve after the backfill completes."
        ),
        reversible=True,
        risk_tier=RiskTier.medium,
    )


# ── Dispatch table ────────────────────────────────────────────────────────

_PREVIEW_DISPATCH = {
    ActionType.rerun_job: _preview_rerun_job,
    ActionType.quarantine_batch: _preview_quarantine_batch,
    ActionType.backfill: _preview_backfill,
}


def preview_action(
    action_type: ActionType,
    target: str,
    dataset: str,
    run_id: Optional[str] = None,
    store=None,
) -> PreviewResult:
    """Generate a human-readable preview of a proposed action.

    Parameters
    ----------
    action_type:
        The action to preview.
    target:
        The target entity — a job name for ``rerun_job``, a run/batch ID
        for ``quarantine_batch``, or a time-window identifier for
        ``backfill``.
    dataset:
        The dataset affected by the action.

    Returns
    -------
    PreviewResult
        A structured preview with description, estimated effect, risk
        tier, and reversibility.

    Raises
    ------
    ValueError
        If *action_type* has no preview generator (e.g. blocked actions).
    """
    generator = _PREVIEW_DISPATCH.get(action_type)
    if generator is None:
        # Fallback: build a generic preview from the registry definition.
        action_def = get_action(action_type)
        if action_def is None:
            raise ValueError(
                f"No preview available for action '{action_type.value}'. "
                f"This action may be blocked or unregistered."
            )
        return PreviewResult(
            action_type=action_type,
            target=target,
            description=f"Execute '{action_type.value}' on '{target}' for dataset '{dataset}'.",
            estimated_effect="Effect details are not available for this action type.",
            reversible=action_def.reversible,
            risk_tier=action_def.risk_tier,
        )
    result = generator(target, dataset)
    if action_type == ActionType.quarantine_batch and store is not None and run_id:
        # Real dry-run: how many rows would move (0 → nothing to quarantine).
        from sentinel.action.executor import rows_not_kept, run_cascade
        if rows_not_kept(store, run_id):
            result.rows_affected = 0
            result.description += (" This run stored no rows (keep_rows off, empty, or not insertable): "
                                   "nothing to quarantine.")
            return result
        try:
            stages = run_cascade(store, target, run_id)
            if not store.count_batch_rows(target, run_id):  # later stages alone would not be what was approved
                result.rows_affected = 0
                result.description += f" This run stored no rows of '{target}': nothing to quarantine."
                return result
            result.rows_affected = sum(store.count_batch_rows(s, run_id) for s in stages)
            result.later_stages = stages[1:]
            if len(stages) > 1:
                result.description += f" Includes the derived rows in {', '.join(stages[1:])}."
        except ValueError:
            result.rows_affected = 0  # unsafe/invalid table name
    return result
