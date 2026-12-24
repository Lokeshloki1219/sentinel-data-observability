"""Decisions: approve, reject, snooze, undo. The rules live in governance.decisions; this only
maps a request onto them. The name on every decision is the session's, never the body's."""

from __future__ import annotations

import logging
from typing import Any, Callable, Literal, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator

from sentinel.action.executor import ActionExecutor
from sentinel.action.rerun import make_rerun_fn
from sentinel.governance import decisions
from sentinel.governance.approval import StaleIncident
from sentinel.governance.decisions import DecisionRefused
from sentinel.observability.store import StoreBusy
from sentinel.schemas import ActionType, DecisionType, ReasonCode
from sentinel.web.accounts import Session
from sentinel.web.api_read import _row, utc
from sentinel.web.deps import clean, current_session, require_name
from sentinel.web.storeaccess import WRITE_BUSY, read_store, write_store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/incidents", dependencies=[Depends(current_session)])

PARTIAL = {"error": "The store got busy partway. Your decision was saved, but the fix may not have "
                    "finished. Reload the incident.", "busy": True, "partial": True}


class _Body(BaseModel):
    model_config = ConfigDict(extra="ignore")  # decided_by / operator in a body are not read
    expected_status: str
    expected_decisions: Optional[int] = None

    @field_validator("*", mode="after")
    @classmethod
    def _text_only(cls, value):
        if isinstance(value, str) and clean(value) is None:  # a lone surrogate is valid JSON, not valid UTF-8
            raise ValueError("not valid text")
        return value


class ApproveBody(_Body):
    action: ActionType
    target: str
    typed: str = ""
    modified: bool = False


class RejectBody(_Body):
    reason: Literal["not_a_problem", "wrong_diagnosis", "will_fix_manually"]
    note: Optional[str] = None


def _memory(app):
    """The memory store, or None when it can't be built: memory writes are best-effort, as in Streamlit."""
    if getattr(app.state, "memory_store", None) is None:
        try:
            from sentinel.config import config
            from sentinel.memory.store import MemoryStore
            app.state.memory_store = MemoryStore(str(config.CHROMA_DIR))
        except Exception:
            logger.exception("Memory store unavailable; decisions go ahead without it")
            return None
    return app.state.memory_store


def _unchanged(app, incident_id: str, expected: str, resolutions: int) -> bool:
    """Nothing was saved: same status and no new resolution row (a recorded approval can leave the
    status where it was, since an actionable incident is already awaiting approval)."""
    try:
        with read_store(app) as store:
            inc = store.get_incident(incident_id)
            return (inc is not None and inc.status.value == expected
                    and len(store.get_resolutions(incident_id)) == resolutions)
    except Exception:  # busy again, or anything else: the partial answer is the safe one
        logger.exception("Could not re-read incident %s after the store got busy", incident_id)
        return False


def _run(request: Request, session: Session, incident_id: str, expected: str,
         work: Callable[[Any], Any], *, partial_aware: bool = False):
    operator = require_name(session)
    app = request.app
    with write_store(app) as store:
        before = len(store.get_resolutions(incident_id))
        try:
            result = work(store, operator)
        except StaleIncident as exc:
            return JSONResponse({"error": str(exc), "stale": True}, 409)
        except DecisionRefused as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except StoreBusy:
            if not partial_aware:
                raise
            pass  # answered after the store is released: re-reading needs the lock
        else:
            try:
                app.state.accounts.flush_events(store)
            except Exception:  # the decision stands whatever went wrong; the events stay queued
                logger.exception("Account events stay queued: flushing them failed")
            inc = store.get_incident(incident_id)
            return {**utc(_row(inc)), "result": utc(result)}
    if _unchanged(app, incident_id, expected, before):
        return JSONResponse(WRITE_BUSY, 503)
    return JSONResponse(PARTIAL, 503)


@router.post("/{incident_id}/approve")
def approve(incident_id: str, body: ApproveBody, request: Request, session: Session = Depends(current_session)):
    def work(store, operator):
        executor = ActionExecutor(store, rerun_fn=make_rerun_fn(store, memory := _memory(request.app)))
        return decisions.approve(incident_id, body.action, body.target, operator=operator,
                                 expected_status=body.expected_status,
                                 expected_decisions=body.expected_decisions, typed=body.typed,
                                 modified=body.modified, store=store, memory_store=memory, executor=executor)
    return _run(request, session, incident_id, body.expected_status, work, partial_aware=True)


def _decide(request, session, incident_id, body, decision, reason, note=None):
    def work(store, operator):
        decisions.decide(incident_id, decision, reason, operator=operator, expected_status=body.expected_status,
                         expected_decisions=body.expected_decisions, note=note, store=store,
                         memory_store=_memory(request.app))
    return _run(request, session, incident_id, body.expected_status, work)


@router.post("/{incident_id}/reject")
def reject(incident_id: str, body: RejectBody, request: Request, session: Session = Depends(current_session)):
    note = (body.note or "")[:2000] if body.reason == "will_fix_manually" else None  # as the dashboard keeps it
    return _decide(request, session, incident_id, body, DecisionType.rejected, ReasonCode(body.reason), note)


@router.post("/{incident_id}/snooze")
def snooze(incident_id: str, body: _Body, request: Request, session: Session = Depends(current_session)):
    return _decide(request, session, incident_id, body, DecisionType.snoozed, ReasonCode.defer)


@router.post("/{incident_id}/undo")
def undo(incident_id: str, body: _Body, request: Request, session: Session = Depends(current_session)):
    def work(store, operator):
        executor = ActionExecutor(store, rerun_fn=make_rerun_fn(store, _memory(request.app)))
        return decisions.undo(incident_id, operator=operator, expected_status=body.expected_status,
                              expected_decisions=body.expected_decisions, store=store, executor=executor)
    return _run(request, session, incident_id, body.expected_status, work, partial_aware=True)
