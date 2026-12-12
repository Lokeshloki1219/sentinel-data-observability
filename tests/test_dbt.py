"""The dbt adapter, on the output of two real `dbt build`s of examples/nyc311_airflow_dbt/dbt.

tests/fixtures/dbt/pass: a clean build. tests/fixtures/dbt/fail: the same project plus a broken
model, a duplicate key (the unique test fails, so requests_by_borough is skipped) and a failing
on-run-end hook. Both were built with dbt-core 1.12.8 + dbt-duckdb 1.11.1 and trimmed to the keys
Sentinel reads.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from sentinel import cli
from sentinel.integrations.dbt import load_dbt_run, observe_dbt
from sentinel.observability.store import SentinelStore
from sentinel.schemas import CheckStatus, IntentConfig, JobStatus

FIXTURES = Path(__file__).parent / "fixtures" / "dbt"
DAY_END = datetime(2026, 12, 2, 5, tzinfo=timezone.utc)  # 2026-12-01 ends at midnight in New York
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
    assert run.tables == {"stg_requests": '"main"."stg_requests"'}  # failed and skipped models aren't read
    checks = {c.name: c for c in run.checks}
    assert checks["unique_stg_requests_unique_key"].status == CheckStatus.fail
    assert checks["unique_stg_requests_unique_key"].stage == "stg_requests"
    assert "Got 1 result" in checks["unique_stg_requests_unique_key"].message
    assert load_dbt_run(FIXTURES / "pass").tables == {"stg_requests": '"main"."stg_requests"',
                                                       "requests_by_borough": '"main"."requests_by_borough"'}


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
    run_id = store.get_recent_run_ids("nyc311_dbt", 1)[0]
    assert store.run_stages(run_id)["data"] == ["stg_requests", "requests_by_borough"]
    assert store.get_run(run_id)["delivery_id"] == load_dbt_run(FIXTURES / "pass").invocation_id


@pytest.mark.parametrize("case", ["dbt_exit_2", "older_than_the_build", "invocation_of_another_day"])
def test_results_left_by_a_previous_build_are_not_read(case, warehouse, tmp_path):
    store = SentinelStore(":memory:")
    kw = {"period_end": DAY_END, "dbt_exit": 1}
    if case == "dbt_exit_2":  # a parse error: dbt writes no results and leaves the old ones
        kw["dbt_exit"] = 2
    elif case == "older_than_the_build":
        kw["not_before"] = load_dbt_run(FIXTURES / "fail").generated_at + timedelta(seconds=1)
    else:  # yesterday's build, observed again for today
        observe_dbt(store, INTENT, FIXTURES / "fail", warehouse, period_end=DAY_END - timedelta(days=1), dbt_exit=1)
    nowhere = tmp_path / "not_read.duckdb"  # reading a table here would fail
    incidents = observe_dbt(store, INTENT, FIXTURES / "fail", nowhere, **kw)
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
    assert "nyc311_dbt at 2026-12-02T00:00:00-05:00" in capsys.readouterr().err
    store = SentinelStore(str(db))
    assert store.get_run(store.get_recent_run_ids("nyc311_dbt", 1)[0])["period_end"] == DAY_END
    store.con.close()
    with pytest.raises(SystemExit):  # a time without an offset is ambiguous
        cli.main([*args, "--period-end", "2026-12-02T00:00:00"])
