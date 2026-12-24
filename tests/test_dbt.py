"""The dbt adapter, on the output of two real `dbt build`s of examples/nyc311_airflow_dbt/dbt.

tests/fixtures/dbt/pass: a clean build. tests/fixtures/dbt/fail: the same project plus a broken
model, a duplicate key (the unique test fails, so requests_by_borough is skipped) and a failing
on-run-end hook. tests/fixtures/dbt/extra: unit tests, a versioned model and a model
with its own schema and alias. All were built with dbt-core 1.12.8 + dbt-duckdb 1.11.1 and trimmed to the keys
Sentinel reads.
"""

from datetime import date, timedelta, timezone
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from sentinel import cli
from sentinel.integrations.dbt import load_dbt_run, observe_dbt
from sentinel.integrations.warehouses import Relation
from sentinel.observability.store import SentinelStore
from sentinel.pipeline.real_sources import day_end_utc
from sentinel.schemas import CheckStatus, IntentConfig, JobStatus

FIXTURES = Path(__file__).parent / "fixtures" / "dbt"
DAY_END = day_end_utc(date(2026, 12, 1))
INTENT = IntentConfig(dataset="nyc311_dbt", owner="t")


@pytest.fixture
def warehouse(tmp_path):
    """The two model tables, as a build of 2026-12-01 leaves them."""
    path = tmp_path / "warehouse.duckdb"
    rows = pd.DataFrame({"unique_key": [str(i) for i in range(30)], "borough": ["QUEENS", "BRONX"] * 15,
                         "created_date": pd.Timestamp("2026-12-01 10:00")})
    con = duckdb.connect(str(path))
    con.register("rows", rows)
    con.execute("CREATE TABLE stg_requests AS SELECT * FROM rows")
    con.execute("CREATE TABLE requests_by_borough AS SELECT borough, count(*) AS requests FROM rows GROUP BY 1")
    con.close()
    return path


def _metrics(incidents):
    return {(a.stage, a.metric) for i in incidents for a in i.anomalies}


def test_a_build_becomes_job_signals_checks_and_the_tables_of_models_that_built():
    run = load_dbt_run(FIXTURES / "fail")
    jobs = {s.job_name: s for s in run.signals}
    assert {n: s.status for n, s in jobs.items()} == {
        "broken": JobStatus.failed, "stg_requests": JobStatus.success,
        "requests_by_borough": JobStatus.upstream_failed,     # skipped after its upstream test failed
        "nyc311-on-run-end-0": JobStatus.failed}              # hooks are jobs too
    assert jobs["requests_by_borough"].upstream_jobs == ["stg_requests"]
    # failed and skipped models aren't read
    assert run.tables == {"stg_requests": Relation("main", "stg_requests", '"warehouse"."main"."stg_requests"')}
    checks = {c.name: c for c in run.checks}
    assert checks["unique_stg_requests_unique_key"].status == CheckStatus.fail
    assert checks["unique_stg_requests_unique_key"].stage == "stg_requests"
    assert "Got 1 result" in checks["unique_stg_requests_unique_key"].message
    assert load_dbt_run(FIXTURES / "pass").tables == {
        "stg_requests": Relation("main", "stg_requests", '"warehouse"."main"."stg_requests"'),
        "requests_by_borough": Relation("main", "requests_by_borough", '"warehouse"."main"."requests_by_borough"')}


def test_a_failed_build_opens_one_incident_and_observing_it_again_does_nothing(warehouse):
    store = SentinelStore(":memory:")
    incidents = observe_dbt(store, INTENT, FIXTURES / "fail", warehouse, period_end=DAY_END, dbt_exit=1)
    assert len(incidents) == 1
    assert {("stg_requests", "external.unique_stg_requests_unique_key"),
            ("broken", "operational.job_failed"),
            ("requests_by_borough", "operational.upstream_failed"),
            ("nyc311-on-run-end-0", "operational.job_failed")} <= _metrics(incidents)
    assert observe_dbt(store, INTENT, FIXTURES / "fail", warehouse, period_end=DAY_END, dbt_exit=1) == []
    assert store.count_runs("nyc311_dbt") == 1


