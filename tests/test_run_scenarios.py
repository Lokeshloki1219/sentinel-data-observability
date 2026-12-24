"""Run-model scenarios (plan PR 1): identity, re-runs, probes, time and the upgrade of old files.

Each test is one sequence from the plan's Scenarios table; its number is in the test name.
"""

import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

import sentinel.pipeline.real_sources as rs  # noqa: E402
from sentinel import samples as live
from sentinel.governance.audit import verify_audit_chain  # noqa: E402
from sentinel.intent.parser import load_intent  # noqa: E402
from sentinel.observability.detection.engine import debounce  # noqa: E402
from sentinel.observability.store import SentinelStore  # noqa: E402
from sentinel.orchestrator import observe_run, process_run  # noqa: E402
from sentinel.pipeline.faults import FaultSpec  # noqa: E402
from sentinel.pipeline.flows import reference_now_for_day, run_pipeline, run_stages  # noqa: E402
from sentinel.schemas import (  # noqa: E402
    ActionType,
    Anomaly,
    CheckStatus,
    CheckType,
    ExternalCheck,
    IncidentStatus,
    JobStatus,
    OperationalSignals,
    SeverityLevel,
)
from tests import old_db, test_real_sources  # noqa: E402

_SIZES = test_real_sources._SIZES
fake_311 = test_real_sources.fake_311  # the fixture, shared

PAYSIM = load_intent("transactions")
DROP = FaultSpec("row_drop", "", {"drop_pct": 0.6}, seed=7)


def day(store, d, fault=None, auto_resolve=True, **manifest_keys):
    """Process PaySim day *d*; returns (run_id, incidents)."""
    m = run_pipeline(d, fault_spec=fault, num_rows=2000)
    m.update(manifest_keys)
    return m["run_id"], process_run(m, store, PAYSIM, reporter=None, auto_resolve=auto_resolve)


def clean_days(store, days, **kw):
    for d in days:
        day(store, d, **kw)


def status(store, incident) -> IncidentStatus:
    return store.get_incident(incident.incident_id).status


def baseline_periods(store, d) -> list:
    before = store.get_metrics_before("transactions", "raw_transactions", reference_now_for_day(d), 30)
    return [m.ts_run for m in before]


# ── Identity and re-runs ───────────────────────────────────────────────────

def test_01_same_delivery_twice_is_one_run():
    s = SentinelStore(":memory:")
    for _ in range(2):
        day(s, 0, delivery_id="inv-1")
    assert s.count_runs("transactions") == 1


def test_02_new_delivery_for_a_period_is_the_next_attempt():
    s = SentinelStore(":memory:")
    first, _ = day(s, 0)
    second, _ = day(s, 0)
    run = s.get_run(second)
    assert (run["attempt"], run["rerun_of"]) == (2, first)
    assert s.get_run(first)["superseded"] and not run["superseded"]


def test_03_two_clean_attempts_take_one_baseline_slot():
    s = SentinelStore(":memory:")
    clean_days(s, [0, 1, 2, 1])
    periods = baseline_periods(s, 3)
    assert len(periods) == 3 and periods.count(reference_now_for_day(1)) == 1


def test_04_backfilled_day_has_no_later_days_in_its_baseline():
    s = SentinelStore(":memory:")
    clean_days(s, range(1, 11))
    assert baseline_periods(s, 0) == []


def test_05_fault_probe_keeps_the_real_day_in_the_baseline():
    s = SentinelStore(":memory:")
    clean_days(s, range(6))
    probe, _ = day(s, 3, fault=DROP, probe=True)
    assert s.get_run(probe)["attempt"] is None
    assert reference_now_for_day(3) in baseline_periods(s, 6)
    real = [r for r in s._fetchall("SELECT run_id FROM runs WHERE NOT probe AND day = 3")]
    assert len(real) == 1 and not s.get_run(real[0][0])["superseded"]


def test_06_clean_rerun_counts_toward_closing_the_incident():
    s = SentinelStore(":memory:")
    clean_days(s, range(7))         # (clean day 6 itself drifts a little, so D = 7 here)
    _, (inc,) = day(s, 7, fault=DROP)
    day(s, 7)                       # the re-run of D: attempt 2, clean
    day(s, 8)
    assert status(s, inc) != IncidentStatus.resolved
    day(s, 9)
    assert status(s, inc) == IncidentStatus.resolved


def test_07_rerun_that_fails_again_joins_its_incident():
    s = SentinelStore(":memory:")
    clean_days(s, range(6))
    _, (inc,) = day(s, 6, fault=DROP)
    rerun, new = day(s, 6, fault=DROP)
    assert new == [] and len(s.get_open_incidents()) == 1
    assert rerun in {a.run_id for a in s.get_incident(inc.incident_id).anomalies}


def test_07a_rerun_of_an_old_day_joins_its_own_incident_not_a_newer_one():
    s = SentinelStore(":memory:")
    clean_days(s, range(6), auto_resolve=False)
    _, (old,) = day(s, 6, fault=DROP, auto_resolve=False)
    clean_days(s, range(7, 11), auto_resolve=False)
    _, (newer,) = day(s, 11, fault=DROP, auto_resolve=False)
    rerun, new = day(s, 6, fault=DROP, auto_resolve=False)
    assert new == []
    assert rerun in {a.run_id for a in s.get_incident(old.incident_id).anomalies}
    assert rerun not in {a.run_id for a in s.get_incident(newer.incident_id).anomalies}


def test_07b_late_day_does_not_join_a_later_days_incident():
    s = SentinelStore(":memory:")
    clean_days(s, [0, 1, 2, 3, 4, 6, 7], auto_resolve=False)
    _, (later,) = day(s, 8, fault=DROP, auto_resolve=False)
    late, new = day(s, 5, fault=DROP, auto_resolve=False)
    assert new and late not in {a.run_id for a in s.get_incident(later.incident_id).anomalies}


def test_08_09_probe_incident_waits_for_new_runs_then_closes_with_the_real_day():
    s = SentinelStore(":memory:")
    clean_days(s, [0, 1, 2, 3, 4, 6, 7, 8])       # D=5 is missing, D+1..D+3 are stored
    _, (inc,) = day(s, 5, fault=DROP, probe=True)
    assert status(s, inc) != IncidentStatus.resolved  # stored later days were processed earlier
    day(s, 5)                                         # D arrives
    day(s, 9)
    assert status(s, inc) != IncidentStatus.resolved
    day(s, 10)
    assert status(s, inc) == IncidentStatus.resolved


def test_10_late_delivery_is_recorded_once():
    s = SentinelStore(":memory:")
    end = rs.day_end_utc(date(2026, 12, 5))
    assert s.record_run("a", "nyc311", end, delivery_id="late", probe=True) is True
    assert s.record_run("b", "nyc311", end, delivery_id="late", probe=True) is False


def test_10a_threads_recording_one_period_get_distinct_attempts():
    from concurrent.futures import ThreadPoolExecutor
    s = SentinelStore(":memory:")
    end = reference_now_for_day(3)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda k: s.record_run(f"r{k}", "transactions", end), range(16)))
    assert sorted(r[0] for r in s._fetchall("SELECT attempt FROM runs")) == list(range(1, 17))


def test_15_dst_day_is_not_counted_done_by_the_day_before():
    s = SentinelStore(":memory:")
    s.record_run("r", "nyc311", rs.day_end_utc(date(2027, 3, 13)))
    assert live._delivered(s, date(2027, 3, 13)) and not live._delivered(s, date(2027, 3, 14))


