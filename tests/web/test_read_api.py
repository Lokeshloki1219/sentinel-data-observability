"""The read API: what the screens are given, for an empty store, odd names, a missing contract,
many closed incidents, and while runs are being recorded."""

import json
import re
import socket
import subprocess
import sys
import textwrap
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from sentinel import views
from sentinel.config import config
from sentinel.governance.decisions import decide
from sentinel.memory.store import MemoryStore
from sentinel.observability.store import SentinelStore
from sentinel.orchestrator import observe_run
from sentinel.schemas import (
    ActionType,
    Anomaly,
    CausedBy,
    DecisionType,
    ExpectedVolume,
    Incident,
    IncidentStatus,
    IntentConfig,
    ReasonCode,
    ReasoningOutput,
    RunMetrics,
    SeverityLevel,
    SuggestedAction,
)
from sentinel.web.storeaccess import STORE_LOCK
from tests.test_store_open import _hold

UTC = timezone.utc
ROOT = Path(__file__).resolve().parents[2]


def _report(sev="high", action=ActionType.rerun_job, target="raw_transactions"):
    return ReasoningOutput(severity=SeverityLevel(sev), likely_root_cause="x", caused_by=CausedBy.data_source,
                           confidence=0.7, suggested_action=SuggestedAction(type=action, target=target))


class _Store:
    """A writable store, closed after the block, so the app can open the file (DuckDB: one config per process)."""
    def __init__(self, url):
        self.url = url

    def __enter__(self):
        self.store = SentinelStore(self.url)
        return self.store

    def __exit__(self, *exc):
        self.store.close()


def _observe(store, dataset, rows, day, *, stage="s", volume=(10, 100), source=None):
    contract = IntentConfig(dataset=dataset, owner="team-a",
                            expected_volume=ExpectedVolume(min_rows=volume[0], max_rows=volume[1]))
    return observe_run(store, contract, period_end=datetime(2025, 1, day, tzinfo=UTC),
                       stages={stage: pd.DataFrame({"x": range(rows)})}, source=source)


def test_empty_store_lists_nothing_and_says_so(app_client):
    assert app_client.get("/api/datasets").json() == []
    body = app_client.get("/api/incidents").json()
    assert body["rows"] == [] and body["truncated"] is False and body["header"]["runs"] == 0
    assert app_client.get("/api/incidents", params={"view": "closed"}).json()["rows"] == []
    assert app_client.get("/api/changes").status_code == 200
    assert app_client.get("/api/audit/verify").json()["intact"] is True
    assert app_client.get("/api/contract", params={"dataset": "transactions"}).json() == {"missing": True}


def test_incident_list_order_and_header(app_client, seeded, store_url):
    base, _ = seeded
    t0 = base.created_at
    made = {
        "low_new": (IncidentStatus.open, "low", t0),
        "crit_old": (IncidentStatus.open, "critical", t0 - timedelta(hours=1)),
        "crit_new": (IncidentStatus.awaiting_approval, "critical", t0),
        "acted": (IncidentStatus.acted, "high", t0),
        "done": (IncidentStatus.resolved, "critical", t0),
    }
    with _Store(store_url) as store:
        store.update_incident(base.model_copy(update={"status": IncidentStatus.resolved, "report": _report("low")}))
        for iid, (status, sev, at) in made.items():
            store.save_incident(base.model_copy(update={"incident_id": iid, "status": status, "created_at": at,
                                                        "report": _report(sev)}))
    body = app_client.get("/api/incidents", params={"dataset": "transactions"}).json()
    assert [r["id"] for r in body["rows"]] == ["crit_new", "crit_old", "low_new"]
    assert body["header"] == {"needs_attention": 3, "critical": 2, "confirming": 1, "runs": 7,
                              "audit_intact": True, "unchained": 0}
    assert body["elsewhere"] == 0
    row = body["rows"][0]
    assert row["short_id"] == "crit_new"[:8] and row["severity"] == "critical" and row["last_decision"] is None
    confirming = app_client.get("/api/incidents", params={"dataset": "transactions", "view": "confirming"}).json()
    assert [r["id"] for r in confirming["rows"]] == ["acted"]
    closed = app_client.get("/api/incidents", params={"view": "closed", "severity": "critical"}).json()
    assert [r["id"] for r in closed["rows"]] == ["done"]


