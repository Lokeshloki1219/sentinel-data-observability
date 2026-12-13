"""Airflow 3 adapter: the REST calls it makes and the job signals it records, no network."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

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