def test_16_short_wiki_windows_are_all_kept():
    s = SentinelStore(":memory:")
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    stream = [(rs.wiki_frame([]), 0, t0 + timedelta(seconds=30 * k)) for k in range(1, 7)]
    assert live.run_wiki(s, load_intent("wiki_rc"), 30, None, stream=stream) == 6
    assert s.count_runs("wiki_rc") == 6


def test_17_direct_process_run_incident_closes_after_three_clean_runs():
    s = SentinelStore(":memory:")
    clean_days(s, range(6))
    _, (inc,) = day(s, 6, fault=DROP)
    clean_days(s, [7, 8])
    assert status(s, inc) != IncidentStatus.resolved
    day(s, 9)
    assert status(s, inc) == IncidentStatus.resolved


def test_18_observe_run_periods_and_defaults():
    s = SentinelStore(":memory:")
    stages = run_pipeline(0, num_rows=2000)["batches"]
    for text in ("2024-01-02T00:00:00Z", "2024-01-02T00:00:00+00:00"):
        observe_run(s, PAYSIM, period_end=datetime.fromisoformat(text), stages=stages, delivery_id="d1")
    assert s.count_runs("transactions") == 1
    assert not s._has_table("raw_transactions")  # no copy of the team's rows by default
    with pytest.raises(ValueError, match="timezone-aware"):
        observe_run(s, PAYSIM, period_end=datetime(2024, 1, 3), stages=stages)


def test_18a_signals_only_run_on_a_new_dataset():
    s = SentinelStore(":memory:")
    when = datetime(2026, 12, 1, tzinfo=timezone.utc)
    sig = OperationalSignals(run_id="", job_name="load", status=JobStatus.success, started_at=when)
    assert observe_run(s, "nyc311", period_end=when, signals=[sig]) == []
    assert s.count_runs("nyc311") == 1


def test_18b_a_probe_does_not_take_the_real_deliverys_token():
    s = SentinelStore(":memory:")
    stages = run_pipeline(0, num_rows=2000)["batches"]
    when = reference_now_for_day(0)
    observe_run(s, PAYSIM, period_end=when, stages=stages, delivery_id="d1", probe=True)
    observe_run(s, PAYSIM, period_end=when, stages=stages, delivery_id="d1")
    observe_run(s, PAYSIM, period_end=when, stages=stages, delivery_id="d1")  # repeated: ignored
    assert s.count_runs("transactions") == 1


def test_18c_keeping_rows_under_a_reserved_name_is_refused_before_anything_is_stored():
    s = SentinelStore(":memory:")
    frame = run_pipeline(0, num_rows=200)["batches"]["raw_transactions"]
    with pytest.raises(ValueError, match="reserved"):
        observe_run(s, PAYSIM, period_end=reference_now_for_day(0), stages={"orders_quarantine": frame},
                    delivery_id="d1", keep_rows=True)
    assert s.count_runs("transactions") == 0


def test_18d_without_stored_rows_a_quarantine_stays_a_diagnosis():
    from sentinel.schemas import ActionType, CausedBy, ReasoningOutput, SuggestedAction

    class Quarantine:
        def generate_report(self, ctx):
            return ReasoningOutput(severity=SeverityLevel.high, likely_root_cause="x",
                                   caused_by=CausedBy.data_source, confidence=0.7,
                                   suggested_action=SuggestedAction(type=ActionType.quarantine_batch,
                                                                    target="raw_transactions")), True

    s = SentinelStore(":memory:")
    for d in range(6):
        observe_run(s, PAYSIM, period_end=reference_now_for_day(d),
                    stages=run_pipeline(d, num_rows=2000)["batches"], auto_resolve=False)
    incs = observe_run(s, PAYSIM, period_end=reference_now_for_day(6), reporter=Quarantine(),
                       stages=run_pipeline(6, fault_spec=DROP, num_rows=2000)["batches"])
    assert incs and all(i.status == IncidentStatus.open for i in incs)


def test_18e_an_empty_kept_stage_has_nothing_to_quarantine():
    from sentinel.schemas import ActionType, CausedBy, ReasoningOutput, SuggestedAction

    class Quarantine:
        def generate_report(self, ctx):
            return ReasoningOutput(severity=SeverityLevel.high, likely_root_cause="x",
                                   caused_by=CausedBy.data_source, confidence=0.7,
                                   suggested_action=SuggestedAction(type=ActionType.quarantine_batch,
                                                                    target="raw_transactions")), True

    s = SentinelStore(":memory:")
    for d in range(6):
        observe_run(s, PAYSIM, period_end=reference_now_for_day(d), keep_rows=True,
                    stages=run_pipeline(d, num_rows=2000)["batches"], auto_resolve=False)
    stages = run_pipeline(6, num_rows=2000)["batches"]
    stages["raw_transactions"] = stages["raw_transactions"].iloc[0:0]  # the stage delivered no rows
    incs = observe_run(s, PAYSIM, period_end=reference_now_for_day(6), reporter=Quarantine(),
                       keep_rows=True, stages=stages)
    assert incs and all(i.status == IncidentStatus.open for i in incs)


def test_19_superseded_failed_attempt_is_never_counted():
    s = SentinelStore(":memory:")
    clean_days(s, range(7))
    _, (inc,) = day(s, 7, fault=DROP)
    day(s, 7, fault=DROP)            # attempt 2 fails again
    day(s, 7)                        # attempt 3 clean
    day(s, 8)
    assert status(s, inc) != IncidentStatus.resolved
    day(s, 9)
    assert status(s, inc) == IncidentStatus.resolved


def test_20_probe_incident_does_not_absorb_the_next_real_symptom():
    s = SentinelStore(":memory:")
    clean_days(s, range(6))
    day(s, 5, fault=DROP, probe=True)
    _, real = day(s, 6, fault=DROP)
    assert real, "the real drop opens its own incident and alerts"


class _Memory:
    def __init__(self):
        self.records = []

    def has_record(self, incident_id):
        return False

    def add_record(self, record, is_negative=False):
        self.records.append(record)


def test_20a_dismissed_probe_creates_no_rules_and_no_memory():
    from types import SimpleNamespace

    from sentinel.governance.approval import _route_rejection
    from sentinel.governance.resolution import check_auto_resolution
    from sentinel.schemas import ReasonCode
    s, memory = SentinelStore(":memory:"), _Memory()
    clean_days(s, range(6))
    _, (dismissed,) = day(s, 5, fault=DROP, probe=True)
    _route_rejection(SimpleNamespace(reason=ReasonCode.not_a_problem), dismissed, s, memory)
    assert dismissed.status == IncidentStatus.suppressed and s.get_active_suppressions("transactions") == []
    _, (noted,) = day(s, 4, fault=DROP, probe=True)
    _route_rejection(SimpleNamespace(reason=ReasonCode.will_fix_manually, manual_fix_note="x"), noted, s, memory)
    _, (watched,) = day(s, 5, fault=DROP, probe=True)
    clean_days(s, [6, 7, 8], auto_resolve=False)
    assert watched.incident_id in check_auto_resolution(s, memory_store=memory, intent=PAYSIM)
    assert memory.records == []  # a test fault is no past example for real diagnoses
    _, real = day(s, 9, fault=DROP)
    assert real, "the same real drop still alerts"


