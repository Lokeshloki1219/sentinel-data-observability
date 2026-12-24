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
    CheckType,
    DecisionType,
    ExpectedVolume,
    Incident,
    IncidentStatus,
    IntentConfig,
    ReasonCode,
    ReasoningOutput,
    Resolution,
    RunMetrics,
    SeverityLevel,
    SuggestedAction,
)
from sentinel.web.storeaccess import STORE_LOCK
from tests.test_airflow import BEFORE_BUILD, DAY_END, DBT, _Airflow, _ti, warehouse  # noqa: F401
from tests.test_airflow import _observe as _airflow_observe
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
        "by_hand": (IncidentStatus.acknowledged_manual, "medium", t0),  # watched until clean runs, like a fix
        "done": (IncidentStatus.resolved, "critical", t0),
    }
    with _Store(store_url) as store:
        def rated(sev):
            return {"anomalies": [a.model_copy(update={"severity_hint": SeverityLevel(sev)}) for a in base.anomalies],
                    "report": _report(sev)}
        store.update_incident(base.model_copy(update={"status": IncidentStatus.resolved, **rated("low")}))
        for iid, (status, sev, at) in made.items():
            store.save_incident(base.model_copy(update={"incident_id": iid, "status": status, "created_at": at,
                                                        **rated(sev)}))
    body = app_client.get("/api/incidents", params={"dataset": "transactions"}).json()
    assert [r["id"] for r in body["rows"]] == ["crit_new", "crit_old", "low_new"]
    assert body["header"] == {"needs_attention": 3, "critical": 2, "confirming": 2, "runs": 7,
                              "audit_intact": True, "unchained": 0}
    assert body["elsewhere"] == 0
    row = body["rows"][0]
    assert row["short_id"] == "crit_new"[:8] and row["severity"] == "critical" and row["last_decision"] is None
    confirming = app_client.get("/api/incidents", params={"dataset": "transactions", "view": "confirming"}).json()
    assert [r["id"] for r in confirming["rows"]] == ["acted", "by_hand"]
    closed = app_client.get("/api/incidents", params={"view": "closed", "severity": "critical"}).json()
    assert [r["id"] for r in closed["rows"]] == ["done"]


def test_the_list_sends_the_selected_incident_once_it_leaves_the_view(app_client, seeded, store_url):
    # The open incident stays on screen after a decision; it needs its new status, not the old one.
    inc, _ = seeded
    with _Store(store_url) as store:
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.acknowledged_manual}))
    body = app_client.get("/api/incidents", params={"view": "attention", "keep": inc.incident_id}).json()
    assert inc.incident_id not in [r["id"] for r in body["rows"]]
    assert body["kept"]["id"] == inc.incident_id and body["kept"]["status"] == "acknowledged_manual"
    assert app_client.get("/api/incidents", params={"view": "attention"}).json()["kept"] is None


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


def test_flow_names_the_demos_stages_as_every_other_page_does(app_client, seeded):
    inc, _ = seeded
    stages = app_client.get("/api/flow", params={"run_id": inc.run_id}).json()["stages"]
    assert [s["label"] for s in stages] == ["raw_transactions", "cleaned_typed", "enriched", "fraud_scoring_features"]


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
    assert body["report_state"] == "present"
    assert body["severity"] == "critical"  # the rules': the report says only "high"
    assert body["decidable"] is True and body["can_undo"] is False and inc.stage in body["targets"]
    assert "incident_created" in [t["event"] for t in body["timeline"]]
    assert all("metric_series" in a for a in body["anomalies"])
    assert body["probe"] is False
    assert body["terms"] == {"clean_runs": 3, "snooze_hours": 24, "mute_days": 30, "mute_margin": 1.5}
    assert app_client.get("/api/incidents/nope").status_code == 404


def test_options_for_another_stage_of_the_run(app_client, seeded):
    inc, _ = seeded
    url = f"/api/incidents/{inc.incident_id}/options"
    other = next(t for t in app_client.get(f"/api/incidents/{inc.incident_id}").json()["targets"] if t != inc.stage)
    found = app_client.get(url, params={"target": other}).json()
    assert {o["target"] for o in found} == {other}
    assert "gate" in next(o for o in found if o["action"] == "rerun_job")
    refused = app_client.get(url, params={"target": "not_a_stage"}).json()
    assert refused and all("refused" in o for o in refused)
    assert app_client.get("/api/incidents/nope/options", params={"target": other}).status_code == 404


