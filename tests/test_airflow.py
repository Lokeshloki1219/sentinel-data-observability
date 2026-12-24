"""Airflow 3 adapter: the REST calls it makes and the job signals it records, no network."""

from __future__ import annotations

import io
import json
import time
from types import SimpleNamespace

import pytest
import requests

from sentinel.integrations.airflow import AirflowClient, task_signals
from sentinel.schemas import JobStatus


class _Http:
    """Answers like Airflow's API server; records every request."""

    def __init__(self, pages=None, cleared=None, expire_first=False):
        self.calls, self.pages, self.cleared, self.expire = [], list(pages or []), cleared or [], expire_first
        self.logins = 0

    def post(self, url, json, timeout):
        self.logins += 1
        self.calls.append(("POST", url, json))
        return SimpleNamespace(status_code=201, raise_for_status=lambda: None,
                               json=lambda: {"access_token": f"tok{self.logins}"})

    def request(self, method, url, timeout, headers, params=None, json=None):
        self.calls.append((method, url, params or json, headers["Authorization"]))
        if self.expire:
            self.expire = False
            return SimpleNamespace(status_code=401, raise_for_status=lambda: None)
        body = self.pages.pop(0) if method == "GET" else {"task_instances": self.cleared}
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: body)


def _ti(task_id, state, try_number=1, map_index=-1, start="2026-12-13T05:00:00+00:00"):
    return {"task_id": task_id, "state": state, "try_number": try_number, "map_index": map_index,
            "start_date": start, "end_date": None, "duration": 12.5}


def test_lists_every_page_with_a_quoted_run_id_and_logs_in_again_on_401():
    http = _Http(pages=[{"task_instances": [_ti("a", "success")] * 100, "total_entries": 101},
                        {"task_instances": [_ti("b", "failed")], "total_entries": 101}], expire_first=True)
    c = AirflowClient("http://af:8080/", "u", "p", session=http)
    tis = c.task_instances("nyc311", "scheduled__2026-12-13T00:00:00+00:00")
    assert len(tis) == 101 and http.logins == 2  # the 401 cost one more login
    gets = [x for x in http.calls if x[0] == "GET"]
    assert gets[-1][1] == ("http://af:8080/api/v2/dags/nyc311/dagRuns/"
                           "scheduled__2026-12-13T00%3A00%3A00%2B00%3A00/taskInstances")
    assert [g[2]["offset"] for g in gets] == [0, 0, 100] and gets[-1][3] == "Bearer tok2"
    assert http.calls[0] == ("POST", "http://af:8080/auth/token", {"username": "u", "password": "p"})


def test_clear_sends_airflows_body_and_returns_what_was_cleared():
    http = _Http(cleared=[_ti("dbt_build", "none")])
    c = AirflowClient("http://af:8080", "u", "p", session=http)
    assert c.clear("nyc311", "run1", "dbt_build") == [_ti("dbt_build", "none")]
    _, url, body, _ = http.calls[-1]
    assert url.endswith("/api/v2/dags/nyc311/clearTaskInstances")
    assert body == {"dag_run_id": "run1", "task_ids": ["dbt_build"], "dry_run": False,
                    "only_failed": False, "include_downstream": True}


def test_needs_an_address(monkeypatch):
    monkeypatch.delenv("AIRFLOW_API_URL", raising=False)
    with pytest.raises(RuntimeError, match="AIRFLOW_API_URL"):
        AirflowClient()


def test_task_signals_map_states_retries_and_mapped_tasks_and_skip_the_observer():
    sigs = task_signals([_ti("fetch", "success", try_number=2), _ti("dbt_build", "upstream_failed", start=None),
                         _ti("load", "failed", map_index=3), _ti("wait", "up_for_reschedule"),
                         _ti("sentinel_check", "running")],
                        skip="sentinel_check", upstream={"dbt_build": ["fetch"]})
    got = {s.job_name: (s.status, s.retries, s.upstream_jobs) for s in sigs}
    assert got == {"fetch": (JobStatus.success, 1, []), "dbt_build": (JobStatus.upstream_failed, 0, ["fetch"]),
                   "load[3]": (JobStatus.failed, 0, []), "wait": (JobStatus.running, 0, [])}
    assert all(s.started_at.tzinfo is not None for s in sigs)  # a task that never started still has a time