def test_02a_run_picker_shows_the_latest_attempt_first():
    s = SentinelStore(":memory:")
    day(s, 0)
    second, _ = day(s, 0)
    assert s.list_runs("transactions", 1) == [second]


def _medium(run_id, metric="null_rate.amount"):
    return Anomaly(anomaly_id=uuid.uuid4().hex, run_id=run_id, dataset="transactions",
                   stage="raw_transactions", metric=metric, check_type=CheckType.null_rate,
                   observed=0.2, expected=0.0, deviation=2.0, severity_hint=SeverityLevel.medium,
                   detected_at=datetime.now(timezone.utc))


def test_21_probe_does_not_reset_a_real_streak():
    s = SentinelStore(":memory:")
    assert debounce([_medium("D")], [], s) == []
    debounce([_medium("P", metric="volume.row_count")], [], s, probe=True)
    assert debounce([_medium("D1")], [], s), "the second real drift in a row alerts"


def test_22_probe_with_the_drift_alerts_but_leaves_the_streak():
    s = SentinelStore(":memory:")
    debounce([_medium("D")], [], s)
    assert debounce([_medium("P")], [], s, probe=True)
    assert s.get_anomaly_streaks("transactions", "raw_transactions") == {"null_rate.amount": 1}



def test_21b_a_backfilled_day_neither_reads_nor_moves_the_count():
    s = SentinelStore(":memory:")
    assert debounce([_medium("D")], [], s) == []
    assert debounce([_medium("D-10")], [], s, backfill=True) == [], "no stale alert off the latest day's count"
    assert s.get_anomaly_streaks("transactions", "raw_transactions") == {"null_rate.amount": 1}


def test_21c_a_clean_backfilled_day_keeps_the_latest_count():
    s = SentinelStore(":memory:")
    day(s, 12)  # the latest delivered day
    s.set_anomaly_streak("transactions", "raw_transactions", "null_rate.amount", 1, "D12")
    day(s, 2)  # an older day, processed afterwards (a backfill)
    assert s.get_anomaly_streaks("transactions", "raw_transactions") == {"null_rate.amount": 1}
    day(s, 13)  # the next real day: a clean one breaks the streak as before
    assert "null_rate.amount" not in s.get_anomaly_streaks("transactions", "raw_transactions")


def test_21e_a_rerun_takes_its_attempts_place_in_the_streak():
    s = SentinelStore(":memory:")
    d10, d11 = reference_now_for_day(10), reference_now_for_day(11)
    s.record_run("A", "transactions", d10)
    assert debounce([_medium("A")], [], s) == []
    s.record_run("B", "transactions", d10)  # the same day re-run, drift still there
    assert debounce([_medium("B")], [], s) == [], "one bad day, seen twice, is not two in a row"
    s.record_run("C", "transactions", d11)
    assert debounce([_medium("C")], [], s), "the next day in a row alerts"


def test_21f_a_signals_only_attempt_between_repeats_is_still_one_day():
    s = SentinelStore(":memory:")
    d10 = reference_now_for_day(10)
    s.record_run("A", "transactions", d10)
    assert debounce([_medium("A")], [], s) == []
    s.record_run("B", "transactions", d10)  # signals only: no stage detection, streak untouched
    s.record_run("C", "transactions", d10)  # the first batch again
    assert debounce([_medium("C")], [], s) == [], "one bad day, seen twice, is not two in a row"


def test_22a_probe_metrics_stay_out_of_recent_history():
    s = SentinelStore(":memory:")
    real, _ = day(s, 0)
    day(s, 0, fault=DROP, probe=True)
    assert {m.run_id for m in s.get_recent_metrics("transactions", "raw_transactions")} == {real}


def test_22b_history_view_keeps_the_replaced_attempt():
    s = SentinelStore(":memory:")
    first, _ = day(s, 0, fault=DROP)
    rerun, _ = day(s, 0)
    assert [m.run_id for m in s.get_recent_metrics("transactions", "raw_transactions")] == [rerun]
    assert [m.run_id for m in s.get_recent_metrics("transactions", "raw_transactions",
                                                   with_replaced=True)] == [rerun, first]


# ── Upgrading files written by older code ──────────────────────────────────

START = date(2026, 11, 1)  # DST ends that day: its NYC midnight is 05:00Z, Chicago 23:00


@pytest.fixture
def old_311(tmp_path, monkeypatch, fake_311):
    """An old-format 311 file: 6 days, a late placeholder for D7, test faults on D2 (stored)
    and D8 (never delivered), written on a computer in Chicago."""
    old_db.in_chicago(monkeypatch)
    path = str(tmp_path / "real.duckdb")
    s, intent = SentinelStore(path), load_intent("nyc311")
    for k in range(9):
        fake_311[START + timedelta(days=k)] = _SIZES[k]
    for k in range(6):
        live.process_311_day(s, intent, START + timedelta(days=k))
    late = START + timedelta(days=7)
    process_run(run_stages("nyc311", rs.nyc311_frame([]), f"late-{late}", rs.day_end_utc(late)),
                s, intent)  # older code: a normal run with no day
    for k in (2, 8):
        live.process_311_day(s, intent, START + timedelta(days=k), fault=DROP)
    s.con.close()
    old_db.downgrade(path)
    return path


def test_11_13_old_file_upgrades_in_place(old_311, fake_311):
    stored = old_db.sql(old_311, "SELECT ts_run, data FROM run_metrics ORDER BY ts_run LIMIT 1")[0]
    assert old_db.sql(old_311, "SELECT data_type FROM information_schema.columns "
                      "WHERE table_name = 'run_metrics' AND column_name = 'ts_run'") == [("TIMESTAMP",)]
    utc = pd.Timestamp(json.loads(stored[1])["ts_run"])
    assert stored[0] == utc.tz_convert(old_db.ZONE).tz_localize(None).to_pydatetime()  # Chicago wall time

    s, intent = SentinelStore(old_311), load_intent("nyc311")
    assert s._fetchall("SELECT COUNT(*) FROM run_metrics WHERE ts_run <> "
                       "CAST(json_extract_string(data, '$.ts_run') AS TIMESTAMPTZ)")[0][0] == 0
    assert s._fetchall("SELECT COUNT(*) FROM audit_log WHERE ts <> "
                       "CAST(json_extract_string(detail, '$.ts') AS TIMESTAMPTZ)")[0][0] == 0
    assert verify_audit_chain(s)[0]
    assert all(live._delivered(s, START + timedelta(days=k)) for k in range(6))
    assert not live._delivered(s, START + timedelta(days=7))  # only the placeholder
    assert not live._delivered(s, START + timedelta(days=8))  # only a test fault

    assert live.process_311_range(s, intent, START, START + timedelta(days=5)) == 0
    late = START + timedelta(days=7)
    assert s.get_run(f"late-{late}")["delivery_id"] == "late"
    assert not live.late_run(s, intent, late, rs.day_end_utc(late) + timedelta(days=30))
    fake_311[START + timedelta(days=9)] = _SIZES[9]  # day 8 is complete once day 9 starts
    assert live.process_311_range(s, intent, START + timedelta(days=8), START + timedelta(days=8)) == 1
    assert s.get_audit_rows(5), "the audit tab reads TIMESTAMPTZ values (pytz installed)"
    # The upgrade keeps the order the runs happened: D2's real run came before its test fault.
    assert [p for p, in s._fetchall("SELECT probe FROM runs WHERE period_end = ? ORDER BY seq",
                                    [rs.day_end_utc(START + timedelta(days=2))])] == [False, True]


