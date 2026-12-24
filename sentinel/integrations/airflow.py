"""
Sentinel — Airflow 3 adapter.

Add one last task to a DAG that calls :func:`observe` with ``trigger_rule="all_done"``: it reads
the other tasks of its DAG run through Airflow's REST API (``/api/v2``) and records them as one
Sentinel run, together with the dbt build if the DAG ran one. Approving a re-run in Sentinel
clears the failed task in that DAG run, so Airflow runs it and what follows it again.

Credentials come only from ``AIRFLOW_API_URL``, ``AIRFLOW_USERNAME`` and ``AIRFLOW_PASSWORD``.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import deque
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

import requests

from sentinel.observability.store import to_utc
from sentinel.schemas import Incident, JobStatus, OperationalSignals

logger = logging.getLogger(__name__)

# shortcut: the logs of at most this many failed tasks are read per DAG run (a mapped task can fail
# hundreds of times, for one reason); raise it if tasks fail for more different reasons at once.
_MAX_LOGS = 5

# Airflow task-instance state -> Sentinel job status; any other state (queued, running, deferred,
# up_for_reschedule, None) is a task that hasn't finished.
_STATES = {"success": JobStatus.success, "failed": JobStatus.failed, "upstream_failed": JobStatus.upstream_failed,
           "skipped": JobStatus.skipped, "removed": JobStatus.skipped, "up_for_retry": JobStatus.retrying}


class AirflowClient:
    """The calls Sentinel needs from Airflow 3's REST API."""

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
        if r.status_code == 404:  # Airflow 2 has no /auth/token
            raise RuntimeError(f"{self.url} has no /auth/token: Sentinel needs Airflow 3's REST API "
                               "(Airflow 2 is not supported)")
        r.raise_for_status()
        return r.json()["access_token"]

    def _call(self, method: str, path: str, **kw) -> dict:
        return self._request(method, path, **kw).json()

    def _request(self, method: str, path: str, headers: Optional[dict] = None, **kw) -> requests.Response:
        for attempt in (1, 2):  # a token that expired is fetched again once
            self._token = self._token or self._login()
            r = self._http.request(method, f"{self.url}/api/v2/{path}", timeout=self._timeout,
                                   headers={**(headers or {}), "Authorization": f"Bearer {self._token}"}, **kw)
            if r.status_code == 401 and attempt == 1:
                self._token = None
                continue
            r.raise_for_status()
            return r

    def task_instances(self, dag_id: str, dag_run_id: str) -> List[dict]:
        """Every task instance of one DAG run."""
        path = f"dags/{quote(dag_id, safe='')}/dagRuns/{quote(dag_run_id, safe='')}/taskInstances"
        out: List[dict] = []
        while True:
            page = self._call("GET", path, params={"limit": 100, "offset": len(out)})
            out += page["task_instances"]
            if not page["task_instances"] or len(out) >= page.get("total_entries", len(out)):
                return out

    def error(self, dag_id: str, dag_run_id: str, ti: dict) -> str:
        """Why the task instance *ti* failed, from the log of its last try. Empty when the log doesn't
        say or can't be read: a missing reason must not stop the run from being recorded."""
        said, printed = "", deque(maxlen=3)
        try:
            path = (f"dags/{quote(dag_id, safe='')}/dagRuns/{quote(dag_run_id, safe='')}/taskInstances/"
                    f"{quote(ti['task_id'], safe='')}/logs/{ti['try_number']}")
            with self._request("GET", path, headers={"Accept": "application/x-ndjson"}, stream=True,
                               params={"map_index": ti.get("map_index", -1)}) as r:
                # One entry per line, so a long log never sits in memory. Small chunks make a long line very slow.
                for line in r.iter_lines(chunk_size=65_536):
                    entry = json.loads(line) if line else None
                    if not isinstance(entry, dict):
                        continue
                    event = str(entry.get("event", ""))
                    if str(entry.get("logger", "")).endswith("SubprocessHook"):  # what a Bash command printed
                        if event == "Output:":
                            printed.clear()
                        elif not event.startswith("Command exited"):
                            printed.append(event)
                    chain = [e for e in entry.get("error_detail") or [] if isinstance(e, dict)]
                    if chain:
                        said = ". Caused by ".join(f"{e.get('exc_type')}: {e.get('exc_value')}" for e in chain)
                    elif entry.get("level") in ("error", "critical"):
                        code = entry.get("exit_code")
                        said = event if code is None else f"{event} (exit code {code})"
                    if event in ("Task failed with exception", "Task exited"):
                        break  # errors after it are a failure callback's or an alert email's
        except Exception as exc:  # a task can log anything, so any entry can be odd
            logger.warning("Could not read why Airflow task %s failed: %s", ti["task_id"], exc)
            return ""
        return f"{said} It printed last: {' / '.join(printed)}" if said and printed else said

    def clear(self, dag_id: str, dag_run_id: str, task_id: str) -> List[dict]:
        """Clear *task_id* and what follows it in one DAG run, so Airflow runs them again.
        Returns the task instances cleared; an empty list means nothing was cleared."""
        body = {"dag_run_id": dag_run_id, "task_ids": [task_id], "dry_run": False,
                "only_failed": False, "include_downstream": True}
        return self._call("POST", f"dags/{quote(dag_id, safe='')}/clearTaskInstances", json=body)["task_instances"]