class _Log:
    """A session whose GET answers with one task log, as Airflow 3.4 streams it (one JSON per line)."""

    def __init__(self, *entries, status=200):
        self.lines = [e if isinstance(e, bytes) else json.dumps(e).encode() for e in entries]
        self.status, self.asked = status, None

    def post(self, url, json, timeout):
        return SimpleNamespace(status_code=201, raise_for_status=lambda: None, json=lambda: {"access_token": "t"})

    def request(self, method, url, timeout, headers, params=None, stream=False):
        self.asked = (method, url, headers["Accept"], params, stream)
        r = requests.Response()
        r.status_code, r.raw = self.status, io.BytesIO(b"\n".join(self.lines))
        return r


def _raised(*chain):
    return {"event": "Task failed with exception", "level": "error", "error_detail": [
        {"exc_type": t, "exc_value": v, "is_cause": i > 0, "frames": []} for i, (t, v) in enumerate(chain)]}


_START = {"event": "Worker startup parse complete", "level": "info", "logger": "task"}
_BASH = "airflow.task.hooks.airflow.providers.standard.hooks.subprocess.SubprocessHook"


def _out(text):
    return {"event": text, "level": "info", "logger": _BASH}


@pytest.mark.parametrize("entries, said", [
    ([_START, _raised(("FileNotFoundError", "the export is not there")), {"event": "::endgroup::"}],
     "FileNotFoundError: the export is not there"),
    ([_raised(("RuntimeError", "load failed"), ("ConnectionError", "refused"))],
     "RuntimeError: load failed. Caused by ConnectionError: refused"),
    ([{"event": "Task exited", "level": "error", "exit_code": 3}], "Task exited (exit code 3)"),
    # Bash's own error only says "exit code 7"; the reason is in what the command printed last.
    ([_out("Running command: ['bash', '-c', 'x']"), _out("Output:"), _out("1"), _out("2"), _out("3"),
      _out("disk full on /data"), _out("Command exited with return code 7"),
      _raised(("AirflowException", "Bash command failed. The command returned a non-zero exit code 7."))],
     "AirflowException: Bash command failed. The command returned a non-zero exit code 7. It printed last: "
     "2 / 3 / disk full on /data"),
    ([_START, "a line Airflow could not parse"], ""),  # the log doesn't say
    # Airflow calls failure callbacks and sends alert emails after the task failed: their errors are not the reason.
    ([_raised(("FileNotFoundError", "the export is not there")),
      {**_raised(("KeyError", "'SLACK_URL'")), "event": "Failed to run task callback"},
      {"event": "Failed to send email", "level": "error"}], "FileNotFoundError: the export is not there"),
    # A task can log any fields of its own.
    ([{"event": "bad row", "level": "error", "error_detail": "boom"}], "bad row"),
    ([{"event": "bad row", "level": "error", "error_detail": 5}], ""),
    ([b"[" * 100_000], ""),
    ([b"{half a line"], ""),
])
def test_a_failed_tasks_error_is_read_from_its_log(entries, said):
    http = _Log(*entries)
    c = AirflowClient("http://af:8080", "u", "p", session=http)
    assert c.error("nyc311", "a+b", _ti("load/x", "failed", try_number=2, map_index=3)) == said
    assert http.asked == ("GET", "http://af:8080/api/v2/dags/nyc311/dagRuns/a%2Bb/taskInstances/load%2Fx/logs/2",
                          "application/x-ndjson", {"map_index": 3}, True)


def test_a_log_that_cannot_be_read_never_stops_the_run():
    for status in (403, 404, 500):
        c = AirflowClient("http://af:8080", "u", "p", session=_Log(status=status))
        assert c.error("nyc311", "run1", _ti("load", "failed")) == ""
    assert c.error("nyc311", "run1", {"task_id": "load", "state": "failed"}) == ""  # no try number


def test_one_very_long_log_line_is_read_quickly():
    c = AirflowClient("http://af:8080", "u", "p", session=_Log({"event": "x" * 4_000_000, "level": "error"}))
    start = time.perf_counter()
    assert c.error("nyc311", "run1", _ti("load", "failed")).startswith("xxx")
    assert time.perf_counter() - start < 5


# ── observe: one DAG run → one Sentinel run (scenarios 29 and 30) ──────────────────────────────

from datetime import date  # noqa: E402

import duckdb  # noqa: E402
import pandas as pd  # noqa: E402