def test_11c_audit_rows_are_shown_in_utc(old_311):
    rows = SentinelStore(old_311).get_audit_rows()  # the computer is still in Chicago here
    assert rows and all(r[1].utcoffset() == timedelta(0) for r in rows)


def test_11a_old_file_first_opened_in_another_zone(old_311, monkeypatch):
    old_db.in_chicago(monkeypatch, "UTC")  # e.g. a Docker container
    s = SentinelStore(old_311)
    assert s._fetchall("SELECT COUNT(*) FROM audit_log WHERE ts <> "
                       "CAST(json_extract_string(detail, '$.ts') AS TIMESTAMPTZ)")[0][0] == 0


def test_11b_upgrade_stopped_after_the_type_change_is_repaired_at_the_next_open(old_311):
    import duckdb
    con = duckdb.connect(old_311)  # a crash after the type change: times not yet copied from the JSON
    con.execute("ALTER TABLE run_metrics ALTER ts_run SET DATA TYPE TIMESTAMPTZ USING CAST(ts_run AS TIMESTAMPTZ)")
    con.execute("UPDATE run_metrics SET ts_run = ts_run + INTERVAL 5 HOUR")
    con.close()
    s = SentinelStore(old_311)
    assert s._fetchall("SELECT COUNT(*) FROM run_metrics WHERE ts_run IS DISTINCT FROM "
                       "CAST(json_extract_string(data, '$.ts_run') AS TIMESTAMPTZ)")[0][0] == 0


def test_12_old_demo_rerun_becomes_attempt_two_and_can_be_rerun(tmp_path, monkeypatch):
    from sentinel.action.rerun import make_rerun_fn
    old_db.in_chicago(monkeypatch)
    path = str(tmp_path / "sentinel.duckdb")
    s = SentinelStore(path)
    parent, _ = day(s, 1)
    clean_days(s, [0, 2])
    m = run_pipeline(1, num_rows=2000)
    m["reference_now"] += timedelta(minutes=1)  # how the old dashboard stored a re-run
    process_run(m, s, PAYSIM, reporter=None)
    s.con.close()
    old_db.downgrade(path)
    old_db.sql(path, "UPDATE runs SET rerun_of = ? WHERE run_id = ?", [parent, m["run_id"]])

    s = SentinelStore(path)
    run = s.get_run(m["run_id"])
    assert (run["attempt"], run["period_end"]) == (2, reference_now_for_day(1))
    assert s.get_run(parent)["superseded"] and run["source"] == {"kind": "demo", "day": 1}
    assert s._fetchall("SELECT COUNT(DISTINCT ts_run) FROM run_metrics WHERE run_id IN (?, ?)",
                       [parent, m["run_id"]])[0][0] == 1

    new = make_rerun_fn(s, None)("raw_transactions", m["run_id"])["new_run_id"]
    assert (s.get_run(new)["source"], s.get_run(new)["attempt"]) == ({"kind": "demo", "day": 1}, 3)


def test_12c_older_branches_still_see_done_days(fake_311):
    s, intent = SentinelStore(":memory:"), load_intent("nyc311")
    fake_311[START] = _SIZES[0]
    live.process_311_day(s, intent, START)
    assert s._fetchall("SELECT day FROM runs")[0][0] == START.toordinal()


def test_14_run_added_by_older_code_is_filled_on_the_next_open(old_311):
    SentinelStore(old_311).con.close()  # upgrade
    data = json.loads(old_db.sql(old_311, "SELECT data FROM run_metrics LIMIT 1")[0][0])
    when = rs.day_end_utc(START + timedelta(days=20))
    data.update(run_id="oldcode", ts_run=when.isoformat())
    old_db.sql(old_311, "INSERT INTO run_metrics (run_id, dataset, stage, ts_run, data) VALUES (?, ?, ?, ?, ?)",
               ["oldcode", "nyc311", data["stage"], when, json.dumps(data)])
    old_db.sql(old_311, "INSERT INTO runs (run_id, dataset, day, fault_injected) VALUES (?, ?, ?, ?)",
               ["oldcode", "nyc311", (START + timedelta(days=20)).toordinal(), False])
    s = SentinelStore(old_311)
    run = s.get_run("oldcode")
    assert run["seq"] and (run["period_end"], run["attempt"]) == (when, 1)


def test_14a_a_job_signal_added_by_older_code_gets_its_dataset(old_311):
    SentinelStore(old_311).con.close()  # upgrade
    when = rs.day_end_utc(START + timedelta(days=20))
    data = json.loads(old_db.sql(old_311, "SELECT data FROM run_metrics LIMIT 1")[0][0])
    data.update(run_id="oldjob", ts_run=when.isoformat())
    old_db.sql(old_311, "INSERT INTO run_metrics (run_id, dataset, stage, ts_run, data) VALUES (?, ?, ?, ?, ?)",
               ["oldjob", "nyc311", data["stage"], when, json.dumps(data)])
    old_db.sql(old_311, "INSERT INTO runs (run_id, dataset, day, fault_injected) VALUES (?, ?, ?, ?)",
               ["oldjob", "nyc311", (START + timedelta(days=20)).toordinal(), False])
    old = sig("fetch").model_copy(update={"run_id": "oldjob"})
    old_db.sql(old_311, "INSERT INTO ops_signals (run_id, job_name, status, data) VALUES (?, ?, ?, ?)",
               ["oldjob", "fetch", "success", old.model_dump_json(by_alias=True)])  # no dataset: older code
    s = SentinelStore(old_311)
    assert [h.run_id for h in s.get_ops_history("nyc311", "fetch", when + timedelta(days=1))] == ["oldjob"]


# ── PR 2: signals, external checks, registry ───────────────────────────────

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def contract(tmp_path, name, **extra) -> str:
    """A minimal data contract file, loaded by path as a team would."""
    import yaml
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump({"dataset": name, "owner": "team", **extra}))
    return str(path)


def sig(job, status="success", duration=10.0, retries=0, upstream=()):
    return OperationalSignals(run_id="", job_name=job, status=JobStatus(status), started_at=T0,
                              duration_seconds=duration, retries=retries, upstream_jobs=list(upstream))


def obs(store, c, d, **kw):
    """One observed run of period day *d*; returns its incidents."""
    return observe_run(store, c, period_end=T0 + timedelta(days=d), **kw)


def test_24_failed_job_without_a_table_alerts_and_closes_after_three_clean_signals(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "jobs")
    (inc,) = obs(s, c, 0, signals=[sig("load", "failed")])
    assert (inc.stage, inc.anomalies[0].metric) == ("load", "operational.job_failed")
    for d in (1, 2):
        obs(s, c, d, signals=[sig("load")])
    assert status(s, inc) != IncidentStatus.resolved
    obs(s, c, 3, signals=[sig("load")])
    assert status(s, inc) == IncidentStatus.resolved