def test_a_clean_build_reads_every_model_table(warehouse):
    store = SentinelStore(":memory:")
    observe_dbt(store, INTENT, FIXTURES / "pass", warehouse, period_end=DAY_END, dbt_exit=0)
    run_id = store.list_runs("nyc311_dbt", 1)[0]
    assert store.run_stages(run_id)["data"] == ["stg_requests", "requests_by_borough"]
    assert store.get_run(run_id)["delivery_id"] == load_dbt_run(FIXTURES / "pass").invocation_id


def test_unit_tests_model_versions_and_custom_schemas_keep_their_own_names(tmp_path):
    # A real build with two unit tests on one model, a model in two versions, and a model with its
    # own schema and alias: each name must be distinct, or observe_run refuses the whole build.
    run = load_dbt_run(FIXTURES / "extra")
    checks = {c.name: c.stage for c in run.checks}
    # dbt keeps unit test names apart only per model, so each is named after its model too.
    assert (checks["requests_by_borough.counts_one_borough"] == checks["requests_by_borough.counts_two_boroughs"]
            == "requests_by_borough")
    assert {"counts_v1", "counts_v2", "borough_dim"} <= {s.job_name for s in run.signals}
    assert run.tables["borough_dim"] == Relation("main_marts", "boroughs", '"warehouse"."main_marts"."boroughs"')
    path = tmp_path / "warehouse.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA main_marts")
    for table in ("stg_requests", "requests_by_borough", "counts_v1", "counts_v2", "main_marts.boroughs"):
        con.execute(f"CREATE TABLE {table} AS SELECT 'QUEENS' AS borough")
    con.close()
    store = SentinelStore(":memory:")
    observe_dbt(store, INTENT, FIXTURES / "extra", path, period_end=DAY_END, dbt_exit=0)
    run_id = store.list_runs("nyc311_dbt", 1)[0]
    assert set(store.run_stages(run_id)["data"]) == {"stg_requests", "borough_dim", "counts_v1", "counts_v2",
                                                     "requests_by_borough"}


def test_the_same_build_at_the_same_moment_in_another_offset_is_not_another_period(warehouse):
    store = SentinelStore(":memory:")
    observe_dbt(store, INTENT, FIXTURES / "pass", warehouse, period_end=DAY_END, dbt_exit=0)
    new_york = DAY_END.astimezone(timezone(timedelta(hours=-5)))
    assert not store.delivered_elsewhere("nyc311_dbt", load_dbt_run(FIXTURES / "pass").invocation_id, new_york)
    with pytest.raises(ValueError, match="timezone-aware"):  # a local clock read as UTC would shift the cutoff
        observe_dbt(store, INTENT, FIXTURES / "pass", warehouse, period_end=DAY_END,
                    not_before=DAY_END.replace(tzinfo=None))


@pytest.mark.parametrize("case", ["dbt_exit_2", "no_results_yet", "older_than_the_build",
                                  "rebuild_of_an_observed_day", "invocation_of_another_day"])
def test_results_left_by_a_previous_build_are_not_read(case, warehouse, tmp_path):
    store = SentinelStore(":memory:")
    kw = {"period_end": DAY_END, "dbt_exit": 1}
    target = FIXTURES / "fail"
    if case == "dbt_exit_2":  # a parse error: dbt writes no results and leaves the old ones
        kw["dbt_exit"] = 2
    elif case == "no_results_yet":  # dbt never got far enough to write any, and no exit code was passed
        target, kw = tmp_path / "target", {"period_end": DAY_END}
    elif case in ("older_than_the_build", "rebuild_of_an_observed_day"):
        if case == "rebuild_of_an_observed_day":  # the old build is recorded for this same day
            observe_dbt(store, INTENT, FIXTURES / "fail", warehouse, period_end=DAY_END, dbt_exit=1)
        kw = {"period_end": DAY_END, "not_before": load_dbt_run(FIXTURES / "fail").generated_at + timedelta(seconds=1)}
    else:  # yesterday's build, observed again for today
        observe_dbt(store, INTENT, FIXTURES / "fail", warehouse, period_end=DAY_END - timedelta(days=1), dbt_exit=1)
    nowhere = tmp_path / "not_read.duckdb"  # reading a table here would fail
    incidents = observe_dbt(store, INTENT, target, nowhere, **kw)
    assert _metrics(incidents) == {("dbt", "operational.job_failed")}
    assert not nowhere.exists()


