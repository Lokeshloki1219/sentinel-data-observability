"""The store on both databases: a DuckDB file, and Postgres when SENTINEL_TEST_PG_URL is set
(e.g. postgresql://postgres:test@127.0.0.1:55432/postgres). Each Postgres test gets its own schema."""

from __future__ import annotations

import multiprocessing
import os
import threading
import time
import uuid
from datetime import timedelta

import pytest

from sentinel.action.executor import rows_not_kept
from sentinel.governance.approval import process_resolution
from sentinel.governance.audit import log_event, verify_audit_chain
from sentinel.observability.store import SentinelStore, copy_store
from sentinel.schemas import AuditEvent, DecisionType, IncidentStatus, ReasonCode, Resolution
from tests.test_airflow import BEFORE_BUILD, DBT, _Airflow, _observe, _ti, warehouse  # noqa: F401
from tests.test_run_scenarios import T0, contract, day, obs, sig

PG = os.getenv("SENTINEL_TEST_PG_URL", "")


def _schema(url: str, name: str, drop: bool = False) -> None:
    import psycopg
    with psycopg.connect(url, autocommit=True) as con:
        con.execute(f'DROP SCHEMA "{name}" CASCADE' if drop else f'CREATE SCHEMA "{name}"')


@pytest.fixture
def pg_url():
    if not PG:
        pytest.skip("set SENTINEL_TEST_PG_URL to run the Postgres cases")
    name = "t_" + uuid.uuid4().hex[:10]
    _schema(PG, name)
    yield f"{PG}{'&' if '?' in PG else '?'}options=-csearch_path%3D{name}"
    _schema(PG, name, drop=True)


@pytest.fixture(params=["duckdb", "postgres"])
def db(request, tmp_path):
    return str(tmp_path / "s.duckdb") if request.param == "duckdb" else request.getfixturevalue("pg_url")


@pytest.fixture
def store(db):
    s = SentinelStore(db)
    yield s
    s.close()


def test_runs_attempts_replays_and_probes(store):
    assert store.record_run("a", "ds", T0, delivery_id="d1")
    assert not store.record_run("a2", "ds", T0, delivery_id="d1")  # the same delivery again
    assert store.record_run("b", "ds", T0, delivery_id="d2")  # the next attempt of the period
    assert store.record_run("p", "ds", T0 + timedelta(days=1), probe=True)
    a, b, p = (store.get_run(r) for r in "abp")
    assert (a["attempt"], a["superseded"], b["attempt"], b["superseded"]) == (1, True, 2, False)
    assert p["attempt"] is None and b["period_end"].utcoffset() == timedelta(0)
    assert store.list_runs("ds") == ["b", "a"] and store.count_runs("ds") == 1
    assert store.previous_run("b") == "a" and store.has_period("ds", T0 - timedelta(days=1))
    assert store.datasets_by_latest_run() == ["ds"]


def test_signals_incidents_contracts_and_recovery(store, tmp_path):
    c = contract(tmp_path, "jobs")
    (inc,) = obs(store, c, 0, signals=[sig("load", "failed")])
    first = store.list_runs("jobs")[0]
    for d in (1, 2, 3):
        obs(store, c, d, signals=[sig("load")])
    assert store.get_incident(inc.incident_id).status == IncidentStatus.resolved
    assert [i.incident_id for i in store.get_incidents_with_run(first)] == [inc.incident_id]
    assert len(store.get_recent_ops("jobs")) == 4 and store.has_result_in([first], job="load")
    assert len(store.get_ops_history("jobs", "load", T0 + timedelta(days=4))) == 3  # the failure isn't a baseline
    assert store.get_run_contract(first).dataset == "jobs"
    assert store._fetchall("SELECT COUNT(*) FROM contract_versions")[0][0] == 1  # same contract, one version
    assert store.list_incidents()[0].incident_id == inc.incident_id


