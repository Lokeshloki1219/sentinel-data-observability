"""Sentinel DB files in the format older code left on disk, for the upgrade tests.

Older code stored moments in ``TIMESTAMP`` columns, so DuckDB wrote the computer's local
time (the real files in ``data/`` were written in America/Chicago), and ``runs`` had no
identity columns. :func:`downgrade` turns a file written by today's code into exactly that.
"""

from __future__ import annotations

import duckdb

from sentinel.observability.store import _TZ_COLUMNS

ZONE = "America/Chicago"
_REAL_CONNECT = duckdb.connect
NEW_RUN_COLUMNS = ("period_end", "delivery_id", "attempt", "seq", "probe", "superseded", "source")


def in_chicago(monkeypatch, zone: str = ZONE) -> None:
    """Make every DuckDB connection behave as if this computer were in *zone* (CI runs in UTC)."""
    def connect(database=":memory:", *args, config=None, **kwargs):
        return _REAL_CONNECT(database, *args, config={**(config or {}), "TimeZone": zone}, **kwargs)

    monkeypatch.setattr(duckdb, "connect", connect)


def downgrade(path: str) -> None:
    """Rewrite *path* the way older code stored it: local-time TIMESTAMPs, no run identity."""
    con = duckdb.connect(path)
    try:
        for table, column, _ in _TZ_COLUMNS:
            con.execute(f"ALTER TABLE {table} ALTER {column} SET DATA TYPE TIMESTAMP USING CAST({column} AS TIMESTAMP)")
        con.execute("DROP INDEX IF EXISTS runs_attempt")
        for column in NEW_RUN_COLUMNS:
            con.execute(f"ALTER TABLE runs DROP COLUMN {column}")
    finally:
        con.close()


def sql(path: str, statement: str, params=None) -> list:
    """Run one statement on a closed file (as older code or a test would) and return its rows."""
    con = duckdb.connect(path)
    try:
        cur = con.execute(statement, params) if params is not None else con.execute(statement)
        return cur.fetchall() if cur.description else []
    finally:
        con.close()