def test_odd_dataset_names_work(app_client, store_url):
    name, stage = "réseau/2 x", "étape 1/a"
    with _Store(store_url) as store:
        (inc,) = _observe(store, name, 3, 1, stage=stage)
    assert [d["dataset"] for d in app_client.get("/api/datasets").json()] == [name]
    rows = app_client.get("/api/incidents", params={"dataset": name}).json()["rows"]
    assert [r["id"] for r in rows] == [inc.incident_id]
    contract = app_client.get("/api/contract", params={"dataset": name}).json()
    assert contract["missing"] is False and contract["owner"] == "team-a"
    health = app_client.get("/api/health", params={"dataset": name}).json()
    assert health["stages"] == [stage] and [m["row_count"] for m in health["metrics"]] == [3]
    (run,) = app_client.get("/api/runs", params={"dataset": name}).json()
    flow = app_client.get("/api/flow", params={"run_id": run["run_id"]}).json()
    assert flow["dataset"] == name and flow["stages"][0]["status"] == "data_error"
    assert app_client.get(f"/api/incidents/{inc.incident_id}").json()["dataset"] == name


def test_detail_has_options_and_refusals(app_client, seeded, store_url):
    inc, _ = seeded
    with _Store(store_url) as store:
        store.update_incident(inc.model_copy(update={"report": _report(target=inc.stage)}))
    body = app_client.get(f"/api/incidents/{inc.incident_id}").json()
    first = body["options"][0]
    assert first["suggested"] and first["action"] == "rerun_job" and first["target"] == inc.stage
    assert first["gate"] in ("one_click", "typed_confirmation") and "preview" in first
    backfill = next(o for o in body["options"] if o["action"] == "backfill")
    assert "blocked" in backfill["refused"] and "gate" not in backfill
    assert body["report_state"] == "present" and body["severity"] == "high"
    assert body["decidable"] is True and body["can_undo"] is False and inc.stage in body["targets"]
    assert "incident_created" in [t["event"] for t in body["timeline"]]
    assert all("metric_series" in a for a in body["anomalies"])
    assert app_client.get("/api/incidents/nope").status_code == 404


def test_missing_contract_shows_missing_and_asks_phrase(app_client, store_url):
    with _Store(store_url) as store:
        (inc,) = _observe(store, "nocontract", 3, 1, source={"kind": "demo", "day": 1})
        store.conn.execute("DELETE FROM contracts")
        store.conn.execute("UPDATE runs SET contract_id = NULL")
    assert app_client.get("/api/contract", params={"dataset": "nocontract"}).json() == {"missing": True}
    options = app_client.get(f"/api/incidents/{inc.incident_id}").json()["options"]
    rerun = next(o for o in options if o["action"] == "rerun_job")
    assert rerun["contract_readable"] is False and rerun["needs_phrase"] is True
    assert rerun["gate"] == "typed_confirmation" and rerun["phrase"]


_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?")


def test_times_are_utc_iso(app_client, seeded):
    inc, run_id = seeded
    texts = [app_client.get(path, params=params).text for path, params in [
        ("/api/datasets", {}), ("/api/incidents", {"view": "all"}), (f"/api/incidents/{inc.incident_id}", {}),
        ("/api/health", {"dataset": "transactions"}), ("/api/runs", {"dataset": "transactions"}),
        ("/api/flow", {"run_id": run_id}), ("/api/audit", {}), ("/api/contract", {"dataset": "transactions"}),
    ]]
    found = [(t, m) for t in texts for m in _ISO.finditer(t)]
    assert len(found) > 20
    for text, m in found:
        assert text[m.end():m.end() + 6] == "+00:00", text[m.start():m.end() + 6]