def test_paysim_metrics_and_kept_rows(store):
    runs = [day(store, d)[0] for d in range(3)]
    assert len(store.get_metrics_before("transactions", "raw_transactions", T0 + timedelta(days=400))) == 3
    assert store.max_run_day("transactions") == 2
    kept = store.run_stages(runs[0])["kept"]
    assert kept is (not store.pg)  # Postgres keeps no rows, so it offers no quarantine
    assert rows_not_kept(store, runs[0]) is store.pg
    store.mark_rows_not_kept(runs[1])
    assert store.run_stages(runs[1])["kept"] is False and store.run_stages(runs[1])["data"]


def test_audit_chain_and_streaks(store):
    for i in range(5):
        log_event(store, AuditEvent.anomaly_detected, detail={"n": i, "text": "100% done?"})
    assert verify_audit_chain(store) == (True, None)
    store.set_anomaly_streak("ds", "st", "m1", 2, "r1")
    store.set_anomaly_streak("ds", "st", "m1", 3, "r2")
    store.set_anomaly_streak("ds", "st", "m2", 1, "r2")
    assert store.get_anomaly_streaks("ds", "st") == {"m1": 3, "m2": 1}
    store.clear_anomaly_streaks("ds", "st", ["m2"])
    assert store.get_anomaly_streaks("ds", "st") == {"m2": 1}


def test_a_failed_statement_fails_the_whole_transaction(store):
    """A caught statement error used to be committed silently, losing the run (both databases)."""
    store.record_run("a", "ds", T0)
    with pytest.raises(RuntimeError, match="rolled back"):
        with store.transaction():
            store.record_run("b", "ds", T0 + timedelta(days=1))
            try:
                store._execute("SELECT CAST('x' AS INTEGER)")
            except Exception:
                pass  # e.g. the auto-resolution sweep logs and carries on
    assert store.get_run("b") is None and store.get_run("a")
    assert store.record_run("c", "ds", T0 + timedelta(days=2))  # the next transaction works


def test_same_incidents_on_both_databases(tmp_path, pg_url, warehouse):  # noqa: F811
    found = []
    for db in (str(tmp_path / "s.duckdb"), pg_url):
        s = SentinelStore(db)
        _observe(s, _Airflow(_ti("fetch_311_day", "success"), _ti("dbt_build", "failed", start=BEFORE_BUILD)),
                 DBT / "fail", warehouse)
        _observe(s, _Airflow(_ti("fetch_311_day", "failed", try_number=2), _ti("dbt_build", "upstream_failed",
                                                                             try_number=2, start=None)),
                 DBT / "fail", tmp_path / "not_read.duckdb")
        found.append(sorted((i.stage, a.metric) for i in s.list_incidents() for a in i.anomalies))
        s.close()
    assert found[0] == found[1] and found[0]


# ── Postgres only ───────────────────────────────────────────────────────────

def test_postgres_sets_up_its_tables_only_when_they_changed(pg_url, monkeypatch):
    SentinelStore(pg_url).close()
    calls = []
    monkeypatch.setattr(SentinelStore, "_setup", lambda self, ddl: calls.append(1))
    SentinelStore(pg_url).close()
    assert calls == []  # nothing changed: no DDL, no lock
    import psycopg
    with psycopg.connect(pg_url, autocommit=True) as con:  # as if set up by older statements
        con.execute("UPDATE sentinel_schema SET hash = 'older'")
    SentinelStore(pg_url).close()
    assert calls == [1]
    monkeypatch.undo()
    s = SentinelStore(pg_url)
    s.record_run("a", "ds", T0)  # a run recorded without stages
    s._execute("UPDATE sentinel_schema SET hash = 'older'")
    SentinelStore(pg_url).close()  # the setup runs again over it


