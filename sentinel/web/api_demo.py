"""The built-in demo's fault controls: run one PaySim batch, optionally with an injected fault."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from sentinel.pipeline.demo import DEMO_DATASET, FAULTS, run_demo_batch
from sentinel.web.accounts import Session
from sentinel.web.api_decide import _memory
from sentinel.web.api_read import provider_configured
from sentinel.web.deps import current_session, require_name
from sentinel.web.storeaccess import write_store

router = APIRouter(prefix="/api/demo")
_one_at_a_time = threading.Lock()
NOT_DEMO = "Fault controls work only on the built-in demo dataset."


class RunBody(BaseModel):
    fault: str
    dataset: str = DEMO_DATASET
    report: bool = False  # an AI report costs money: only when asked, as the dashboard's checkbox does


@router.get("/faults", dependencies=[Depends(current_session)])
def faults():
    return [{"key": key, "label": label} for key, (label, _) in FAULTS.items()]


@router.post("/run")
def run(body: RunBody, request: Request, session: Session = Depends(current_session)):
    require_name(session)
    if body.fault not in FAULTS:
        raise HTTPException(422, "Choose one of the listed faults.")  # never echoes what was sent
    if body.dataset != DEMO_DATASET:
        raise HTTPException(409, NOT_DEMO)
    if body.report and not provider_configured():
        raise HTTPException(409, "No AI provider is set up on this machine.")
    if not _one_at_a_time.acquire(blocking=False):
        raise HTTPException(409, "A demo run is already going.")
    try:
        # shortcut: the batch holds the store for its whole run (seconds), so other requests answer "busy"; fine here
        with write_store(request.app) as store:
            for run_id in store.list_runs(DEMO_DATASET, 5):  # a real dataset that shares the name is not the demo
                found = store.get_run(run_id)
                if found and (found.get("source") or {}).get("kind") != "demo":
                    raise HTTPException(409, NOT_DEMO)
            reporter = None
            if body.report:
                from sentinel.reasoning.reporter import make_reporter
                reporter = make_reporter()
            ran = run_demo_batch(store, _memory(request.app), body.fault, reporter=reporter)
            incidents = len(store.get_incidents_with_run(ran["run_id"]))
        return {"run_id": ran["run_id"], "fault": body.fault, "label": FAULTS[body.fault][0],
                "incidents": incidents}
    finally:
        _one_at_a_time.release()