from sentinel.integrations.airflow import observe  # noqa: E402
from sentinel.observability.detection.operational import is_limited  # noqa: E402
from sentinel.observability.store import SentinelStore  # noqa: E402
from sentinel.pipeline.real_sources import day_end_utc  # noqa: E402
from sentinel.schemas import IntentConfig  # noqa: E402

DBT = __import__("pathlib").Path(__file__).parent / "fixtures" / "dbt"  # built 2026-12-12 16:00 UTC
DAY_END = day_end_utc(date(2026, 12, 1))
INTENT = IntentConfig(dataset="nyc311_dbt", owner="t")
BEFORE_BUILD = "2026-12-12T15:59:00+00:00"


class _Airflow:
    def __init__(self, *tis):
        self.tis = list(tis)

    def task_instances(self, dag_id, dag_run_id):
        assert (dag_id, dag_run_id) == ("nyc311", "run1")
        return self.tis

    def error(self, dag_id, dag_run_id, ti):
        return f"{ti['task_id']}[{ti['map_index']}] broke"


def _context():
    dag = SimpleNamespace(task_dict={"dbt_build": SimpleNamespace(upstream_task_ids={"fetch_311_day"}),
                                     "fetch_311_day": SimpleNamespace(upstream_task_ids=set())})
    return {"dag_run": SimpleNamespace(dag_id="nyc311", run_id="run1"),
            "ti": SimpleNamespace(task_id="sentinel_check"), "dag": dag}


@pytest.fixture
def warehouse(tmp_path):
    path = tmp_path / "warehouse.duckdb"
    rows = pd.DataFrame({"unique_key": [str(i) for i in range(30)], "borough": ["QUEENS", "BRONX"] * 15,
                         "created_date": pd.Timestamp("2026-12-01 10:00")})
    con = duckdb.connect(str(path))
    con.register("rows", rows)
    con.execute("CREATE TABLE stg_requests AS SELECT * FROM rows")
    con.execute("CREATE TABLE requests_by_borough AS SELECT borough, count(*) AS requests FROM rows GROUP BY 1")
    con.close()
    return path


def _observe(store, airflow, target, warehouse):
    return observe(_context(), INTENT, period_end=DAY_END, dbt_task_id="dbt_build", dbt_target=target,
                   warehouse=warehouse, store=store, client=airflow, memory_store=None)


def _runs(store):
    return store.con.execute("SELECT delivery_id, attempt, source FROM runs ORDER BY seq").fetchall()


def _metrics(incidents):
    return {(a.stage, a.metric) for i in incidents for a in i.anomalies}


def test_29_a_failed_fetch_rerun_that_fails_again_is_a_new_attempt_and_never_reads_target(tmp_path):
    store, nowhere = SentinelStore(":memory:"), tmp_path / "not_read.duckdb"
    me = _ti("sentinel_check", "running")
    try1 = _Airflow(_ti("fetch_311_day", "failed"), _ti("dbt_build", "upstream_failed", start=None), me)
    incidents = _observe(store, try1, DBT / "pass", nowhere)
    assert ("fetch_311_day", "operational.job_failed") in _metrics(incidents)
    assert _observe(store, try1, DBT / "pass", nowhere) == []  # the same state again: nothing new
    try2 = _Airflow(_ti("fetch_311_day", "failed", try_number=2),
                    _ti("dbt_build", "upstream_failed", try_number=2, start=None), me)
    _observe(store, try2, DBT / "pass", nowhere)
    runs = _runs(store)
    assert [(d, a) for d, a, _ in runs] == [("run1#2", 1), ("run1#4", 2)]
    assert '"kind": "airflow"' in runs[0][2] and '"dag_run_id": "run1"' in runs[0][2]
    assert not nowhere.exists()  # target/ holds an older build: never read


def test_30_dbt_built_on_try_1_then_the_reruns_fetch_fails_so_target_is_not_read_again(warehouse, tmp_path):
    store, nowhere = SentinelStore(":memory:"), tmp_path / "not_read.duckdb"
    me = _ti("sentinel_check", "running")
    ok = _Airflow(_ti("fetch_311_day", "success"), _ti("dbt_build", "success", start=BEFORE_BUILD), me)
    _observe(store, ok, DBT / "pass", warehouse)
    stages = {r[0] for r in store.con.execute("SELECT DISTINCT stage FROM run_metrics").fetchall()}
    assert {"stg_requests", "requests_by_borough"} <= stages  # the build's tables were read
    rerun = _Airflow(_ti("fetch_311_day", "failed", try_number=2),
                     _ti("dbt_build", "upstream_failed", try_number=2, start=None), me)
    incidents = _observe(store, rerun, DBT / "pass", nowhere)
    assert ("fetch_311_day", "operational.job_failed") in _metrics(incidents)
    assert [a for _, a, _ in _runs(store)] == [1, 2] and not nowhere.exists()


