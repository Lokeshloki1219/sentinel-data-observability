"""The read API the screens use. Nothing here writes; every route needs a session.

Datasets and runs are query parameters, never path segments, so any name works.
"""

from __future__ import annotations

import functools
import math
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from sentinel.action.executor import ActionExecutor
from sentinel.action.registry import get_action
from sentinel.config import config
from sentinel.governance.approval import snooze_expired
from sentinel.governance.audit import verify_audit_chain
from sentinel.governance.decisions import DecisionRefused, check_approval
from sentinel.governance.resolution import WATCHABLE, unreported
from sentinel.intent.parser import load_contract
from sentinel.observability.store import to_utc
from sentinel.schemas import ActionType, DecisionType, Incident, IncidentStatus, IntentConfig
from sentinel.views import (
    CLOSED,
    CONFIRMING,
    REPORT_WAIT,
    SEVERITY_RANK,
    actor_name,
    audit_payload,
    detected_at,
    flow,
    headline,
    health,
    measures,
    metric_series,
    needs_attention,
    overview,
    report_state,
    run_context,
    run_history,
    sentence,
    severity,
    timeline,
)
from sentinel.web.deps import current_session
from sentinel.web.storeaccess import read_store

router = APIRouter(prefix="/api", dependencies=[Depends(current_session)])

CLOSED_LIMIT = 500
DECIDABLE = {IncidentStatus.open, IncidentStatus.awaiting_approval, IncidentStatus.snoozed,
             IncidentStatus.report_invalid}  # and acted, which offers undo instead
VIEWS = {
    "attention": needs_attention,
    "confirming": lambda i: i.status in CONFIRMING,
    "snoozed": lambda i: i.status == IncidentStatus.snoozed and not snooze_expired(i),
    "closed": lambda i: i.status in CLOSED,
    "all": lambda i: True,
}
CONTRACT_FIELDS = {"dataset", "owner", "consumers", "criticality", "expected_schedule_cron", "schedule_tz",
                   "freshness_sla_minutes", "expected_volume",
                   "accepted_null_pct", "expected_ranges", "unique_key", "key_columns", "max_duration_seconds",
                   "max_retries", "job_limits", "row_rules", "accepted_values", "mean_ranges",
                   "weekend_baseline_tz"}


