"""Another process holding Sentinel's file: open waits for it, then gives up with a clear error."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from sentinel.observability.store import SentinelStore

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
