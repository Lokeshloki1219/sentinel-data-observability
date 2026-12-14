"""Another process holding Sentinel's file: open waits for it, then gives up with a clear error."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sentinel.observability.store import SentinelStore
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