def test_24b_a_dismissed_skipped_job_does_not_hide_its_failures(tmp_path):
    from sentinel.governance.suppression import create_suppression_from_incident, rule_suppresses
    from sentinel.observability.detection.operational import check_operational
    from sentinel.schemas import Incident
    intent = load_intent(contract(tmp_path, "jobs"))

    def job(status):
        (a,) = check_operational(sig("load", status), [], "jobs", intent)
        return a
    skip_rule, = create_suppression_from_incident(
        Incident.model_construct(incident_id="i", dataset="jobs", anomalies=[job("skipped")]),
        SentinelStore(":memory:"))
    assert rule_suppresses(skip_rule, job("skipped"))
    assert not rule_suppresses(skip_rule, job("failed"))


def test_24c_a_job_that_stops_reporting_is_flagged(tmp_path):
    from sentinel.governance.resolution import unreported
    s, c = SentinelStore(":memory:"), contract(tmp_path, "jobs")
    (inc,) = obs(s, c, 0, signals=[sig("load", "failed")])
    for d in (1, 2, 3):
        obs(s, c, d, signals=[sig("other")])
    assert unreported(inc, s) == ["job load"]


def test_24a_upstream_failed_task_alerts(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "jobs")
    (inc,) = obs(s, c, 0, signals=[sig("fetch", "failed"), sig("build", "upstream_failed", upstream=["fetch"])])
    assert inc.stage == "fetch"  # the upstream job names the incident
    assert {a.metric for a in inc.anomalies} == {"operational.job_failed", "operational.upstream_failed"}


def test_25_job_limits_apply_only_to_named_jobs(tmp_path):
    s = SentinelStore(":memory:")
    c = contract(tmp_path, "feed", max_duration_seconds=30, max_retries=1,
                 job_limits={"fetch": {"max_duration_seconds": 60}})
    assert obs(s, c, 0, signals=[sig("wait_for_day", duration=6 * 3600, retries=9)]) == []
    (inc,) = obs(s, c, 1, signals=[sig("fetch", duration=120)])
    assert inc.anomalies[0].metric == "operational.timeout"


def test_26_same_job_name_in_two_datasets_has_separate_histories(tmp_path):
    s = SentinelStore(":memory:")
    a = contract(tmp_path, "a", job_limits={"load": {}})
    b = contract(tmp_path, "b", job_limits={"load": {}})
    for d in range(8):
        obs(s, a, d, signals=[sig("load", duration=10 + d % 2)])
    assert obs(s, b, 0, signals=[sig("load", duration=100)]) == []  # b has no history yet
    (inc,) = obs(s, a, 8, signals=[sig("load", duration=100)])
    assert inc.anomalies[0].metric == "operational.slow"


def check(status_, name="not_null_id"):
    return ExternalCheck(name=name, status=CheckStatus(status_), stage="customers")


