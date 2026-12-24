"""Real-data sources (NYC 311, Wikimedia) and the live runner — offline, hand-written data."""

import json
import random
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

import sentinel.pipeline.real_sources as rs
from sentinel import samples as live
from sentinel.intent.parser import load_intent
from sentinel.observability.metrics import compute_metrics
from sentinel.observability.store import SentinelStore
from sentinel.pipeline.flows import PIPELINE_STAGES, downstream_stages, run_stages
from sentinel.schemas import IncidentStatus

_AGENCIES = ["NYPD", "HPD", "DSNY", "DOT", "DEP"]
_TYPES = ["Noise - Residential", "HEAT/HOT WATER", "Illegal Parking", "Blocked Driveway", "Graffiti"]
_BOROUGHS = ["BROOKLYN", "QUEENS", "MANHATTAN", "BRONX", "STATEN ISLAND"]
_CHANNELS = ["PHONE", "ONLINE", "MOBILE"]


def rows_311(d: date, n: int, until_s: int = 86_399, seed: int = 0) -> list:
    """*n* requests spread over NYC-local day *d*, as Socrata returns them (null keys omitted)."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        t = datetime(d.year, d.month, d.day) + timedelta(seconds=int(until_s * i / max(n - 1, 1)))
        row = {"unique_key": f"{d:%Y%m%d}{i:06d}", "created_date": t.isoformat(timespec="milliseconds"),
               "agency": rng.choice(_AGENCIES), "complaint_type": rng.choice(_TYPES),
               "borough": rng.choice(_BOROUGHS), "open_data_channel_type": rng.choice(_CHANNELS),
               "status": "Open", "latitude": "40.72", "longitude": "-73.85"}
        if i % 2:  # half the requests are closed; open ones have no closed_date key at all
            row.update(status="Closed", closed_date=(t + timedelta(hours=3)).isoformat(timespec="milliseconds"))
        out.append(row)
    return out


def _schema_hash(df, dataset):
    return compute_metrics("r", dataset, "s", df, [], datetime.now(timezone.utc)).schema_hash


# ── 311 parsing ────────────────────────────────────────────────────────────

def test_311_frame_has_fixed_columns_and_dtypes_whatever_keys_arrive():
    full = rs.nyc311_frame(rows_311(date(2026, 12, 1), 4))
    sparse = rs.nyc311_frame([{"unique_key": "1", "created_date": "2026-12-01T10:00:00.000"}])
    empty = rs.nyc311_frame([])
    assert list(full.columns) == list(rs.NYC311_COLS) == list(sparse.columns) == list(empty.columns)
    assert _schema_hash(full, "nyc311") == _schema_hash(sparse, "nyc311") == _schema_hash(empty, "nyc311")


def test_311_local_time_becomes_utc_and_a_full_day_is_fresh_on_every_stage():
    d = date(2026, 12, 7)
    df = rs.nyc311_frame([{"unique_key": "1", "created_date": "2026-12-07T23:59:00.000"}])
    assert df["created_date"][0] == datetime(2026, 12, 8, 4, 59, tzinfo=timezone.utc)  # EST = UTC-5

    intent = load_intent("nyc311")
    m = run_stages("nyc311", rs.nyc311_frame(rows_311(d, 50)), "r1", rs.day_end_utc(d), day=d.toordinal())
    for stage, batch in m["batches"].items():
        metrics = compute_metrics("r1", "nyc311", stage, batch, intent.key_columns, m["reference_now"],
                                  intent=intent)
        assert metrics.freshness_minutes < intent.freshness_sla_minutes, stage


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code, self._payload = status, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._payload


def test_socrata_503s_are_retried_and_counted_then_the_day_is_cached(monkeypatch, tmp_path):
    answers = [_Resp(503), _Resp(503), _Resp(200, rows_311(date(2026, 12, 1), 3))]
    monkeypatch.setattr(rs, "_BACKOFF_S", 0)
    monkeypatch.setattr(rs.requests, "get", lambda *a, **k: answers.pop(0))
    df, retries = rs.fetch_day(date(2026, 12, 1), cache_dir=tmp_path)
    assert (len(df), retries) == (3, 2)

    def no_network(*a, **k):
        raise AssertionError("a cached day must not call the API")
    monkeypatch.setattr(rs.requests, "get", no_network)
    df2, retries2 = rs.fetch_day(date(2026, 12, 1), cache_dir=tmp_path)
    assert (len(df2), retries2) == (3, 0)


def test_complete_day_needs_half_a_normal_next_day():
    d = date(2026, 12, 6)
    counts = {d - timedelta(days=k): 11_000 for k in range(0, 15)}  # D itself and 14 days before
    assert not rs.is_complete(d, {**counts, d + timedelta(days=1): 415})   # the real 9 Dec case
    assert rs.is_complete(d, {**counts, d + timedelta(days=1): 6_000})
    assert not rs.is_complete(d, {d + timedelta(days=1): 6_000})           # no history: wait


# ── Wikimedia ──────────────────────────────────────────────────────────────

def _event(eid, kind="edit", domain="en.wikipedia.org", length=True):
    e = {"meta": {"id": eid, "dt": "2026-12-09T09:51:06.792Z", "domain": domain},
         "type": kind, "namespace": 0, "wiki": "enwiki", "bot": False, "user": "198.51.100.7",
         "title": "T", "comment": "c"}
    if length:
        e.update(minor=False, length={"old": 10, "new": 12})
    return e


def test_window_with_all_null_optional_fields_keeps_schema_inserts_and_rules_run():
    intent = load_intent("wiki_rc")
    edits = rs.wiki_frame([_event("a"), _event("b")])
    logs = rs.wiki_frame([_event("c", kind="log", length=False)])
    assert "user" not in edits.columns and "title" not in edits.columns
    assert _schema_hash(edits, "wiki_rc") == _schema_hash(logs, "wiki_rc")

    store = SentinelStore(":memory:")
    store.save_batch("wiki_raw", "r1", edits)
    store.save_batch("wiki_raw", "r2", logs)  # same table, created from the first batch
    m = compute_metrics("r2", "wiki_rc", "wiki_raw", logs, intent.key_columns, datetime.now(timezone.utc),
                        intent=intent)
    assert m.rule_violations["rule.edit_has_length"] == 0.0  # evaluated, not None


def _sse(eid, event):
    return ["event: message", f"id: {eid}", f"data: {json.dumps(event)}", ""]


class _Stream:
    """A fake streaming response: yields lines, runs *on_end*, then drops the connection."""

    def __init__(self, lines=(), status=200, on_end=None):
        self.lines, self.status_code, self.on_end = list(lines), status, on_end

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_lines(self, decode_unicode=True):
        yield from self.lines
        if self.on_end:
            self.on_end()
        raise requests.ConnectionError("read timed out / dropped")


def test_stream_drops_canaries_dedupes_replays_and_resumes_from_last_id():
    clock = {"t": 0.0}
    sent = []
    first = _sse("id1", _event("e1")) + _sse("idc", _event("c", domain="canary")) + _sse("id2", _event("e2"))
    replay = _sse("id2", _event("e2")) + _sse("id3", _event("e3"))  # resume replays e2
    responses = [_Stream(first), _Stream(replay), _Stream(on_end=lambda: clock.update(t=11.0))]

    def get(url, headers, **kw):
        sent.append(dict(headers))
        return responses.pop(0)

    frame, reconnects, _ = next(rs.windows(10, get=get, clock=lambda: clock["t"], sleep=lambda s: None))
    assert list(frame["meta_id"]) == ["e1", "e2", "e3"]
    assert reconnects == 2
    assert "Last-Event-ID" not in sent[0] and sent[1]["Last-Event-ID"] == "id2"


def test_silent_stream_still_closes_an_empty_window():
    clock = {"t": 0.0}
    get = lambda url, headers, **kw: _Stream(on_end=lambda: clock.update(t=clock["t"] + 6))  # noqa: E731
    frame, reconnects, _ = next(rs.windows(10, get=get, clock=lambda: clock["t"], sleep=lambda s: None))
    assert len(frame) == 0 and list(frame.columns) == list(rs.WIKI_COLS) and reconnects == 1


def test_403_stops_with_a_clear_message_and_no_retry():
    calls = []
    get = lambda url, headers, **kw: calls.append(1) or _Stream(status=403)  # noqa: E731
    with pytest.raises(rs.StreamBlocked, match="SENTINEL_WIKI_UA"):
        next(rs.windows(10, get=get, clock=lambda: 0.0, sleep=lambda s: None))
    assert len(calls) == 1


# ── Pipelines ──────────────────────────────────────────────────────────────

def test_stage_registry_spans_datasets_without_crossing_them():
    assert {"nyc311_raw", "wiki_typed", "raw_transactions"} <= set(PIPELINE_STAGES)
    assert downstream_stages("nyc311_raw") == ("nyc311_raw", "nyc311_typed")
    assert downstream_stages("enriched") == ("enriched", "fraud_scoring_features")


def test_stage_bug_on_real_data_keeps_pipeline_logic_label():
    d = date(2026, 12, 1)
    fault = live.parse_fault("duplicate_rows:@nyc311_typed", "nyc311")
    m = run_stages("nyc311", rs.nyc311_frame(rows_311(d, 20)), "r", rs.day_end_utc(d), fault_spec=fault)
    assert m["fault_label"]["caused_by"] == "pipeline_logic"
    assert m["fault_label"]["at_stage"] == "nyc311_typed"


def test_fault_flag_rejects_the_first_stage_and_paysim_only_faults():
    with pytest.raises(ValueError, match="nyc311_typed"):
        live.parse_fault("row_drop:@nyc311_raw", "nyc311")
    with pytest.raises(ValueError, match="stale_data"):
        live.parse_fault("stale_data:", "nyc311")


# ── Runner: idempotency and late days ──────────────────────────────────────

_SIZES = [6000, 6100, 5900, 6050, 5950, 6000, 6020, 5980, 6010, 5990, 6030, 5970]


@pytest.fixture
def fake_311(monkeypatch):
    """Serve synthetic 311 days through the runner; `published` decides which days exist."""
    published = {}

    def fetch(d):
        return rs.nyc311_frame(rows_311(d, published[d], seed=d.toordinal())), 0

    def counts(start, end):
        return {d: n for d, n in published.items() if start <= d < end}

    monkeypatch.setattr(live, "fetch_day", fetch)
    monkeypatch.setattr(live, "daily_counts", counts)
    return published


def test_clean_days_raise_nothing_and_a_partial_day_raises_volume(fake_311, capsys):
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    start = date(2026, 11, 1)
    for k, n in enumerate(_SIZES):
        fake_311[start + timedelta(days=k)] = n
    assert sum(len(live.process_311_day(store, intent, start + timedelta(days=k))) for k in range(6)) == 0
    partial = start + timedelta(days=6)
    fake_311[partial] = 415
    incidents = live.process_311_day(store, intent, partial)
    assert any(a.check_type.value == "volume" for i in incidents for a in i.anomalies)


def test_same_range_twice_adds_no_runs(fake_311):
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    start = date(2026, 11, 1)
    for k, n in enumerate(_SIZES):
        fake_311[start + timedelta(days=k)] = n
    first = live.process_311_range(store, intent, start + timedelta(days=1), start + timedelta(days=5))
    second = live.process_311_range(store, intent, start + timedelta(days=1), start + timedelta(days=5))
    assert (first, second) == (5, 0)


def test_restarted_consumer_still_processes_new_windows():
    store, intent = SentinelStore(":memory:"), load_intent("wiki_rc")
    frame = rs.wiki_frame([_event(f"e{i}") for i in range(600)])
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    w = [(frame, 0, t0 + timedelta(minutes=k)) for k in range(3)]
    assert live.run_wiki(store, intent, 60, None, stream=w[:2]) == 2
    assert live.run_wiki(store, intent, 60, None, stream=w[2:]) == 1  # a restart starts new windows
    assert store.count_runs("wiki_rc") == 3


def test_late_day_alerts_once_is_processed_when_it_arrives_and_resolves_after_three_days(fake_311, tmp_path):
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    start = date(2026, 11, 1)
    for k in range(6):
        fake_311[start + timedelta(days=k)] = _SIZES[k]
    for k in range(6):
        live.process_311_day(store, intent, start + timedelta(days=k))

    late = start + timedelta(days=6)
    deadline = rs.day_end_utc(late) + live.OVERDUE_AFTER
    assert not live.late_run(store, intent, late, deadline - timedelta(hours=1))  # not overdue yet
    assert live.late_run(store, intent, late, deadline + timedelta(hours=1))
    assert not live.late_run(store, intent, late, deadline + timedelta(hours=2))   # one per day
    open_late = [i for i in store.get_open_incidents() if i.run_id == f"late-{late}"]
    assert len(open_late) == 1
    inc_id = open_late[0].incident_id

    for k in (7, 8):  # the publisher moved on without D
        fake_311[start + timedelta(days=k)] = _SIZES[k]
        live.process_311_day(store, intent, start + timedelta(days=k))
    assert store.get_incident(inc_id).status != IncidentStatus.resolved  # 2 later runs < K=3

    fake_311[late] = _SIZES[6]                     # D finally published
    fake_311[start + timedelta(days=9)] = _SIZES[9]
    fake_311[start + timedelta(days=10)] = _SIZES[10]
    live.process_311_range(store, intent, start, start + timedelta(days=8))
    assert live._delivered(store, late)  # processed although D+2 was done
    # D's own run is the third clean run processed after the placeholder
    assert store.get_incident(inc_id).status == IncidentStatus.resolved

    summary = live.report(store, "nyc311", tmp_path / "alerts.csv")
    assert summary["late"] == 1


def test_late_run_does_not_fire_for_a_processed_day(fake_311):
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    d = date(2026, 11, 1)
    fake_311[d] = 6000
    live.process_311_day(store, intent, d)
    assert not live.late_run(store, intent, d, rs.day_end_utc(d) + timedelta(days=30))


# ── Review fixes ───────────────────────────────────────────────────────────

def test_empty_first_batch_does_not_break_later_saves():
    store = SentinelStore(":memory:")
    store.save_batch("nyc311_raw", "empty", rs.nyc311_frame([]))  # e.g. a late- run or an offline minute
    store.save_batch("nyc311_raw", "real", rs.nyc311_frame(rows_311(date(2026, 12, 1), 3)))
    assert store.count_batch_rows("nyc311_raw", "real") == 3


def test_quarantine_cascade_stays_inside_its_own_pipeline():
    from sentinel.action.executor import ActionExecutor
    ex = ActionExecutor(SentinelStore(":memory:"))
    assert ex._cascade("enriched", None) == ["enriched", "fraud_scoring_features"]  # unrecorded run
    assert ex._cascade("nyc311_raw", None) == ["nyc311_raw", "nyc311_typed"]


def test_window_must_be_positive():
    with pytest.raises(SystemExit):
        live.main(["wiki_rc", "--window", "0"])


def test_report_leaves_out_test_fault_incidents(fake_311, tmp_path):
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    start = date(2026, 11, 1)
    for k in range(7):
        fake_311[start + timedelta(days=k)] = _SIZES[k]
        live.process_311_day(store, intent, start + timedelta(days=k))
    live.process_311_day(store, intent, start + timedelta(days=6), fault=live.parse_fault("row_drop:", "nyc311"))
    summary = live.report(store, "nyc311", tmp_path / "a.csv")
    assert summary["faults"] == 1 and summary["incidents"] == 0


def test_dashboard_rerun_refuses_real_data_runs():
    from sentinel.action.rerun import make_rerun_fn
    store = SentinelStore(":memory:")
    store.record_run("r311", "nyc311", rs.day_end_utc(date(2026, 12, 1)), source={"kind": "sample"})
    with pytest.raises(RuntimeError, match="only Airflow runs and the demo"):
        make_rerun_fn(store, None)("nyc311_raw", "r311")
    assert store.count_runs("nyc311") == 1  # no fake run was added


def test_day_and_late_runs_get_memory_slack_and_reporter(fake_311, monkeypatch):
    seen = []
    monkeypatch.setattr(live, "process_run", lambda manifest, store, intent, **kw: seen.append(kw) or [])
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    kw = {"memory_store": object(), "slack_webhook": "https://hooks.example/x", "reporter": object()}
    d = date(2026, 11, 1)
    fake_311[d] = 6000
    live.process_311_day(store, intent, d, kw)
    live.late_run(store, intent, d + timedelta(days=1), rs.day_end_utc(d) + timedelta(days=30), kw)
    assert seen == [kw, kw]


@pytest.mark.parametrize("db, folder", [
    ("data/real.duckdb", "data/real.chroma"),
    ("scratch/real.duckdb", "scratch/real.chroma"),  # a copy elsewhere gets its own memory
    (":memory:", "chroma_data"),
])
def test_memory_folder_follows_the_db_file(db, folder):
    import os
    import subprocess
    env = {**os.environ, "SENTINEL_DB_URL": db}
    out = subprocess.run([sys.executable, "-c", "from sentinel.config import config; print(config.CHROMA_DIR)"],
                         env=env, capture_output=True, text=True, check=True,
                         cwd=Path(__file__).resolve().parent.parent).stdout.strip()
    assert Path(out) == Path(__file__).resolve().parent.parent / folder


@pytest.mark.parametrize("set_home", [True, False])
def test_home_folder_holds_env_data_memory_contracts_and_cache(tmp_path, set_home):
    import os
    import subprocess
    home, elsewhere = tmp_path / "home", tmp_path / "elsewhere"
    (home / "contracts").mkdir(parents=True)
    elsewhere.mkdir()
    (home / ".env").write_text("SENTINEL_DB_URL=data/team.duckdb\n")
    repo = Path(__file__).resolve().parent.parent
    (home / "contracts" / "orders.yaml").write_text((repo / "sentinel/intent/datasets/transactions.yaml").read_text())
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SENTINEL_DB", "SENTINEL_HOME", "SENTINEL_CON"))}
    env["PYTHONPATH"] = str(repo)
    if set_home:
        env["SENTINEL_HOME"] = str(home)
    code = ("from sentinel.config import config; from sentinel.intent.parser import load_intent; "
            "import sentinel.pipeline.real_sources as rs; "
            "print(config.DB_URL, config.CHROMA_DIR, rs.NYC311_CACHE, load_intent('orders').dataset, sep='\\n')")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True,
                         cwd=elsewhere if set_home else home).stdout.split("\n")
    home = home.resolve()  # without SENTINEL_HOME, home is the folder Sentinel runs from
    assert [Path(p) for p in out[:3]] == [home / "data/team.duckdb", home / "data/team.chroma",
                                          home / "data/real/nyc311"]
    assert out[3] == "transactions"  # contracts/ in the home folder is searched by name


def test_events_keep_their_arrival_window_while_the_consumer_is_busy():
    clock = {"t": 0.0}
    release, drained = threading.Event(), threading.Event()
    responses = [_Stream(_sse("id1", _event("e1")), on_end=lambda: clock.update(t=12.0)),
                 _Stream(_sse("id2", _event("e2")), on_end=lambda: clock.update(t=25.0)),
                 _Stream(_sse("id3", _event("e3")), on_end=lambda: (clock.update(t=31.0), drained.set()))]

    def get(url, headers, **kw):
        if len(responses) < 3:  # e2 and e3 arrive only while the consumer holds window 1
            assert release.wait(5)
        return responses.pop(0)
    gen = rs.windows(10, get=get, clock=lambda: clock["t"], sleep=lambda s: None)
    frame, _, end = next(gen)
    got = [(end.timestamp(), list(frame["meta_id"]))]
    release.set()
    assert drained.wait(5)  # the reader kept reading while window 1 was being processed
    for _ in range(2):  # windows 2 and 3 are now both due at once
        frame, _, end = next(gen)
        got.append((end.timestamp(), list(frame["meta_id"])))
    assert got == [(10.0, ["e1"]), (20.0, ["e2"]), (30.0, ["e3"])]


def test_a_window_does_not_close_while_an_earlier_event_is_being_queued():
    t, stamping, go = {"v": 0.0}, threading.Event(), threading.Event()
    first = []

    def clock():
        if threading.current_thread().name not in ("MainThread", "consumer") and not first:
            first.append(1)  # the reader stamps e1 at t=5, then stalls before queueing it
            stamping.set()
            assert go.wait(5)
            return 5.0
        return t["v"]
    responses = [_Stream(_sse("id1", _event("e1")))]
    gen = rs.windows(10, get=lambda url, headers, **kw: responses.pop(0), clock=clock, sleep=lambda s: None)
    out = []
    consumer = threading.Thread(target=lambda: out.append(next(gen)), name="consumer")
    consumer.start()
    assert stamping.wait(5)
    t["v"] = 11.0          # the cutoff passes while e1 is still in flight
    consumer.join(0.8)     # the consumer must wait for it, not close window 1 empty
    go.set()
    consumer.join(5)
    assert list(out[0][0]["meta_id"]) == ["e1"]
    gen.close()


def test_a_timed_capture_processes_every_window_it_collected(monkeypatch):
    store, intent = SentinelStore(":memory:"), load_intent("wiki_rc")
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    frame = rs.wiki_frame([_event(f"e{i}") for i in range(600)])
    stream = [(frame, 0, t0 + timedelta(minutes=k)) for k in range(1, 6)]  # 2 and 3 were due at once
    assert live.run_wiki(store, intent, 60, 3, stream=iter(stream)) == 3


@pytest.mark.parametrize("sizes, incidents", [((535, 482, 473, 574), 0), ((535, 482, 90, 80), 1)])
def test_the_volume_limits_fit_the_window_length(sizes, incidents):
    """The contract's 500-row minimum is for 60 s: a normal 15 s window holds about 500 rows, a dying one 90."""
    store, intent = SentinelStore(":memory:"), load_intent("wiki_rc")
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    stream = [(rs.wiki_frame([_event(f"{k}-{i}") for i in range(n)]), 0, t0 + timedelta(seconds=15 * k))
              for k, n in enumerate(sizes, 1)]
    live.run_wiki(store, intent, 15, None, stream=stream)
    volume = [i for i in store.list_incidents(10) if any(a.metric == "row_count_bounds" for a in i.anomalies)]
    assert len(volume) == incidents
    assert intent.expected_volume.min_rows == 500  # the caller's contract is not changed