def test_an_open_incident_older_than_the_newest_500_is_still_listed(app_client, store_url):
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    with _Store(store_url) as store, store.transaction():
        for n in range(502):
            store.save_incident(Incident(incident_id=f"i{n}", created_at=t0 + timedelta(minutes=n), dataset="d",
                                         stage="s", run_id="r", status="resolved" if n else "open"))
    for view in ("attention", "all"):
        body = app_client.get("/api/incidents", params={"view": view}).json()
        assert body["rows"][0]["id"] == "i0" and body["header"]["needs_attention"] == 1
    assert body["truncated"] is True and len(body["rows"]) == 501


def test_an_airflow_run_shows_its_jobs_failed_tests_and_links(app_client, store_url, tmp_path, warehouse,  # noqa: F811
                                                              monkeypatch):
    """A dbt build with a failing test, then a re-run whose fetch failed, so dbt never ran."""
    monkeypatch.setenv("AIRFLOW_UI_URL", "http://localhost:8080")
    early = "2026-12-01T05:00:00+00:00"
    with _Store(store_url) as store:
        store.record_run("t1", "transactions", DAY_END, source={"kind": "demo", "day": 0})
        built = _Airflow(_ti("fetch_311_day", "success", start=early), _ti("dbt_build", "failed", start=BEFORE_BUILD))
        _airflow_observe(store, built, DBT / "fail", warehouse)
        failed = _Airflow(_ti("fetch_311_day", "failed", try_number=2, start=early),
                          _ti("dbt_build", "upstream_failed", try_number=2, start=None))
        _airflow_observe(store, failed, DBT / "fail", tmp_path / "not_read.duckdb")
        first = next(i for i in store.list_incidents(10) if store.get_check_results(i.run_id))
        assert views.flow_order(store, store.list_runs("nyc311_dbt")[0]) == ["fetch_311_day", "dbt_build"]
    assert app_client.get("/api/datasets").json()[0]["dataset"] == "nyc311_dbt"  # the newest run's dataset
    runs = app_client.get("/api/runs", params={"dataset": "nyc311_dbt"}).json()
    assert [r["attempt"] for r in runs] == [2, 1]  # the failed fetch is listed
    run = app_client.get(f"/api/incidents/{first.incident_id}").json()["run"]
    assert run["source"] == "airflow" and {j["job"] for j in run["jobs"]} >= {"fetch_311_day", "dbt_build"}
    assert "unique_stg_requests_unique_key" in {c["test"] for c in run["checks_not_passing"]}
    assert run["links"][0]["url"].startswith("http://localhost:8080/dags/")


def test_airflow_links_are_encoded_and_point_at_the_stages_task():
    run = {"source": {"kind": "airflow", "dag_id": "nyc311", "dag_run_id": "scheduled__2026-12-09T05:00:00+00:00",
                      "dbt_task_id": "dbt_build", "tasks": ["dbt_build", "fetch_311_day"]}}
    links = views.airflow_links(run, "stg_requests", {"stg_requests", "dbt_build"}, "http://localhost:8080/")
    assert links == [
        ("Open DAG run in Airflow",
         "http://localhost:8080/dags/nyc311/runs/scheduled__2026-12-09T05%3A00%3A00%2B00%3A00"),
        ("Open task dbt_build",
         "http://localhost:8080/dags/nyc311/runs/scheduled__2026-12-09T05%3A00%3A00%2B00%3A00/tasks/dbt_build")]
    assert views.airflow_links({"source": {"kind": "demo"}}, "x", set(), "http://a") == []
    old = {"source": {k: v for k, v in run["source"].items() if k != "tasks"}}  # recorded before task ids were kept
    labels = [label for label, _ in views.airflow_links(old, "stg_requests", set(), "http://a")]
    assert labels == ["Open DAG run in Airflow"]


def test_a_store_that_cannot_open_is_an_error_not_busy(make_client, caplog):
    """Only a store in use answers "busy"; a wrong address or password must not look like one."""
    pytest.importorskip("psycopg")
    from fastapi.testclient import TestClient
    client = make_client(db_url="postgresql://u:Secret1@127.0.0.1:1/sentinel?connect_timeout=2")  # nothing listens
    client.cookies.set(client.app.state.cookie_name, client.app.state.accounts.new_session(None, "link"))
    quiet = TestClient(client.app, base_url="http://localhost", cookies=client.cookies, raise_server_exceptions=False)
    answer = quiet.get("/api/incidents")
    assert answer.status_code == 500 and "busy" not in answer.text and "Secret1" not in answer.text + caplog.text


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


def _decide_at(store, inc, decision, at):
    store.save_resolution(Resolution(incident_id=inc.incident_id, decision=decision, decided_by="ann", decided_at=at))


