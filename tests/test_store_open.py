"""Another process holding Sentinel's file: open waits for it, then gives up with a clear error."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

from sentinel.observability.store import SentinelStore, StoreBusy
from tests.test_store_backends import pg_url  # noqa: F401, F811

_HOLD = textwrap.dedent("""
    import sys, time
    from sentinel.observability.store import SentinelStore
    s = SentinelStore(sys.argv[1])
    print("ready", flush=True)
    time.sleep(float(sys.argv[2]))
    s.close()
""")


def _hold(path: str, seconds: float) -> subprocess.Popen:
    p = subprocess.Popen([sys.executable, "-c", _HOLD, path, str(seconds)], stdout=subprocess.PIPE, text=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert p.stdout.readline().strip() == "ready"
    return p


def test_open_waits_for_another_process_then_gives_up(tmp_path):
    path = str(tmp_path / "s.duckdb")
    SentinelStore(path).close()

    holder = _hold(path, 2.0)
    with pytest.raises(RuntimeError, match="another process holds it"):
        SentinelStore.open(path, wait_seconds=0.3)  # still held: a clear error, no hang
    s = SentinelStore.open(path, wait_seconds=30)   # held for 2 s, then released
    s.list_incidents(1)
    s.close()
    holder.wait(10)

    holder = _hold(path, 0)  # and the dashboard's close lets the other process in
    holder.wait(10)
    assert holder.returncode == 0


_WRITE = textwrap.dedent("""
    import sys
    from datetime import datetime, timezone
    from sentinel.observability.store import SentinelStore
    s = SentinelStore(sys.argv[1])
    s.record_run("other-proc", "ds", datetime(2025, 1, 1, tzinfo=timezone.utc))
    s.close()
""")


def test_released_lets_another_process_write(tmp_path):
    store = SentinelStore(str(tmp_path / "s.duckdb"))
    before = store.count_runs()
    with store.released():
        subprocess.run([sys.executable, "-c", _WRITE, store.db_path], check=True, timeout=60,
                       cwd=Path(__file__).resolve().parents[1])
    assert store.count_runs() == before + 1
    store.close()


def test_released_refuses_inside_transaction(tmp_path):
    store = SentinelStore(str(tmp_path / "s.duckdb"))
    with store.transaction(), pytest.raises(RuntimeError, match="cannot release the store inside a transaction"):
        with store.released():
            pass
    store.count_runs()  # the connection is still open
    store.close()


def test_released_is_noop_for_memory():
    store = SentinelStore(":memory:")
    store.record_run("r1", "ds", datetime(2025, 1, 1, tzinfo=timezone.utc))
    with store.released():
        pass
    assert store.count_runs() == 1
    store.close()


def test_released_is_noop_for_postgres(pg_url):  # noqa: F811
    store = SentinelStore(pg_url)
    store.record_run("r1", "ds", datetime(2025, 1, 1, tzinfo=timezone.utc))
    with store.released():
        pass
    assert store.count_runs() == 1
    store.close()


_READ = textwrap.dedent("""
    import sys, time, duckdb
    c = duckdb.connect(sys.argv[1], read_only=True)
    print("ready", flush=True)
    time.sleep(float(sys.argv[2]))
    c.close()
""")


def _read_hold(path: str, seconds: float) -> subprocess.Popen:
    p = subprocess.Popen([sys.executable, "-c", _READ, path, str(seconds)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "ready"
    return p


def test_writer_waits_for_a_brief_reader(tmp_path):
    path = str(tmp_path / "s.duckdb")
    SentinelStore(path).close()
    holder = _read_hold(path, 1.0)
    SentinelStore(path).close()  # default wait is 5 s
    holder.wait(10)


def test_writer_gives_up_after_wait(tmp_path):
    path = str(tmp_path / "s.duckdb")
    SentinelStore(path).close()
    holder = _read_hold(path, 3.0)
    with pytest.raises(StoreBusy):
        SentinelStore(path, wait_seconds=0.5)
    holder.wait(10)


def test_read_only_creates_nothing(tmp_path):
    path = str(tmp_path / "s.duckdb")
    SentinelStore(path).close()
    tables = lambda c: sorted(r[0] for r in c.execute("SHOW TABLES").fetchall())  # noqa: E731
    before_mtime = Path(path).stat().st_mtime_ns
    store = SentinelStore(path, read_only=True)
    assert tables(store.con) == tables(duckdb.connect(path, read_only=True))
    with store.released():  # reconnects read-only too
        pass
    with pytest.raises(duckdb.Error):
        store.con.execute("CREATE TABLE x (a INT)")
    store.close()
    assert Path(path).stat().st_mtime_ns == before_mtime


def test_read_only_postgres_refuses_writes(pg_url):  # noqa: F811
    SentinelStore(pg_url).close()  # the tables
    store = SentinelStore(pg_url, read_only=True)
    with pytest.raises(Exception, match="read-only"):
        store._execute("DELETE FROM runs")
    store.close()


def test_read_only_missing_file_fails_at_once(tmp_path):
    path = tmp_path / "new" / "s.duckdb"
    start = time.monotonic()
    with pytest.raises(FileNotFoundError, match="s.duckdb"):
        SentinelStore(str(path), read_only=True, wait_seconds=5)
    assert time.monotonic() - start < 1
    assert not path.parent.exists()


def test_threads_with_their_own_store_on_one_file_take_turns(tmp_path):
    # Each thread opens its own store on the same file: DuckDB shares the file inside one process,
    # so without one lock per file their writes collide ("write-write conflict").
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta

    import pandas as pd

    from sentinel import IntentConfig, observe_run

    db = str(tmp_path / "s.duckdb")
    intent = IntentConfig(dataset="iot", owner="x", criticality="medium")

    def run(i):
        store = SentinelStore.open(db)
        observe_run(store, intent, period_end=datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(days=i),
                    stages={"raw": pd.DataFrame({"id": range(50), "v": [1.0] * 50})})
        return store

    with ThreadPoolExecutor(6) as ex:
        stores = list(ex.map(run, range(6)))
    assert len(stores[0].list_runs("iot")) == 6