@pytest.mark.parametrize("minutes, windows_made", [(2.6, 2), (0.5, 0), (0, 0)])
def test_a_timed_capture_never_processes_a_window_past_its_duration(minutes, windows_made):
    store, intent = SentinelStore(":memory:"), load_intent("wiki_rc")
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    frame = rs.wiki_frame([_event(f"e{i}") for i in range(600)])
    stream = iter([(frame, 0, t0 + timedelta(minutes=k)) for k in range(1, 6)])
    assert live.run_wiki(store, intent, 60, minutes, stream=stream) == windows_made
    assert len(list(stream)) == 5 - windows_made  # nothing past the duration was read


def test_an_unpublished_empty_day_is_never_complete_or_cached(monkeypatch, tmp_path):
    d = date(2026, 12, 6)
    counts = {d - timedelta(days=k): 11_000 for k in range(1, 15)}
    assert not rs.is_complete(d, {**counts, d + timedelta(days=1): 6_000})  # D itself has no rows
    monkeypatch.setattr(rs.requests, "get", lambda *a, **k: _Resp(200, []))
    with pytest.raises(RuntimeError, match="no rows"):
        rs.fetch_day(d, cache_dir=tmp_path)
    assert not list(tmp_path.iterdir())


def test_run_is_recorded_only_after_processing(monkeypatch):
    from sentinel import orchestrator
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    d = date(2026, 11, 1)
    m = run_stages("nyc311", rs.nyc311_frame(rows_311(d, 50)), "r1", rs.day_end_utc(d), day=d.toordinal())

    def boom(*a, **k):
        raise RuntimeError("stopped part-way")
    monkeypatch.setattr(orchestrator, "compute_metrics", boom)
    with pytest.raises(RuntimeError):
        orchestrator.process_run(m, store, intent)
    assert not live._delivered(store, d)  # the day will be retried


