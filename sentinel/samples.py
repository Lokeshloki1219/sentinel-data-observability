"""
Sentinel — run the control loop on real data (`sentinel try`).

NYC 311 (daily batch, one run per complete NYC-local day)::

    sentinel try nyc311 --from 2026-10-08 --to 2026-12-06
    sentinel try nyc311 --watch            # hourly; new complete days + late-day alerts

Wikimedia recentchange (live stream, one run per wall-clock window)::

    sentinel try wiki_rc --window 60 --minutes 30

Report (any dataset)::

    sentinel try nyc311 --report           # writes data/<db name>_alerts_nyc311.csv

Each dataset/period should get its own DB (``SENTINEL_DB_URL``): baselines are the
newest 30 runs by timestamp, so mixing e.g. 2021 replays with 2026 runs in one
file would compare unrelated periods. DuckDB allows one writing process per file.
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd

from sentinel.config import config
from sentinel.intent.parser import load_intent
from sentinel.observability.store import SentinelStore
from sentinel.orchestrator import process_run
from sentinel.pipeline.faults import FaultSpec
from sentinel.pipeline.flows import run_stages, stage_names
from sentinel.pipeline.real_sources import (
    NYC_TZ,
    StreamBlocked,
    daily_counts,
    day_end_utc,
    fetch_day,
    is_complete,
    nyc311_frame,
    windows,
)
from sentinel.schemas import JobStatus

logger = logging.getLogger("sentinel.live")

# A day normally becomes complete (D+1 at least half loaded) around D+3 midday NYC
# (measured Dec 2026: loads arrive in chunks about once a day). One day of slack on top.
OVERDUE_AFTER = timedelta(days=3, hours=12)  # from the end of D (D+1 00:00) → D+4 12:00 NYC


def parse_fault(text: Optional[str], dataset: str) -> Optional[FaultSpec]:
    """``TYPE:COLUMN[@stage]`` → FaultSpec. ``@stage`` = a bug in that stage (``pipeline_logic``)."""
    if not text:
        return None
    head, _, stage = text.partition("@")
    ftype, _, column = head.partition(":")
    if ftype == "stale_data":
        raise ValueError("stale_data shifts PaySim's `step` column and does not apply to real data")
    names = stage_names(dataset)
    if stage and stage not in names[1:]:
        raise ValueError(f"@{stage}: a stage bug can only be injected at {', '.join(names[1:])} "
                         f"(the first stage, {names[0]}, is the arriving data: omit @ for that)")
    params = {"at_stage": stage} if stage else {}
    return FaultSpec(fault_type=ftype, target=column, params=params, seed=0)


def _add_fetch_signal(manifest: dict, stage: str, retries: int, seconds: float) -> None:
    """Put the source's retries/fetch time on the first stage's op signal (the ingest job)."""
    sig = manifest["operational_signals"][stage]
    manifest["operational_signals"][stage] = sig.model_copy(update={
        "retries": sig.retries + retries,
        "duration_seconds": round((sig.duration_seconds or 0.0) + seconds, 3)})


# ── NYC 311 ────────────────────────────────────────────────────────────────

def process_311_day(store, intent, d: date, run_kw: Optional[dict] = None,
                    fault: Optional[FaultSpec] = None) -> list:
    t0 = time.perf_counter()
    batch, retries = fetch_day(d)
    manifest = run_stages("nyc311", batch, uuid.uuid4().hex[:12], day_end_utc(d),
                          # `day` is still written for older branches; a test fault isn't the real day
                          day=None if fault else d.toordinal(), fault_spec=fault)
    manifest["probe"] = fault is not None  # a test fault must not count as the day's delivery
    _add_fetch_signal(manifest, "nyc311_raw", retries, time.perf_counter() - t0)
    incidents = process_run(manifest, store, intent, **(run_kw or {}))
    try:  # the day is committed: a broken stdout must not make it look failed
        print(f"{d}  rows={len(batch):>6}  retries={retries}  incidents={len(incidents)}"
              + (f"  [fault {fault.fault_type}]" if fault else ""))
    except OSError:
        pass
    return incidents


def process_311_range(store, intent, start: date, end: date, run_kw: Optional[dict] = None,
                      fault: Optional[FaultSpec] = None, failed: Optional[list] = None) -> int:
    """Process every complete day in ``[start, end]`` not already in the store. Returns runs made.

    A day that fails is logged and the rest go on; the failed days are added to *failed*,
    or, without that list, raised as one error at the end (a nonzero exit for the CLI).
    """
    errors: list = [] if failed is None else failed
    counts = daily_counts(start - timedelta(days=14), end + timedelta(days=2))
    made = 0
    d = start
    while d <= end:
        if fault is None and _delivered(store, d):
            pass
        elif not is_complete(d, counts):
            print(f"{d}  not complete yet (next day has {counts.get(d + timedelta(days=1), 0)} rows)")
        else:
            try:
                process_311_day(store, intent, d, run_kw, fault)
                made += 1
            except Exception:  # one bad day (e.g. an empty answer) must not block the others
                logger.exception("%s failed; it stays unrecorded and is retried later", d)
                errors.append(d)
        d += timedelta(days=1)
    if failed is None and errors:
        raise RuntimeError(f"{len(errors)} complete day(s) failed to ingest: {', '.join(map(str, errors))}")
    return made


def _delivered(store, d: date) -> bool:
    """Day *d* has a delivered run: one whose period ends after D-1's real end and by D's
    (from the real day ends, so 23- and 25-hour DST days work)."""
    return store.has_period("nyc311", day_end_utc(d - timedelta(days=1)), day_end_utc(d))


def late_run(store, intent, d: date, now: datetime, run_kw: Optional[dict] = None) -> bool:
    """Record the one 'publisher late' run for day *d* once it is overdue. Returns True if made."""
    run_id = f"late-{d.isoformat()}"
    if _delivered(store, d) or store.get_run(run_id) is not None:
        return False
    if now < day_end_utc(d) + OVERDUE_AFTER:
        return False
    # A probe: it never counts as the day's delivery, so D is still processed when it arrives;
    # the "late" delivery id makes the core record it once.
    manifest = run_stages("nyc311", nyc311_frame([]), run_id, day_end_utc(d), day=None)
    manifest.update(probe=True, delivery_id="late")
    sig = manifest["operational_signals"]["nyc311_raw"]
    manifest["operational_signals"]["nyc311_raw"] = sig.model_copy(
        update={"status": JobStatus.skipped, "exit_code": None})
    incidents = process_run(manifest, store, intent, **(run_kw or {}))
    print(f"{d}  OVERDUE: not published in full by {(day_end_utc(d) + OVERDUE_AFTER).isoformat()}"
          f"  incidents={len(incidents)}")
    return True


def watch_311(store, intent, run_kw: Optional[dict] = None, interval_s: int = 3600) -> None:
    while True:
        now = pd.Timestamp.now(tz="UTC").to_pydatetime()
        today = pd.Timestamp.now(tz=NYC_TZ).date()
        try:
            failed: list = []
            process_311_range(store, intent, today - timedelta(days=14), today - timedelta(days=1), run_kw,
                              failed=failed)
            for back in range(1, 15):
                if today - timedelta(days=back) not in failed:  # published, just not ingested yet: not late
                    late_run(store, intent, today - timedelta(days=back), now, run_kw)
        except Exception:
            logger.exception("Watch tick failed; trying again next tick")
        time.sleep(interval_s)


# ── Wikimedia ──────────────────────────────────────────────────────────────

def run_wiki(store, intent, window_s: float, minutes: Optional[float], run_kw: Optional[dict] = None,
             fault: Optional[FaultSpec] = None, stream=None) -> int:
    # The duration counts windows, not wall time: windows collected while a slow run was
    # processed are still drained, and none ending after the duration is waited for.
    left = int(minutes * 60 // window_s) if minutes is not None else None
    if left == 0:
        print(f"--minutes {minutes} is shorter than one {window_s:g}s window: nothing to capture")
        return 0
    ev, scale = intent.expected_volume, window_s / 60  # the contract's limits are per 60 s
    if ev is not None:
        intent = intent.model_copy(update={"expected_volume": ev.model_copy(update={
            "min_rows": max(round(ev.min_rows * scale), 1), "max_rows": max(round(ev.max_rows * scale), 1)})})
    made = 0
    # No "already stored" skip: a restart starts a fresh set of windows (the resume point lives in
    # memory only), so it never repeats a stored window end.
    for batch, reconnects, window_end in (stream if stream is not None else windows(window_s)):
        t0 = time.perf_counter()
        manifest = run_stages("wiki_rc", batch, uuid.uuid4().hex[:12], window_end,
                              # epoch minute, still written for older branches
                              day=None if fault else int(window_end.timestamp() // 60),
                              fault_spec=fault)
        manifest["probe"] = fault is not None
        _add_fetch_signal(manifest, "wiki_raw", reconnects, 0.0)
        incidents = process_run(manifest, store, intent, **(run_kw or {}))
        made += 1
        print(f"{window_end:%H:%M:%S}  rows={len(batch):>5}  reconnects={reconnects}  "
              f"incidents={len(incidents)}  ({time.perf_counter() - t0:.2f}s)")
        fault = None  # a test fault applies to one window
        if left is not None:
            left -= 1
            if left == 0:
                break
    return made


# ── Report ─────────────────────────────────────────────────────────────────

def _csv_value(v):
    """A category distribution would put a page of numbers in one cell: its three largest shares instead."""
    if isinstance(v, dict) and len(v) > 3 and all(isinstance(x, (int, float)) for x in v.values()):
        top = sorted(v.items(), key=lambda kv: -kv[1])[:3]
        return ", ".join(f"{k} {x:.0%}" for k, x in top) + f" (+{len(v) - 3} more)"
    return v


def report(store, dataset: str, out: Path) -> dict:
    """Alerts per run and per check; CSV with an empty `verdict` column for labelling."""
    incidents = [i for i in store.list_incidents(100_000) if i.dataset == dataset]
    runs = store.count_runs(dataset)
    run_of = {i.incident_id: store.get_run(i.run_id) or {} for i in incidents}
    late = [i for i in incidents if run_of[i.incident_id].get("probe")
            and run_of[i.incident_id].get("delivery_id") == "late"]
    faults = [i for i in incidents if run_of[i.incident_id].get("probe") and i not in late]
    regular = [i for i in incidents if i not in late and i not in faults]
    checks = Counter((a.stage, a.check_type.value, a.metric) for i in regular for a in i.anomalies)

    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["incident_id", "run_id", "when", "stage", "checks", "metrics",
                    "observed", "expected", "severity", "status", "verdict"])
        for i in sorted(incidents, key=lambda x: x.created_at):
            a = i.anomalies[0]
            end = run_of[i.incident_id].get("period_end") or i.created_at
            # 311: the NYC day the data covers (its period ends at the midnight after it); wiki: window end
            when = ((pd.Timestamp(end).tz_convert(NYC_TZ) - pd.Timedelta(seconds=1)).date().isoformat()
                    if dataset == "nyc311" else pd.Timestamp(end).isoformat())
            w.writerow([i.incident_id, i.run_id, when, i.stage,
                        ";".join(sorted({x.check_type.value for x in i.anomalies})),
                        ";".join(sorted({x.metric for x in i.anomalies})),
                        _csv_value(a.observed), _csv_value(a.expected), i.severity.value,
                        i.status.value, ""])

    print(f"\n{dataset}: {runs} runs, {len(regular)} incidents "
          f"({len(regular) / runs:.2f} per run)" if runs else f"\n{dataset}: no runs")
    if late:
        print(f"  + {len(late)} overdue-day incidents (not counted per run)")
    if faults:
        print(f"  + {len(faults)} incidents from --fault test runs (not counted)")
    print("  Alerts were not judged: this is an alert rate, not a false-alarm rate.")
    for (stage, check, metric), n in checks.most_common():
        print(f"  {n:>4}  {stage:<14} {check:<12} {metric}")
    print(f"  CSV: {out}")
    return {"runs": runs, "incidents": len(regular), "late": len(late), "faults": len(faults),
            "checks": dict(checks)}


# ── CLI ────────────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sentinel try", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dataset", choices=["nyc311", "wiki_rc"])
    ap.add_argument("--from", dest="start", type=date.fromisoformat, help="nyc311: first day (YYYY-MM-DD)")
    ap.add_argument("--to", dest="end", type=date.fromisoformat, help="nyc311: last day, inclusive")
    ap.add_argument("--watch", action="store_true", help="nyc311: check hourly for new complete or overdue days")
    ap.add_argument("--window", type=float, default=60, help="wiki_rc: window length in seconds")
    ap.add_argument("--minutes", type=float, help="wiki_rc: stop after this many minutes")
    ap.add_argument("--llm", action="store_true", help="LLM root-cause report per new incident (costs a call each)")
    ap.add_argument("--fault", help="inject a labelled test fault: TYPE:COLUMN, or TYPE:COLUMN@STAGE for a bug "
                                    "in a stage. Only the second stage takes @ (nyc311_typed / wiki_typed). "
                                    "Test runs never mark a day as done.")
    ap.add_argument("--report", action="store_true", help="print alerts per run/check and write a CSV")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if args.window <= 0:
        ap.error("--window must be a positive number of seconds")
    if args.minutes is not None and args.minutes < 0:
        ap.error("--minutes must not be negative")
    try:
        fault = parse_fault(args.fault, args.dataset)
    except ValueError as exc:
        ap.error(str(exc))
    store = SentinelStore(config.DB_URL)
    intent = load_intent(args.dataset)
    if args.report:
        report(store, args.dataset, config.DATA_DIR / f"{Path(config.DB_URL).stem}_alerts_{args.dataset}.csv")
        return 0
    run_kw = run_kwargs(args.llm, ap.error)

    try:
        if args.dataset == "nyc311":
            if args.watch:
                watch_311(store, intent, run_kw)
            elif args.start and args.end:
                process_311_range(store, intent, args.start, args.end, run_kw, fault)
            else:
                ap.error("nyc311 needs --from and --to, or --watch")
        else:
            run_wiki(store, intent, args.window, args.minutes, run_kw, fault)
    except StreamBlocked as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:  # Ctrl+C: a run in progress has rolled back (store.transaction)
        print("Stopped.", file=sys.stderr)
        return 130
    return 0


def run_kwargs(llm: bool, error) -> dict:
    """The demo's layers for :func:`process_run`: memory of past incidents, Slack, and with *llm*
    the LLM report. *error* reports an --llm that can't work (argparse's ``ap.error``)."""
    # Memory follows the DB file (config.CHROMA_DIR), shared with the dashboard's decisions.
    from sentinel.memory.store import MemoryStore
    try:
        memory = MemoryStore(str(config.CHROMA_DIR))
    except ImportError as exc:  # the core install: runs work, past incidents just aren't recalled
        print(f"{exc} (running without incident memory)", file=sys.stderr)
        memory = None
    run_kw = {"memory_store": memory, "slack_webhook": config.SLACK_WEBHOOK_URL, "reporter": None}
    if llm:
        from sentinel.reasoning.reporter import make_reporter
        try:
            run_kw["reporter"] = make_reporter()
        except (ImportError, RuntimeError, ValueError) as exc:  # extra missing, no key, unknown provider
            error(f"--llm: {exc}")
    return run_kw


if __name__ == "__main__":
    sys.exit(main())
