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


@router.post("/run")
def run(body: RunBody, request: Request, session: Session = Depends(current_session)):
    require_name(session)
    if body.fault not in FAULTS:
        raise HTTPException(422, "Choose one of the listed faults.")  # never echoes what was sent
    if body.dataset != DEMO_DATASET:
        raise HTTPException(409, NOT_DEMO)
    if not _one_at_a_time.acquire(blocking=False):
        raise HTTPException(409, "A demo run is already going.")
    try:
        with write_store(request.app) as store:
            for run_id in store.list_runs(DEMO_DATASET, 5):  # a real dataset that shares the name is not the demo
                found = store.get_run(run_id)
                if found and (found.get("source") or {}).get("kind") != "demo":
                    raise HTTPException(409, NOT_DEMO)
            reporter = None
            if provider_configured():  # a report only when a provider is set up, as in the dashboard
                from sentinel.reasoning.reporter import make_reporter
                reporter = make_reporter()
            ran = run_demo_batch(store, _memory(request.app), body.fault, reporter=reporter)
            incidents = len(store.get_incidents_with_run(ran["run_id"]))
        return {"run_id": ran["run_id"], "fault": body.fault, "label": FAULTS[body.fault][0],
                "incidents": incidents}
    finally:
        _one_at_a_time.release()