def _back(app_client, inc):
    row = next(r for r in app_client.get("/api/incidents", params={"view": "all"}).json()["rows"]
               if r["id"] == inc.incident_id)
    events = app_client.get(f"/api/incidents/{inc.incident_id}").json()["timeline"]
    return row["resurfaced_at"], [e for e in events if e["event"] == "resurfaced"], events


def test_an_expired_snooze_resurfaces_in_the_row_and_the_timeline(app_client, seeded, store_url):
    inc, _ = seeded
    ended = datetime.now(timezone.utc) - timedelta(hours=1)
    with _Store(store_url) as store:
        _decide_at(store, inc, DecisionType.snoozed, ended - timedelta(hours=24))
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.snoozed, "snoozed_until": ended}))
    at, found, events = _back(app_client, inc)
    assert datetime.fromisoformat(at) == ended and len(found) == 1
    assert datetime.fromisoformat(found[0]["at"]) == ended
    assert [e["at"] for e in events] == sorted(e["at"] for e in events)
    with _Store(store_url) as store:  # still snoozed: nothing came back yet
        later = datetime.now(timezone.utc) + timedelta(hours=3)
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.snoozed, "snoozed_until": later}))
    assert _back(app_client, inc)[:2] == (None, [])


def test_resurfacing_survives_a_later_approval(app_client, seeded, store_url):
    inc, _ = seeded
    ended = datetime.now(timezone.utc) - timedelta(hours=2)
    with _Store(store_url) as store:
        _decide_at(store, inc, DecisionType.snoozed, ended - timedelta(hours=24))
        _decide_at(store, inc, DecisionType.approved, ended + timedelta(hours=1))
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.resolved, "snoozed_until": ended}))
    at, found, _ = _back(app_client, inc)
    assert datetime.fromisoformat(at) == ended and len(found) == 1


def test_approval_during_the_snooze_means_it_never_came_back(app_client, seeded, store_url):
    inc, _ = seeded
    start = datetime.now(timezone.utc) - timedelta(hours=30)
    with _Store(store_url) as store:
        _decide_at(store, inc, DecisionType.snoozed, start)
        _decide_at(store, inc, DecisionType.approved, start + timedelta(hours=2))
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.resolved,
                                                     "snoozed_until": start + timedelta(hours=24)}))
    assert _back(app_client, inc)[:2] == (None, [])


def test_an_earlier_snooze_expires_at_its_decision_plus_the_snooze_hours(app_client, seeded, store_url):
    inc, _ = seeded
    first = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=100)
    with _Store(store_url) as store:
        _decide_at(store, inc, DecisionType.snoozed, first)
        _decide_at(store, inc, DecisionType.snoozed, first + timedelta(hours=config.SNOOZE_HOURS + 1))
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.snoozed,
                                                     "snoozed_until": datetime.now(timezone.utc) + timedelta(hours=9)}))
    at, found, _ = _back(app_client, inc)
    assert len(found) == 1 and datetime.fromisoformat(found[0]["at"]) == first + timedelta(hours=config.SNOOZE_HOURS)
    assert datetime.fromisoformat(at) == datetime.fromisoformat(found[0]["at"])  # the latest one that ran out


def test_a_naive_snooze_time_works(app_client, seeded, store_url):
    inc, _ = seeded
    ended = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None, microsecond=0)
    with _Store(store_url) as store:
        _decide_at(store, inc, DecisionType.snoozed, ended - timedelta(hours=24))
        store.update_incident(inc.model_copy(update={"status": IncidentStatus.snoozed, "snoozed_until": ended}))
    assert _back(app_client, inc)[0] is not None


def _anomaly(check, metric, stage="load", observed=1, expected=2):
    return Anomaly(anomaly_id="a", run_id="r", dataset="d", stage=stage, metric=metric, check_type=check,
                   observed=observed, expected=expected, deviation=1.0, severity_hint=SeverityLevel.high,
                   detected_at=datetime.now(timezone.utc))


@pytest.mark.parametrize("check, metric, words", [
    (CheckType.volume, "row_count", "row count on load is outside its normal range"),
    (CheckType.freshness, "freshness_minutes", "load data is older than expected"),
    (CheckType.schema, "schema", "schema of load changed"),
    (CheckType.null_rate, "null_rate.amount", "amount on load has more nulls than usual"),
    (CheckType.distribution, "mean_range.amount", "values of amount on load shifted"),
    (CheckType.validity, "row_rule.positive", "positive on load has values outside the allowed range"),
    (CheckType.uniqueness, "uniqueness.duplicate_rate", "load has duplicate rows"),
    (CheckType.operational, "job.oom", "job load had a problem: OOM"),
    (CheckType.external, "external.not_null_id", "check not null id failed on load"),
])
def test_the_sentence_reads_plainly_for_each_check(check, metric, words):
    inc = Incident(incident_id="i", created_at=datetime.now(timezone.utc), dataset="d", stage="load", run_id="r",
                   anomalies=[_anomaly(check, metric), _anomaly(check, metric)])
    out = views.sentence(inc)
    assert words.lower() in out.lower() and out.endswith("and 1 more")
    assert views.sentence(inc.model_copy(update={"anomalies": []})) == "No signals recorded on load"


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