def test_a_failed_build_in_this_try_is_read_and_one_from_before_this_try_is_not(warehouse, tmp_path):
    store = SentinelStore(":memory:")
    failed = _Airflow(_ti("fetch_311_day", "success"), _ti("dbt_build", "failed", start=BEFORE_BUILD))
    read = _metrics(_observe(store, failed, DBT / "fail", warehouse))  # this try's build: its nodes are read
    assert ("broken", "operational.job_failed") in read and ("dbt", "operational.job_failed") not in read
    store, nowhere = SentinelStore(":memory:"), tmp_path / "not_read.duckdb"
    later = _Airflow(_ti("fetch_311_day", "success"), _ti("dbt_build", "failed", start="2026-12-12T17:00:00+00:00"))
    stale = _metrics(_observe(store, later, DBT / "fail", nowhere))
    assert ("dbt", "operational.job_failed") in stale and ("broken", "operational.job_failed") not in stale
    assert not nowhere.exists()  # run_results.json predates this try's dbt task: an older build


def test_a_dbt_task_failed_before_it_started_is_not_read(tmp_path):
    store, nowhere = SentinelStore(":memory:"), tmp_path / "not_read.duckdb"
    never = _Airflow(_ti("fetch_311_day", "success"), _ti("dbt_build", "failed", start=None))
    assert ("dbt_build", "operational.job_failed") in _metrics(_observe(store, never, DBT / "pass", nowhere))
    assert not nowhere.exists()  # target/ holds an older build


def test_an_airflow_task_named_like_a_dbt_job_is_kept_apart(warehouse):
    store = SentinelStore(":memory:")
    af = _Airflow(_ti("fetch_311_day", "success"), _ti("dbt", "success", start=BEFORE_BUILD),
                  _ti("publish", "success"))
    ctx = _context()
    ctx["dag"].task_dict["publish"] = SimpleNamespace(upstream_task_ids={"dbt"})
    observe(ctx, INTENT, period_end=DAY_END, dbt_task_id="dbt", dbt_target=DBT / "pass",
            warehouse=warehouse, store=store, client=af, memory_store=None)
    jobs = dict(store.con.execute("SELECT job_name, data FROM ops_signals").fetchall())
    assert {"dbt", "task:dbt", "fetch_311_day"} <= set(jobs)
    assert "task:dbt" in str(jobs["publish"])  # what follows the task points at the renamed task
    limited = IntentConfig(dataset="d", owner="t", job_limits={"dbt": {"max_duration_seconds": 60}})
    assert is_limited(limited, "task:dbt", set()) and is_limited(limited, "dbt", set())


def test_dbt_task_needs_its_target_and_warehouse():
    with pytest.raises(ValueError, match="dbt_target"):
        observe(_context(), INTENT, period_end=DAY_END, dbt_task_id="dbt_build", store=object(), client=_Airflow())


def test_observe_alerts_and_remembers_like_the_cli_unless_told_otherwise(monkeypatch):
    seen = []
    monkeypatch.setattr("sentinel.orchestrator.observe_run", lambda *a, **kw: seen.append(kw) or [])
    monkeypatch.setattr("sentinel.samples.run_kwargs",
                        lambda llm, error: {"memory_store": "memory", "slack_webhook": "hook", "reporter": None})
    observe(_context(), INTENT, period_end=DAY_END, store=object(), client=_Airflow())
    observe(_context(), INTENT, period_end=DAY_END, store=object(), client=_Airflow(), slack_webhook="")
    assert (seen[0]["slack_webhook"], seen[0]["memory_store"]) == ("hook", "memory")
    assert seen[1]["slack_webhook"] == ""


# ── re-run: clear the right task in the run's DAG run ─────────────────────────────────────────

from sentinel.action.rerun import make_rerun_fn, rerun_unavailable  # noqa: E402
from sentinel.integrations.airflow import clear_target, rerun  # noqa: E402