def test_observe_dbt_command_takes_the_day_in_the_contracts_time_zone(warehouse, tmp_path, monkeypatch, capsys):
    import sentinel.memory.store as memory
    from sentinel.config import config

    db = tmp_path / "sentinel.duckdb"
    monkeypatch.setattr(config, "DB_URL", str(db))
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "")
    monkeypatch.setattr(memory, "chromadb", None)
    contract = tmp_path / "nyc311_dbt.yaml"
    contract.write_text("dataset: nyc311_dbt\nowner: t\nweekend_baseline_tz: America/New_York\n", encoding="utf-8")
    args = ["observe-dbt", "--contract", str(contract), "--warehouse", str(warehouse),
            "--target", str(FIXTURES / "pass")]
    assert cli.main([*args, "--day", "2026-12-01", "--dbt-exit", "0"]) == 0
    assert "nyc311_dbt at 2026-12-02T05:00:00+00:00" in capsys.readouterr().err
    store = SentinelStore(str(db))
    assert store.get_run(store.list_runs("nyc311_dbt", 1)[0])["period_end"] == DAY_END
    store.con.close()
    with pytest.raises(SystemExit):  # a time without an offset is ambiguous
        cli.main([*args, "--period-end", "2026-12-02T00:00:00"])


def test_observe_dbt_command_reads_the_warehouse_from_the_environment(warehouse, tmp_path, monkeypatch):
    """A URL with a password stays off the command line (shell history, process list, task logs)."""
    import sentinel.memory.store as memory
    from sentinel.config import config

    monkeypatch.setattr(config, "DB_URL", str(tmp_path / "sentinel.duckdb"))
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "")
    monkeypatch.setattr(memory, "chromadb", None)
    contract = tmp_path / "nyc311_dbt.yaml"
    contract.write_text("dataset: nyc311_dbt\nowner: t\n", encoding="utf-8")
    args = ["observe-dbt", "--contract", str(contract), "--target", str(FIXTURES / "pass"),
            "--day", "2026-12-01", "--dbt-exit", "0"]
    monkeypatch.setattr(config, "WAREHOUSE_URL", "")
    with pytest.raises(SystemExit):  # neither given
        cli.main(args)
    monkeypatch.setattr(config, "WAREHOUSE_URL", str(warehouse))
    assert cli.main(args) == 0


def test_observe_dbt_command_names_each_problems_own_stage(tmp_path, monkeypatch, capsys):
    # One incident per run is named after its most upstream stage; each problem keeps its own.
    from types import SimpleNamespace as NS

    import sentinel.integrations.dbt as dbt
    from sentinel.config import config

    monkeypatch.setattr(config, "DB_URL", str(tmp_path / "sentinel.duckdb"))
    found = NS(incident_id="abc123", stage="stg_orders", anomalies=[
        NS(stage="stg_orders", metric="freshness_minutes"), NS(stage="fct_orders", metric="freshness_minutes")])
    monkeypatch.setattr(dbt, "observe_dbt", lambda *a, **k: [found])
    contract = tmp_path / "orders.yaml"
    contract.write_text("dataset: orders\nowner: t\n", encoding="utf-8")
    assert dbt.main(["--contract", str(contract), "--warehouse", "w.duckdb", "--day", "2026-12-01"]) == 0
    assert "abc123  stg_orders: freshness_minutes, fct_orders: freshness_minutes" in capsys.readouterr().err


def test_the_store_is_free_while_the_warehouse_is_read(warehouse, tmp_path, monkeypatch):
    import subprocess
    import sys

    import sentinel.integrations.dbt as dbt
    path, real, seen = str(tmp_path / "s.duckdb"), dbt.read_tables, []

    def read(*a):
        code = "import sys, duckdb; duckdb.connect(sys.argv[1]).close()"  # another process, writing
        seen.append(subprocess.run([sys.executable, "-c", code, path], capture_output=True).returncode)
        return real(*a)
    monkeypatch.setattr(dbt, "read_tables", read)
    store = SentinelStore(path)
    observe_dbt(store, INTENT, FIXTURES / "pass", warehouse, period_end=DAY_END)
    assert seen == [0] and store.count_runs("nyc311_dbt") == 1
    store.close()