def test_a_run_that_stops_after_saving_a_stage_leaves_nothing_behind(monkeypatch):
    from sentinel import orchestrator
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    d = date(2026, 11, 1)
    m = run_stages("nyc311", rs.nyc311_frame(rows_311(d, 50)), "r1", rs.day_end_utc(d), day=d.toordinal())

    real, saved = orchestrator.run_detection, []

    def detect(metrics, *a, **k):
        if metrics.stage == "nyc311_typed":  # the raw stage is already saved by now
            saved.append((len(store.get_recent_metrics("nyc311", "nyc311_raw")),
                          store.count_batch_rows("nyc311_raw", "r1")))
            raise RuntimeError("stopped after the first stage was saved")
        return real(metrics, *a, **k)
    monkeypatch.setattr(orchestrator, "run_detection", detect)
    with pytest.raises(RuntimeError):
        orchestrator.process_run(m, store, intent)
    assert saved == [(1, 50)]
    assert store.get_recent_metrics("nyc311", "nyc311_raw") == []  # rolled back: no partial baseline
    assert store.count_batch_rows("nyc311_raw", "r1") == 0


def test_one_failing_day_does_not_stop_the_rest_of_the_range(fake_311, monkeypatch):
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    start = date(2026, 11, 1)
    for k, n in enumerate(_SIZES):
        fake_311[start + timedelta(days=k)] = n
    fetch = live.fetch_day
    bad = start + timedelta(days=2)

    def flaky(d):
        if d == bad:
            raise RuntimeError(f"311 day {d} returned no rows; not caching it")
        return fetch(d)
    monkeypatch.setattr(live, "fetch_day", flaky)
    failed = []
    assert live.process_311_range(store, intent, start + timedelta(days=1), start + timedelta(days=5),
                                  failed=failed) == 4
    assert failed == [bad] and not live._delivered(store, bad)
    with pytest.raises(RuntimeError, match="1 complete day"):  # the one-shot CLI exits nonzero
        live.process_311_range(store, intent, start + timedelta(days=1), start + timedelta(days=5))