def test_opening_postgres_does_not_wait_for_a_running_write(pg_url):
    writer = SentinelStore(pg_url)
    writer.record_run("a", "ds", T0)
    tx = writer.transaction()
    tx.__enter__()  # a run in progress: it holds the advisory lock and has written to runs
    writer.record_run("b", "ds", T0 + timedelta(days=1))
    seen = []
    t = threading.Thread(target=lambda: seen.append(SentinelStore(pg_url).list_runs("ds")), daemon=True)
    t.start()
    t.join(timeout=5)
    tx.__exit__(None, None, None)
    writer.close()
    assert seen == [["a"]]


def test_a_postgres_url_makes_no_folder(pg_url, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    SentinelStore(pg_url).close()
    assert list(tmp_path.iterdir()) == []


def test_a_wrong_password_fails_at_once_without_showing_it(pg_url):
    user_part = pg_url.split("://", 1)[1].split("@", 1)[0]  # user:password
    bad = pg_url.replace(user_part, user_part.split(":", 1)[0] + ":Wr0ngSecret", 1)
    started = time.monotonic()
    with pytest.raises(RuntimeError) as err:
        SentinelStore.open(bad, wait_seconds=30)
    assert time.monotonic() - started < 10
    assert "Wr0ngSecret" not in str(err.value) and "***" in str(err.value)


def test_a_sqlalchemy_style_url_opens_postgres(pg_url):
    s = SentinelStore(pg_url.replace("postgresql://", "postgresql+psycopg://", 1))  # as Airflow writes it
    assert s.pg and s.record_run("a", "ds", T0)
    s.close()


def test_another_scheme_is_refused_without_a_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="Unsupported store address") as err:
        SentinelStore("mysql://u:Secret1@db/sentinel")
    assert "Secret1" not in str(err.value) and list(tmp_path.iterdir()) == []


def test_keeping_rows_on_postgres_is_refused(pg_url, tmp_path):
    import pandas as pd
    s = SentinelStore(pg_url)
    with pytest.raises(ValueError, match="DuckDB"):
        obs(s, contract(tmp_path, "rows"), 0, stages={"orders": pd.DataFrame({"x": [1]})}, keep_rows=True)
    with pytest.raises(ValueError, match="DuckDB"):
        s.save_batch("orders", "r", pd.DataFrame({"x": [1]}))
    s.close()


def _writer(url: str, name: str, n: int) -> None:
    s = SentinelStore(url)
    for i in range(n):
        s.record_run(f"{name}-{i}", "ds", T0, delivery_id=f"{name}-{i}")
        log_event(s, AuditEvent.anomaly_detected, detail={"by": name, "i": i})
    s.close()


def test_two_processes_write_at_once(pg_url):
    SentinelStore(pg_url).close()
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_writer, args=(pg_url, name, 20)) for name in ("p1", "p2")]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=120)
        assert p.exitcode == 0
    s = SentinelStore(pg_url)
    rows = s._fetchall("SELECT attempt, seq FROM runs ORDER BY attempt")
    assert [a for a, _ in rows] == list(range(1, 41)) and len({q for _, q in rows}) == 40
    assert verify_audit_chain(s) == (True, None) and len(s.get_audit_chain()) == 40
    s.close()


def test_copy_a_duckdb_store_into_postgres(tmp_path, pg_url):
    src = str(tmp_path / "old.duckdb")
    s = SentinelStore(src)
    demo, _ = day(s, 0)  # the PaySim demo keeps its rows on DuckDB
    c = contract(tmp_path, "jobs")
    (inc,) = obs(s, c, 0, signals=[sig("load", "failed")])
    process_resolution(Resolution(incident_id=inc.incident_id, decision=DecisionType.snoozed,
                                  reason=ReasonCode.defer, decided_by="alice"), inc, s, None)
    assert s.run_stages(demo)["kept"]
    source_counts = {t: s._fetchall(f"SELECT COUNT(*) FROM {t}")[0][0]
                     for t in ("runs", "run_metrics", "ops_signals", "incidents", "audit_log", "resolution_log")}
    runs, incident = s.list_runs("jobs"), s.get_incident(inc.incident_id)
    s.close()

    counts = copy_store(src, pg_url)
    assert {t: counts[t] for t in source_counts} == source_counts
    t = SentinelStore(pg_url)
    assert verify_audit_chain(t) == (True, None)
    assert t.list_runs("jobs") == runs and t.get_incident(inc.incident_id) == incident
    assert t.run_stages(demo)["kept"] is False and rows_not_kept(t, demo)  # its rows stayed behind
    t.close()
    with pytest.raises(ValueError, match="empty store"):
        copy_store(src, pg_url)


