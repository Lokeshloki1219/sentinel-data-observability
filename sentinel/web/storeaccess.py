"""How a request gets Sentinel's store.

DuckDB: opened per request and closed after, so Airflow tasks and scripts can record runs while
the app is open (DuckDB lets one process write a file). Postgres: one long-lived store per app.
"""

from __future__ import annotations

import contextlib
import threading
from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException

from sentinel.observability.store import SentinelStore, StoreBusy, is_postgres_url

# shortcut: one store user at a time per process (DuckDB refuses two configurations of one file in
# a process), fine for a team's app; revisit if pages feel slow.
STORE_LOCK = threading.Lock()

try:
    import psycopg
    _DROPPED: tuple = (psycopg.OperationalError, psycopg.InterfaceError)
except ImportError:  # DuckDB-only install
    _DROPPED = ()

READ_BUSY = {"error": "store busy", "busy": True}
WRITE_BUSY = {"error": "store busy, nothing changed, try again", "busy": True}


LOCK_WAIT = 2.0  # seconds a request waits for the store before answering "busy"


def _empty() -> SentinelStore:
    """A fresh install has no store yet: an empty one in memory answers every read with nothing."""
    return SentinelStore(":memory:")


@contextmanager
def _locked(busy: dict) -> Iterator[None]:
    """STORE_LOCK, or 503 *busy* after LOCK_WAIT: waiting requests must not pile up on threads."""
    if not STORE_LOCK.acquire(timeout=LOCK_WAIT):
        raise HTTPException(503, busy)
    try:
        yield
    finally:
        STORE_LOCK.release()


@contextmanager
def _postgres(app, read_only: bool, busy: dict) -> Iterator[SentinelStore]:
    # shortcut: one long-lived connection per app, shared by every request under the store's own
    # lock (one worker); pages slow down with many viewers. Use a small pool if a team reports it.
    attr = "read_store" if read_only else "write_store"
    with _locked(busy):
        store = getattr(app.state, attr, None)
        if store is None:
            store = SentinelStore(app.state.settings.db_url, read_only=read_only)
            if read_only and not store._has_table("runs"):  # nothing recorded yet: tables come with the first run
                store.close()
                store = None
            else:
                setattr(app.state, attr, store)
    if store is None:
        with _locked(busy):
            empty = _empty()
            try:
                yield empty
            finally:
                empty.close()
        return
    try:
        yield store
    except _DROPPED:
        # A statement timeout or deadlock is also an OperationalError, but its connection is healthy
        # and shared with other requests: leave it alone. Only a connection that is really gone is dropped.
        if not (store.con.closed or store.con.broken):
            raise
        with _locked(busy):
            if getattr(app.state, attr, None) is store:
                setattr(app.state, attr, None)
        with store._lock, contextlib.suppress(Exception):
            store.close()
        raise StoreBusy("connection lost") from None


@contextmanager
def _duckdb(app, read_only: bool, busy: dict) -> Iterator[SentinelStore]:
    with _locked(busy):
        try:
            store = SentinelStore(app.state.settings.db_url, read_only=read_only, wait_seconds=2)
        except FileNotFoundError:  # read-only and no file yet: a fresh install
            store = _empty()
        try:
            yield store
        finally:
            store.close()


@contextmanager
def _open(app, read_only: bool) -> Iterator[SentinelStore]:
    busy = READ_BUSY if read_only else WRITE_BUSY
    backend = _postgres if is_postgres_url(app.state.settings.db_url) else _duckdb
    try:
        with backend(app, read_only, busy) as store:
            yield store
    except StoreBusy:  # at open, or mid-request (another process held the file)
        raise HTTPException(503, busy) from None


def read_store(app):
    """``with read_store(request.app) as store:`` a read-only store for one request."""
    return _open(app, True)


def write_store(app):
    """``with write_store(request.app) as store:`` a writable store for one request."""
    return _open(app, False)
