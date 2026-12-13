"""
Sentinel — Airflow 3 adapter.

Add one last task to a DAG that calls :func:`observe` with ``trigger_rule="all_done"``: it reads
the other tasks of its DAG run through Airflow's REST API (``/api/v2``) and records them as one
Sentinel run, together with the dbt build if the DAG ran one. Approving a re-run in Sentinel
clears the failed task in that DAG run, so Airflow runs it and what follows it again.

Credentials come only from ``AIRFLOW_API_URL``, ``AIRFLOW_USERNAME`` and ``AIRFLOW_PASSWORD``.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import quote

import requests

from sentinel.observability.store import to_utc
from sentinel.schemas import JobStatus, OperationalSignals

# Airflow task-instance state -> Sentinel job status; any other state (queued, running, deferred,
# up_for_reschedule, None) is a task that hasn't finished.
_STATES = {"success": JobStatus.success, "failed": JobStatus.failed, "upstream_failed": JobStatus.upstream_failed,
           "skipped": JobStatus.skipped, "removed": JobStatus.skipped, "up_for_retry": JobStatus.retrying}


class AirflowClient:
    """The three calls Sentinel needs from Airflow 3's REST API."""

    def __init__(self, url: Optional[str] = None, username: Optional[str] = None,
                 password: Optional[str] = None, session=None, timeout: float = 30.0) -> None:
        url = url or os.getenv("AIRFLOW_API_URL", "")
        if not url:
            raise RuntimeError("Set AIRFLOW_API_URL (e.g. http://airflow-apiserver:8080)")
        self.url = url.rstrip("/")
        self._user = username if username is not None else os.getenv("AIRFLOW_USERNAME", "")
        self._password = password if password is not None else os.getenv("AIRFLOW_PASSWORD", "")
        self._http = session or requests.Session()
        self._timeout = timeout
        self._token: Optional[str] = None

    def _login(self) -> str:
        r = self._http.post(f"{self.url}/auth/token", json={"username": self._user, "password": self._password},
                            timeout=self._timeout)
        r.raise_for_status()
        return r.json()["access_token"]

    def _call(self, method: str, path: str, **kw) -> dict:
        for attempt in (1, 2):  # a token that expired is fetched again once
            self._token = self._token or self._login()
            r = self._http.request(method, f"{self.url}/api/v2/{path}", timeout=self._timeout,
                                   headers={"Authorization": f"Bearer {self._token}"}, **kw)
            if r.status_code == 401 and attempt == 1:
                self._token = None
                continue
            r.raise_for_status()
            return r.json()

    def task_instances(self, dag_id: str, dag_run_id: str) -> List[dict]:
        """Every task instance of one DAG run."""
        path = f"dags/{quote(dag_id, safe='')}/dagRuns/{quote(dag_run_id, safe='')}/taskInstances"
        out: List[dict] = []
        while True:
            page = self._call("GET", path, params={"limit": 100, "offset": len(out)})
            out += page["task_instances"]
            if not page["task_instances"] or len(out) >= page.get("total_entries", len(out)):
                return out

    def clear(self, dag_id: str, dag_run_id: str, task_id: str) -> List[dict]:
        """Clear *task_id* and what follows it in one DAG run, so Airflow runs them again.
        Returns the task instances cleared; an empty list means nothing was cleared."""
        body = {"dag_run_id": dag_run_id, "task_ids": [task_id], "dry_run": False,
                "only_failed": False, "include_downstream": True}
        return self._call("POST", f"dags/{quote(dag_id, safe='')}/clearTaskInstances", json=body)["task_instances"]


def _when(value) -> Optional[datetime]:
    return to_utc(datetime.fromisoformat(value)) if value else None


def task_signals(task_instances: List[dict], *, skip: str, upstream: Optional[dict] = None,
                 now: Optional[datetime] = None) -> List[OperationalSignals]:
    """One job signal per task instance, except the task named *skip* (the one observing).
    A mapped task's instances are named ``task[index]``."""
    upstream = upstream or {}
    out = []
    for ti in task_instances:
        if ti["task_id"] == skip:
            continue
        name = ti["task_id"] if ti.get("map_index", -1) < 0 else f"{ti['task_id']}[{ti['map_index']}]"
        out.append(OperationalSignals(
            job_name=name, status=_STATES.get(ti.get("state"), JobStatus.running),
            started_at=_when(ti.get("start_date")) or _when(ti.get("queued_when")) or now or datetime.now(timezone.utc),
            ended_at=_when(ti.get("end_date")), duration_seconds=ti.get("duration"),
            # shortcut: a clear also raises try_number, so a task Sentinel re-ran counts one retry;
            # read the task's tries from its TaskReschedule/try history if that trips retry limits.
            retries=max(int(ti.get("try_number") or 1) - 1, 0), upstream_jobs=upstream.get(ti["task_id"], [])))
    return out