def test_new_store_has_no_resolutions_table(store):
    assert not store._has_table("resolutions")


def test_old_store_keeps_resolutions_table(db):
    s = SentinelStore(db)
    s._execute("CREATE TABLE resolutions (incident_id VARCHAR NOT NULL PRIMARY KEY)")
    s.close()
    s = SentinelStore(db)
    assert s._has_table("resolutions")
    s.close()


def test_copy_store_batches_and_skips_resolutions(tmp_path, db, monkeypatch):
    s = SentinelStore(db)
    s._execute("CREATE TABLE resolutions (incident_id VARCHAR NOT NULL PRIMARY KEY)")
    s._execute("INSERT INTO resolutions VALUES ('old')")
    s._executemany("INSERT INTO run_metrics (run_id, dataset, stage, ts_run, data) VALUES (?, ?, ?, ?, ?)",
                   [[f"r{i}", "ds", "load", T0, "{}"] for i in range(2500)])
    s.close()
    calls = []
    real = SentinelStore._executemany
    monkeypatch.setattr(SentinelStore, "_executemany",
                        lambda self, sql, rows: (calls.append((sql, len(rows))), real(self, sql, rows))[1])
    dst = str(tmp_path / "copy.duckdb")
    counts = copy_store(db, dst)
    assert counts["run_metrics"] == 2500 and "resolutions" not in counts
    assert [n for sql, n in calls if "INTO run_metrics" in sql] == [1000, 1000, 500]
    t = SentinelStore(dst)
    assert t._fetchall("SELECT COUNT(*) FROM run_metrics")[0][0] == 2500 and not t._has_table("resolutions")
    t.close()


def test_copy_refuses_a_missing_file(tmp_path, db):
    with pytest.raises(ValueError, match="no such file"):
        copy_store(str(tmp_path / "typo.duckdb"), db)
    assert not (tmp_path / "typo.duckdb").exists()


def test_config_keeps_a_postgres_url_and_memory_in_home(monkeypatch):
    import importlib

    import sentinel.config as cfg
    try:
        for url in ("postgresql://u:p@db.example/sentinel", "postgresql+psycopg://u:p@db.example/sentinel"):
            monkeypatch.setenv("SENTINEL_DB_URL", url)
            fresh = importlib.reload(cfg).config
            assert fresh.DB_URL == url and fresh.CHROMA_DIR == fresh.HOME / "chroma_data"
    finally:
        monkeypatch.delenv("SENTINEL_DB_URL")
        importlib.reload(cfg)


def test_an_infinite_value_is_recorded_and_alerts(store):
    import pandas as pd

    from sentinel.schemas import IntentConfig
    c = IntentConfig(dataset="orders", owner="t", freshness_sla_minutes=0, key_columns=["amount"],
                     expected_ranges={"amount": {"min": 0, "max": 100}})
    good = {"orders": pd.DataFrame({"amount": [1.0, 2.0, 50.0]})}
    assert obs(store, c, 0, stages=good) == []
    (inc,) = obs(store, c, 1, stages={"orders": pd.DataFrame({"amount": [1.0, float("inf"), 50.0]})})
    assert [a.metric for a in inc.anomalies] == ["validity.amount"]
    for d in (2, 3, 4):
        assert obs(store, c, d, stages=good) == []
    assert store.get_incident(inc.incident_id).status == IncidentStatus.resolved