def test_a_negative_duration_is_refused_before_anything_runs(capsys):
    with pytest.raises(SystemExit):
        live.main(["wiki_rc", "--minutes", "-1"])
    assert "--minutes must not be negative" in capsys.readouterr().err


def test_ctrl_c_stops_the_watcher_without_a_traceback(monkeypatch, capsys):
    from sentinel.memory import store as memory_store

    def interrupted(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(live, "watch_311", interrupted)
    monkeypatch.setattr(live, "SentinelStore", lambda _url: SentinelStore(":memory:"))
    monkeypatch.setattr(memory_store, "MemoryStore", lambda _dir: None)
    assert live.main(["nyc311", "--watch"]) == 130
    assert capsys.readouterr().err.strip() == "Stopped."


# ── Weekend baselines ──────────────────────────────────────────────────────

def test_a_day_is_weekend_by_its_nyc_date_not_its_utc_run_clock():
    from types import SimpleNamespace

    from sentinel.observability.detection.rules import same_day_kind
    intent = load_intent("nyc311")
    runs = [SimpleNamespace(ts_run=rs.day_end_utc(date(2026, 11, d))) for d in range(20, 27)]  # Fri..Thu
    sat = same_day_kind(runs, rs.day_end_utc(date(2026, 11, 28)), intent)
    assert [r.ts_run for r in sat] == [rs.day_end_utc(date(2026, 11, d)) for d in (21, 22)]
    assert len(same_day_kind(runs, rs.day_end_utc(date(2026, 11, 27)), intent)) == 5  # a Friday
    assert len(same_day_kind(runs, sat[0].ts_run, intent.model_copy(update={"weekend_baseline_tz": None}))) == 7


@pytest.mark.parametrize("split, alerts", [(True, False), (False, True)])
def test_a_normal_weekend_mix_is_not_an_alert_with_weekend_baselines(monkeypatch, split, alerts):
    def fetch(d):
        df = rs.nyc311_frame(rows_311(d, 5200, seed=d.toordinal()))
        if d.weekday() >= 5:  # weekends: a third of requests are noise complaints
            df.loc[::3, "complaint_type"] = "Noise - Residential"
        return df, 0
    monkeypatch.setattr(live, "fetch_day", fetch)
    store, intent = SentinelStore(":memory:"), load_intent("nyc311")
    if not split:
        intent = intent.model_copy(update={"weekend_baseline_tz": None})
    incidents = [i for k in range(21)  # Mon 2 Nov .. Sun 22 Nov
                 for i in live.process_311_day(store, intent, date(2026, 11, 2) + timedelta(days=k))]
    assert any(a.check_type.value == "distribution" for i in incidents for a in i.anomalies) == alerts


def test_a_statistical_symptom_is_not_cleared_without_enough_same_kind_history():
    from types import SimpleNamespace

    from sentinel.governance.resolution import _still_anomalous
    from sentinel.schemas import Anomaly, CheckType, SeverityLevel

    def run(d, rows):
        return SimpleNamespace(run_id=f"r{d}", dataset="nyc311", stage="nyc311_raw",
                               ts_run=rs.day_end_utc(date(2026, 11, d)), row_count=rows, null_rate={},
                               numeric_stats={"x": None} if d in (2, 3) else {},
                               categorical_dist={"borough": {"A": 0.5, "B": 0.5}} if d in (2, 3, 13) else {})

    def symptom(metric, ct=CheckType.volume):
        return Anomaly(anomaly_id=metric, run_id="inc", dataset="nyc311", stage="nyc311_raw", metric=metric,
                       check_type=ct, observed=12000, expected=6000, deviation=4.0,
                       severity_hint=SeverityLevel.high, detected_at=datetime.now(timezone.utc))

    before = [run(d, 6000) for d in (12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2)]  # 9 weekdays, only 2 weekend days
    saturday = run(14, 12000)  # inside the contract's bounds, but double the usual weekend
    intent = load_intent("nyc311")
    assert _still_anomalous(symptom("row_count"), saturday, before, intent, None) is None  # unjudged, not clean
    assert not _still_anomalous(symptom("row_count_bounds"), saturday, before, intent, None)  # bounds need no history
    # 9 earlier weekdays, but only 2 profiled column x: its drift check would be skipped, so not cleared
    assert _still_anomalous(symptom("distribution.x", CheckType.distribution), run(13, 6000), before, intent,
                            None) is None
    # categorical drift needs only one earlier profile, as check_distribution does: an unchanged mix clears
    assert not _still_anomalous(symptom("distribution.borough", CheckType.distribution), run(13, 6000),
                                before, intent, None)

    def profiled(d, numeric, categorical):  # column m profiled as a number and/or a category
        r = run(d, 6000)
        r.numeric_stats = {"m": None} if numeric else {}
        r.categorical_dist = {"m": {"A": 1.0}} if categorical else {}
        return r
    weekdays, drift_m = (12, 11, 10, 9, 6, 5, 4, 3, 2), symptom("distribution.m", CheckType.distribution)
    # a categorical run with only numeric history: no categorical comparison is possible
    assert _still_anomalous(drift_m, profiled(13, False, True), [profiled(d, True, False) for d in weekdays],
                            intent, None) is None
    # a numeric run with 4 numeric profiles and 1 categorical: still too few numeric profiles
    mixed = [profiled(d, i < 4, i == 4) for i, d in enumerate(weekdays)]
    assert _still_anomalous(drift_m, profiled(13, True, False), mixed, intent, None) is None


def test_a_weekend_incident_closes_on_weekend_runs_when_weekdays_lack_history():
    from types import SimpleNamespace

    from sentinel.governance.resolution import _anomaly_cleared
    from sentinel.schemas import Anomaly, CheckType, SeverityLevel

    def run(d, rows):
        return SimpleNamespace(run_id=f"r{d}", dataset="nyc311", stage="nyc311_raw", null_rate={},
                               ts_run=rs.day_end_utc(date(2026, 11, 1) + timedelta(days=d - 1)), row_count=rows,
                               numeric_stats={}, categorical_dist={})

    # before the incident: 6 weekend days (Nov 7/8, 14/15, 21/22) but only 2 weekdays (Nov 19/20)
    before = [run(d, 9000 + 10 * d) for d in (22, 21, 20, 19, 15, 14, 8, 7)]
    a = Anomaly(anomaly_id="v", run_id="r22", dataset="nyc311", stage="nyc311_raw", metric="row_count",
                check_type=CheckType.volume, observed=20000, expected=9000, deviation=6.0,
                severity_hint=SeverityLevel.high, detected_at=datetime.now(timezone.utc))
    intent = load_intent("nyc311")

    def cleared(post_days):
        post = [run(d, 9150) for d in sorted(post_days, reverse=True)]  # normal again, newest first
        store = SimpleNamespace(get_metrics_after_run=lambda *_a, limit, **_k: post[:limit],
                                get_metrics_before=lambda *_a, **_k: before)
        incident = SimpleNamespace(run_id="r22", created_at=before[0].ts_run)
        return _anomaly_cleared(a, incident, intent, store, 3)

    assert cleared(range(23, 28)) is None  # Mon-Fri only: none can be judged, so not yet
    assert cleared(range(23, 37)) is True  # two weeks of daily runs: the weekend runs close it


@pytest.mark.parametrize("zone", ["Mars/Base", "", "America", "a" * 300])
def test_an_unknown_baseline_zone_fails_at_load(zone):
    with pytest.raises(ValueError, match="unknown weekend_baseline_tz"):
        load_intent("nyc311").model_validate({"dataset": "x", "owner": "o", "weekend_baseline_tz": zone})