def _when(value) -> Optional[datetime]:
    return to_utc(datetime.fromisoformat(value)) if value else None


def task_signals(task_instances: List[dict], *, skip: str, upstream: Optional[dict] = None,
                 now: Optional[datetime] = None,
                 errors: Optional[Dict[Tuple[str, int], str]] = None) -> List[OperationalSignals]:
    """One job signal per task instance, except the task named *skip* (the one observing).
    A mapped task's instances are named ``task[index]``. *errors* says why a task instance failed,
    by task id and map index."""
    upstream, errors = upstream or {}, errors or {}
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
            retries=max(int(ti.get("try_number") or 1) - 1, 0), upstream_jobs=upstream.get(ti["task_id"], []),
            error_message=errors.get((ti["task_id"], ti.get("map_index", -1)), "")))
    return out


def observe(context, contract, *, period_end: datetime, dbt_task_id: Optional[str] = None,
            dbt_target=None, warehouse=None, store=None, client: Optional[AirflowClient] = None,
            **kwargs) -> List[Incident]:
    """Record this DAG run in Sentinel; returns the incidents it opened.

    Call it from the DAG's last task, with ``trigger_rule="all_done"``, passing the task's
    ``context``. Every other task of the DAG run becomes a job signal. With *dbt_task_id*, the
    build that task ran is read from *dbt_target* (dbt's ``target/``) and *warehouse*, but only
    if that task finished (``success`` or ``failed``) in this try of the DAG run.

    The DAG run is one delivery per set of tries: re-running a task (an Airflow retry or a
    clear, e.g. after approving a re-run in Sentinel) makes the next call a new attempt of the
    same period, while observing the same state twice records nothing.

    Args:
        store: a :class:`SentinelStore`; by default ``SENTINEL_DB_URL``'s, opened here (waiting
            while another process, such as the web app, holds it) and closed after.
        **kwargs: passed to :func:`~sentinel.observe_run` (``memory_store``, ``reporter``, ...). By
            default, as ``sentinel observe-dbt``: incident memory, and Slack at ``SLACK_WEBHOOK_URL``.
    """
    from sentinel.config import config
    from sentinel.integrations.dbt import observe_dbt
    from sentinel.observability.store import SentinelStore
    from sentinel.orchestrator import observe_run  # lazy: the orchestrator loads the whole loop
    from sentinel.samples import run_kwargs

    if dbt_task_id and (dbt_target is None or warehouse is None):
        raise ValueError("dbt_task_id needs dbt_target (dbt's target/ folder) and warehouse "
                         "(its DuckDB file, or a postgresql://, snowflake:// or bigquery:// URL)")
    dag_run, me = context["dag_run"], context["ti"].task_id
    client = client or AirflowClient()
    tis = client.task_instances(dag_run.dag_id, dag_run.run_id)
    dag = context.get("dag")
    upstream = {t: sorted(task.upstream_task_ids) for t, task in getattr(dag, "task_dict", {}).items()}
    failed = [ti for ti in tis if ti.get("state") == "failed" and ti["task_id"] != me]
    one_each = list({ti["task_id"]: ti for ti in reversed(failed)}.values())  # so a mapped task can't use up the limit
    to_read = (one_each + [ti for ti in failed if ti not in one_each])[:_MAX_LOGS]
    errors = {(ti["task_id"], ti.get("map_index", -1)): client.error(dag_run.dag_id, dag_run.run_id, ti)
              for ti in to_read}
    signals = task_signals(tis, skip=me, upstream=upstream, errors=errors)
    others = [ti for ti in tis if ti["task_id"] != me]
    delivery_id = f"{dag_run.run_id}#{sum(int(ti.get('try_number') or 0) for ti in others)}"
    source = {"kind": "airflow", "dag_id": dag_run.dag_id, "dag_run_id": dag_run.run_id, "dbt_task_id": dbt_task_id,
              "tasks": sorted({ti["task_id"] for ti in others})}  # tells tasks from dbt jobs later (task_for)
    dbt = [ti for ti in others if ti["task_id"] == dbt_task_id]

    kwargs = {**run_kwargs(False, None), **kwargs}  # the caller's choices win
    own = store is None
    store = store or SentinelStore.open(config.DB_URL, wait_seconds=60)
    try:
        # No start time: it failed before it ran (queue timeout, marked failed), so target/ is older.
        if dbt and dbt[0].get("state") in ("success", "failed") and dbt[0].get("start_date"):
            return observe_dbt(store, contract, dbt_target, warehouse, period_end=period_end,
                               delivery_id=delivery_id, not_before=_when(dbt[0].get("start_date")),
                               source=source, signals=signals, **kwargs)
        # The build didn't run in this try (e.g. upstream_failed): its target/ is an older build's.
        return observe_run(store, contract, period_end=period_end, signals=signals, delivery_id=delivery_id,
                           source=source, **kwargs)
    finally:
        if own:
            store.close()


