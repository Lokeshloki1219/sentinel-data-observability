import threading

import pytest

from sentinel.action.executor import ActionExecutor
from sentinel.governance.policy import confirmation_phrase
from sentinel.memory.store import MemoryStore
from sentinel.observability.store import SentinelStore, StoreBusy, is_postgres_url
from sentinel.schemas import IncidentStatus

TARGET = "raw_transactions"


@pytest.fixture(autouse=True)
def memory(request, app_client, tmp_path):
    if request.node.get_closest_marker("real_memory") is None:  # those tests build the memory store themselves
        app_client.app.state.memory_store = MemoryStore(str(tmp_path / "chroma2"))


def _store(url):
    return SentinelStore(url)


def _status(url, iid):
    store = _store(url)
    try:
        return store.get_incident(iid).status.value
    finally:
        store.close()


def _resolutions(url, iid):
    store = _store(url)
    try:
        return store.get_resolutions(iid)
    finally:
        store.close()


def _approve(client, inc, **kw):
    # Postgres keeps no stage rows, so quarantine has nothing to move there: approve a rerun instead
    action = "rerun_job" if is_postgres_url(client.app.state.settings.db_url) else "quarantine_batch"
    body = {"expected_status": inc.status.value, "action": action, "target": TARGET,
            "typed": confirmation_phrase(inc.incident_id)}
    body.update(kw)
    return client.post(f"/api/incidents/{inc.incident_id}/approve", json=body)


def _named(app_client, name="alice"):
    app = app_client.app
    app_client.cookies.set(app.state.cookie_name, app.state.accounts.new_session(None, "link"))
    assert app_client.post("/api/me/name", json={"name": name}).status_code == 200


@pytest.fixture
def named(app_client):
    _named(app_client)
    return app_client


@pytest.mark.parametrize("override,words", [
    ({"target": "not_a_stage"}, "not a stage"),
    ({"target": "<b>ECHO-ME</b>"}, "not a stage"),
    ({"action": "backfill"}, "blocked"),
    ({"expected_status": "resolved"}, "reload"),
])
def test_each_refusal_through_the_api(named, seeded, store_url, override, words):
    inc, _ = seeded
    r = _approve(named, inc, **override)
    assert r.status_code == 409, r.text
    assert words.lower() in r.json()["error"].lower()
    assert "ECHO-ME" not in r.text
    assert r.json().get("stale", False) is bool(override.get("expected_status"))
    assert _status(store_url, inc.incident_id) == inc.status.value
    assert _resolutions(store_url, inc.incident_id) == []