def test_closed_view_truncates_at_500_and_search_finds_older(app_client, store_url):
    t0 = datetime(2025, 1, 1, tzinfo=UTC)
    with _Store(store_url) as store, store.transaction():
        for n in range(520):  # n == 0 is the oldest
            store.save_incident(Incident(incident_id=("deadbeef0000" if n == 0 else f"{n:012x}"),
                                         created_at=t0 + timedelta(minutes=n), dataset="d", stage="s",
                                         run_id="r", status=IncidentStatus.resolved))
    body = app_client.get("/api/incidents", params={"view": "closed"}).json()
    assert len(body["rows"]) == 500 and body["truncated"] is True
    assert body["rows"][0]["id"] == f"{519:012x}" and "deadbeef0000" not in {r["id"] for r in body["rows"]}
    found = app_client.get("/api/incidents", params={"view": "closed", "q": "DEADBEEF"}).json()["rows"]
    assert [r["id"] for r in found] == ["deadbeef0000"]
    assert app_client.get("/api/incidents", params={"view": "attention"}).json()["truncated"] is False


def test_an_expired_snooze_resurfaces_in_the_row_and_the_timeline(app_client, seeded, store_url):
    inc, _ = seeded
    ended = datetime.now(timezone.utc) - timedelta(hours=1)
    with _Store(store_url) as store:
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.snoozed, "snoozed_until": ended}))
    row = app_client.get("/api/incidents").json()["rows"][0]
    assert datetime.fromisoformat(row["resurfaced_at"]) == ended
    events = app_client.get(f"/api/incidents/{inc.incident_id}").json()["timeline"]
    assert events[-1]["event"] == "resurfaced" and datetime.fromisoformat(events[-1]["at"]) == ended
    with _Store(store_url) as store:  # still snoozed: nothing came back yet
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.snoozed,
                                                     "snoozed_until": datetime.now(timezone.utc) + timedelta(hours=3)}))
    assert app_client.get("/api/incidents", params={"view": "all"}).json()["rows"][0]["resurfaced_at"] is None
    detail = app_client.get(f"/api/incidents/{inc.incident_id}").json()
    assert all(e["event"] != "resurfaced" for e in detail["timeline"])


def test_changes_token_moves_after_run_and_decision(app_client, seeded, store_url, tmp_path):
    inc, _ = seeded
    token = app_client.get("/api/changes").json()["token"]
    assert app_client.get("/api/changes", params={"since": token}).json() == {"token": token, "changed": False}
    with _Store(store_url) as store:
        store.record_run("another", "transactions", datetime(2030, 1, 1, tzinfo=UTC))
    after_run = app_client.get("/api/changes", params={"since": token}).json()
    assert after_run["changed"] is True
    with _Store(store_url) as store:
        decide(inc.incident_id, DecisionType.snoozed, ReasonCode.defer, operator="ann", expected_status="open",
               store=store, memory_store=MemoryStore(str(tmp_path / "chroma")))
    after_decision = app_client.get("/api/changes", params={"since": after_run["token"]}).json()
    assert after_decision["changed"] is True
    rows = app_client.get("/api/incidents", params={"view": "snoozed"}).json()["rows"]
    assert rows[0]["last_decision"]["by"] == "ann"


def test_changes_token_moves_when_a_report_fails(app_client, seeded, store_url):
    inc, _ = seeded  # the LLM call failing sets report_invalid and writes no audit entry
    token = app_client.get("/api/changes").json()["token"]
    with _Store(store_url) as store:
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.report_invalid}))
    assert app_client.get("/api/changes", params={"since": token}).json()["changed"] is True


def test_report_state_cases():
    now = datetime(2025, 1, 1, 12, tzinfo=UTC)

    def inc(minutes_ago, **kw):
        a = Anomaly(anomaly_id="a", run_id="r", dataset="d", stage="s", metric="row_count",
                          check_type="volume", observed=1, expected=2, deviation=-5, severity_hint="high",
                          detected_at=now - timedelta(minutes=minutes_ago))
        return Incident(incident_id="i", created_at=datetime(2020, 1, 1, tzinfo=UTC), dataset="d", stage="s",
                        run_id="r", anomalies=[a], **kw)

    assert views.report_state(inc(60, report=_report()), now, True) == "present"
    assert views.report_state(inc(1, status=IncidentStatus.report_invalid), now, True) == "failed"
    assert views.report_state(inc(6), now, True) == "failed"
    assert views.report_state(inc(60), now, False) == "not_configured"
    assert views.report_state(inc(1), now, True) == "writing"


