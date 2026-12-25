"""Runs that never came (``sentinel check-late``).

Every other check looks at a run that arrived. A pipeline that stopped sends nothing, so something
else has to ask: this command from a scheduler, or the web app while it is up. The contract's
``expected_schedule_cron`` says when a run is due.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Set
from zoneinfo import ZoneInfo

from sentinel.config import config
from sentinel.schemas import CheckStatus, ExternalCheck, Incident

logger = logging.getLogger(__name__)

MISSING_RUN = "sentinel_run_missing"  # the check's name; its symptom is external.sentinel_run_missing

_MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
_DAYS = {d: i for i, d in enumerate("SUN MON TUE WED THU FRI SAT".split())}
_NICKNAMES = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
              "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
_FIELDS = ((0, 59, {}), (0, 23, {}), (1, 31, {}), (1, 12, _MONTHS), (0, 7, _DAYS))


def _values(text: str, low: int, high: int, names: dict) -> Set[int]:
    """The numbers one cron field stands for: ``*``, ``5``, ``1-5``, ``*/15``, ``MON,WED``."""
    out: Set[int] = set()
    for part in text.upper().split(","):
        span, stepped, step = part.partition("/")
        first, ranged, last = ("*", "", "") if span == "*" else span.partition("-")
        a = low if first == "*" else names[first] if first in names else int(first)
        b = (high if first == "*" or stepped else a) if not ranged else names[last] if last in names else int(last)
        if names is _DAYS and ranged and b == 0:
            b = 7  # FRI-SUN
        if not low <= a <= b <= high or (stepped and int(step) < 1):
            raise ValueError(part)
        out.update(range(a, b + 1, int(step) if stepped else 1))
    return out


def next_run(cron: str, after: datetime, tz: Optional[str] = None) -> datetime:
    """The first time after *after* that *cron* (five fields, or ``@daily`` and the like) is due, in UTC.
    The schedule is read in the time zone *tz*, else UTC."""
    bad = f"expected_schedule_cron {cron!r} is not a schedule"
    fields = _NICKNAMES.get(cron.strip().lower(), cron).split()
    if len(fields) != 5:
        raise ValueError(f"{bad}: it needs five fields (minute hour day month weekday), such as '0 6 * * *'")
    try:
        minutes, hours, days, months, weekdays = (_values(f, *spec) for f, spec in zip(fields, _FIELDS))
    except ValueError as exc:
        raise ValueError(f"{bad}: can't read {str(exc)!r}") from None
    weekdays = {d % 7 for d in weekdays}
    either = not fields[2].startswith("*") and not fields[4].startswith("*")  # cron: both set means either day
    zone = ZoneInfo(tz) if tz else timezone.utc
    start = after.astimezone(zone).date()
    for n in range(366 * 4 + 1):  # reaches the next 29 February
        day = start + timedelta(days=n)
        in_month, in_week = day.day in days, day.isoweekday() % 7 in weekdays
        if day.month not in months or not (in_month or in_week if either else in_month and in_week):
            continue
        for hour in sorted(hours):
            for minute in sorted(minutes):
                due = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone).astimezone(timezone.utc)
                if due > after:
                    return due
    raise ValueError(f"{bad}: no such day ever comes")


def check_late(store, now: Optional[datetime] = None) -> List[Incident]:
    """Open one incident per dataset whose next run is overdue; returns the new ones (not yet posted to Slack).

    Only datasets that have run before are known. The alert is a probe: it never counts as a run, and
    asking again during the same outage opens nothing. The next run closes it.
    """
    from sentinel.orchestrator import observe_run  # it loads contracts, whose parser needs next_run

    now = now or datetime.now(timezone.utc)
    opened: List[Incident] = []
    for dataset in store.contract_datasets():
        last = store.last_delivery(dataset)
        if last is None or last["source"].get("kind") == "demo":  # nobody runs the demo on its schedule
            continue
        try:
            contract = store.get_contract(dataset)
            if not contract.expected_schedule_cron:
                continue
            due = next_run(contract.expected_schedule_cron, last["recorded_at"], contract.schedule_tz)
        except ValueError as exc:  # built in code, or stored by another version
            logger.warning("%s is not watched for missing runs: %s", dataset, exc)
            continue
        # shortcut: a run is only known by when it was recorded, so one that ends after the next is due
        # counts for that one too; record what each run was scheduled for if that hides real gaps.
        if now <= due + timedelta(minutes=contract.late_after_minutes):
            continue
        opened += observe_run(store, contract, period_end=due, probe=True, delivery_id="late", slack_webhook="",
                              source={"kind": "schedule"}, checks=[ExternalCheck(
                                  name=MISSING_RUN, status=CheckStatus.fail, stage=dataset,
                                  message=f"No run of {dataset} when expected: due {due:%Y-%m-%d %H:%M} UTC, "
                                          f"last one recorded {last['recorded_at']:%Y-%m-%d %H:%M} UTC")])
    return opened


def main(argv: Optional[List[str]] = None) -> int:
    """``sentinel check-late``."""
    from sentinel.observability.store import SentinelStore, display_db, is_postgres_url
    from sentinel.orchestrator import _post_to_slack
    from sentinel.views import sentence

    argparse.ArgumentParser(prog="sentinel check-late", description="Alert on datasets whose next run is overdue by "
                            "their contract's expected_schedule_cron. Run it every few minutes, from "
                            "something other than the pipeline it watches.").parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if not is_postgres_url(config.DB_URL) and not Path(config.DB_URL).is_file():  # opening it would create one
        print(f"No Sentinel store at {display_db(config.DB_URL)}. Set SENTINEL_DB_URL or SENTINEL_HOME to the "
              "ones your pipeline uses.", file=sys.stderr)
        return 1
    store = SentinelStore.open(config.DB_URL, wait_seconds=60)
    try:
        incidents = check_late(store)
    finally:
        store.close()
    _post_to_slack(incidents, config.SLACK_WEBHOOK_URL)
    for incident in incidents:
        print(f"{incident.incident_id}  {sentence(incident)}")
    if not incidents:
        print("Nothing new is late.")
    return 0
