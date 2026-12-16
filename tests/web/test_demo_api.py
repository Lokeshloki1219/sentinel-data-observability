import threading

import pytest

from sentinel.memory.store import MemoryStore
from sentinel.observability.store import SentinelStore
from sentinel.web import api_demo


@pytest.fixture(autouse=True)
def no_provider(monkeypatch, app_client, tmp_path):
    monkeypatch.setattr(api_demo, "provider_configured", lambda: False)  # no network, no LLM
    app_client.app.state.memory_store = MemoryStore(str(tmp_path / "chroma-demo"))


def _named(client, name="alice"):
    app = client.app
    client.cookies.set(app.state.cookie_name, app.state.accounts.new_session(None, "link"))
    assert client.post("/api/me/name", json={"name": name}).status_code == 200


def test_needs_sign_in(make_client):
    anon = make_client()
    r = anon.post("/api/demo/run", json={"fault": "none"}, headers={"Origin": "http://localhost", "X-Sentinel": "1"})
    assert r.status_code == 401


def test_needs_a_name(app_client):
    r = app_client.post("/api/demo/run", json={"fault": "none"})
    assert r.status_code == 409 and r.json()["need_name"] is True


def test_unknown_preset_is_422_and_never_echoed(app_client):
    _named(app_client)
    r = app_client.post("/api/demo/run", json={"fault": "<b>nope-XYZ</b>"})
    assert r.status_code == 422 and "XYZ" not in r.text


def test_non_demo_dataset_is_refused(app_client):
    _named(app_client)
    r = app_client.post("/api/demo/run", json={"fault": "none", "dataset": "orders"})
    assert r.status_code == 409 and "built-in demo" in r.json()["error"]


def test_a_real_dataset_named_transactions_is_refused(app_client, monkeypatch):
    _named(app_client)
    ran = []
    monkeypatch.setattr(api_demo, "run_demo_batch", lambda *a, **k: ran.append(1))
    monkeypatch.setattr(SentinelStore, "list_runs", lambda self, d, n=25: ["r1"])
    monkeypatch.setattr(SentinelStore, "get_run", lambda self, r: {"source": {"kind": "airflow"}})
    r = app_client.post("/api/demo/run", json={"fault": "none"})
    assert r.status_code == 409 and not ran


def test_one_run_at_a_time(app_client, monkeypatch):
    _named(app_client)
    started, release = threading.Event(), threading.Event()

    def slow(store, memory, fault, reporter=None):
        started.set()
        release.wait(5)
        return {"run_id": "run-1", "day": 600}
    monkeypatch.setattr(api_demo, "run_demo_batch", slow)
    first = {}
    t = threading.Thread(target=lambda: first.update(r=app_client.post("/api/demo/run", json={"fault": "row_drop"})))
    t.start()
    assert started.wait(5)
    second = app_client.post("/api/demo/run", json={"fault": "none"})
    release.set()
    t.join(5)
    assert second.status_code == 409 and second.json()["error"] == "A demo run is already going."
    assert first["r"].status_code == 200 and first["r"].json()["run_id"] == "run-1"
    # the lock is let go again
    assert app_client.post("/api/demo/run", json={"fault": "none"}).status_code == 200


def test_a_clean_batch_runs_and_says_what_changed(app_client):
    _named(app_client)
    r = app_client.post("/api/demo/run", json={"fault": "none"})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"run_id", "fault", "label", "incidents"} and body["fault"] == "none"
    runs = app_client.get("/api/runs", params={"dataset": "transactions"}).json()
    assert body["run_id"] in [x["run_id"] for x in runs]


def test_default_run_never_builds_a_reporter(app_client, monkeypatch):
    _named(app_client)
    monkeypatch.setattr(api_demo, "provider_configured", lambda: True)

    def boom():
        raise AssertionError("a paid report was asked for")
    monkeypatch.setattr("sentinel.reasoning.reporter.make_reporter", boom)
    assert app_client.post("/api/demo/run", json={"fault": "none"}).status_code == 200


def test_report_asked_for_without_a_provider_is_refused(app_client):
    _named(app_client)
    r = app_client.post("/api/demo/run", json={"fault": "none", "report": True})
    assert r.status_code == 409 and r.json()["error"] == "No AI provider is set up on this machine."


def test_report_asked_for_builds_the_reporter(app_client, monkeypatch):
    _named(app_client)
    monkeypatch.setattr(api_demo, "provider_configured", lambda: True)
    seen = []
    monkeypatch.setattr("sentinel.reasoning.reporter.make_reporter", lambda: "R")
    monkeypatch.setattr(api_demo, "run_demo_batch",
                        lambda s, m, f, reporter=None: seen.append(reporter) or {"run_id": "r", "day": 600})
    assert app_client.post("/api/demo/run", json={"fault": "none", "report": True}).status_code == 200
    assert seen == ["R"]


def test_faults_come_from_the_server(app_client):
    from sentinel.pipeline.demo import FAULTS
    got = app_client.get("/api/demo/faults").json()
    assert [f["key"] for f in got] == list(FAULTS) and got[0] == {"key": "none", "label": "None (clean run)"}


def test_faults_need_sign_in(make_client):
    assert make_client().get("/api/demo/faults").status_code == 401
