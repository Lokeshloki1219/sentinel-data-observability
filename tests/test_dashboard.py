"""The dashboard on any dataset: an Airflow + dbt one and the PaySim demo, rendered headless."""

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from sentinel.dashboard import app
from sentinel.observability.store import SentinelStore
from tests.test_airflow import BEFORE_BUILD, DAY_END, DBT, _Airflow, _observe, _ti, warehouse  # noqa: F401

APP = str(Path(app.__file__))
EARLY = "2026-12-01T05:00:00+00:00"


@pytest.fixture
def two_runs(tmp_path, warehouse):  # noqa: F811
    """A PaySim run, then two Airflow runs of nyc311_dbt: a build with a failing dbt test, then a
    re-run whose fetch failed, so dbt never ran (signals, no metrics)."""
    path = str(tmp_path / "s.duckdb")
    store = SentinelStore(path)
    store.record_run("t1", "transactions", DAY_END, source={"kind": "demo", "day": 0})
    built = _Airflow(_ti("fetch_311_day", "success", start=EARLY), _ti("dbt_build", "failed", start=BEFORE_BUILD))
    _observe(store, built, DBT / "fail", warehouse)
    failed = _Airflow(_ti("fetch_311_day", "failed", try_number=2, start=EARLY),
                      _ti("dbt_build", "upstream_failed", try_number=2, start=None))
    _observe(store, failed, DBT / "fail", tmp_path / "not_read.duckdb")
    yield store, path
    store.close()


def _render(path, monkeypatch, tmp_path, dataset=None):
    from sentinel.config import config
    monkeypatch.setattr(config, "DB_URL", path)
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_path / "chroma")
    monkeypatch.setenv("AIRFLOW_UI_URL", "http://localhost:8080")
    at = AppTest.from_file(APP, default_timeout=60).run()
    if dataset:
        at.selectbox(key="sidebar_dataset").set_value(dataset).run()
    assert not at.exception
    return at


def _cells(at):
    return {str(v) for df in at.dataframe for v in df.value.to_numpy().ravel()}


def test_an_airflow_dataset_shows_its_runs_jobs_tests_and_failed_fetch(two_runs, monkeypatch, tmp_path):
    store, path = two_runs
    store.close()
    at = _render(path, monkeypatch, tmp_path)
    assert at.selectbox(key="sidebar_dataset").value == "nyc311_dbt"  # the newest run's dataset
    picker = at.selectbox(key="flow_pick_run_nyc311_dbt")
    assert len(picker.options) == 2 and "attempt 2" in picker.options[0]  # the failed fetch is listed
    cells = _cells(at)
    assert {"fetch_311_day", "failed", "unique_stg_requests_unique_key"} <= cells
    assert not any(b.key == "flow_run" for b in at.button)  # "Run a batch" is the PaySim demo's


def test_the_demo_dataset_keeps_its_batch_button(two_runs, monkeypatch, tmp_path):
    store, path = two_runs
    store.close()
    at = _render(path, monkeypatch, tmp_path, dataset="transactions")
    assert any(b.key == "flow_run" for b in at.button)


def test_the_flow_draws_jobs_in_the_order_they_ran(two_runs):
    store, _ = two_runs
    newest = store.list_runs("nyc311_dbt")[0]
    assert app._flow_order(store, newest) == ["fetch_311_day", "dbt_build"]  # dbt_build never started


def test_airflow_links_are_encoded_and_point_at_the_stages_task():
    run = {"source": {"kind": "airflow", "dag_id": "nyc311", "dag_run_id": "scheduled__2026-12-09T05:00:00+00:00",
                      "dbt_task_id": "dbt_build", "tasks": ["dbt_build", "fetch_311_day"]}}
    links = app.airflow_links(run, "stg_requests", {"stg_requests", "dbt_build"}, "http://localhost:8080/")
    assert links == [
        ("Open DAG run in Airflow",
         "http://localhost:8080/dags/nyc311/runs/scheduled__2026-12-09T05%3A00%3A00%2B00%3A00"),
        ("Open task dbt_build",
         "http://localhost:8080/dags/nyc311/runs/scheduled__2026-12-09T05%3A00%3A00%2B00%3A00/tasks/dbt_build")]
    assert app.airflow_links({"source": {"kind": "demo"}}, "x", set(), "http://a") == []
    old = {"source": {k: v for k, v in run["source"].items() if k != "tasks"}}  # recorded before task ids were kept
    labels = [label for label, _ in app.airflow_links(old, "stg_requests", set(), "http://a")]
    assert labels == ["Open DAG run in Airflow"]