def utc(x: Any) -> Any:
    """JSON-ready: datetimes as UTC ISO 8601 with "+00:00", enums as values, NaN/inf as null."""
    if isinstance(x, datetime):
        return to_utc(x).isoformat()
    if isinstance(x, BaseModel):
        return utc(x.model_dump())
    if isinstance(x, Enum):
        return x.value
    if isinstance(x, dict):
        return {str(k): utc(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        return [utc(v) for v in x]
    if isinstance(x, float) and not math.isfinite(x):
        return None
    if hasattr(x, "item") and type(x).__module__ == "numpy":
        return utc(x.item())
    return x


@functools.cache
def provider_configured() -> bool:
    """Whether a report writer can be built: the check ``--llm`` makes (builds a client, calls nothing)."""
    from sentinel.reasoning.ping import _LOCAL, key_set
    try:
        from sentinel.reasoning.reporter import make_reporter
        make_reporter()
    except Exception:  # SDK missing or unknown provider
        return False
    return config.LLM_PROVIDER in _LOCAL or key_set()  # the AI settings page's key rule: a client builds without a key


def _split(value: Optional[str]) -> set[str]:
    return {v.strip().lower() for v in (value or "").split(",") if v.strip()}


def _contract(store, dataset: str) -> Optional[IntentConfig]:
    """*dataset*'s contract, or None. Only for datasets the store knows: an unknown name is never
    looked up as a file path."""
    if dataset not in store.datasets_by_latest_run() and dataset not in store.contract_datasets():
        return None
    try:
        return load_contract(store, dataset)
    except Exception:
        return None


def _resurfaced(i: Incident, store) -> list[datetime]:
    """When each snooze ran out with nobody deciding (derived at read time, never stored). A snooze
    expires at its own ``snoozed_until`` if it is the latest, else its decision plus the snooze hours;
    any later decision, or the incident resolving, before that means it never came back."""
    if i.snoozed_until is None:
        return []
    rs = store.get_resolutions(i.incident_id)
    snoozes = [r for r in rs if r.decision == DecisionType.snoozed]
    now = datetime.now(timezone.utc)
    done = to_utc(i.outcome.resolved_at) if i.outcome and i.outcome.resolved_at else None
    out = []
    for r in snoozes:
        start = to_utc(r.decided_at)
        expiry = to_utc(i.snoozed_until) if r is snoozes[-1] else start + timedelta(hours=config.SNOOZE_HOURS)
        later = [to_utc(x.decided_at) for x in rs if to_utc(x.decided_at) > start] + ([done] if done else [])
        if expiry <= now and not any(t < expiry for t in later):
            out.append(expiry)
    return out


def _row(i: Incident, back: Optional[datetime] = None) -> dict:
    r = i.resolution
    return {"id": i.incident_id, "short_id": i.incident_id[:8], "dataset": i.dataset, "severity": severity(i),
            "stage": i.stage, "status": i.status.value, "needs_attention": needs_attention(i),
            "headline": headline(i), "created_at": i.created_at,
            "detected_at": detected_at(i), "resurfaced_at": back, "sentence": sentence(i),
            "last_decision": r and {"decision": r.decision.value, "reason": r.reason.value,
                                    "by": r.decided_by, "at": r.decided_at}}


def _order(incidents: list[Incident]) -> list[Incident]:
    """Needs attention first, then by severity, then newest."""
    return sorted(incidents, key=lambda i: (not needs_attention(i), SEVERITY_RANK.get(severity(i), 9),
                                            -to_utc(detected_at(i)).timestamp()))


@router.get("/changes")
def changes(request: Request, since: Optional[str] = None):
    with read_store(request.app) as store:
        token = store.change_token()
    return {"token": token, "changed": since != token}


@router.get("/datasets")
def datasets(request: Request):
    with read_store(request.app) as store:
        attention = [i.dataset for i in store.get_open_incidents() if needs_attention(i)]
        return utc([{"dataset": r["dataset"], "last_run_id": r["run_id"], "last_run_at": r["recorded_at"],
                     "needs_attention": attention.count(r["dataset"])} for r in store.last_runs()])


@router.get("/incidents")
def incidents(request: Request, dataset: Optional[str] = None,
              view: Literal["attention", "confirming", "snoozed", "closed", "all"] = "attention",
              q: str = "", status: str = "", severity_: str = Query("", alias="severity"), keep: str = ""):
    """``keep``: the incident on screen; sent as ``kept`` when it is no longer in the view, so its
    row on screen shows what happened to it (the list keeps it there until the person moves on)."""
    q = q.strip().lower()
    with read_store(request.app) as store:
        open_incs = store.get_open_incidents()
        mine = [i for i in open_incs if dataset is None or i.dataset == dataset]
        attention = [i for i in mine if needs_attention(i)]
        intact, _ = verify_audit_chain(store)
        header = {"needs_attention": len(attention),
                  "critical": sum(1 for i in attention if severity(i) == "critical"),
                  "confirming": sum(1 for i in mine if i.status in CONFIRMING),
                  "runs": store.count_runs(dataset), "audit_intact": intact,
                  "unchained": store.count_unchained_audit_rows()}
        elsewhere = 0 if dataset is None else sum(1 for i in open_incs if i.dataset != dataset and needs_attention(i))
        truncated = False
        if view in ("closed", "all"):  # the only views that reach past open incidents: the newest 500
            statuses = [s.value for s in CLOSED] if view == "closed" else None
            shown = store.list_incidents(CLOSED_LIMIT + 1, dataset=dataset, statuses=statuses)
            truncated = len(shown) > CLOSED_LIMIT
            shown = shown[:CLOSED_LIMIT]
            if q:  # an id or short id also finds older ones
                seen = {i.incident_id for i in shown}
                shown += [i for i in store.list_incidents(CLOSED_LIMIT, dataset=dataset, statuses=statuses,
                                                          id_prefix=q) if i.incident_id not in seen]
            if view == "all":  # an old incident nobody closed is never left out
                seen = {i.incident_id for i in shown}
                shown += [i for i in mine if i.incident_id not in seen]
        else:
            shown = mine
        back = {i.incident_id: max(_resurfaced(i, store), default=None) for i in shown}
        kept_inc = store.get_incident(keep) if keep else None
        kept_back = max(_resurfaced(kept_inc, store), default=None) if kept_inc else None
    shown = [i for i in shown if VIEWS[view](i)]
    if statuses_wanted := _split(status):
        shown = [i for i in shown if i.status.value in statuses_wanted]
    if severities := _split(severity_):
        shown = [i for i in shown if severity(i) in severities]
    if q:
        def hay(i):
            return " ".join([i.incident_id, i.run_id, i.stage, i.dataset] + [a.metric for a in i.anomalies]).lower()
        shown = [i for i in shown if q in hay(i)]
    kept = (_row(kept_inc, kept_back) if kept_inc and keep not in {i.incident_id for i in shown} else None)
    return utc({"rows": [_row(i, back[i.incident_id]) for i in _order(shown)], "header": header, "elsewhere": elsewhere,
                "truncated": truncated, "kept": kept})


def _options(incident: Incident, store, stage: Optional[str] = None) -> list[dict]:
    """The suggested action and each alternative on *stage* (default: the incident's): what approving
    would do and need, or why it can't be approved. Reads only (a preview never executes)."""
    stage = stage or incident.stage
    executor = ActionExecutor(store)  # no rerun hook: check_approval only previews
    suggested = incident.report.suggested_action if incident.report else None
    real = [t for t in ActionType if t not in (ActionType.none, ActionType.manual)]
    pairs = [(suggested.type, suggested.target, True)] if suggested is not None and suggested.type in real else []
    if suggested is not None:  # the page shows the first option: not a re-run the report didn't suggest
        real.sort(key=lambda t: t == ActionType.rerun_job)
    pairs += [(t, stage, False) for t in real if pairs[:1] != [(t, stage, True)]]
    out = []
    for action, target, is_suggested in pairs:
        base = {"action": action.value, "target": target, "suggested": is_suggested}
        try:
            check = check_approval(incident, action, target, store=store, executor=executor)
        except DecisionRefused as exc:
            out.append({**base, "refused": str(exc)})
            continue
        p = check.preview
        out.append({**base, "gate": check.gate.value, "needs_phrase": check.phrase is not None,
                    "phrase": check.phrase, "contract_readable": check.contract_readable,
                    "preview": {"description": p.description, "estimated_effect": p.estimated_effect,
                                "reversible": p.reversible, "risk_tier": p.risk_tier.value,
                                "rows_affected": p.rows_affected, "later_stages": p.later_stages}})
    return out


@router.get("/incidents/{incident_id}")
def incident_detail(incident_id: str, request: Request):
    with read_store(request.app) as store:
        inc = store.get_incident(incident_id)
        if inc is None:
            raise HTTPException(404, "No such incident.")
        decidable = inc.status in DECIDABLE
        similar = inc.context_used.similar_incidents if inc.context_used else []
        came_back = _resurfaced(inc, store)
        state = report_state(inc, datetime.now(timezone.utc), provider_configured())
        detail = {
            **inc.model_dump(exclude={"context_used", "embedding_id", "anomalies"}),
            "short_id": inc.incident_id[:8],
            "sentence": sentence(inc),
            "report_due_at": detected_at(inc) + REPORT_WAIT if state == "writing" else None,
            "severity": severity(inc),
            "needs_attention": needs_attention(inc),
            "detected_at": detected_at(inc),
            "report_state": state,
            "anomalies": [{**a.model_dump(), "metric_series": metric_series(store, inc, a)} for a in inc.anomalies],
            "run": run_context(store, inc),
            "related": [{"incident_id": m.incident_id, "summary": m.summary_text, "outcome": m.outcome}
                        for m in similar],
            "no_later_metric": unreported(inc, store) if inc.status in WATCHABLE else [],
            "timeline": sorted(
                timeline(store.get_audit_rows(1000, incident_id=inc.incident_id))
                + [{"at": t, "event": "resurfaced", "by": "system"} for t in came_back],
                key=lambda e: to_utc(e["at"])),
            "resurfaced_at": max(came_back, default=None),
            "decidable": decidable,
            "rows_lost": inc.stage in (store.run_stages(inc.run_id) or {}).get("lost", []),
            "decisions": len(store.get_resolutions(incident_id)),  # sent back with a decision, to notice another's
            "can_undo": inc.status == IncidentStatus.acted and inc.executed_action is not None
            and bool((done := get_action(inc.executed_action.type)) and done.reversible),
            "options": _options(inc, store) if decidable else [],
            "targets": sorted(ActionExecutor(store).allowed(inc.run_id)) if decidable else [],
            "probe": bool(store.is_probe(inc.run_id)),  # a test run: "not a problem" mutes nothing
            # what a decision leads to, so the decision strip can say it before the click
            "terms": {"clean_runs": config.AUTO_RESOLVE_K, "snooze_hours": config.SNOOZE_HOURS,
                      "mute_days": config.SUPPRESSION_TTL_DAYS, "mute_margin": config.SUPPRESSION_MARGIN},
        }
    return utc(detail)


@router.get("/incidents/{incident_id}/options")
def incident_options(incident_id: str, target: str, request: Request):
    """The fixes on another stage or job of the incident's run, as ``options`` lists them for its own."""
    with read_store(request.app) as store:
        inc = store.get_incident(incident_id)
        if inc is None:
            raise HTTPException(404, "No such incident.")
        found = _options(inc, store, target) if inc.status in DECIDABLE else []
    return utc([o for o in found if o["target"] == target])


@router.get("/contract")
def contract(request: Request, dataset: str):
    with read_store(request.app) as store:
        intent = _contract(store, dataset)
    if intent is None:
        return {"missing": True}
    return utc({"missing": False, **intent.model_dump(include=CONTRACT_FIELDS)})


@router.get("/health")
def health_route(request: Request, dataset: str, stage: Optional[str] = None):
    with read_store(request.app) as store:
        intent = _contract(store, dataset)
        newest = next(iter(store.list_runs(dataset, 1)), None)
        steps = flow(store, newest, dataset)["stages"] if newest else []
        if stage is None:  # open where the newest run broke
            stage = next((s["id"] for s in steps if s["severity"] and not s["handled"]), None)
        found = health(store, dataset, stage)
        if stage in {s["id"] for s in steps}:  # a job that writes no table is a step too
            found["stage"] = stage
        found["stage"] = found["stage"] or (steps[0]["id"] if steps else None)
        return utc({**found, "tz": intent.weekend_baseline_tz if intent else None,
                    "steps": [{k: s[k] for k in ("id", "kind", "severity", "handled", "incident_id")} for s in steps],
                    "measures": measures(store, dataset, found["stage"], intent, found["stages"])
                    if found["stage"] else []})


@router.get("/runs")
def runs(request: Request, dataset: str):
    with read_store(request.app) as store:
        return utc(run_history(store, dataset))


@router.get("/overview")
def overview_route(request: Request):
    with read_store(request.app) as store:
        return utc(overview(store, _contract))


@router.get("/flow")
def flow_route(request: Request, run_id: str):
    with read_store(request.app) as store:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(404, "No such run.")
        found = flow(store, run_id, run["dataset"])
        rows = [_row(i, max(_resurfaced(i, store), default=None)) for i in _order(found["incidents"])]
    return utc({"run_id": run_id, "dataset": run["dataset"], "stages": found["stages"],
                "links_recorded": found["links_recorded"], "incidents": rows})


@router.get("/audit")
def audit(request: Request, event: str = "", actor: str = "", limit: int = Query(300, ge=1, le=1000)):
    with read_store(request.app) as store:
        rows = store.get_audit_rows(limit)
    events, actors = _split(event), _split(actor)
    out = []
    for _, ts, incident_id, ev, act, raw in rows:
        if (events and ev not in events) or (actors and act not in actors):
            continue
        payload = audit_payload(raw)
        out.append({"at": ts, "incident_id": incident_id, "short_id": (incident_id or "")[:8], "event": ev,
                    "actor": act, "by": actor_name(act, payload), "detail": payload})
    return utc({"rows": out, "fetched": len(rows), "events": sorted({r[3] for r in rows})})


@router.get("/audit/verify")
def audit_verify(request: Request):
    with read_store(request.app) as store:
        intact, broken_at = verify_audit_chain(store)
        return {"intact": intact, "broken_at": broken_at, "latest_hash": store.last_audit_hash(),
                "unchained": store.count_unchained_audit_rows()}
