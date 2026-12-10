"""
Sentinel — Action Executor (§12).

Executes approved actions and provides undo capabilities.
Sandboxed to orchestrator + warehouse operations only: every target is checked
against the pipeline's stage allow-list before any SQL runs, because targets can
originate from LLM output (untrusted).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Optional

from schemas import ActionType

logger = logging.getLogger(__name__)


def _default_stages() -> tuple:
    from pipeline.flows import PIPELINE_STAGES  # lazy: keeps executor import-light
    return PIPELINE_STAGES


class ActionExecutor:
    """Executes approved actions against the warehouse / orchestrator."""

    def __init__(
        self,
        store,
        allowed_stages: Optional[Iterable[str]] = None,
        rerun_fn: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    ) -> None:
        """
        Args:
            store: SentinelStore instance for warehouse operations.
            allowed_stages: Stage tables actions may touch (default: the pipeline's stages).
            rerun_fn: ``rerun_fn(stage, run_id) -> dict`` that re-executes the
                pipeline for that run; without it ``rerun_job`` fails (it never
                pretends to succeed).
        """
        self._store = store
        self._allowed = frozenset(allowed_stages if allowed_stages is not None else _default_stages())
        self._rerun_fn = rerun_fn

    # ── public API ────────────────────────────────────────────────────

    def is_valid_target(self, target: str) -> bool:
        return target in self._allowed

    def execute(self, action_type: ActionType, target: str, run_id: str) -> Dict[str, Any]:
        """Execute an approved action. Never raises; returns ``success`` False on any failure."""
        handler = {
            ActionType.rerun_job: self._execute_rerun_job,
            ActionType.quarantine_batch: self._execute_quarantine_batch,
        }.get(action_type)
        return self._run(handler, action_type, target, run_id, "executed_at")

    def undo(self, action_type: ActionType, target: str, run_id: str) -> Dict[str, Any]:
        """Reverse a previously executed action (only quarantine is reversible)."""
        handler = {
            ActionType.quarantine_batch: self._undo_quarantine_batch,
        }.get(action_type)
        return self._run(handler, action_type, target, run_id, "undone_at")

    def _run(self, handler, action_type: ActionType, target: str, run_id: str, ts_key: str) -> Dict[str, Any]:
        base = {"success": False, "action_type": action_type.value, "target": target, "run_id": run_id}
        if handler is None:
            return {**base, "error": f"No handler implemented for '{action_type.value}' here"}
        if not self.is_valid_target(target):
            logger.warning("Rejected action %s: target %r is not a pipeline stage", action_type.value, target)
            return {**base, "error": f"Target {target!r} is not an allowed pipeline stage"}
        try:
            result = handler(target, run_id)
        except Exception as exc:
            logger.exception("Action %s failed", action_type.value)
            return {**base, "error": str(exc)}
        logger.info("Action %s (%s) target=%s run=%s", action_type.value, ts_key, target, run_id)
        return {**base, **result, "success": True, ts_key: datetime.now(timezone.utc).isoformat()}

    # ── rerun_job ─────────────────────────────────────────────────────

    def _execute_rerun_job(self, target: str, run_id: str) -> Dict[str, Any]:
        """Re-execute the pipeline for the run (via the injected orchestrator hook)."""
        if self._rerun_fn is None:
            raise RuntimeError("rerun_job is not wired to an orchestrator in this context")
        result = self._rerun_fn(target, run_id)
        return {"description": f"Re-ran pipeline for run '{run_id}' (stage '{target}')", **result}

    # ── quarantine_batch ──────────────────────────────────────────────

    def _cascade(self, target: str) -> list:
        """*target* plus every allowed stage derived from it (bad rows flow downstream)."""
        from pipeline.flows import downstream_stages  # lazy, as _default_stages
        if target not in self._allowed:
            return [target]
        return [s for s in downstream_stages(target) if s in self._allowed]

    def _execute_quarantine_batch(self, target: str, run_id: str) -> Dict[str, Any]:
        """Atomically move one run's rows of *target* and its downstream stages to quarantine."""
        stages = self._cascade(target)
        moved = self._store.quarantine_rows(stages, run_id)
        if moved == 0:
            raise RuntimeError(f"No rows of run '{run_id}' found in '{target}' — nothing quarantined")
        return {
            "description": f"Quarantined {moved} rows from {', '.join(stages)}",
            "stages": stages,
            "rows_moved": moved,
        }

    def _undo_quarantine_batch(self, target: str, run_id: str) -> Dict[str, Any]:
        """Atomically move the rows back from the quarantine tables."""
        stages = self._cascade(target)
        restored = self._store.restore_rows(stages, run_id)
        return {
            "description": f"Un-quarantined {restored} rows back to {', '.join(stages)}",
            "stages": stages,
            "rows_restored": restored,
        }
