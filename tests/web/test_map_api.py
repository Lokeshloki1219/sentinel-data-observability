"""What the Data and Pipeline pages read: the map's links and states, each step's measures, the
overview of every dataset, and what each run raised."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from sentinel.observability.store import SentinelStore
from sentinel.orchestrator import observe_run
from sentinel.schemas import IntentConfig, JobStatus, OperationalSignals

T0 = datetime(2026, 12, 1, 6, tzinfo=timezone.utc)
LINKS = {"check_source": [], "raw": ["check_source"], "clean": ["raw"], "report": ["clean", "not_in_this_run"]}


def _contract(**extra) -> IntentConfig:
    return IntentConfig(dataset="orders", owner="sales-data", freshness_sla_minutes=0,
                        accepted_null_pct={"amount": 0.02}, max_duration_seconds=180, max_retries=2, **extra)


def _run(store, day, rows=1000, links=LINKS, nulls=0, seconds=60, contract=None):
    end = T0 + timedelta(days=day)
    frame = pd.DataFrame({"order_id": range(rows), "amount": [None] * nulls + [1.5] * (rows - nulls)})
    signals = [OperationalSignals(job_name=j, status=JobStatus.success, started_at=end + timedelta(minutes=i),
                                  ended_at=end + timedelta(minutes=i, seconds=seconds), duration_seconds=seconds,
                                  upstream_jobs=up) for i, (j, up) in enumerate(links.items())]
    return observe_run(store, contract or _contract(), period_end=end, signals=signals,
                       stages={"raw": frame, "clean": frame})


@pytest.fixture
def broken(store_url):
    """Eight steady runs, then one that lost most of its rows."""
    store = SentinelStore(store_url)
    try:
        for day in range(8):
            _run(store, day, rows=1000 + day % 3)
        return _run(store, 8, rows=200)[0]
    finally:
        store.close()


def _flow(client, n=0):
    run = client.get("/api/runs", params={"dataset": "orders"}).json()[n]
    return client.get("/api/flow", params={"run_id": run["run_id"]}).json()


def test_the_map_has_links_kinds_rows_and_times(app_client, broken):
    body = _flow(app_client)
    by = {s["id"]: s for s in body["stages"]}
    assert body["links_recorded"] is True
    assert {k: s["feeds_from"] for k, s in by.items()} == {
        "check_source": [], "raw": ["check_source"], "clean": ["raw"], "report": ["clean"]}  # only steps of this run
    assert {k: s["kind"] for k, s in by.items()} == {
        "check_source": "job", "raw": "table", "clean": "table", "report": "job"}
    assert by["raw"]["rows"] == 200 and by["check_source"]["rows"] is None
    assert by["raw"]["duration_seconds"] == 60
    assert by["raw"]["severity"] and by["raw"]["incident_id"] == broken.incident_id and by["raw"]["handled"] is False
    assert by["check_source"]["severity"] is None and by["check_source"]["incident_id"] is None


def test_a_run_without_links_says_so(app_client, store_url):
    store = SentinelStore(store_url)
    _run(store, 0, links={"a": [], "b": []})
    store.close()
    body = _flow(app_client)
    assert body["links_recorded"] is False and all(s["feeds_from"] == [] for s in body["stages"])


def test_dbt_models_hang_from_the_airflow_task_that_built_them():
    from sentinel.views import links
    ops = {"fetch": [], "dbt_build": ["fetch"], "stg": [], "mart": ["stg"], "mart2": ["mart", "mart2"]}
    source = {"kind": "airflow", "tasks": ["fetch", "dbt_build"], "dbt_task_id": "dbt_build"}
    assert links(ops, source) == {
        "fetch": [], "dbt_build": ["fetch"], "stg": ["dbt_build"], "mart": ["stg"], "mart2": ["mart"]}
    assert links(ops, {"kind": "dbt"})["stg"] == []


def test_measures_carry_their_limit_and_state(app_client, broken):
    body = app_client.get("/api/health", params={"dataset": "orders", "stage": "raw"}).json()
    by = {m["metric"]: m for m in body["measures"]}
    rows = by["row_count"]
    assert rows["state"] == "outside" and rows["value"] == 200 and rows["incident_id"] == broken.incident_id
    assert rows["band"]["low"] < 1000 < rows["band"]["high"] and rows["severity"]
    assert rows["anomaly"]["value"] == 200 and rows["points"][-1]["in_baseline"] is False
    assert by["null_rate.amount"]["band"] == {"low": None, "high": 0.02} and by["null_rate.amount"]["state"] == "ok"
    assert by["duration_seconds"]["band"] == {"low": None, "high": 180} and by["duration_seconds"]["value"] == 60
    assert by["retries"]["band"] == {"low": None, "high": 2}
    assert body["measures"][0]["metric"] == "row_count"  # what broke comes first
    assert "uniqueness.duplicate_rate" not in by and "freshness_minutes" not in by  # the contract asks for neither


def test_a_limit_beats_the_severity_of_other_runs(app_client, store_url):
    store = SentinelStore(store_url)
    _run(store, 0)
    _run(store, 1, nulls=100)
    _run(store, 2)
    store.close()
    body = app_client.get("/api/health", params={"dataset": "orders", "stage": "raw"}).json()
    m = {x["metric"]: x for x in body["measures"]}
    assert m["null_rate.amount"]["state"] == "ok"  # the newest run is fine; an earlier one was not
    # the detector leaves the run that raised something out of its baseline
    assert m["row_count"]["state"] == "learning" and m["row_count"]["forming"] == {"have": 1, "need": 5}


def test_health_opens_on_the_step_that_broke_and_reads_jobs_too(app_client, broken):
    body = app_client.get("/api/health", params={"dataset": "orders"}).json()
    assert body["stage"] == "raw"
    assert [s["id"] for s in body["steps"]] == ["check_source", "raw", "clean", "report"]
    job = app_client.get("/api/health", params={"dataset": "orders", "stage": "check_source"}).json()
    assert job["stage"] == "check_source" and {m["metric"] for m in job["measures"]} == {"duration_seconds", "retries"}
    # not a data stage and not in job_limits: only its failing is checked
    assert all(m["state"] == "none" for m in job["measures"])


def test_the_overview_has_one_row_per_dataset(app_client, broken):
    (row,) = app_client.get("/api/overview").json()
    assert row["dataset"] == "orders" and row["owner"] == "sales-data" and row["steps"] == 4
    assert row["broke_at"] == "raw" and row["severity"] and row["outside"] == 2
    assert row["needs_attention"] == 1 and row["incident_id"] == broken.incident_id and row["learning"] is None


def test_the_overview_says_a_new_dataset_is_learning(app_client, store_url):
    store = SentinelStore(store_url)
    for day in range(3):
        _run(store, day)
    store.close()
    (row,) = app_client.get("/api/overview").json()
    assert row["learning"] == {"have": 3, "need": 5} and row["severity"] is None and row["incident_id"] is None


def test_runs_say_what_they_raised(app_client, broken):
    newest, before = app_client.get("/api/runs", params={"dataset": "orders"}).json()[:2]
    assert newest["severity"] and newest["broke_at"] == "raw" and newest["incident_id"] == broken.incident_id
    assert newest["sentence"] and newest["duration_seconds"] == 240  # first start to last end
    assert before["severity"] is None and before["broke_at"] is None and before["incident_id"] is None


def test_data_and_the_incident_chart_show_the_same_range(app_client, broken):
    detail = app_client.get(f"/api/incidents/{broken.incident_id}").json()
    chart = next(a["metric_series"] for a in detail["anomalies"] if a["metric"] == "row_count" and a["stage"] == "raw")
    body = app_client.get("/api/health", params={"dataset": "orders", "stage": "raw"}).json()
    rows = next(m for m in body["measures"] if m["metric"] == "row_count")
    assert rows["band"] == chart["band"] and rows["anomaly"] == chart["anomaly"]


@pytest.mark.parametrize("status, severity, handled", [
    ("acknowledged_manual", True, True), ("suppressed", False, False)])
def test_a_dealt_with_incident_stays_on_the_map_but_a_false_alarm_does_not(
        app_client, store_url, broken, status, severity, handled):
    store = SentinelStore(store_url)
    for inc in store.list_incidents(50):
        inc.status = type(inc.status)(status)
        store.update_incident(inc)
    store.close()
    raw = next(s for s in _flow(app_client)["stages"] if s["id"] == "raw")
    assert (raw["severity"] is not None, raw["handled"]) == (severity, handled)
    assert app_client.get("/api/overview").json()[0]["needs_attention"] == 0


def test_a_step_without_the_whole_key_shows_no_duplicate_check(app_client, store_url):
    """The detector skips it there, so calling it OK would be untrue."""
    store = SentinelStore(store_url)
    _run(store, 0, contract=_contract(unique_key=["order_id", "line"]))
    _run(store, 1, contract=_contract(unique_key=["order_id", "line"]))
    store.close()
    body = app_client.get("/api/health", params={"dataset": "orders", "stage": "raw"}).json()
    assert "uniqueness.duplicate_rate" not in {m["metric"] for m in body["measures"]}
    assert "row_count" in {m["metric"] for m in body["measures"]}


def test_a_changed_column_is_a_problem_of_its_step_with_its_incident(app_client, store_url):
    store = SentinelStore(store_url)
    for day in range(2):
        _run(store, day)
    frame = pd.DataFrame({"order_id": range(1000), "price": 1.5})
    found = observe_run(store, _contract(), period_end=T0 + timedelta(days=2), stages={"raw": frame})
    store.close()
    step = next(s for s in app_client.get("/api/health", params={"dataset": "orders", "stage": "raw"}).json()["steps"]
                if s["id"] == "raw")
    assert step["severity"] and step["incident_id"] in {i.incident_id for i in found}


def test_a_job_that_did_not_run_is_not_called_healthy(app_client, store_url):
    store = SentinelStore(store_url)
    signals = [OperationalSignals(job_name=j, status=JobStatus(s), started_at=T0, ended_at=T0)
               for j, s in (("load", "failed"), ("clean", "upstream_failed"), ("notify", "success"))]
    observe_run(store, _contract(), period_end=T0, signals=signals, stages={})
    store.close()
    assert {s["id"]: s["status"] for s in _flow(app_client)["stages"]} == {
        "load": "failed", "clean": "upstream_failed", "notify": "success"}