def test_only_failed_tasks_carry_their_error_into_the_run_and_only_five_logs_are_read():
    store = SentinelStore(":memory:")
    tis = [_ti("fetch_311_day", "success"), *(_ti("load", "failed", map_index=i) for i in range(7)),
           _ti("transform", "failed")]
    _observe(store, _Airflow(*tis, _ti("sentinel_check", "running")), DBT / "pass", "unused.duckdb")
    ops = {json.loads(d)["job_name"]: json.loads(d)["error_message"]
           for (d,) in store.con.execute("SELECT data FROM ops_signals").fetchall()}
    assert ops["fetch_311_day"] == "" and ops["load[3]"] == "load[3] broke" and ops["load[4]"] == ""
    assert ops["transform"] == "transform[-1] broke"  # every failed task gets a turn before a mapped one's second


_SOURCE = {"kind": "airflow", "dag_id": "nyc311", "dag_run_id": "run1", "dbt_task_id": "dbt_build"}


class _Clearing(_Airflow):
    def __init__(self, *tis, cleared=True):
        super().__init__(*tis)
        self.cleared, self.ok = [], cleared

    def clear(self, dag_id, dag_run_id, task_id):
        self.cleared.append((dag_id, dag_run_id, task_id))
        return [_ti(task_id, None), _ti("sentinel_check", None)] if self.ok else []


def test_clear_target_prefers_the_earliest_failed_task_then_the_stage_then_dbt():
    late, early = (_ti("load", "failed", start="2026-12-13T06:00:00+00:00"),
                   _ti("fetch_311_day", "failed", start="2026-12-13T05:00:00+00:00"))
    assert clear_target([late, early, _ti("dbt_build", "upstream_failed", start=None)], "x", "dbt_build") \
        == "fetch_311_day"
    not_run = [_ti("fetch_311_day", "success"), _ti("dbt_build", "upstream_failed", start=None)]
    assert clear_target(not_run, "fetch_311_day", "dbt_build") == "fetch_311_day"  # the stage before upstream_failed
    assert clear_target([_ti("load", "success", map_index=3)], "load[3]", None) == "load"  # a mapped instance
    assert clear_target([_ti("dbt", "success")], "task:dbt", None) == "dbt"  # renamed apart from dbt's own job
    ok = [_ti("fetch_311_day", "success"), _ti("dbt_build", "success")]
    assert clear_target(ok, "fetch_311_day", "dbt_build") == "fetch_311_day"  # the incident's stage is a task
    assert clear_target(ok, "requests_by_borough", "dbt_build") == "dbt_build"  # a dbt model: rebuild
    assert clear_target(ok, "requests_by_borough", None) is None


def test_rerun_clears_in_the_runs_own_dag_run_and_an_empty_clear_is_a_failed_action():
    af = _Clearing(_ti("fetch_311_day", "failed"), _ti("dbt_build", "upstream_failed", start=None))
    out = rerun({"source": _SOURCE}, "fetch_311_day", client=af)
    assert af.cleared == [("nyc311", "run1", "fetch_311_day")]
    assert out["cleared"] == ["fetch_311_day", "sentinel_check"]
    with pytest.raises(RuntimeError, match="cleared nothing"):
        rerun({"source": _SOURCE}, "fetch_311_day", client=_Clearing(_ti("fetch_311_day", "failed"), cleared=False))
    with pytest.raises(RuntimeError, match="No task to clear"):
        rerun({"source": _SOURCE}, "stg_requests", client=_Clearing(_ti("fetch_311_day", "success")))


def test_airflow_runs_offer_rerun_only_with_airflows_address(monkeypatch, tmp_path):
    monkeypatch.delenv("AIRFLOW_API_URL", raising=False)
    assert "AIRFLOW_API_URL" in rerun_unavailable({"source": _SOURCE})
    monkeypatch.setenv("AIRFLOW_API_URL", "http://af:8080")
    assert rerun_unavailable({"source": _SOURCE}) is None
    # the executor's hook reaches Airflow for a recorded Airflow run
    store = SentinelStore(":memory:")
    observe(_context(), INTENT, period_end=DAY_END, store=store,
            client=_Airflow(_ti("fetch_311_day", "failed"), _ti("sentinel_check", "running")))
    run_id = store.con.execute("SELECT run_id FROM runs").fetchone()[0]
    af = _Clearing(_ti("fetch_311_day", "failed"))
    monkeypatch.setattr("sentinel.integrations.airflow.AirflowClient", lambda: af)
    assert make_rerun_fn(store)("fetch_311_day", run_id)["cleared_task"] == "fetch_311_day"