def test_metric_series_forming(app_client, store_url):
    with _Store(store_url) as store:
        for day in (1, 2, 3):
            assert _observe(store, "forming", 50, day) == []
        (inc,) = _observe(store, "forming", 3, 4)
        anomaly = next(a for a in inc.anomalies if a.metric == "row_count_bounds")
        series = views.metric_series(store, inc, anomaly)
    assert series["forming"] == {"have": 3, "need": config.MIN_BASELINE}
    assert series["band"] == {"low": 10, "high": 100}
    assert series["anomaly"] == {"run_id": inc.run_id, "value": 3}
    assert [(p["value"], p["in_baseline"]) for p in series["points"]] == [(50, True)] * 3 + [(3, False)]
    detail = app_client.get(f"/api/incidents/{inc.incident_id}").json()
    shown = next(a for a in detail["anomalies"] if a["metric"] == "row_count_bounds")["metric_series"]
    assert shown["forming"] == series["forming"]


def _duckdb_only(store_url):
    if "://" in store_url:
        pytest.skip("holding the store is DuckDB's file lock; Postgres has no file to hold")


def test_waiting_for_the_store_lock_is_bounded(app_client):
    with STORE_LOCK:  # another request (or a slow write) holds the store
        started = time.monotonic()
        res = app_client.get("/api/datasets")
    assert res.status_code == 503 and res.json() == {"error": "store busy", "busy": True}
    assert time.monotonic() - started < 3


def test_busy_store_is_503(app_client, store_url):
    _duckdb_only(store_url)
    SentinelStore(store_url).close()
    holder = _hold(store_url, 5.0)
    try:
        res = app_client.get("/api/datasets")
        assert res.status_code == 503 and res.json() == {"error": "store busy", "busy": True}
    finally:
        holder.kill()
        holder.wait(10)


_POLL = textwrap.dedent("""
    import json, sys, threading, time
    from pathlib import Path
    import httpx, uvicorn
    from sentinel.web.server import WebSettings, create_app
    db, accounts, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
    app = create_app(WebSettings(accounts_path=Path(accounts), db_url=db))
    sid = app.state.accounts.new_session(None, "link")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           access_log=False, workers=1))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline:
            sys.exit("uvicorn did not start within 20 s")
        time.sleep(0.02)
    codes, tokens = [], set()
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", cookies={"sentinel_session": sid}) as c:
        tokens.add(c.get("/api/changes").json()["token"])  # the token before any write
        print("ready", flush=True)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            r = c.get("/api/changes")
            codes.append(r.status_code)
            if r.status_code == 200:
                tokens.add(r.json()["token"])
            time.sleep(0.05)
    print(json.dumps({"codes": codes, "tokens": len(tokens)}), flush=True)
    server.should_exit = True
""")


def test_run_records_while_app_polls(store_url, tmp_path):
    _duckdb_only(store_url)
    SentinelStore(store_url).close()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    poller = subprocess.Popen([sys.executable, "-c", _POLL, store_url, str(tmp_path / "web-users.sqlite"), str(port)],
                              stdout=subprocess.PIPE, text=True, cwd=ROOT)
    try:
        first = []  # readline has no timeout of its own: read it in a thread, wait at most 20 s
        reader = threading.Thread(target=lambda: first.append(poller.stdout.readline()), daemon=True)
        reader.start()
        reader.join(20)
        assert first and first[0].strip() == "ready", "the poller did not start within 20 s"
        for n in range(20):  # each like an Airflow task: open, record, close
            store = SentinelStore(store_url)
            store.save_metrics(RunMetrics(run_id=f"r{n}", dataset="d", stage="s", row_count=n, schema_hash="h",
                                          schema=[], ts_run=datetime(2025, 1, 1, tzinfo=UTC)))
            store.close()
        out, _ = poller.communicate(timeout=15)
    finally:
        poller.kill()
        poller.wait(10)
    result = json.loads(out.strip().splitlines()[-1])
    assert set(result["codes"]) <= {200, 503} and result["codes"].count(200) > len(result["codes"]) / 2
    assert result["tokens"] > 1  # the polls saw the runs being recorded