def test_a_store_that_cannot_open_shows_its_error_not_busy(monkeypatch, tmp_path):
    """Only DuckDB's one-writer lock means "recording a run"; a wrong address or password must show."""
    from sentinel.config import config
    pytest.importorskip("psycopg")
    # port 1: nothing listens there
    monkeypatch.setattr(config, "DB_URL", "postgresql://u:Secret1@127.0.0.1:1/sentinel?connect_timeout=2")
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_path / "chroma")
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not any("recording a run" in i.value for i in at.info)
    assert at.exception and "Cannot open Sentinel DB" in at.exception[0].message
    assert "Secret1" not in at.exception[0].message


def test_llm_text_is_never_rendered_as_markdown(monkeypatch, tmp_path):
    """LLM text comes from pipeline data: a crafted value must not become a live link or image."""
    from datetime import datetime, timezone

    from sentinel.schemas import Incident
    from tests.test_audit_fixes import _anom, _good_report

    path = str(tmp_path / "s.duckdb")
    store = SentinelStore(path)
    store.record_run("t1", "transactions", DAY_END, source={"kind": "demo", "day": 0})
    bad = "fine\n\n[click](http://evil.example) ![x](http://evil.example/p.png)"
    report = _good_report()
    report.likely_root_cause = bad
    report.evidence = [bad]
    report.suggested_action.rationale = bad
    store.save_incident(Incident(incident_id="i1", created_at=datetime.now(timezone.utc), dataset="transactions",
                                 stage="raw_transactions", run_id="t1", anomalies=[_anom(4.0)], report=report))
    store.close()
    at = _render(path, monkeypatch, tmp_path)
    shown = [e.value for e in [*at.markdown, *at.caption] if "evil.example" in str(e.value)]
    assert len(shown) == 3  # root cause, rationale, evidence
    for value in shown:  # inside an HTML block that no blank line can end, so Markdown never parses it
        assert value.startswith("<div") and "\n" not in value


def test_a_click_on_a_page_from_before_someone_elses_decision_changes_nothing(monkeypatch, tmp_path):
    from datetime import datetime, timezone

    from sentinel.governance.decisions import decide
    from sentinel.schemas import DecisionType, Incident, ReasonCode
    from tests.test_audit_fixes import _anom

    path = str(tmp_path / "s.duckdb")
    with contextlib.closing(SentinelStore(path)) as store:
        store.record_run("t1", "transactions", DAY_END, source={"kind": "demo", "day": 0})
        store.save_incident(Incident(incident_id="i1", created_at=datetime.now(timezone.utc), dataset="transactions",
                                     stage="raw_transactions", run_id="t1", anomalies=[_anom(4.0)]))
    at = _render(path, monkeypatch, tmp_path)
    at.text_input(key="operator_name").set_value("bob").run()
    snooze = next(b.key for b in at.button if b.key.endswith("_snooze"))
    with contextlib.closing(SentinelStore(path)) as store:  # the incident stays open, as bob's page shows it
        decide("i1", DecisionType.rejected, ReasonCode.wrong_diagnosis, operator="ana", expected_status="open",
               store=store, memory_store=None)
    at.button(key=snooze).click().run()
    assert any("in the meantime" in w.value for w in at.warning)
    at.button(key=snooze).click().run()  # now drawn with ana's decision: bob's goes ahead
    with contextlib.closing(SentinelStore(path)) as store:
        assert [r.decided_by for r in store.get_resolutions("i1")] == ["ana", "bob"]


def test_an_open_incident_older_than_the_newest_500_is_still_listed(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone

    from sentinel.schemas import Incident
    path = str(tmp_path / "s.duckdb")
    store = SentinelStore(path)
    store.record_run("r", "transactions", DAY_END)
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with store.transaction():
        for n in range(501):
            store.save_incident(Incident(incident_id=f"i{n}", created_at=t0 + timedelta(minutes=n),
                                         dataset="transactions", stage="enriched", run_id="r",
                                         status="resolved" if n else "open"))
    store.close()
    at = _render(path, monkeypatch, tmp_path)
    assert any("Incidents (1)" in t.label for t in at.tabs)