def task_for(stage: str, jobs, tasks, dbt_task_id: Optional[str]) -> Optional[str]:
    """The Airflow task behind a recorded stage, or None.

    *jobs* are the run's recorded job names, *tasks* the DAG run's task ids. ``task:<name>`` is an
    Airflow task renamed apart from a dbt job of the same name, so a plain name that has such a
    twin is the dbt job. A mapped instance (``load[3]``) is its task (``load``). A dbt model or
    job is the dbt task."""
    name = re.sub(r"\[\d+\]$", "", stage)
    if name.startswith("task:"):
        name = name.removeprefix("task:")
        return name if name in tasks else None
    if name in tasks and f"task:{name}" not in jobs and f"task:{stage}" not in jobs:
        return name
    return dbt_task_id if dbt_task_id in tasks else None


def clear_target(task_instances: List[dict], stage: str, dbt_task_id: Optional[str], jobs=()) -> Optional[str]:
    """The task to clear for a re-run: the earliest failed task of the DAG run (what follows it is
    cleared with it), else the task behind the incident's stage (:func:`task_for`)."""
    by_start = sorted(task_instances, key=lambda ti: ti.get("start_date") or "9999")
    for ti in by_start:
        if ti.get("state") == "failed":
            return ti["task_id"]
    return task_for(stage, jobs, {ti["task_id"] for ti in task_instances}, dbt_task_id)


def rerun(run: dict, stage: str, client: Optional[AirflowClient] = None, jobs=()) -> dict:
    """Re-run an Airflow run: clear the right task, and what follows it, in its DAG run. Airflow
    runs them again, and the DAG's Sentinel task records the result as the next attempt."""
    source = run["source"]
    client = client or AirflowClient()
    tis = client.task_instances(source["dag_id"], source["dag_run_id"])
    task = clear_target(tis, stage, source.get("dbt_task_id"), jobs)
    if task is None:
        raise RuntimeError(f"No task to clear in DAG run {source['dag_run_id']} of {source['dag_id']}")
    cleared = client.clear(source["dag_id"], source["dag_run_id"], task)
    if not cleared:
        raise RuntimeError(f"Airflow cleared nothing for {task} in DAG run {source['dag_run_id']}")
    return {"cleared_task": task, "cleared": sorted({ti["task_id"] for ti in cleared}),
            "dag_id": source["dag_id"], "dag_run_id": source["dag_run_id"]}