def test_zero_row_impossible_rerun_and_unreadable_contract(named, seeded, store_url, monkeypatch):
    inc, _ = seeded
    import dataclasses

    from sentinel.governance import decisions
    real = decisions.preview_action
    monkeypatch.setattr(decisions, "preview_action",
                        lambda *a, **k: dataclasses.replace(real(*a, **k), rows_affected=0))
    r = _approve(named, inc)
    assert r.status_code == 409 and "no rows" in r.json()["error"]
    monkeypatch.setattr(decisions, "preview_action", real)
    real_ru = decisions.rerun_unavailable
    monkeypatch.setattr(decisions, "rerun_unavailable", lambda run: "Set AIRFLOW_API_URL first.")
    r = _approve(named, inc, action="rerun_job")
    assert r.status_code == 409 and "AIRFLOW_API_URL" in r.json()["error"]
    monkeypatch.setattr(decisions, "rerun_unavailable", real_ru)
    monkeypatch.setattr(decisions, "load_contract", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    r = _approve(named, inc, typed="")
    assert r.status_code == 409 and "Type" in r.json()["error"]
    assert _resolutions(store_url, inc.incident_id) == []


def test_approve_then_undo(named, seeded, store_url):
    if is_postgres_url(store_url):
        pytest.skip("a rerun can't be undone, and Postgres keeps no rows to quarantine")
    inc, _ = seeded
    r = _approve(named, inc)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == inc.incident_id and body["status"] == "acted" and body["result"]["success"]
    r = named.post(f"/api/incidents/{inc.incident_id}/undo", json={"expected_status": "acted"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] != "acted"
    # another tab, drawn before that approval: its status reads the same again, its count doesn't
    assert named.get(f"/api/incidents/{inc.incident_id}").json()["decisions"] == 1
    again = _approve(named, inc, expected_status="awaiting_approval", expected_decisions=0)
    assert again.status_code == 409 and again.json()["stale"] is True
    assert len(_resolutions(store_url, inc.incident_id)) == 1
    for path, body in (("snooze", {}), ("reject", {"reason": "wrong_diagnosis"})):
        r = named.post(f"/api/incidents/{inc.incident_id}/{path}",
                       json={"expected_status": "awaiting_approval", "expected_decisions": 0, **body})
        assert r.status_code == 409 and r.json()["stale"] is True


def test_spoofed_decided_by_is_ignored(app_client, seeded, store_url):
    _named(app_client, "bob")
    inc, _ = seeded
    r = _approve(app_client, inc, decided_by="alice", operator="alice")
    assert r.status_code == 200, r.text
    (res,) = _resolutions(store_url, inc.incident_id)
    assert res.decided_by == "bob"
    audit = app_client.get("/api/audit").json()
    assert "alice" not in str(audit) and "bob" in str(audit)


def test_link_session_without_name_gets_need_name(app_client, seeded):
    inc, _ = seeded
    r = _approve(app_client, inc)
    assert r.status_code == 409 and r.json()["need_name"] is True


def test_reject_and_snooze(named, seeded, store_url):
    inc, _ = seeded
    bad = named.post(f"/api/incidents/{inc.incident_id}/reject",
                     json={"expected_status": inc.status.value, "reason": "defer"})
    assert bad.status_code == 422
    r = named.post(f"/api/incidents/{inc.incident_id}/snooze", json={"expected_status": inc.status.value})
    assert r.status_code == 200 and r.json()["status"] == "snoozed"
    r = named.post(f"/api/incidents/{inc.incident_id}/reject",
                   json={"expected_status": "snoozed", "reason": "will_fix_manually", "note": "by hand"})
    assert r.status_code == 200 and r.json()["last_decision"]["reason"] == "will_fix_manually"
    timeline = named.get(f"/api/incidents/{inc.incident_id}").json()["timeline"]
    assert [e.get("note") for e in timeline if e["event"] == "resolution_recorded"][-1] == "by hand"


def test_a_click_on_a_page_from_before_someone_elses_decision_changes_nothing(named, seeded, store_url):
    inc, _ = seeded
    drawn = {"expected_status": inc.status.value, "expected_decisions": 0}  # what alice's page shows
    _named(named, "bob")
    first = named.post(f"/api/incidents/{inc.incident_id}/reject", json={**drawn, "reason": "wrong_diagnosis"})
    assert first.json()["status"] == inc.status.value  # still open, so the status alone can't tell
    _named(named, "alice")
    stale = named.post(f"/api/incidents/{inc.incident_id}/snooze", json=drawn)
    assert stale.status_code == 409 and stale.json()["stale"] and "in the meantime" in stale.json()["error"]
    assert [r.decided_by for r in _resolutions(store_url, inc.incident_id)] == ["bob"]
    assert named.post(f"/api/incidents/{inc.incident_id}/snooze",
                      json={**drawn, "expected_decisions": 1}).status_code == 200  # a reloaded page works


def test_two_requests_execute_once(app_client, seeded, store_url, monkeypatch):
    _named(app_client, "alice")
    inc, _ = seeded
    count = []
    real = ActionExecutor.execute

    def counting(self, *a, **k):
        count.append(1)
        return real(self, *a, **k)

    monkeypatch.setattr(ActionExecutor, "execute", counting)
    app = app_client.app
    from fastapi.testclient import TestClient
    cookie = app_client.cookies.get(app.state.cookie_name)
    barrier, out = threading.Barrier(2), []

    def go():
        c = TestClient(app, base_url="http://localhost", headers={"Origin": "http://localhost", "X-Sentinel": "1"})
        c.cookies.set(app.state.cookie_name, cookie)
        barrier.wait()
        out.append(_approve(c, inc).status_code)

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == [200, 409]
    assert len(count) == 1
    assert [r.decision.value for r in _resolutions(store_url, inc.incident_id)] == ["approved"]


def test_busy_store_answers_503_and_nothing_changes(named, seeded, store_url, monkeypatch):
    inc, _ = seeded
    from sentinel.web import api_decide

    def busy(*a, **k):
        raise StoreBusy("held")
    monkeypatch.setattr(api_decide.decisions, "decide", busy)
    r = named.post(f"/api/incidents/{inc.incident_id}/snooze", json={"expected_status": inc.status.value})
    assert r.status_code == 503 and r.json()["error"] == "store busy, nothing changed, try again"
    assert _status(store_url, inc.incident_id) == inc.status.value
    assert _resolutions(store_url, inc.incident_id) == []


def test_busy_during_the_action_is_partial(named, seeded, store_url, monkeypatch):
    inc, _ = seeded
    store = _store(store_url)  # an actionable incident is already awaiting approval
    try:
        inc = inc.model_copy(update={"status": IncidentStatus.awaiting_approval})
        store.update_incident(inc)
    finally:
        store.close()

    def busy(self, *a, **k):
        raise StoreBusy("held")
    monkeypatch.setattr(ActionExecutor, "execute", busy)
    r = _approve(named, inc)
    assert r.status_code == 503 and r.json()["partial"] is True
    assert [x.decision.value for x in _resolutions(store_url, inc.incident_id)] == ["approved"]


@pytest.mark.real_memory
def test_approve_builds_the_memory_store_from_config(named, seeded, tmp_path, monkeypatch):
    from sentinel.config import config
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_path / "chroma-real")
    inc, _ = seeded
    r = _approve(named, inc)
    assert r.status_code == 200, r.text
    assert (tmp_path / "chroma-real").exists()


@pytest.mark.real_memory
def test_memory_store_failure_does_not_stop_the_decision(named, seeded, monkeypatch):
    import sentinel.memory.store as memory_store

    def broken(*a, **k):
        raise RuntimeError("chroma is locked")
    monkeypatch.setattr(memory_store, "MemoryStore", broken)
    inc, _ = seeded
    r = _approve(named, inc)
    assert r.status_code == 200, r.text


def test_lone_surrogates_are_a_422(named, seeded, store_url):
    inc, _ = seeded
    url = f"/api/incidents/{inc.incident_id}"
    for path, body in [("approve", {"action": "quarantine_batch", "target": "\ud800", "expected_status": "open"}),
                       ("approve", {"action": "quarantine_batch", "target": TARGET, "typed": "\ud800",
                                    "expected_status": "open"}),
                       ("reject", {"reason": "will_fix_manually", "note": "\ud800", "expected_status": "open"}),
                       ("snooze", {"expected_status": "\ud800"})]:
        r = named.post(f"{url}/{path}", content=__import__("json").dumps(body),
                       headers={"Content-Type": "application/json"})
        assert r.status_code == 422, (path, r.text)
        assert r.json()["error"].startswith("Invalid fields")
    assert _resolutions(store_url, inc.incident_id) == []


def test_flush_failure_keeps_the_decision(named, seeded, store_url, monkeypatch):
    inc, _ = seeded

    def locked(self, store):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(type(named.app.state.accounts), "flush_events", locked)
    r = named.post(f"/api/incidents/{inc.incident_id}/snooze", json={"expected_status": inc.status.value})
    assert r.status_code == 200 and r.json()["status"] == "snoozed"


def test_undo_with_nothing_executed_is_refused(named, seeded):
    inc, _ = seeded
    r = named.post(f"/api/incidents/{inc.incident_id}/undo", json={"expected_status": inc.status.value})
    assert r.status_code == 409 and "nothing to undo" in r.json()["error"]


def test_approve_on_an_acted_incident_is_refused_and_runs_nothing(named, seeded, store_url, monkeypatch):
    if is_postgres_url(store_url):
        pytest.skip("Postgres keeps no rows to quarantine, so a first approval can't reach acted")
    inc, _ = seeded
    assert _approve(named, inc).status_code == 200
    before = _resolutions(store_url, inc.incident_id)
    ran = []
    monkeypatch.setattr(ActionExecutor, "execute", lambda *a, **k: ran.append(1))
    r = _approve(named, inc, expected_status="acted", action="rerun_job")
    assert r.status_code == 409 and "already decided" in r.json()["error"]
    assert ran == [] and _resolutions(store_url, inc.incident_id) == before
    assert _status(store_url, inc.incident_id) == "acted"


def test_postgres_reconnects_after_a_dropped_connection(app_client, seeded, store_url):
    if not is_postgres_url(store_url):
        pytest.skip("only Postgres keeps a long-lived connection")
    assert app_client.get("/api/incidents").status_code == 200
    app = app_client.app
    app.state.read_store.con.close()
    assert app_client.get("/api/incidents").status_code == 503
    assert app_client.get("/api/incidents").status_code == 200


def test_a_timeout_keeps_the_shared_postgres_connection(app_client, seeded, store_url):
    if not is_postgres_url(store_url):
        pytest.skip("only Postgres keeps a long-lived connection")
    import psycopg
    from fastapi import HTTPException

    from sentinel.web.storeaccess import read_store
    app = app_client.app
    with read_store(app) as first:
        pass
    with pytest.raises(psycopg.errors.QueryCanceled):  # healthy connection, one slow statement
        with read_store(app) as store:
            raise psycopg.errors.QueryCanceled("statement timeout")
    assert app.state.read_store is first and not first.con.closed
    with pytest.raises(HTTPException) as gone:  # a connection that is really gone
        with read_store(app) as store:
            store.con.close()
            raise psycopg.OperationalError("server closed the connection")
    assert gone.value.status_code == 503 and app.state.read_store is None
    with read_store(app) as again:
        assert again is not first and not again.con.closed
