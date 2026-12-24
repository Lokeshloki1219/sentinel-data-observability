"""Sentinel for dbt: observe one ``dbt build`` as one run.

Run it right after the build::

    dbt build; sentinel observe-dbt --contract orders --warehouse warehouse.duckdb --day 2026-12-01 --dbt-exit $?

It reads ``target/run_results.json`` and ``target/manifest.json`` (dbt-core 1.8+), and the tables
of the models that built from the warehouse: a DuckDB file, or a ``postgresql://``, ``snowflake://``
or ``bigquery://`` URL (see :mod:`sentinel.integrations.warehouses`). Models and hooks become job
signals, tests become checks.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from sentinel.integrations.warehouses import Relation, read_tables
from sentinel.intent.parser import load_intent
from sentinel.observability.store import to_utc
from sentinel.schemas import CheckStatus, ExternalCheck, Incident, IntentConfig, JobStatus, OperationalSignals

logger = logging.getLogger(__name__)

# In `dbt build`, a node is skipped only because something it depends on failed.
_JOB = {"success": JobStatus.success, "no-op": JobStatus.success, "skipped": JobStatus.upstream_failed}
_CHECK = {"pass": CheckStatus.pass_, "fail": CheckStatus.fail, "warn": CheckStatus.warn,
          "error": CheckStatus.error, "skipped": CheckStatus.not_run}
_TESTS = ("test.", "unit_test.")
DBT_JOB = "dbt"  # the build itself: failed when its results can't be read


@dataclass
class DbtRun:
    invocation_id: str
    generated_at: datetime
    tables: Dict[str, Relation]  # model name -> its table, for the models built, in run order
    signals: List[OperationalSignals]
    checks: List[ExternalCheck]


def _name(uid: str, node: dict) -> str:
    """A node's stage or check name: a model's versions (dim v1, dim v2) are dim_v1 and dim_v2, and a
    unit test is model.test, as dbt only keeps unit test names apart per model."""
    if not node.get("name") or uid.startswith("unit_test."):
        return uid.split(".", 2)[2]
    return f"{node['name']}_v{node['version']}" if node.get("version") is not None else node["name"]


def load_dbt_run(target_dir) -> DbtRun:
    """What the build that wrote *target_dir* did: one signal per model, seed, snapshot or hook,
    one check per test, and the table of every model that succeeded."""
    target = Path(target_dir)
    results = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    nodes = {**manifest["nodes"], **manifest.get("unit_tests", {})}  # unit tests are listed apart
    generated_at = to_utc(datetime.fromisoformat(results["metadata"]["generated_at"]))
    names = {r["unique_id"]: _name(r["unique_id"], nodes.get(r["unique_id"], {})) for r in results["results"]}
    tables: Dict[str, Relation] = {}
    signals: List[OperationalSignals] = []
    checks: List[ExternalCheck] = []
    for r in results["results"]:
        uid, status, node = r["unique_id"], r["status"], nodes.get(r["unique_id"], {})
        if uid.startswith(_TESTS):
            # A unit test names only its model's base name: the versioned name comes from what it depends on.
            tested = [names[u] for u in node.get("depends_on", {}).get("nodes", [])
                      if u.startswith("model.") and u in names]
            stage = names.get(node.get("attached_node")) or next(iter(tested), node.get("model"))
            checks.append(ExternalCheck(name=names[uid], status=_CHECK.get(status, CheckStatus.error),
                                        stage=stage, message=r.get("message") or ""))
            continue
        timing = [t for t in r.get("timing") or [] if t.get("started_at")]  # empty for a skipped node
        job_status = _JOB.get(status, JobStatus.failed)
        signals.append(OperationalSignals(
            job_name=names[uid], status=job_status,
            error_message=(r.get("message") or "") if job_status == JobStatus.failed else "",
            started_at=to_utc(datetime.fromisoformat(timing[0]["started_at"])) if timing else generated_at,
            ended_at=to_utc(datetime.fromisoformat(timing[-1]["completed_at"])) if timing else None,
            duration_seconds=r.get("execution_time"),
            upstream_jobs=[names[u] for u in node.get("depends_on", {}).get("nodes", [])
                           if u in names and not u.startswith(_TESTS)]))
        if uid.startswith("model.") and status == "success" and r.get("relation_name"):  # ephemeral: no table
            if "schema" not in node:
                raise ValueError(f"manifest.json doesn't list {uid}: it is from another build")
            tables[names[uid]] = Relation(node["schema"], node["alias"], r["relation_name"])
    return DbtRun(results["metadata"]["invocation_id"], generated_at, tables, signals, checks)


def observe_dbt(store, contract, target_dir, warehouse, *, period_end: datetime,
                delivery_id: Optional[str] = None, not_before: Optional[datetime] = None,
                dbt_exit: Optional[int] = None, source: Optional[dict] = None,
                signals: Optional[List[OperationalSignals]] = None, **kwargs) -> List[Incident]:
    """Observe one ``dbt build`` with :func:`~sentinel.observe_run`; returns the incidents it opened.

    Args:
        target_dir: dbt's ``target/`` folder.
        warehouse: where the build wrote: a DuckDB file (opened read-only), or a ``postgresql://``,
            ``snowflake://`` or ``bigquery://`` URL. A model over ``SENTINEL_DBT_MAX_ROWS`` rows (or,
            on BigQuery, ``SENTINEL_BIGQUERY_MAX_BYTES`` billed) isn't measured: it gets a
            ``sentinel_model_too_large`` warning instead, and the rest of the run is recorded.
        delivery_id: defaults to dbt's ``invocation_id``, so observing the same build twice does nothing.
        not_before: when the build started; older results are a previous build's.
        dbt_exit: dbt's exit code. Above 1, dbt wrote no results (e.g. a parse error) and the
            files in *target_dir* are a previous build's.
        signals: the other jobs of the same run (e.g. the Airflow tasks around the build).
        **kwargs: passed to :func:`~sentinel.observe_run` (``memory_store``, ``reporter``, ...).

    Results that are missing or a previous build's (exit code above 1, older than *not_before*, or
    an ``invocation_id`` already recorded for another period) are not read: the run records the
    ``dbt`` job as failed instead. The ``invocation_id`` check needs the default *delivery_id*;
    a caller with its own should pass *not_before*.
    """
    from sentinel.orchestrator import observe_run  # lazy: the orchestrator loads the whole loop

    extra = signals

    if not_before is not None and not_before.tzinfo is None:
        raise ValueError("not_before must be timezone-aware (e.g. ...+00:00)")
    intent = contract if isinstance(contract, IntentConfig) else load_intent(contract)
    wrote = dbt_exit in (None, 0, 1) and (Path(target_dir) / "run_results.json").exists()
    run = load_dbt_run(target_dir) if wrote else None
    stale = ""
    if run is None:
        stale = (f"dbt exited with {dbt_exit}, so it wrote no results" if dbt_exit not in (None, 0, 1)
                 else "there is no run_results.json")
    elif not_before is not None and run.generated_at < to_utc(not_before):
        # Not the old build's invocation_id: that one may be recorded for this period, which would
        # make this failed build look like a replay of it and record nothing.
        stale = f"run_results.json was written at {run.generated_at.isoformat()}, before this build started"
    else:
        delivery_id = delivery_id or run.invocation_id
        if store.delivered_elsewhere(intent.dataset, delivery_id, period_end):
            stale = f"dbt invocation {delivery_id} is already recorded for another period"

    stages, checks = {}, []
    if stale:
        logger.warning("Not reading the dbt results in %s: %s", target_dir, stale)
        signals = [OperationalSignals(job_name=DBT_JOB, status=JobStatus.failed,
                                      started_at=datetime.now(timezone.utc), exit_code=dbt_exit, error_message=stale)]
    else:
        too_large: Dict[str, str] = {}
        if run.tables:
            # shortcut: each built model's whole table is loaded into pandas, up to the caps in
            # read_tables; compute metrics in SQL in the warehouse for bigger tables.
            with store.released(wait_seconds=300):  # a long read must not keep the dashboard out
                stages, too_large = read_tables(str(warehouse), run.tables)
        signals = [OperationalSignals(job_name=DBT_JOB, status=JobStatus.success, exit_code=dbt_exit,
                                      started_at=min((s.started_at for s in run.signals), default=run.generated_at),
                                      ended_at=run.generated_at), *run.signals]
        checks = [*run.checks, *(ExternalCheck(name=f"sentinel_model_too_large.{name}", status=CheckStatus.warn,
                                               stage=name, message=f"not measured: {why}")
                                 for name, why in too_large.items())]
    # Another job named like a dbt job (an Airflow task called "dbt" or after a model) is kept apart,
    # and the tasks after it point at the renamed task. Its job_limits still apply (see is_limited).
    clash = {s.job_name for s in signals} & {s.job_name for s in extra or []}
    renamed = {name: f"task:{name}" for name in clash}
    extra = [s.model_copy(update={"job_name": renamed.get(s.job_name, s.job_name),
                                  "upstream_jobs": [renamed.get(u, u) for u in s.upstream_jobs]})
             for s in extra or []]
    return observe_run(store, intent, period_end=period_end, stages=stages, signals=[*extra, *signals],
                       checks=checks,
                       delivery_id=delivery_id, source={"kind": "dbt", **(source or {}),
                                                        **({} if stale else {"dbt_invocation_id": run.invocation_id})},
                       **kwargs)


def main(argv: Optional[List[str]] = None) -> int:
    """``sentinel observe-dbt``."""
    ap = argparse.ArgumentParser(prog="sentinel observe-dbt", description="Observe one dbt build; run it after "
                                 "`dbt build` and pass --dbt-exit $? ($LASTEXITCODE in PowerShell).")
    ap.add_argument("--contract", required=True, help="contract name or .yaml path")
    ap.add_argument("--warehouse", help="where dbt builds: a DuckDB file, or a postgresql://, snowflake:// or "
                    "bigquery:// URL (default: SENTINEL_WAREHOUSE_URL; put a URL with a password there)")
    ap.add_argument("--target", default="target", help="dbt's target folder (default: ./target)")
    when = ap.add_mutually_exclusive_group(required=True)
    when.add_argument("--day", type=date.fromisoformat,
                      help="the day the build covers (YYYY-MM-DD); its end in the contract's time zone, else UTC")
    when.add_argument("--period-end", type=datetime.fromisoformat,
                      help="end of the data the build covers, with a UTC offset")
    ap.add_argument("--dbt-exit", type=int, help="dbt's exit code; above 1 means dbt wrote no results")
    ap.add_argument("--llm", action="store_true", help="LLM root-cause report per new incident (costs a call each)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    from sentinel.config import config
    from sentinel.observability.store import SentinelStore
    from sentinel.pipeline.real_sources import day_end_utc
    from sentinel.samples import run_kwargs

    warehouse = args.warehouse or config.WAREHOUSE_URL
    if not warehouse:
        ap.error("give --warehouse, or set SENTINEL_WAREHOUSE_URL")
    intent = load_intent(args.contract)
    if args.day:
        period_end = day_end_utc(args.day, intent.weekend_baseline_tz or "UTC")
    elif args.period_end.tzinfo is None:
        ap.error("--period-end needs a UTC offset, e.g. 2026-12-02T00:00:00-05:00")
    else:
        period_end = args.period_end
    incidents = observe_dbt(SentinelStore.open(config.DB_URL, wait_seconds=60), intent, args.target, warehouse,
                            period_end=period_end, dbt_exit=args.dbt_exit, **run_kwargs(args.llm, ap.error))
    print(f"{intent.dataset} at {period_end.isoformat()}: {len(incidents)} new incident(s)", file=sys.stderr)
    for i in incidents:
        print(f"  {i.incident_id}  {', '.join(f'{a.stage}: {a.metric}' for a in i.anomalies)}", file=sys.stderr)
    return 0