# ── the task behind a stage, and what a run keeps for links (dashboard) ───────────────────────

from sentinel.integrations.airflow import task_for  # noqa: E402

_TASKS = {"pick_day", "fetch_311_day", "dbt_build", "load", "dbt"}


def test_task_for_maps_models_renamed_and_mapped_jobs_to_their_task():
    jobs = {"fetch_311_day", "dbt_build", "dbt", "task:dbt", "stg_requests", "load[3]"}
    assert task_for("stg_requests", jobs, _TASKS, "dbt_build") == "dbt_build"  # a model
    assert task_for("task:dbt", jobs, _TASKS, "dbt_build") == "dbt"
    assert task_for("dbt", jobs, _TASKS, "dbt_build") == "dbt_build"  # the plain name is dbt's own job
    assert task_for("load[3]", jobs, _TASKS, "dbt_build") == "load"
    assert task_for("fetch_311_day", jobs, _TASKS, "dbt_build") == "fetch_311_day"
    assert task_for("nowhere", jobs, {"pick_day"}, "dbt_build") is None


def test_a_model_named_like_an_airflow_task_reruns_the_dbt_task_not_the_other_task():
    jobs = {"task:stg_requests", "stg_requests", "dbt_build"}
    tasks = {"stg_requests", "dbt_build"}
    assert task_for("stg_requests", jobs, tasks, "dbt_build") == "dbt_build"
    assert task_for("task:stg_requests", jobs, tasks, "dbt_build") == "stg_requests"
    af = _Clearing(_ti("stg_requests", "success"), _ti("dbt_build", "success"))
    rerun({"source": _SOURCE}, "stg_requests", client=af, jobs=jobs)
    assert af.cleared == [("nyc311", "run1", "dbt_build")]


def test_a_run_keeps_its_task_ids_and_dbt_build_id_and_lists_even_without_metrics(warehouse, tmp_path):
    store, nowhere = SentinelStore(":memory:"), tmp_path / "not_read.duckdb"
    built = _Airflow(_ti("fetch_311_day", "success"), _ti("dbt_build", "success", start=BEFORE_BUILD))
    _observe(store, built, DBT / "pass", warehouse)
    failed = _Airflow(_ti("fetch_311_day", "failed", try_number=2),
                      _ti("dbt_build", "upstream_failed", try_number=2, start=None))
    _observe(store, failed, DBT / "pass", nowhere)  # dbt never ran: signals, no metrics
    first, second = (json.loads(s) for _, _, s in _runs(store))
    assert first["tasks"] == ["dbt_build", "fetch_311_day"] and first["dbt_invocation_id"]
    assert "dbt_invocation_id" not in second
    runs = store.list_runs("nyc311_dbt")
    assert len(runs) == 2 and store.get_run(runs[0])["attempt"] == 2  # newest first, the failed fetch too
    assert store.datasets_by_latest_run() == ["nyc311_dbt"]
    ops = store.get_recent_ops("nyc311_dbt")
    assert [a for _, _, a, s in ops if s.job_name == "fetch_311_day"] == [1, 2]  # replaced attempt kept
    assert {c.status.value for _, _, _, c in store.get_recent_checks("nyc311_dbt")} == {"pass"}
    assert store.get_check_results(runs[1]) and not store.get_check_results(runs[0])


def test_probes_are_left_out_of_run_lists_and_history():
    store = SentinelStore(":memory:")
    store.record_run("p1", "d", DAY_END, probe=True)
    store.record_run("r1", "d", DAY_END)
    assert store.list_runs("d") == ["r1"] and store.list_runs("other") == []


def test_an_airflow_without_the_v3_login_says_airflow_3_is_needed():
    class _Airflow2(_Http):
        def post(self, url, json, timeout):
            return SimpleNamespace(status_code=404, raise_for_status=lambda: (_ for _ in ()).throw(Exception("404")))

    c = AirflowClient("http://af:8080", "u", "p", session=_Airflow2())
    with pytest.raises(RuntimeError, match="Airflow 3"):
        c.task_instances("nyc311", "run1")