def test_27_failed_check_closes_only_after_three_passes(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    (inc,) = obs(s, c, 0, checks=[check("fail")])
    assert (inc.stage, inc.anomalies[0].metric) == ("customers", "external.not_null_id")
    obs(s, c, 1, checks=[check("not_run")])   # not confirmation
    obs(s, c, 2, checks=[check("pass")])
    obs(s, c, 3, checks=[check("pass")])
    assert status(s, inc) != IncidentStatus.resolved
    obs(s, c, 4, checks=[check("pass")])
    assert status(s, inc) == IncidentStatus.resolved


def test_observe_run_gives_the_llm_report_its_code_version(tmp_path):
    seen = []

    class Reporter:
        def generate_report(self, ctx):
            seen.append(ctx.code_version)
            return None, False

    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    obs(s, c, 0, checks=[check("fail")], reporter=Reporter(), code_version="abc123")
    assert seen == ["abc123"]


def test_27b_a_check_that_stops_reporting_is_flagged_not_closed(tmp_path):
    from sentinel.governance.resolution import unreported
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    (inc,) = obs(s, c, 0, checks=[check("fail")])
    obs(s, c, 1)
    obs(s, c, 2)
    assert unreported(inc, s) == []  # only 2 later runs: still waiting normally
    obs(s, c, 3)
    assert unreported(inc, s) == ["external.not_null_id"]
    assert status(s, inc) != IncidentStatus.resolved
    obs(s, c, 4, checks=[check("pass")])
    assert unreported(inc, s) == []


def test_27a_check_statuses(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    (warn,) = obs(s, c, 0, checks=[check("warn", "w")])
    assert warn.anomalies[0].severity_hint == SeverityLevel.low   # warn alerts, at low severity
    (err,) = obs(s, c, 1, checks=[check("error", "e")])
    assert err.anomalies[0].severity_hint == SeverityLevel.high
    assert obs(s, c, 2, checks=[check("pass", "p"), check("not_run", "n")]) == []
    with pytest.raises(ValueError, match="unique"):  # results are keyed by name: refuse, don't crash mid-run
        obs(s, c, 3, checks=[check("pass", "p"), check("fail", "p")])
    with pytest.raises(ValueError, match="job names"):  # a failed first attempt must not vanish
        obs(s, c, 3, signals=[sig("fetch", JobStatus.failed), sig("fetch", JobStatus.success)])
    assert s.count_runs("shop") == 3


def test_31_default_observe_run_keeps_no_rows_and_offers_no_quarantine(tmp_path):
    from sentinel.action.executor import ActionExecutor
    from sentinel.action.preview import preview_action
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    obs(s, c, 0, stages={"customers": pd.DataFrame({"id": [1, 2]})})
    run_id = s._fetchall("SELECT run_id FROM runs")[0][0]
    assert not s._has_table("customers")
    preview = preview_action(ActionType.quarantine_batch, "customers", "shop", run_id=run_id, store=s)
    assert preview.rows_affected == 0 and "stored no rows" in preview.description
    res = ActionExecutor(s).execute(ActionType.quarantine_batch, "customers", run_id)
    assert not res["success"] and "stored no rows" in res["error"]


def test_registry_any_stage_name_and_targets_from_the_run(tmp_path):
    from sentinel.action.executor import ActionExecutor
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    obs(s, c, 0, stages={"dbt model: customers": pd.DataFrame({"id": [1]})}, signals=[sig("dbt_build")])
    run_id = s._fetchall("SELECT run_id FROM runs")[0][0]
    ex = ActionExecutor(s)
    assert ex.is_valid_target("dbt model: customers", run_id) and ex.is_valid_target("dbt_build", run_id)
    assert not ex.is_valid_target("raw_transactions", run_id)


def test_registry_kept_stage_name_of_another_dataset_is_refused(tmp_path):
    s = SentinelStore(":memory:")
    rows = {"orders": pd.DataFrame({"id": [1]})}
    obs(s, contract(tmp_path, "a"), 0, stages=rows, keep_rows=True)
    with pytest.raises(ValueError, match="orders"):
        obs(s, contract(tmp_path, "b"), 0, stages=rows, keep_rows=True)
    obs(s, contract(tmp_path, "b"), 0, stages=rows)  # not kept: no shared table, fine


def test_registry_contract_by_path_by_name_and_built_in(tmp_path, monkeypatch):
    path = contract(tmp_path, "jobs")
    assert load_intent(path).dataset == "jobs"
    monkeypatch.setenv("SENTINEL_CONTRACTS_DIR", str(tmp_path))
    assert load_intent("jobs").dataset == "jobs"
    assert load_intent("transactions").dataset == "transactions"  # built-in still found


def test_registry_step_is_read_only_where_the_contract_declares_it(tmp_path):
    from sentinel.observability.metrics import compute_metrics
    batch = pd.DataFrame({"step": [1, 2]})
    plain = compute_metrics("r", "x", "s", batch, [], T0, intent=load_intent(contract(tmp_path, "x")))
    assert plain.event_time_max is None
    paysim = compute_metrics("r", "transactions", "s", batch, [], T0, intent=PAYSIM)
    assert paysim.event_time_max == datetime(2024, 1, 1, 2, tzinfo=timezone.utc)


def test_registry_sweep_uses_the_stored_contract_of_another_dataset(tmp_path):
    from sentinel.governance.resolution import check_auto_resolution
    s, c = SentinelStore(":memory:"), contract(tmp_path, "jobs")
    (inc,) = obs(s, c, 0, signals=[sig("load", "failed")])
    for d in (1, 2, 3):
        obs(s, c, d, signals=[sig("load")], auto_resolve=False)
    check_auto_resolution(s, intent=PAYSIM)   # another dataset's run says nothing about this one
    assert status(s, inc) != IncidentStatus.resolved
    check_auto_resolution(s)                  # the sweep after a decision covers every dataset
    assert status(s, inc) == IncidentStatus.resolved


def test_registry_rerun_is_unavailable_outside_the_demo():
    from sentinel.action.rerun import rerun_unavailable
    assert rerun_unavailable({"source": {"kind": "demo", "day": 3}}) is None
    assert "sample" in rerun_unavailable({"source": {"kind": "sample"}})


def test_registry_old_run_of_a_team_dataset_gets_its_own_stages_and_no_kept_rows(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    obs(s, c, 0, stages={"customers": pd.DataFrame({"id": [1, 2]})})
    s._execute("UPDATE runs SET stages = NULL")  # as written before stages were recorded
    s._fill_old_stages()
    run_id = s._fetchall("SELECT run_id FROM runs")[0][0]
    assert s.run_stages(run_id) == {"data": ["customers"], "signals": [], "kept": False}


def test_a_stage_may_not_take_the_name_of_a_sentinel_table():

    from sentinel.observability.store import _OWN_TABLES
    s = SentinelStore(":memory:")
    tables = {r[0] for r in s._fetchall("SELECT table_name FROM information_schema.tables")}
    assert tables == _OWN_TABLES - {"sentinel_schema", "resolutions"}  # resolutions: only old stores have it
    for name in ("runs", "Incidents", "resolutions", "orders_quarantine"):
        with pytest.raises(ValueError, match="reserved"):
            s.save_batch(name, "r", pd.DataFrame({"id": [1]}))
    assert s._fetchall("SELECT COUNT(*) FROM runs")[0][0] == 0


def test_a_typed_phrase_with_an_accent_is_wrong_not_a_crash():
    from sentinel.governance.policy import confirmation_ok
    from sentinel.schemas import GateType
    assert confirmation_ok(GateType.typed_confirmation, "abc", "café") is False


# ── Gaps found by the PR 1 test review (each fails when its guarded line is removed) ──

def test_08b_backfilled_older_days_do_not_close_an_incident():
    s = SentinelStore(":memory:")
    clean_days(s, range(3, 10))
    _, (inc,) = day(s, 10, fault=DROP)
    clean_days(s, [0, 1, 2])
    assert status(s, inc) != IncidentStatus.resolved


def test_08c_clean_probes_do_not_close_a_real_incident():
    s = SentinelStore(":memory:")
    clean_days(s, range(7))
    _, (inc,) = day(s, 7, fault=DROP)
    for d in (8, 9, 10):
        day(s, d, probe=True)
    assert status(s, inc) != IncidentStatus.resolved


def test_01b_a_repeated_delivery_writes_no_metrics():
    s = SentinelStore(":memory:")
    day(s, 0, delivery_id="inv-1")
    n = s._fetchall("SELECT COUNT(*) FROM run_metrics")[0][0]
    day(s, 0, delivery_id="inv-1")
    assert s._fetchall("SELECT COUNT(*) FROM run_metrics")[0][0] == n


def test_01c_a_crashed_delivery_can_be_retried(monkeypatch):
    from sentinel import orchestrator
    s = SentinelStore(":memory:")
    real = orchestrator.run_detection

    def boom(*_a, **_k):
        raise RuntimeError("crash")
    monkeypatch.setattr(orchestrator, "run_detection", boom)
    with pytest.raises(RuntimeError):
        day(s, 0, delivery_id="inv-1")
    monkeypatch.setattr(orchestrator, "run_detection", real)
    day(s, 0, delivery_id="inv-1")
    assert s.count_runs("transactions") == 1
    assert s._fetchall("SELECT COUNT(*) FROM run_metrics")[0][0] > 0


def test_10b_a_late_placeholder_is_recorded_for_each_day():
    s = SentinelStore(":memory:")
    a, b = rs.day_end_utc(date(2026, 12, 5)), rs.day_end_utc(date(2026, 12, 6))
    assert s.record_run("a", "nyc311", a, delivery_id="late", probe=True) is True
    assert s.record_run("b", "nyc311", b, delivery_id="late", probe=True) is True
    assert s.record_run("c", "wiki_rc", a, delivery_id="late", probe=True) is True


def test_12d_an_upgraded_rerun_stays_on_its_period_after_a_second_open(tmp_path, monkeypatch):
    old_db.in_chicago(monkeypatch)
    path = str(tmp_path / "s.duckdb")
    s = SentinelStore(path)
    parent, _ = day(s, 1)
    m = run_pipeline(1, num_rows=2000)
    m["reference_now"] += timedelta(minutes=1)
    process_run(m, s, PAYSIM, reporter=None)
    s.con.close()
    old_db.downgrade(path)
    old_db.sql(path, "UPDATE runs SET rerun_of = ? WHERE run_id = ?", [parent, m["run_id"]])
    SentinelStore(path).con.close()
    s = SentinelStore(path)
    assert s._fetchall("SELECT COUNT(DISTINCT ts_run) FROM run_metrics")[0][0] == 1


def test_13b_an_old_demo_fault_day_stays_a_delivery(tmp_path, monkeypatch):
    old_db.in_chicago(monkeypatch)
    path = str(tmp_path / "s.duckdb")
    s = SentinelStore(path)
    clean_days(s, range(6))
    rid, _ = day(s, 6, fault=DROP)
    s.con.close()
    old_db.downgrade(path)
    old_db.sql(path, "UPDATE runs SET fault_injected = TRUE WHERE run_id = ?", [rid])
    run = SentinelStore(path).get_run(rid)
    assert (run["probe"], run["attempt"]) == (False, 1)


def test_21d_a_clean_probe_keeps_the_real_streak():
    s = SentinelStore(":memory:")
    day(s, 12)
    s.set_anomaly_streak("transactions", "raw_transactions", "null_rate.amount", 1, "D12")
    day(s, 12, probe=True)
    assert s.get_anomaly_streaks("transactions", "raw_transactions") == {"null_rate.amount": 1}


def test_27a_a_dismissed_warning_or_error_does_not_hide_a_later_failure():
    from sentinel.governance.suppression import create_suppression_from_incident, rule_suppresses
    from sentinel.orchestrator import _check_anomaly
    from sentinel.schemas import Incident

    def check(status):
        return _check_anomaly(ExternalCheck(name="not_null_id", status=status, message=""), "r", "orders")
    def rule(status):
        r, = create_suppression_from_incident(
            Incident.model_construct(incident_id="i", dataset="orders", anomalies=[check(status)]),
            SentinelStore(":memory:"))
        return r
    warn_rule, error_rule = rule(CheckStatus.warn), rule(CheckStatus.error)
    assert rule_suppresses(warn_rule, check(CheckStatus.warn))
    assert not rule_suppresses(warn_rule, check(CheckStatus.fail))
    assert not rule_suppresses(warn_rule, check(CheckStatus.error))
    assert rule_suppresses(error_rule, check(CheckStatus.error))
    assert not rule_suppresses(error_rule, check(CheckStatus.fail))

def test_24d_a_clean_job_in_another_dataset_does_not_close_the_incident(tmp_path):
    s = SentinelStore(":memory:")
    a, b = contract(tmp_path, "a"), contract(tmp_path, "b")
    (inc,) = obs(s, a, 0, signals=[sig("load", "failed")])
    for d in (1, 2, 3):
        obs(s, b, d, signals=[sig("load")])
    assert status(s, inc) != IncidentStatus.resolved
    from sentinel.governance.resolution import unreported
    assert unreported(inc, s) == []  # b's runs are not a's later runs

def test_27c_a_pass_in_another_dataset_does_not_close_the_check(tmp_path):
    s = SentinelStore(":memory:")
    a, b = contract(tmp_path, "a"), contract(tmp_path, "b")
    (inc,) = obs(s, a, 0, checks=[check("fail")])
    for d in (1, 2, 3):
        obs(s, b, d, checks=[check("pass")])
    assert status(s, inc) != IncidentStatus.resolved

def test_27d_a_failing_check_that_now_warns_or_errors_stays_open(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    (inc,) = obs(s, c, 0, checks=[check("fail")])
    for d, st in ((1, "warn"), (2, "error"), (3, "warn")):
        obs(s, c, d, checks=[check(st)])
    assert status(s, inc) != IncidentStatus.resolved

def test_25a_a_limited_job_that_still_times_out_stays_open(tmp_path):
    s = SentinelStore(":memory:")
    c = contract(tmp_path, "feed", job_limits={"fetch": {"max_duration_seconds": 60}})
    (inc,) = obs(s, c, 0, signals=[sig("fetch", duration=120)])
    for d in (1, 2, 3):
        obs(s, c, d, signals=[sig("fetch", duration=120)])
    assert status(s, inc) != IncidentStatus.resolved

def test_26a_a_flagged_job_signal_stays_out_of_the_baseline(tmp_path):
    s = SentinelStore(":memory:")
    c = contract(tmp_path, "a", job_limits={"load": {"max_duration_seconds": 50}})
    obs(s, c, 0, signals=[sig("load", duration=10)])
    obs(s, c, 1, signals=[sig("load", duration=100)])  # SLA breach
    hist = s.get_ops_history("a", "load", T0 + timedelta(days=5))
    assert [h.duration_seconds for h in hist] == [10]

def test_registry_a_probe_does_not_replace_the_stored_contract(tmp_path):
    s = SentinelStore(":memory:")
    obs(s, contract(tmp_path, "a", criticality="high"), 0)
    p = tmp_path / "t"
    p.mkdir()
    obs(s, contract(p, "a", criticality="low"), 1, probe=True)
    assert s.get_contract("a").criticality.value == "high"

def test_registry_an_incident_keeps_the_contract_its_run_was_observed_with(tmp_path):
    from sentinel.intent.parser import load_contract
    s = SentinelStore(":memory:")
    (inc,) = obs(s, contract(tmp_path, "a", criticality="high"), 0, signals=[sig("load", "failed")])
    p = tmp_path / "later"
    p.mkdir()
    low = contract(p, "a", criticality="low")
    (probe_inc,) = obs(s, low, 1, signals=[sig("load", "failed")], probe=True)
    obs(s, low, 2)
    # The approval gate reads this: a later, weaker contract must not lower an older incident's.
    assert load_contract(s, "a", inc.run_id).criticality.value == "high"
    assert load_contract(s, "a", probe_inc.run_id).criticality.value == "low"  # a probe's own
    assert load_contract(s, "a").criticality.value == "low"  # the dataset's latest

def test_registry_an_incident_from_before_the_upgrade_keeps_the_contract_it_was_opened_under(tmp_path):
    import duckdb

    from sentinel.intent.parser import load_contract
    path = str(tmp_path / "old.duckdb")
    s = SentinelStore(path)
    (inc,) = obs(s, contract(tmp_path, "a", criticality="high"), 0, signals=[sig("load", "failed")])
    s.con.close()
    con = duckdb.connect(path)  # as older code left it: no contract per run
    con.execute("DROP INDEX runs_attempt")
    con.execute("ALTER TABLE runs DROP COLUMN contract_id")
    con.execute("DROP TABLE contract_versions")
    con.close()
    s = SentinelStore(path)
    p = tmp_path / "later"
    p.mkdir()
    obs(s, contract(p, "a", criticality="low"), 1)
    assert load_contract(s, "a", inc.run_id).criticality.value == "high"

def test_registry_the_dashboard_gate_follows_the_incidents_contract_not_the_latest(tmp_path, monkeypatch):
    pytest.importorskip("chromadb")
    testing = pytest.importorskip("streamlit.testing.v1")
    from pathlib import Path

    from sentinel.config import config
    from sentinel.schemas import ActionType, CausedBy, ReasoningOutput, SuggestedAction

    class Rerun:
        def generate_report(self, ctx):
            return ReasoningOutput(severity=SeverityLevel.high, likely_root_cause="x",
                                   caused_by=CausedBy.data_source, confidence=0.7,
                                   suggested_action=SuggestedAction(type=ActionType.rerun_job, target="load")), True

    path = str(tmp_path / "s.duckdb")
    s = SentinelStore(path)
    demo = {"kind": "demo", "day": 0}  # a run the dashboard can re-run, so the gate is shown
    (inc,) = obs(s, contract(tmp_path, "a", criticality="critical"), 0, signals=[sig("load", "failed")],
                 source=demo, reporter=Rerun())
    assert inc.status == IncidentStatus.awaiting_approval
    p = tmp_path / "later"
    p.mkdir()
    obs(s, contract(p, "a", criticality="low"), 1)  # a later, weaker contract
    s.con.close()
    monkeypatch.setattr(config, "DB_URL", path)
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_path / "chroma")
    at = testing.AppTest.from_file(str(Path(rs.__file__).parents[1] / "dashboard" / "app.py"),
                                   default_timeout=60).run()
    assert not at.exception
    # critical asks the operator to type the incident's phrase; low would be one click
    assert any(t.key and t.key.endswith("_sug_confirm") for t in at.text_input)

def test_25b_a_jobs_own_limit_overrides_the_dataset_limit(tmp_path):
    s = SentinelStore(":memory:")
    c = contract(tmp_path, "feed", max_duration_seconds=30, job_limits={"fetch": {"max_duration_seconds": 600}})
    assert obs(s, c, 0, signals=[sig("fetch", duration=120)]) == []

def test_26b_a_probe_signal_stays_out_of_the_baseline(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "a", job_limits={"load": {}})
    obs(s, c, 0, signals=[sig("load", duration=10)], probe=True)
    assert s.get_ops_history("a", "load", T0 + timedelta(days=5)) == []


def test_registry_a_case_variant_of_another_datasets_kept_table_is_refused():
    s = SentinelStore(":memory:")
    s.record_run("r1", "a", T0, stages={"data": ["orders"], "signals": [], "kept": True})
    s.save_batch("orders", "r1", pd.DataFrame({"id": [1]}))
    with pytest.raises(ValueError, match="another dataset"):
        s.record_run("r2", "b", T0, stages={"data": ["ORDERS"], "signals": [], "kept": True})
    s.quarantine_rows("orders", "r1")  # quarantined rows still belong to dataset a
    with pytest.raises(ValueError, match="another dataset"):
        s.record_run("r3", "b", T0, stages={"data": ["orders"], "signals": [], "kept": True})


def test_registry_a_stage_that_saved_no_rows_claims_no_table(tmp_path):
    # Dataset a keeps rows, but its `items` rows don't fit the table: only `orders` is saved.
    s = SentinelStore(":memory:")
    s.save_batch("items", "old", pd.DataFrame({"qty": [1]}))  # an INTEGER column the next batch won't fit
    c = contract(tmp_path, "a")
    obs(s, c, 0, stages={"orders": pd.DataFrame({"id": [1]}), "items": pd.DataFrame({"qty": ["x"]})},
        keep_rows=True)
    assert s.count_batch_rows("items", s.list_runs("a", 1)[0]) == 0
    b = contract(tmp_path, "b")
    obs(s, b, 0, stages={"items": pd.DataFrame({"qty": [2]})}, keep_rows=True)  # used to be refused
    with pytest.raises(ValueError, match="another dataset"):
        obs(s, b, 1, stages={"orders": pd.DataFrame({"id": [2]})}, keep_rows=True)


def test_registry_a_date_only_hours_since_is_midnight_utc(tmp_path):
    s = SentinelStore(":memory:")
    c = contract(tmp_path, "steps", event_time_column="step", event_time_hours_since="2024-01-01")
    obs(s, c, 0, stages={"t": pd.DataFrame({"step": [1, 2]})})  # used to crash: naive minus aware
    assert load_intent(c).event_time_hours_since == datetime(2024, 1, 1, tzinfo=timezone.utc)


def test_27e_a_check_outside_the_runs_stages_suggests_no_action(tmp_path):
    from sentinel.schemas import ActionType, CausedBy, ReasoningOutput, SuggestedAction

    class Rerun:
        def generate_report(self, ctx):
            return ReasoningOutput(severity=SeverityLevel.high, likely_root_cause="x",
                                   caused_by=CausedBy.data_source, confidence=0.7,
                                   suggested_action=SuggestedAction(type=ActionType.rerun_job,
                                                                    target="dbt_model_x")), True

    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    (inc,) = obs(s, c, 0, checks=[check("fail")], reporter=Rerun())
    assert inc.stage == "customers" and inc.report.suggested_action.type == ActionType.manual
    assert inc.status == IncidentStatus.open  # nothing to approve that the executor would refuse


def test_registry_a_run_that_stored_no_rows_claims_no_table(tmp_path):
    s = SentinelStore(":memory:")
    obs(s, contract(tmp_path, "a"), 0, stages={"orders": pd.DataFrame()}, keep_rows=True)
    assert s.run_stages(s.get_runs_after_run("a", "none", T0 - timedelta(days=1))[0])["kept"] is False
    obs(s, contract(tmp_path, "b"), 0, stages={"orders": pd.DataFrame({"x": [1]})}, keep_rows=True)


# ── CodeRabbit's review of PR 2 (each fails when its fix is removed) ──

def test_cr_fractional_hours_since_keep_their_minutes(tmp_path):
    from sentinel.observability.metrics import compute_metrics
    c = load_intent(contract(tmp_path, "x", event_time_column="step",
                             event_time_hours_since="2024-01-01T00:00:00Z"))
    m = compute_metrics("r", "x", "s", pd.DataFrame({"step": [1.75]}), [], T0, intent=c)
    assert m.event_time_max == datetime(2024, 1, 1, 1, 45, tzinfo=timezone.utc)


def test_cr_a_duration_timeout_does_not_close_on_runs_without_a_duration(tmp_path):
    s = SentinelStore(":memory:")
    c = contract(tmp_path, "jobs", job_limits={"load": {"max_duration_seconds": 50}})
    (inc,) = obs(s, c, 0, signals=[sig("load", duration=100.0)])
    assert inc.anomalies[0].metric == "operational.timeout"
    for d in (1, 2, 3):
        obs(s, c, d, signals=[sig("load", duration=None)])
    assert status(s, inc) != IncidentStatus.resolved


def test_cr_a_check_that_reported_once_then_stopped_is_unreported(tmp_path):
    from sentinel.governance.resolution import unreported
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    (inc,) = obs(s, c, 0, checks=[check("fail")])
    obs(s, c, 1, checks=[check("pass")])
    for d in (2, 3, 4):
        obs(s, c, d, signals=[sig("load")])
    assert unreported(s.get_incident(inc.incident_id), s) == ["external.not_null_id"]


def test_cr_an_old_run_keeps_its_stage_order_and_is_kept_where_its_rows_are(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    obs(s, c, 0, stages={"zeta": pd.DataFrame({"id": [1]}), "alpha": pd.DataFrame({"id": [2]})},
        keep_rows=True)
    s._execute("UPDATE runs SET stages = NULL")  # as written before stages were recorded
    s._fill_old_stages()
    run_id = s._fetchall("SELECT run_id FROM runs")[0][0]
    assert s.run_stages(run_id) == {"data": ["zeta", "alpha"], "signals": [], "kept": True}


def test_cr_an_old_run_whose_rows_are_all_quarantined_still_keeps_its_table(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    obs(s, c, 0, stages={"orders": pd.DataFrame({"id": [1]})}, keep_rows=True)
    run_id = s._fetchall("SELECT run_id FROM runs")[0][0]
    s.quarantine_rows("orders", run_id)
    s._execute("UPDATE runs SET stages = NULL")  # as written before stages were recorded
    s._fill_old_stages()
    assert s.run_stages(run_id)["kept"] is True


def test_cr_a_replayed_delivery_is_a_no_op_after_its_table_changed_hands(tmp_path):
    s, a = SentinelStore(":memory:"), contract(tmp_path, "a")
    obs(s, a, 0, delivery_id="d1", stages={"orders": pd.DataFrame()}, keep_rows=True)  # stores no rows
    obs(s, contract(tmp_path, "b"), 0, stages={"orders": pd.DataFrame({"x": [1]})}, keep_rows=True)
    assert obs(s, a, 0, delivery_id="d1", stages={"orders": pd.DataFrame()}, keep_rows=True) == []


def test_cr_an_upstream_job_names_the_incident_over_the_stage_it_feeds(tmp_path):
    s, c = SentinelStore(":memory:"), contract(tmp_path, "shop")
    (inc,) = obs(s, c, 0, stages={"build": pd.DataFrame({"id": [1]})},
                 signals=[sig("build", "upstream_failed", upstream=["fetch"]), sig("fetch", "failed")])
    assert inc.stage == "fetch"


def test_cr_a_long_job_chain_and_a_cycle_are_ordered_without_recursion():
    from sentinel.orchestrator import _stage_order
    chain = [sig(f"j{i}", upstream=[f"j{i + 1}"]) for i in range(1100)]
    order = _stage_order([], chain)
    assert len(order) == 1100 and order[0] == "j1099" and order[-1] == "j0"
    assert sorted(_stage_order([], [sig("a", upstream=["b"]), sig("b", upstream=["a"])])) == ["a", "b"]