def test_a_writing_report_says_when_it_stops_waiting(app_client, seeded, store_url, monkeypatch):
    inc, _ = seeded
    monkeypatch.setattr("sentinel.web.api_read.provider_configured", lambda: True)
    now = datetime.now(timezone.utc)
    fresh = [a.model_copy(update={"detected_at": now}) for a in inc.anomalies]
    with _Store(store_url) as store:
        store.update_incident(inc.model_copy(update={"report": None, "anomalies": fresh}))
    body = app_client.get(f"/api/incidents/{inc.incident_id}").json()
    assert body["report_state"] == "writing" and body["sentence"]
    assert datetime.fromisoformat(body["report_due_at"]) == fresh[0].detected_at + views.REPORT_WAIT


@pytest.mark.parametrize(("provider", "key", "own", "expected"), [
    ("claude", "", "", False), ("claude", "k", "", True), ("claude", "", "own", True),
    ("gemini", "", "", False), ("ollama", "", "", True), ("vllm", "", "", True),
])
def test_provider_configured_follows_the_key_rule_of_the_ai_settings_page(monkeypatch, provider, key, own, expected):
    from sentinel.reasoning import ping
    from sentinel.web import api_read
    for cfg in {id(c): c for c in (ping.config, api_read.config)}.values():  # other tests may reload the module
        monkeypatch.setattr(cfg, "LLM_PROVIDER", provider)
        monkeypatch.setattr(cfg, "LLM_API_KEY", key)
        monkeypatch.setattr(cfg, "ANTHROPIC_API_KEY", own)
        monkeypatch.setattr(cfg, "GEMINI_API_KEY", own)
    monkeypatch.setattr("sentinel.reasoning.reporter.make_reporter", lambda: object())  # the SDK is not what is tested
    api_read.provider_configured.cache_clear()
    try:
        assert api_read.provider_configured() is expected
    finally:
        api_read.provider_configured.cache_clear()


def test_list_rows_carry_the_detection_time_not_only_the_run_period(app_client, seeded):
    inc, _ = seeded
    (row,) = [r for r in app_client.get("/api/incidents").json()["rows"] if r["id"] == inc.incident_id]
    assert row["detected_at"] != row["created_at"]  # the seeded run period is synthetic


def test_health_names_the_metrics_that_were_flagged(app_client, seeded):
    inc, run_id = seeded
    stage = inc.anomalies[0].stage
    health = app_client.get("/api/health", params={"dataset": inc.dataset, "stage": stage}).json()
    flagged = [m for m in health["metrics"] if m["run_id"] == run_id][0]["flagged_metrics"]
    assert flagged == sorted({a.metric for a in inc.anomalies if a.stage == stage})
    assert all(not m["flagged_metrics"] for m in health["metrics"] if m["run_id"] != run_id)


def test_openai_key_counts_only_for_api_openai_com(monkeypatch):
    from sentinel.reasoning import ping
    config = ping.config  # the object key_set reads, even if another test reloaded sentinel.config
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "LLM_BASE_URL", "")
    monkeypatch.setattr(ping, "BASE_URLS", {"openai": ""})
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert ping.key_set() is True
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://gateway.example/v1")
    assert ping.key_set() is False


@pytest.mark.parametrize("suggested, first", [
    (None, "rerun_job"), ("manual", "quarantine_batch"), ("rerun_job", "rerun_job")])
def test_a_rerun_the_report_did_not_suggest_is_not_offered_first(app_client, seeded, store_url, suggested, first):
    inc, _ = seeded  # the page shows the first option before anyone chooses
    with _Store(store_url) as store:
        report = _report(action=ActionType(suggested), target=inc.stage) if suggested else None
        store.update_incident(store.get_incident(inc.incident_id).model_copy(update={"report": report}))
    options = app_client.get(f"/api/incidents/{inc.incident_id}").json()["options"]
    assert options[0]["action"] == first and {"rerun_job", "quarantine_batch"} <= {o["action"] for o in options}
