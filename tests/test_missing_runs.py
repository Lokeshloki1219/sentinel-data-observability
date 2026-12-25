"""A run that never came: noticed from the contract's schedule, by a check that isn't the pipeline."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from sentinel import cli
from sentinel.config import config
from sentinel.governance.approval import process_resolution
from sentinel.intent.parser import load_intent
from sentinel.observability.store import _RUNS_INDEX, SentinelStore
from sentinel.orchestrator import observe_run
from sentinel.schedule import check_late, next_run
from sentinel.schemas import (
    DecisionType,
    IncidentStatus,
    IntentConfig,
    ReasonCode,
    Resolution,
    SeverityLevel,
)
from sentinel.views import sentence
from tests import test_store_backends

pg_url, db, store = test_store_backends.pg_url, test_store_backends.db, test_store_backends.store  # shared fixtures

UTC = timezone.utc
NOW = datetime.now(UTC)
DAILY = f"{NOW.minute} {NOW.hour} * * *"  # due at this time every day


def contract(dataset="orders", cron=DAILY, **kw):
    return IntentConfig(**{**dict(dataset=dataset, owner="t", criticality="high", freshness_sla_minutes=0,
                                  expected_schedule_cron=cron), **kw})


def ran(store, days_ago=0.0, period_days_ago=None, c=None, **kw):
    """A run recorded *days_ago*, covering the period that ended *period_days_ago* (default: the same)."""
    c = c or contract()
    period = NOW - timedelta(days=days_ago if period_days_ago is None else period_days_ago)
    opened = observe_run(store, c, stages={"t": pd.DataFrame({"a": [1]})}, period_end=period, slack_webhook="", **kw)
    if days_ago:
        store._execute("UPDATE runs SET recorded_at = ? WHERE seq = (SELECT MAX(seq) FROM runs)",
                       [NOW - timedelta(days=days_ago)])
    return opened


# ── the schedule ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cron, after, tz, due", [
    ("0 6 * * *", "2026-12-24T05:59", "UTC", "2026-12-24T06:00"),
    ("0 6 * * *", "2026-12-24T06:00", "UTC", "2026-12-25T06:00"),          # strictly after
    ("*/15 * * * *", "2026-12-24T06:07", "UTC", "2026-12-24T06:15"),
    ("0 */6 * * *", "2026-12-24T18:30", "UTC", "2026-12-25T00:00"),
    ("30 7 * * MON-FRI", "2026-12-25T08:00", "UTC", "2026-12-28T07:30"),   # a Friday, then Monday
    ("0 0 * * 7", "2026-12-24T00:00", "UTC", "2026-12-27T00:00"),          # 7 is Sunday too
    ("0 0 1,15 * *", "2026-12-24T00:00", "UTC", "2027-01-01T00:00"),
    ("0 0 13 * 5", "2026-12-24T00:00", "UTC", "2026-12-25T00:00"),         # both set: either day counts
    ("0 0 29 2 *", "2026-12-24T00:00", "UTC", "2028-02-29T00:00"),
    ("@daily", "2026-12-24T10:00", "UTC", "2026-12-25T00:00"),
    ("0 6 * * *", "2026-12-24T00:00", "America/New_York", "2026-12-24T11:00"),
    ("0 6 * * *", "2026-07-24T00:00", "America/New_York", "2026-07-24T10:00"),  # summer time
])
def test_the_next_time_a_schedule_is_due(cron, after, tz, due):
    at = lambda s: datetime.fromisoformat(s).replace(tzinfo=UTC)  # noqa: E731
    assert next_run(cron, at(after), tz) == at(due)


@pytest.mark.parametrize("cron", ["daily", "0 6 * *", "60 * * * *", "0 6 * * MONDAY", "*/0 * * * *", "5-1 * * * *",
                                  "0 0 30 2 *", "0 0 L * *", "@reboot"])
def test_a_schedule_that_makes_no_sense_is_refused_when_the_file_is_read(cron, tmp_path):
    path = tmp_path / "orders.yaml"
    path.write_text(f"dataset: orders\nowner: t\nexpected_schedule_cron: '{cron}'\n")
    with pytest.raises(ValueError, match="expected_schedule_cron") as err:
        load_intent(str(path))
    assert cron in str(err.value)


# ── the alert ──────────────────────────────────────────────────────────────────

def test_one_alert_per_outage_that_closes_when_a_run_comes_and_a_new_one_next_time(store):
    ran(store, days_ago=5.5)
    due = next_run(DAILY, NOW - timedelta(days=5.5))
    assert check_late(store, now=due + timedelta(minutes=59)) == []       # still inside its hour of grace
    (inc,) = check_late(store, now=due + timedelta(minutes=61))
    assert (inc.dataset, inc.severity, inc.anomalies[0].metric) == (
        "orders", SeverityLevel.high, "external.sentinel_run_missing")
    assert sentence(inc).startswith("No run of orders when expected: due ")
    assert check_late(store, now=due + timedelta(minutes=61)) == []       # the same outage, asked again
    assert check_late(store, now=NOW) == []                               # and days later
    ran(store)
    assert store.get_incident(inc.incident_id).status == IncidentStatus.resolved
    assert check_late(store, now=NOW + timedelta(minutes=30)) == []
    store._execute("UPDATE runs SET recorded_at = ? WHERE seq = (SELECT MAX(seq) FROM runs WHERE NOT probe)",
                   [NOW - timedelta(days=1.5)])                           # and then it stops again
    assert len(check_late(store, now=NOW)) == 1


def test_data_that_is_always_days_behind_is_not_late(store):
    ran(store, days_ago=0.5, period_days_ago=4)  # today's run, on data four days old
    assert check_late(store, now=NOW) == []


def test_a_backfill_does_not_hide_a_missing_run_but_another_try_of_the_newest_day_counts(store):
    ran(store, days_ago=3.5)
    ran(store, days_ago=0.5, period_days_ago=30)  # someone loads an old day
    (inc,) = check_late(store, now=NOW)
    ran(store, period_days_ago=29)
    assert store.get_incident(inc.incident_id).status == IncidentStatus.open
    ran(store, period_days_ago=3.5)
    assert store.get_incident(inc.incident_id).status == IncidentStatus.resolved


def test_a_dismissed_outage_stays_quiet_and_the_next_one_alerts(store):
    ran(store, days_ago=9.5)
    (inc,) = check_late(store, now=NOW - timedelta(days=5))
    process_resolution(Resolution(incident_id=inc.incident_id, decision=DecisionType.rejected,
                                  reason=ReasonCode.not_a_problem, decided_by="t", decided_at=NOW), inc, store, None)
    assert check_late(store, now=NOW) == []
    ran(store, days_ago=2.5)
    assert len(check_late(store, now=NOW)) == 1


def test_only_datasets_with_a_schedule_that_have_run_are_watched(store):
    ran(store, days_ago=9, c=contract("no_schedule", cron=""))
    ran(store, days_ago=9, c=contract("transactions"), source={"kind": "demo", "day": 1})  # nobody runs it daily
    assert check_late(store, now=NOW) == []


def test_the_grace_and_the_time_zone_come_from_the_contract(store):
    ran(store, days_ago=0.1, c=contract(late_after_minutes=600))
    ran(store, days_ago=0.1, c=contract("trips", schedule_tz="Etc/GMT+3"))  # due three hours later than in UTC
    late = lambda hours: [i.dataset for i in check_late(store, now=NOW + timedelta(hours=hours))]  # noqa: E731
    assert [late(h) for h in (3.5, 4.5, 9.5, 10.5)] == [[], ["trips"], [], ["orders"]]
    with pytest.raises(ValueError, match="schedule_tz"):
        contract(schedule_tz="Mars")
    with pytest.raises(ValueError, match="late_after_minutes"):
        contract(late_after_minutes=-1)


def test_a_bad_schedule_from_an_older_version_does_not_stop_the_others(store, caplog):
    ran(store, days_ago=3.5, c=contract("a_bad", cron="daily"))
    ran(store, days_ago=3.5, c=contract("orders"))
    with caplog.at_level(logging.WARNING):
        assert [i.dataset for i in check_late(store, now=NOW)] == ["orders"]
    assert "a_bad" in caplog.text and "daily" in caplog.text


def test_a_stored_contract_that_no_longer_opens_does_not_stop_the_others(store, caplog):
    ran(store, days_ago=3.5, c=contract("a_broken"))
    ran(store, days_ago=3.5)
    store._execute("UPDATE contracts SET data = ? WHERE dataset = 'a_broken'", ['{"dataset": "a_broken"}'])
    with caplog.at_level(logging.WARNING):
        assert [i.dataset for i in check_late(store, now=NOW)] == ["orders"]
    assert "a_broken" in caplog.text


def test_a_schedule_in_utc_needs_no_time_zone_data(monkeypatch):
    def none_here(key):
        raise KeyError(key)
    monkeypatch.setattr("sentinel.schemas.ZoneInfo", none_here)
    monkeypatch.setattr("sentinel.schedule.ZoneInfo", none_here)
    assert next_run(DAILY, NOW, contract().schedule_tz) > NOW


def test_runs_recorded_before_the_upgrade_raise_no_alarm_that_day(tmp_path):
    path = str(tmp_path / "s.duckdb")
    old = SentinelStore(path)
    ran(old, days_ago=9)
    old._execute("DROP INDEX runs_attempt")
    old._execute("ALTER TABLE runs DROP COLUMN recorded_at")  # as 0.1.4 left it
    old._execute(_RUNS_INDEX)
    old.close()
    store = SentinelStore(path)
    assert check_late(store, now=datetime.now(UTC)) == []
    assert len(check_late(store, now=NOW + timedelta(days=2))) == 1
    store.close()


# ── who asks ───────────────────────────────────────────────────────────────────

def test_the_command_says_what_is_late_and_posts_to_slack(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "s.duckdb")
    monkeypatch.setattr(config, "DB_URL", path)
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "https://hooks.example/x")
    sent = []
    monkeypatch.setattr("sentinel.orchestrator.send_incident_to_slack",
                        lambda inc, url: sent.append((inc.dataset, url)))
    s = SentinelStore(path)
    ran(s, days_ago=3.5)
    s.close()
    assert cli.main(["check-late"]) == 0
    assert "No run of orders when expected" in capsys.readouterr().out
    assert sent == [("orders", "https://hooks.example/x")]
    assert cli.main(["check-late"]) == 0
    assert "Nothing new is late" in capsys.readouterr().out and len(sent) == 1


def test_the_command_creates_no_store(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "DB_URL", str(tmp_path / "nothing.duckdb"))
    assert cli.main(["check-late"]) == 1
    assert "nothing.duckdb" in capsys.readouterr().err and list(tmp_path.iterdir()) == []
