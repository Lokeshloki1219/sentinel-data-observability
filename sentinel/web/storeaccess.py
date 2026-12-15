"""How a request gets Sentinel's store.

DuckDB: opened per request and closed after, so Airflow tasks and scripts can record runs while
the app is open (DuckDB lets one process write a file). Postgres: one long-lived store per app.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException

from sentinel.observability.store import SentinelStore, StoreBusy, is_postgres_url

# shortcut: one store user at a time per process (DuckDB refuses two configurations of one file in
# a process), fine for a team's app; revisit if pages feel slow.
STORE_LOCK = threading.Lock()

READ_BUSY = {"error": "store busy", "busy": True}
WRITE_BUSY = {"error": "store busy, nothing changed, try again", "busy": True}


def _empty() -> SentinelStore:
    """A fresh install has no store yet: an empty one in memory answers every read with nothing."""
    return SentinelStore(":memory:")


@contextmanager
def _postgres(app, read_only: bool) -> Iterator[SentinelStore]:
    # shortcut: one long-lived connection per app, shared by every request under the store's own
    # lock (one worker); pages slow down with many viewers and a dropped connection needs a
    # restart. Use a small pool if a team reports either.
    attr = "read_store" if read_only else "write_store"
    with STORE_LOCK:
        store = getattr(app.state, attr, None)
        if store is None:
            store = SentinelStore(app.state.settings.db_url, read_only=read_only)
            if read_only and not store._has_table("runs"):  # nothing recorded yet: tables come with the first run
                store.close()
                store = None
            else:
                setattr(app.state, attr, store)
    if store is None:
        with STORE_LOCK:
            empty = _empty()
            try:
                yield empty
            finally:
                empty.close()
        return
    yield store


@contextmanager
def _duckdb(app, read_only: bool) -> Iterator[SentinelStore]:
    with STORE_LOCK:
        try:
            store = SentinelStore(app.state.settings.db_url, read_only=read_only, wait_seconds=2)
        except StoreBusy:
            raise HTTPException(503, READ_BUSY if read_only else WRITE_BUSY) from None
        except FileNotFoundError:  # read-only and no file yet: a fresh install
            store = _empty()
        try:
            yield store
        finally:
            store.close()


def read_store(app):
    """``with read_store(request.app) as store:`` a read-only store for one request."""
    return (_postgres if is_postgres_url(app.state.settings.db_url) else _duckdb)(app, True)


def write_store(app):
    """``with write_store(request.app) as store:`` a writable store for one request."""
    return (_postgres if is_postgres_url(app.state.settings.db_url) else _duckdb)(app, False)
