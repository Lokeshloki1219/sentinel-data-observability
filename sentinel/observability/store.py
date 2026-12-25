"""
Sentinel — Persistence Layer (a DuckDB file, or Postgres).

Provides :class:`SentinelStore`, the single read/write gateway for every
persistent artefact in the Sentinel observability system.  All tables use a
``data`` JSON column that holds the full Pydantic-serialised model so that
the schema can evolve without DDL migrations.

``SENTINEL_DB_URL`` picks the database: a file path (DuckDB, one writing process at a time)
or a ``postgresql://`` URL (several processes and machines at once). The SQL is written once
for both; ``?`` placeholders become ``%s`` on Postgres.

All SQL goes through :meth:`SentinelStore._execute`, which holds a re-entrant
lock: one connection is shared by every web app thread, and DuckDB
connections are not safe for concurrent use from several threads.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import duckdb
import pandas as pd

from sentinel.schemas import (
    AuditEntry,
    ExternalCheck,
    Incident,
    IntentConfig,
    OperationalSignals,
    Outcome,
    Resolution,
    RunMetrics,
    SuppressionRule,
)

logger = logging.getLogger(__name__)

# Seed for the first link of the audit hash chain.
AUDIT_GENESIS_HASH = "0" * 64

# A run that is neither a test probe nor replaced by a later attempt of its period.
# Metrics saved without a runs row (unit tests) count as eligible.
_ELIGIBLE = "COALESCE(r.probe, FALSE) = FALSE AND COALESCE(r.superseded, FALSE) = FALSE"

# Moments, not wall times: TIMESTAMP columns made DuckDB store the computer's local time.
# (table, column, its UTC copy in the row's JSON): the JSON holds the true time.
_TZ_COLUMNS = [
    ("run_metrics", "ts_run", "CAST(data->>'ts_run' AS TIMESTAMPTZ)"),
    ("audit_log", "ts", "CAST(detail->>'ts' AS TIMESTAMPTZ)"),
    ("resolution_log", "decided_at", "CAST(data->>'decided_at' AS TIMESTAMPTZ)"),
]

# Columns later code added to `runs` (older files get them on open).
_RUN_COLUMNS = (("period_end", "TIMESTAMPTZ"), ("delivery_id", "VARCHAR"), ("attempt", "INTEGER"),
                ("seq", "BIGINT"), ("probe", "BOOLEAN"), ("superseded", "BOOLEAN"), ("source", "JSON"),
                ("stages", "JSON"), ("contract_id", "VARCHAR"),
                # When the row was written; runs from before this column get the time of the upgrade.
                ("recorded_at", "TIMESTAMPTZ DEFAULT now()"))
_RUNS_INDEX = "CREATE UNIQUE INDEX IF NOT EXISTS runs_attempt ON runs (dataset, period_end, attempt)"

# Postgres advisory lock key: Sentinel's writers (and its table setup) take turns.
_PG_LOCK = 0x53454E54
# One lock per DuckDB file in this process: DuckDB lets every store opened on the file share it, so
# stores in different threads would write at once and fail with "write-write conflict".
_FILE_LOCKS: Dict[str, threading.RLock] = {}
_FILE_LOCKS_GUARD = threading.Lock()


def _file_lock(db_path: str) -> threading.RLock:
    if db_path == ":memory:":  # each in-memory store is its own database
        return threading.RLock()
    with _FILE_LOCKS_GUARD:
        return _FILE_LOCKS.setdefault(str(Path(db_path).resolve()), threading.RLock())


# Sentinel's own tables: a stage (whose rows live in a table of its name) may not take one.
_OWN_TABLES = frozenset({"anomaly_streaks", "audit_log", "check_results", "contract_versions", "contracts",
                         "incidents",
                         "ops_signals", "outcomes", "resolution_log", "resolutions", "run_metrics", "runs",
                         "sentinel_schema", "suppression_rules"})


class StoreBusy(RuntimeError):
    """Another process holds the DuckDB file (one writer at a time); worth waiting for."""


def is_postgres_url(db: str) -> bool:
    """postgresql://, postgres://, or SQLAlchemy's postgresql+psycopg:// (as Airflow writes it)."""
    return bool(re.match(r"postgres(ql)?(\+psycopg2?)?://", str(db)))


def display_db(db: str) -> str:
    """*db* for logs and errors: a URL's password and its query values replaced by ***."""
    return re.sub(r"([?&][^=&#\s]+=)[^&#\s]*", r"\1***", re.sub(r"(://[^:/@]*:)[^@]*@", r"\1***@", str(db)))


def _connect_postgres(url: str, what: str = "Sentinel DB"):
    try:
        import psycopg
        from psycopg.types.string import TextLoader
    except ImportError as exc:
        raise RuntimeError("Postgres needs: pip install 'sentinel-observability[postgres]'") from exc
    try:
        # transaction() sends BEGIN/COMMIT itself; libpq knows no "+driver" part
        con = psycopg.connect(re.sub(r"^postgres(ql)?\+\w+://", "postgresql://", url), autocommit=True)
    except psycopg.Error as exc:
        raise RuntimeError(f"Cannot open {what} '{display_db(url)}': {display_db(str(exc)).strip()}") from None
    con.adapters.register_loader("json", TextLoader)  # JSON as stored text, as DuckDB returns it
    return con


def quote_ident(name: str) -> str:
    """A SQL identifier, double-quoted, so any name is read as a name."""
    return '"' + str(name).replace('"', '""') + '"'


def to_utc(dt: datetime) -> datetime:
    """A timezone-aware UTC datetime; a naive one is read as UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def audit_entry_hash(prev_hash: str, entry_json: str) -> str:
    """Hash of one audit-log link: sha256(prev_hash + canonical entry JSON)."""
    return hashlib.sha256((prev_hash + entry_json).encode("utf-8")).hexdigest()


class SentinelStore:
    """DuckDB-backed store for all Sentinel observability data.

    Parameters
    ----------
    db_path : str
        Filesystem path to the DuckDB database file.  Use ``":memory:"``
        for ephemeral / test databases.
    read_only : bool
        Open without writing: no table setup, and the database refuses writes.
    wait_seconds : float
        How long to retry while another process holds the DuckDB file, before ``StoreBusy``.
    """

    # ── lifecycle ──────────────────────────────────────────────────────────

    def __init__(self, db_path: str, read_only: bool = False, wait_seconds: float = 5.0) -> None:
        self.db_path = db_path
        self.read_only = read_only
        self.pg = is_postgres_url(db_path)
        self._lock = threading.RLock() if self.pg else _file_lock(db_path)
        self._tx_depth = 0  # transaction() nesting: only the outermost one commits
        self._tx_failed = False  # a statement or nested step failed: the outermost must not commit
        if self.pg:
            self.con = _connect_postgres(db_path)
            if read_only:
                self.con.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        elif "://" in db_path:  # never a file: it would create a folder named after the URL
            raise ValueError(f"Unsupported store address '{display_db(db_path)}': use a DuckDB file path "
                             "or a postgresql:// URL")
        else:
            if read_only and not Path(db_path).exists():  # nothing to read, and nothing to wait for
                raise FileNotFoundError(f"Sentinel DB '{db_path}' does not exist")
            if db_path != ":memory:" and not read_only:  # a first run in a new folder: data/ does not exist yet
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            self.con = self._wait_while_busy(self._connect_file, wait_seconds)
        if not read_only:
            self._init_tables()

    def _connect_file(self):
        try:
            return duckdb.connect(self.db_path, read_only=self.read_only)
        except duckdb.IOException as exc:
            # DuckDB allows one writing process per file (e.g. the web app
            # holds it while seed/eval scripts try to open it).
            raise StoreBusy(
                f"Cannot open Sentinel DB '{self.db_path}'. If another process holds it, stop the "
                f"web app or the running script first. {exc}"
            ) from exc

    @staticmethod
    def _wait_while_busy(connect, wait_seconds: float):
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                return connect()
            except StoreBusy:  # a wrong address or password fails at once
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)

    @classmethod
    def open(cls, db_path: str, wait_seconds: float = 5.0) -> "SentinelStore":
        """Open the store, waiting while another process (an Airflow task, a script) holds the file.
        DuckDB lets one process at a time open a file for writing."""
        return cls(db_path, wait_seconds=wait_seconds)

    @contextmanager
    def released(self, wait_seconds: float = 5.0):
        """Let go of a DuckDB file for the block (a slow LLM call), so the web app and other
        processes can use it; reconnect after, waiting like ``open``. No-op for ``:memory:`` and Postgres."""
        if self._tx_depth:
            raise RuntimeError("cannot release the store inside a transaction")
        if self.pg or self.db_path == ":memory:":
            yield
            return
        with self._lock:
            self.con.close()
            try:
                yield
            finally:
                self.con = self._wait_while_busy(self._connect_file, wait_seconds)

    def close(self) -> None:
        """Release the file, so another process can open it."""
        self.con.close()

    @property
    def conn(self):
        """Raw connection — for tests/diagnostics only; app code uses store methods."""
        return self.con

    def _execute(self, sql: str, params: Optional[Sequence[Any]] = None):
        """Run one statement under the store lock (the only SQL entry point).

        A statement that fails inside a transaction fails the transaction, even when the caller
        catches the error: both databases would otherwise roll it back silently at COMMIT."""
        if self.pg and params is not None:  # psycopg reads % only when parameters are passed
            sql = sql.replace("%", "%%").replace("?", "%s")
        with self._lock:
            try:
                return self.con.execute(sql, params) if params is not None else self.con.execute(sql)
            except Exception:
                if self._tx_depth:
                    self._tx_failed = True
                raise

    def _executemany(self, sql: str, rows: List[Sequence[Any]]) -> None:
        """Run one statement for many rows, with the same lock and failure rules as ``_execute``."""
        if self.pg:
            sql = sql.replace("%", "%%").replace("?", "%s")
        with self._lock:
            try:
                if self.pg:
                    with self.con.cursor() as cur:
                        cur.executemany(sql, rows)
                else:
                    self.con.executemany(sql, rows)
            except Exception:
                if self._tx_depth:
                    self._tx_failed = True
                raise

    def _fetchall(self, sql: str, params: Optional[Sequence[Any]] = None) -> list:
        with self._lock:
            return self._execute(sql, params).fetchall()

    @contextmanager
    def transaction(self):
        """BEGIN … COMMIT under the lock; ROLLBACK on any error. Nested calls join the outer one,
        and a nested step that raised rolls the whole transaction back, even if its caller
        caught the error (its partial writes would otherwise be committed)."""
        with self._lock:
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield
                except BaseException:
                    self._tx_failed = True
                    raise
                finally:
                    self._tx_depth -= 1
                return
            self._tx_depth, self._tx_failed = 1, False
            try:
                with self._own_transaction():
                    yield
                    if self._tx_failed:
                        raise RuntimeError("a statement or nested step failed; the transaction was rolled back")
            finally:
                self._tx_depth = 0

    @contextmanager
    def _own_transaction(self):
        with self._lock:
            self._execute("BEGIN TRANSACTION")
            try:
                if self.pg:  # other processes write too: one writer at a time (seq, attempts, audit chain)
                    # shortcut: one lock for all of Sentinel's writes, held for a whole run's transaction
                    # (the LLM report and Slack post come after it); runs of all datasets queue behind each other,
                    # split it per dataset if they wait too long.
                    self._execute("SELECT pg_advisory_xact_lock(?)", [_PG_LOCK])
                yield
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            else:
                self.con.execute("COMMIT")

    def _init_tables(self) -> None:
        """Create all required tables if they do not already exist."""
        ddl_statements = [
            # 1. run_metrics
            """
            CREATE TABLE IF NOT EXISTS run_metrics (
                run_id    VARCHAR NOT NULL,
                dataset   VARCHAR NOT NULL,
                stage     VARCHAR NOT NULL,
                ts_run    TIMESTAMPTZ NOT NULL,
                data      JSON NOT NULL,
                PRIMARY KEY (run_id, stage)
            )
            """,
            # Runs that raised anomalies are excluded from baselines (no poisoning).
            "ALTER TABLE run_metrics ADD COLUMN IF NOT EXISTS baseline_ok BOOLEAN DEFAULT TRUE",
            # 2. ops_signals
            """
            CREATE TABLE IF NOT EXISTS ops_signals (
                run_id    VARCHAR NOT NULL,
                job_name  VARCHAR NOT NULL,
                status    VARCHAR NOT NULL,
                data      JSON NOT NULL,
                PRIMARY KEY (run_id, job_name)
            )
            """,
            "ALTER TABLE ops_signals ADD COLUMN IF NOT EXISTS dataset VARCHAR",
            # False when the signal itself was anomalous: kept out of later jobs' baselines.
            "ALTER TABLE ops_signals ADD COLUMN IF NOT EXISTS baseline_ok BOOLEAN DEFAULT TRUE",
            # Results of checks the team's own tooling ran (dbt tests, …); not_run is never stored.
            """
            CREATE TABLE IF NOT EXISTS check_results (
                run_id    VARCHAR NOT NULL,
                dataset   VARCHAR NOT NULL,
                name      VARCHAR NOT NULL,
                status    VARCHAR NOT NULL,
                data      JSON NOT NULL,
                PRIMARY KEY (run_id, name)
            )
            """,
            # The latest contract each dataset was observed with (resolution, web app).
            "CREATE TABLE IF NOT EXISTS contracts (dataset VARCHAR PRIMARY KEY, data JSON NOT NULL)",
            # Every contract a run was observed with, by hash (runs.contract_id): the approval gate.
            "CREATE TABLE IF NOT EXISTS contract_versions (contract_id VARCHAR PRIMARY KEY, "
            "dataset VARCHAR NOT NULL, data JSON NOT NULL)",
            # 3. incidents
            """
            CREATE TABLE IF NOT EXISTS incidents (
                incident_id VARCHAR NOT NULL PRIMARY KEY,
                dataset     VARCHAR NOT NULL,
                stage       VARCHAR NOT NULL,
                run_id      VARCHAR NOT NULL,
                status      VARCHAR NOT NULL,
                data        JSON NOT NULL
            )
            """,
            # 4. audit_log
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                entry_id    VARCHAR NOT NULL PRIMARY KEY,
                ts          TIMESTAMPTZ NOT NULL,
                incident_id VARCHAR,
                event       VARCHAR NOT NULL,
                actor       VARCHAR NOT NULL,
                detail      JSON NOT NULL
            )
            """,
            # Hash chain columns (tamper evidence) — added to pre-existing DBs too.
            "ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS seq BIGINT",
            "ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS prev_hash VARCHAR",
            "ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS hash VARCHAR",
            # 5. suppression_rules
            """
            CREATE TABLE IF NOT EXISTS suppression_rules (
                rule_id    VARCHAR NOT NULL PRIMARY KEY,
                dataset    VARCHAR NOT NULL,
                metric     VARCHAR NOT NULL,
                check_type VARCHAR NOT NULL,
                effect     VARCHAR NOT NULL,
                data       JSON NOT NULL
            )
            """,
            # 7. outcomes
            """
            CREATE TABLE IF NOT EXISTS outcomes (
                incident_id VARCHAR NOT NULL PRIMARY KEY,
                resolved    BOOLEAN NOT NULL,
                data        JSON NOT NULL
            )
            """,
            # 6. resolution_log — full decision history (replaced the one-row `resolutions`, which old stores keep)
            """
            CREATE TABLE IF NOT EXISTS resolution_log (
                resolution_id VARCHAR NOT NULL PRIMARY KEY,
                incident_id   VARCHAR NOT NULL,
                decision      VARCHAR NOT NULL,
                reason        VARCHAR NOT NULL,
                decided_at    TIMESTAMPTZ NOT NULL,
                data          JSON NOT NULL
            )
            """,
            # 6c. runs — run_id → logical day (lets rerun_job re-execute a run)
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id         VARCHAR NOT NULL PRIMARY KEY,
                dataset        VARCHAR NOT NULL,
                day            INTEGER,
                fault_injected BOOLEAN NOT NULL,
                rerun_of       VARCHAR
            )
            """,
            # 8. anomaly_streaks — debounce bookkeeping (Section 11)
            """
            CREATE TABLE IF NOT EXISTS anomaly_streaks (
                dataset      VARCHAR NOT NULL,
                stage        VARCHAR NOT NULL,
                metric       VARCHAR NOT NULL,
                streak       INTEGER NOT NULL,
                last_run_id  VARCHAR NOT NULL,
                PRIMARY KEY (dataset, stage, metric)
            )
            """,
        ]
        if not self.pg:
            self._setup(ddl_statements)
            return
        # Postgres: ALTER and CREATE INDEX lock their table before finding nothing to do, so a
        # page load would wait for a running process_run. Set up only when the statements changed.
        digest = hashlib.sha256(repr((ddl_statements, _RUN_COLUMNS, _TZ_COLUMNS, _RUNS_INDEX)).encode()).hexdigest()
        if self._schema_hash() == digest:
            return
        self._execute("SELECT pg_advisory_lock(?)", [_PG_LOCK])
        try:
            if self._schema_hash() != digest:  # another process may have just done it
                self._setup(ddl_statements)
                self._execute("CREATE TABLE IF NOT EXISTS sentinel_schema (hash VARCHAR NOT NULL)")
                with self.transaction():
                    self._execute("DELETE FROM sentinel_schema")
                    self._execute("INSERT INTO sentinel_schema (hash) VALUES (?)", [digest])
        finally:
            self._execute("SELECT pg_advisory_unlock(?)", [_PG_LOCK])

    def _schema_hash(self) -> Optional[str]:
        """The hash of the setup statements a Postgres store was last set up with."""
        if not self._has_table("sentinel_schema"):
            return None
        rows = self._fetchall("SELECT hash FROM sentinel_schema")
        return rows[0][0] if rows else None

    def _setup(self, ddl_statements: List[str]) -> None:
        for ddl in ddl_statements:
            self._execute(ddl)
        if not self.pg:  # only old DuckDB files have the old column types
            self._upgrade_types()
        with self.transaction():
            self._upgrade()
        # After the commit: DuckDB can't build an index over rows updated in the same transaction.
        self._execute(_RUNS_INDEX)
        logger.info("SentinelStore tables initialised at %s", display_db(self.db_path))

    def _upgrade_types(self) -> None:
        """Older code stored moments as local wall time (TIMESTAMP): make them TIMESTAMPTZ.

        A plain cast (this computer's zone) here; :meth:`_upgrade` then copies the exact UTC
        time from each row's JSON. The checkpoint matters: DuckDB 1.5 loses an UPDATE of a
        type-changed column when both are replayed from one write-ahead log after a crash.
        """
        changed = False
        for table, column, _ in _TZ_COLUMNS:
            kind = self._fetchall(
                "SELECT data_type FROM information_schema.columns WHERE table_name = ? AND column_name = ?",
                [table, column])
            if kind and kind[0][0] == "TIMESTAMP":
                self._execute(f"ALTER TABLE {table} ALTER {column} SET DATA TYPE TIMESTAMPTZ "
                              f"USING CAST({column} AS TIMESTAMPTZ)")
                changed = True
        if changed:
            self._execute("CHECKPOINT")

    def _upgrade(self) -> None:
        """Bring a file written by older code up to date. Every step is safe to repeat, so rows
        that older code adds later are filled at the next open."""
        for table, column, utc in _TZ_COLUMNS:  # the JSON's UTC time wins (also after a crash above)
            self._execute(f"UPDATE {table} SET {column} = {utc} "
                          f"WHERE {utc} IS NOT NULL AND {column} IS DISTINCT FROM {utc}")
        for column, kind in _RUN_COLUMNS:
            self._execute(f"ALTER TABLE runs ADD COLUMN IF NOT EXISTS {column} {kind}")
        self._fill_old_runs()
        # Runs from before contracts were kept per run get the dataset's latest one: a later,
        # weaker contract then can't lower the gate of an incident that was already open.
        for dataset, data in self._fetchall("SELECT dataset, CAST(data AS VARCHAR) FROM contracts"):
            self._execute("UPDATE runs SET contract_id = ? WHERE dataset = ? AND contract_id IS NULL",
                          [self._contract_version(dataset, data), dataset])
        self._execute("UPDATE ops_signals SET dataset = (SELECT r.dataset FROM runs r "
                      "WHERE r.run_id = ops_signals.run_id) WHERE dataset IS NULL")
        if not self.pg:  # only files written before stages were recorded need it (and rowid is DuckDB's)
            self._fill_old_stages()

    def _fill_old_stages(self) -> None:
        """Runs recorded before stages were: the stages the run has metrics for, in the order it
        wrote them, and "kept" only where its rows are really in those stages' tables."""
        for (run_id,) in self._fetchall("SELECT run_id FROM runs WHERE stages IS NULL"):
            data = [s for (s,) in self._fetchall(
                "SELECT stage FROM run_metrics WHERE run_id = ? GROUP BY stage ORDER BY MIN(rowid)", [run_id])]
            jobs = [j for (j,) in self._fetchall("SELECT job_name FROM ops_signals WHERE run_id = ? "
                                                 "ORDER BY job_name", [run_id]) if j not in data]
            self._execute("UPDATE runs SET stages = ? WHERE run_id = ?", [json.dumps(
                {"data": data, "signals": jobs, "kept": any(self._kept_rows(s, run_id) for s in data)}), run_id])

    def _kept_rows(self, stage: str, run_id: str) -> bool:
        try:  # quarantined rows still belong to the run: restoring them needs the table
            return (self.count_batch_rows(stage, run_id) + self.count_batch_rows(stage, run_id, quarantined=True)) > 0
        except ValueError:  # not a usable table name: no rows were ever kept under it
            return False

    def _fill_old_runs(self) -> None:
        """Give runs recorded by older code (``seq IS NULL``) their period, attempt and order."""
        rows = self._fetchall(
            """
            SELECT r.run_id, r.dataset, r.day, r.fault_injected, r.rerun_of,
                   (SELECT MIN(CAST(m.data->>'ts_run' AS TIMESTAMPTZ))
                      FROM run_metrics m WHERE m.run_id = r.run_id),
                   (SELECT MIN(CAST(o.data->>'started_at' AS TIMESTAMPTZ))
                      FROM ops_signals o WHERE o.run_id = r.run_id)
            FROM runs r WHERE r.seq IS NULL
            """)
        if not rows:
            return
        old = {r[0]: r for r in rows}
        known = dict(self._fetchall("SELECT run_id, period_end FROM runs WHERE seq IS NOT NULL"))

        def period(rid: str, hops: int = 0) -> Optional[datetime]:
            # A re-run covers its parent's period (old re-runs were stored one minute later).
            if rid not in old:
                return known.get(rid)
            r = old[rid]
            own = r[5] and to_utc(r[5])
            return (period(r[4], hops + 1) or own) if r[4] and hops < 50 else own

        def depth(r) -> int:  # parents before their re-runs
            n, parent = 0, r[4]
            while parent in old and n < 50:
                n, parent = n + 1, old[parent][4]
            return n

        never = datetime.min.replace(tzinfo=timezone.utc)
        todo = []
        for r in rows:
            # Old placeholders, and test faults beside real data (PaySim fault days are the demo's data).
            probe = r[0].startswith("late-") or (bool(r[3]) and r[1] != "transactions")
            todo.append((period(r[0]), probe, r))
        # Within a period, in the order the runs happened (a test fault usually replays a stored day).
        todo.sort(key=lambda t: (t[0] or never, depth(t[2]), t[2][6] or never, t[2][0]))

        seq = self._fetchall("SELECT COALESCE(MAX(seq), 0) FROM runs")[0][0]
        touched = set()
        for period_end, probe, r in todo:
            seq += 1
            attempt = None
            if not probe and period_end is not None:
                attempt = 1 + self._fetchall(
                    "SELECT COALESCE(MAX(attempt), 0) FROM runs WHERE dataset = ? AND period_end = ?",
                    [r[1], period_end])[0][0]
                touched.add((r[1], period_end))
            source = {"kind": "demo", "day": r[2]} if r[1] == "transactions" else {"kind": "sample"}
            self._execute(
                "UPDATE runs SET period_end = ?, delivery_id = ?, attempt = ?, seq = ?, probe = ?, "
                "superseded = FALSE, source = ? WHERE run_id = ?",
                [period_end, "late" if r[0].startswith("late-") else r[0], attempt, seq, probe,
                 json.dumps(source), r[0]])
            if r[4] and period_end is not None and r[5] is not None and to_utc(r[5]) != period_end:
                self._set_ts_run(r[0], period_end)
        for dataset, period_end in touched:
            self._mark_superseded(dataset, period_end)
        logger.info("Filled run identity for %d run(s) recorded by older code", len(rows))

    def _mark_superseded(self, dataset: str, period_end: datetime) -> None:
        """Only the newest attempt of a period counts; older attempts were replaced."""
        self._execute(
            "UPDATE runs SET superseded = attempt < (SELECT MAX(attempt) FROM runs "
            "WHERE dataset = ? AND period_end = ?) WHERE dataset = ? AND period_end = ? "
            "AND attempt IS NOT NULL", [dataset, period_end, dataset, period_end])

    def _set_ts_run(self, run_id: str, period_end: datetime) -> None:
        """Move a run's metrics onto its period (column and JSON copy agree: ts_run = period_end)."""
        for stage, data in self._fetchall("SELECT stage, data FROM run_metrics WHERE run_id = ?", [run_id]):
            d = json.loads(data)
            d["ts_run"] = period_end.isoformat()
            self._execute("UPDATE run_metrics SET ts_run = ?, data = ? WHERE run_id = ? AND stage = ?",
                          [period_end, json.dumps(d), run_id, stage])

    # ── Batch data (warehouse tables) ──────────────────────────────────────

    @staticmethod
    def _safe_table(name: str) -> str:
        """Whitelist a stage name to a safe DuckDB identifier.

        Callers additionally restrict names to the pipeline's stage list; this
        regex guarantees a dynamic identifier can never be an injection vector.
        """
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError(f"Unsafe table name: {name!r}")
        if name.lower() in _OWN_TABLES or name.lower().endswith("_quarantine"):
            raise ValueError(f"Stage name {name!r} is reserved for Sentinel's own tables; rename the stage")
        return name

    def save_batch(self, stage: str, run_id: str, batch: "pd.DataFrame") -> None:
        """Persist a stage's batch rows to a warehouse table tagged with run_id.

        Each stage gets its own table (named after the stage).  A ``run_id``
        column is added so a later :class:`~sentinel.action.executor.ActionExecutor`
        can quarantine exactly the rows produced by one run.
        """
        table = self._safe_table(stage)
        if self.pg:
            raise ValueError("keeping rows needs a DuckDB store; on Postgres, rows stay in your own warehouse")
        if batch.empty:  # nothing to quarantine, and an empty frame would create the table with wrong (INTEGER) types
            return
        df = batch.copy()
        df["run_id"] = run_id

        with self._lock:
            self.con.register("_incoming_batch", df)
            try:
                self.con.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} AS SELECT * FROM _incoming_batch WHERE 1=0"
                )
                self._check_insertable(table, df)
                # BY NAME: columns match on name, not position (a reordered
                # batch can't silently land values in the wrong columns).
                self.con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM _incoming_batch")
            finally:
                self.con.unregister("_incoming_batch")
        logger.debug("Saved %d rows to warehouse table '%s' (run=%s)", len(df), table, run_id)

    def _check_insertable(self, table: str, df: "pd.DataFrame") -> None:
        """Raise before an INSERT that would fail: inside a transaction, DuckDB aborts the
        whole transaction on a failed statement, even when the caller catches the error."""
        types = dict(self.con.execute(
            "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ?",
            [table]).fetchall())
        extra = [c for c in df.columns if c not in types]
        if extra:
            raise ValueError(f"columns {extra} are not in table {table}")
        for col in df.columns:
            q = quote_ident(col)
            if self.con.execute(f"SELECT count(*) FROM _incoming_batch WHERE {q} IS NOT NULL "
                                f"AND TRY_CAST({q} AS {types[col]}) IS NULL").fetchall()[0][0]:
                raise ValueError(f"values in {col} don't fit {table}.{col} ({types[col]})")

    def count_batch_rows(self, stage: str, run_id: str, quarantined: bool = False) -> int:
        """Rows of *run_id* in the stage table (or its quarantine table); 0 if absent."""
        table = self._safe_table(stage) + ("_quarantine" if quarantined else "")
        with self._lock:
            if not self._has_table(table):
                return 0
            return int(self._fetchall(f"SELECT COUNT(*) FROM {table} WHERE run_id = ?", [run_id])[0][0])

    def _has_table(self, table: str) -> bool:
        # Checked first, not caught after: DuckDB 2 aborts the open transaction on a missing table.
        # Only where an unqualified name resolves: a same-named table in another schema doesn't count.
        return bool(self._fetchall(
            "SELECT COUNT(*) FROM information_schema.tables WHERE lower(table_name) = lower(?) "
            "AND table_schema = current_schema() AND table_catalog = current_database()",
            [table])[0][0])

    def quarantine_rows(self, stages, run_id: str) -> int:
        """Atomically move one run's rows from each stage table to ``<stage>_quarantine``.

        *stages* is one stage or several (the target plus everything derived from it);
        all move in one transaction. Returns the total rows moved.
        """
        tables = [self._safe_table(s) for s in ([stages] if isinstance(stages, str) else stages)]
        total = 0
        with self.transaction():
            for table in tables:
                if not self._has_table(table):
                    continue
                qtable = f"{table}_quarantine"
                self._execute(f"CREATE TABLE IF NOT EXISTS {qtable} AS SELECT * FROM {table} WHERE 1=0")
                total += int(self._fetchall(f"SELECT COUNT(*) FROM {table} WHERE run_id = ?", [run_id])[0][0])
                self._execute(f"INSERT INTO {qtable} SELECT * FROM {table} WHERE run_id = ?", [run_id])
                self._execute(f"DELETE FROM {table} WHERE run_id = ?", [run_id])
        return total

    def restore_rows(self, stages, run_id: str) -> int:
        """Atomically move one run's rows back from each ``<stage>_quarantine``."""
        tables = [self._safe_table(s) for s in ([stages] if isinstance(stages, str) else stages)]
        total = 0
        with self.transaction():
            for table in tables:
                qtable = f"{table}_quarantine"
                if not self._has_table(qtable):
                    continue
                total += int(self._fetchall(f"SELECT COUNT(*) FROM {qtable} WHERE run_id = ?", [run_id])[0][0])
                self._execute(f"INSERT INTO {table} SELECT * FROM {qtable} WHERE run_id = ?", [run_id])
                self._execute(f"DELETE FROM {qtable} WHERE run_id = ?", [run_id])
        return total

    # ── RunMetrics ─────────────────────────────────────────────────────────

    def save_metrics(self, m: RunMetrics, baseline_ok: bool = True) -> None:
        """Insert a new RunMetrics snapshot.

        ``baseline_ok=False`` marks a run that raised anomalies: it is kept for
        display but excluded from the baselines future runs are judged against.
        """
        self._execute(
            """
            INSERT INTO run_metrics (run_id, dataset, stage, ts_run, data, baseline_ok)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [m.run_id, m.dataset, m.stage, m.ts_run, m.model_dump_json(by_alias=True),
             baseline_ok],
        )

    def set_baseline_ok(self, run_id: str, stage: Optional[str], ok: bool) -> None:
        """Re-admit (or exclude) a run's metrics in baselines; all stages if *stage* is None."""
        if stage is None:
            self._execute("UPDATE run_metrics SET baseline_ok = ? WHERE run_id = ?", [ok, run_id])
        else:
            self._execute("UPDATE run_metrics SET baseline_ok = ? WHERE run_id = ? AND stage = ?",
                          [ok, run_id, stage])

    def get_recent_metrics(
        self, dataset: str, stage: str, n: int = 30, baseline_only: bool = False,
        with_replaced: bool = False,
    ) -> List[RunMetrics]:
        """Return the *n* most recent RunMetrics for a (dataset, stage) pair.

        Results are ordered newest-first so ``history[0]`` is the latest
        previous run (a period's attempts newest first).  Test probes are left out, and
        replaced attempts too unless ``with_replaced`` (history views);
        ``baseline_only`` also skips runs that raised anomalies.
        """
        eligible = "COALESCE(r.probe, FALSE) = FALSE" if with_replaced else _ELIGIBLE
        rows = self._fetchall(
            "SELECT m.data FROM run_metrics m LEFT JOIN runs r ON r.run_id = m.run_id "
            f"WHERE m.dataset = ? AND m.stage = ? AND {eligible} "
            + ("AND m.baseline_ok IS NOT FALSE " if baseline_only else "")
            + "ORDER BY m.ts_run DESC, r.seq DESC NULLS LAST LIMIT ?",
            [dataset, stage, n],
        )
        return [RunMetrics.model_validate_json(row[0]) for row in rows]

    def known_columns(self, dataset: str, n: int = 30) -> set:
        """Every column seen in the last *n* runs of any stage of *dataset*."""
        stages = [r[0] for r in self._fetchall(
            "SELECT DISTINCT stage FROM run_metrics WHERE dataset = ?", [dataset])]
        # Replaced attempts were real data too; probes are left out.
        return {c.name for st in stages for m in self.get_recent_metrics(dataset, st, n, with_replaced=True)
                for c in m.schema_}

    def get_metrics_before(self, dataset: str, stage: str, ts, n: int = 30,
                           baseline_only: bool = False) -> List[RunMetrics]:
        """Up to *n* eligible runs of an earlier period than *ts*, newest first (the baseline)."""
        rows = self._fetchall(
            "SELECT m.data FROM run_metrics m LEFT JOIN runs r ON r.run_id = m.run_id "
            f"WHERE m.dataset = ? AND m.stage = ? AND m.ts_run < ? AND {_ELIGIBLE} "
            + ("AND m.baseline_ok IS NOT FALSE " if baseline_only else "")
            + "ORDER BY m.ts_run DESC LIMIT ?",
            [dataset, stage, to_utc(ts), n],
        )
        return [RunMetrics.model_validate_json(r[0]) for r in rows]

    def _after_run(self, select: str, where: str, params: list, period: str, run_col: str,
                   run_id: str, created_at: datetime, limit: Optional[int]) -> List[str]:
        """JSON of eligible rows after the incident run *run_id*, newest first (the newest *limit*).

        "After" = processed later (``seq``) and not an earlier period, so a re-run of the
        incident's period counts and a backfilled older day or an already-stored later day does
        not. An unrecorded incident run falls back to everything of a later period than
        *created_at*.
        """
        return [r[0] for r in self._fetchall(
            "WITH inc AS (SELECT COALESCE(MAX(seq), 0) AS seq, MAX(period_end) AS period_end "
            "             FROM runs WHERE run_id = ?) "
            f"{select}, inc WHERE {where} AND {run_col} <> ? AND {_ELIGIBLE} AND "
            f"  CASE WHEN inc.period_end IS NULL THEN {period} > ? "
            f"       ELSE COALESCE(r.seq, 0) > inc.seq AND {period} >= inc.period_end END "
            f"ORDER BY {period} DESC, r.attempt DESC NULLS LAST" + (" LIMIT ?" if limit else ""),
            [run_id, *params, run_id, to_utc(created_at)] + ([limit] if limit else []))]

    def get_metrics_after_run(self, dataset: str, stage: str, run_id: str, created_at: datetime,
                              limit: Optional[int] = None) -> List[RunMetrics]:
        """A stage's metrics of the eligible runs after the incident run (see :meth:`_after_run`)."""
        rows = self._after_run("SELECT m.data FROM run_metrics m LEFT JOIN runs r ON r.run_id = m.run_id",
                               "m.dataset = ? AND m.stage = ?", [dataset, stage], "m.ts_run", "m.run_id",
                               run_id, created_at, limit)
        return [RunMetrics.model_validate_json(r) for r in rows]

    def get_ops_after_run(self, dataset: str, job: str, run_id: str, created_at: datetime,
                          limit: Optional[int] = None) -> List[OperationalSignals]:
        """A job's signals of the eligible runs after the incident run (see :meth:`_after_run`)."""
        rows = self._after_run("SELECT o.data FROM ops_signals o JOIN runs r ON r.run_id = o.run_id",
                               "o.dataset = ? AND o.job_name = ?", [dataset, job], "r.period_end",
                               "o.run_id", run_id, created_at, limit)
        return [OperationalSignals.model_validate_json(r) for r in rows]

    def get_runs_after_run(self, dataset: str, run_id: str, created_at: datetime,
                           limit: Optional[int] = None) -> List[str]:
        """IDs of the eligible runs of *dataset* after the incident run (see :meth:`_after_run`)."""
        return self._after_run("SELECT r.run_id FROM runs r", "r.dataset = ?", [dataset], "r.period_end",
                               "r.run_id", run_id, created_at, limit)

    def get_checks_after_run(self, dataset: str, name: str, run_id: str, created_at: datetime,
                             limit: Optional[int] = None) -> List[ExternalCheck]:
        """A check's results in the eligible runs after the incident run (see :meth:`_after_run`)."""
        rows = self._after_run("SELECT c.data FROM check_results c JOIN runs r ON r.run_id = c.run_id",
                               "c.dataset = ? AND c.name = ?", [dataset, name], "r.period_end",
                               "c.run_id", run_id, created_at, limit)
        return [ExternalCheck.model_validate_json(r) for r in rows]

    def has_result_in(self, run_ids: List[str], *, check: Optional[str] = None,
                      job: Optional[str] = None) -> bool:
        """Whether the check *check* (or the job *job*) reported in any of *run_ids*."""
        table, column, name = ("check_results", "name", check) if check is not None else (
            "ops_signals", "job_name", job)
        return bool(run_ids) and bool(self._fetchall(
            f"SELECT 1 FROM {table} WHERE {column} = ? AND run_id IN ({', '.join('?' * len(run_ids))}) LIMIT 1",
            [name, *run_ids]))

    def save_check_result(self, run_id: str, dataset: str, check: ExternalCheck) -> None:
        self._execute("INSERT INTO check_results (run_id, dataset, name, status, data) VALUES (?, ?, ?, ?, ?)",
                      [run_id, dataset, check.name, check.status.value, check.model_dump_json()])

    def _contract_version(self, dataset: str, data: str) -> str:
        """Store contract JSON *data* once, by hash; returns its contract_id."""
        contract_id = hashlib.sha256(data.encode()).hexdigest()
        self._execute("INSERT INTO contract_versions (contract_id, dataset, data) VALUES (?, ?, ?) "
                      "ON CONFLICT DO NOTHING",
                      [contract_id, dataset, data])
        return contract_id

    def save_contract(self, intent: IntentConfig, run_id: str, latest: bool = True) -> None:
        """Keep the contract *run_id* was observed with and, when *latest*, as the dataset's latest."""
        data = intent.model_dump_json()
        with self.transaction():  # look, delete, insert as one step: runs may be processed at once
            self._execute("UPDATE runs SET contract_id = ? WHERE run_id = ?",
                          [self._contract_version(intent.dataset, data), run_id])
            if not latest or self._fetchall("SELECT 1 FROM contracts WHERE dataset = ? AND CAST(data AS VARCHAR) = ?",
                                            [intent.dataset, data]):
                return
            self._execute("DELETE FROM contracts WHERE dataset = ?", [intent.dataset])
            self._execute("INSERT INTO contracts (dataset, data) VALUES (?, ?)", [intent.dataset, data])

    def get_contract(self, dataset: str) -> Optional[IntentConfig]:
        rows = self._fetchall("SELECT data FROM contracts WHERE dataset = ?", [dataset])
        return IntentConfig.model_validate_json(rows[0][0]) if rows else None

    def get_run_contract(self, run_id: str) -> Optional[IntentConfig]:
        """The contract *run_id* was observed with; None for runs recorded before contracts were kept."""
        rows = self._fetchall("SELECT v.data FROM runs r JOIN contract_versions v USING (contract_id) "
                              "WHERE r.run_id = ?", [run_id])
        return IntentConfig.model_validate_json(rows[0][0]) if rows else None

    def contract_datasets(self) -> List[str]:
        return [r[0] for r in self._fetchall("SELECT dataset FROM contracts ORDER BY dataset")]

    def datasets_by_latest_run(self) -> List[str]:
        """Datasets with runs, the one with the newest run first."""
        return [r[0] for r in self._fetchall(
            "SELECT dataset FROM runs GROUP BY dataset ORDER BY MAX(seq) DESC NULLS LAST, dataset")]

    def list_runs(self, dataset: str, n: int = 25) -> List[str]:
        """The dataset's runs, newest first, probes left out. Read from ``runs``: a run whose
        build never ran has job signals but no metrics."""
        return [r[0] for r in self._fetchall(
            "SELECT run_id FROM runs WHERE dataset = ? AND COALESCE(probe, FALSE) = FALSE "
            "ORDER BY seq DESC NULLS LAST LIMIT ?", [dataset, n])]

    def get_check_results(self, run_id: str) -> List[ExternalCheck]:
        return [ExternalCheck.model_validate_json(r[0])
                for r in self._fetchall("SELECT data FROM check_results WHERE run_id = ?", [run_id])]

    def _recent(self, table: str, dataset: str, n: int) -> list:
        """``(run_id, period_end, attempt, data)`` of *table*'s rows in the dataset's last *n* runs,
        oldest first. Same runs as ``get_recent_metrics(with_replaced=True)``: probes left out,
        replaced attempts kept."""
        rows = self._fetchall(
            f"WITH r AS (SELECT run_id, period_end, attempt, seq FROM runs r WHERE dataset = ? "
            f"AND COALESCE(r.probe, FALSE) = FALSE ORDER BY seq DESC NULLS LAST LIMIT ?) "
            f"SELECT r.run_id, r.period_end, r.attempt, t.data FROM {table} t JOIN r USING (run_id) "
            f"ORDER BY r.seq", [dataset, n])
        return [(rid, pe and to_utc(pe), att, data) for rid, pe, att, data in rows]

    def get_recent_ops(self, dataset: str, n: int = 60) -> list:
        """Every job signal (anomalous ones too) of the dataset's last *n* runs; see :meth:`_recent`."""
        return [(*r[:3], OperationalSignals.model_validate_json(r[3])) for r in self._recent("ops_signals", dataset, n)]

    def get_recent_checks(self, dataset: str, n: int = 60) -> list:
        """Every check result of the dataset's last *n* runs; see :meth:`_recent`."""
        return [(*r[:3], ExternalCheck.model_validate_json(r[3])) for r in self._recent("check_results", dataset, n)]

    # ── OperationalSignals ─────────────────────────────────────────────────

    def save_ops_signals(self, s: OperationalSignals, dataset: Optional[str] = None,
                         baseline_ok: bool = True) -> None:
        """Persist one job's signals; *baseline_ok* False keeps an anomalous one out of baselines."""
        self._execute(
            "INSERT INTO ops_signals (run_id, job_name, status, data, dataset, baseline_ok) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [s.run_id, s.job_name, s.status.value, s.model_dump_json(by_alias=True), dataset, baseline_ok],
        )

    def get_ops_signals(self, run_id: str) -> List[OperationalSignals]:
        """Return all operational signals for a given run."""
        rows = self._fetchall("SELECT data FROM ops_signals WHERE run_id = ?", [run_id])
        return [OperationalSignals.model_validate_json(row[0]) for row in rows]

    def get_ops_history(self, dataset: str, job: str, before: datetime, n: int = 30) -> List[OperationalSignals]:
        """A job's baseline: its non-anomalous signals in eligible runs of earlier periods, newest first."""
        rows = self._fetchall(
            "SELECT o.data FROM ops_signals o JOIN runs r ON r.run_id = o.run_id "
            f"WHERE o.dataset = ? AND o.job_name = ? AND r.period_end < ? AND {_ELIGIBLE} "
            "AND o.baseline_ok IS NOT FALSE ORDER BY r.period_end DESC LIMIT ?",
            [dataset, job, to_utc(before), n])
        return [OperationalSignals.model_validate_json(r[0]) for r in rows]

    # ── Incidents ──────────────────────────────────────────────────────────

    def save_incident(self, i: Incident) -> None:
        """Insert a new Incident."""
        self._execute(
            """
            INSERT INTO incidents (incident_id, dataset, stage, run_id, status, data)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [i.incident_id, i.dataset, i.stage, i.run_id, i.status.value, i.model_dump_json(by_alias=True)],
        )

    def update_incident(self, i: Incident) -> None:
        """Update an existing Incident (status changes, added report, etc.)."""
        self._execute(
            "UPDATE incidents SET status = ?, data = ? WHERE incident_id = ?",
            [i.status.value, i.model_dump_json(by_alias=True), i.incident_id],
        )

    def get_open_incidents(self) -> List[Incident]:
        """Return all incidents not in a terminal state (resolved/suppressed/rejected).

        ``report_invalid`` and ``acknowledged_manual`` stay open: the data
        problem is still real and must still be watched for recovery.
        """
        rows = self._fetchall(
            """
            SELECT data FROM incidents
            WHERE status NOT IN ('resolved', 'suppressed', 'rejected')
            ORDER BY incident_id
            """
        )
        return [Incident.model_validate_json(row[0]) for row in rows]

    def get_incident(self, incident_id: str) -> Optional[Incident]:
        """Fetch a single incident by ID, or ``None`` if not found."""
        rows = self._fetchall("SELECT data FROM incidents WHERE incident_id = ?", [incident_id])
        if not rows:
            return None
        return Incident.model_validate_json(rows[0][0])

    def get_incidents_with_run(self, run_id: str) -> List[Incident]:
        """Every incident holding a symptom from *run_id*, including runs attached later."""
        rows = self._fetchall(
            "SELECT data FROM incidents WHERE "
            + ("EXISTS (SELECT 1 FROM json_array_elements(data->'anomalies') a WHERE a->>'run_id' = ?)"
               if self.pg else "list_contains(json_extract_string(data, '$.anomalies[*].run_id'), ?)"),
            [run_id],
        )
        out: List[Incident] = []
        for (data,) in rows:
            try:
                out.append(Incident.model_validate_json(data))
            except Exception:
                logger.warning("Skipping unreadable incident row")
        return out

    def list_incidents(self, limit: int = 500, *, dataset: Optional[str] = None,
                       statuses: Optional[Sequence[str]] = None, id_prefix: Optional[str] = None) -> List[Incident]:
        """Return the newest *limit* incidents (by ``created_at``), newest first; optionally only
        *dataset*'s, those in *statuses*, or those whose id starts with *id_prefix*."""
        where, params = ["TRUE"], []
        if dataset is not None:
            where.append("dataset = ?")
            params.append(dataset)
        if statuses:
            where.append(f"status IN ({', '.join('?' * len(statuses))})")
            params += list(statuses)
        if id_prefix:
            where.append("starts_with(incident_id, ?)")
            params.append(id_prefix)
        rows = self._fetchall(
            f"SELECT data FROM incidents WHERE {' AND '.join(where)} "
            "ORDER BY CAST(data->>'created_at' AS TIMESTAMPTZ) DESC LIMIT ?",
            [*params, limit],
        )
        out: List[Incident] = []
        for (data,) in rows:
            try:
                out.append(Incident.model_validate_json(data))
            except Exception:
                logger.warning("Skipping unreadable incident row")
        return out

    # ── AuditEntry (hash-chained, append-only) ─────────────────────────────

    def save_audit(self, e: AuditEntry) -> str:
        """Append an entry to the audit log, linking it into the hash chain.

        Returns the entry's hash.  Read-last-link and insert happen under the
        lock so concurrent writers can never fork the chain.
        """
        entry_json = e.model_dump_json(by_alias=True)
        with self.transaction():  # on Postgres, other processes append too: one at a time
            last = self._fetchall(
                "SELECT seq, hash FROM audit_log WHERE seq IS NOT NULL ORDER BY seq DESC LIMIT 1")
            last = last[0] if last else None
            seq = (last[0] + 1) if last else 1
            prev_hash = last[1] if last else AUDIT_GENESIS_HASH
            h = audit_entry_hash(prev_hash, entry_json)
            self._execute(
                """
                INSERT INTO audit_log (entry_id, ts, incident_id, event, actor, detail, seq, prev_hash, hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [e.entry_id, e.ts, e.incident_id, e.event.value, e.actor.value, entry_json, seq, prev_hash, h],
            )
        return h

    def get_audit_chain(self) -> List[Dict[str, Any]]:
        """All hash-chained audit rows in sequence order (for verification)."""
        rows = self._fetchall(
            "SELECT seq, detail, prev_hash, hash, event, actor, incident_id, entry_id, ts FROM audit_log "
            "WHERE seq IS NOT NULL ORDER BY seq"
        )
        return [{"seq": s, "detail": d, "prev_hash": p, "hash": h, "event": ev, "actor": ac, "incident_id": i,
                 "entry_id": e, "ts": ts} for s, d, p, h, ev, ac, i, e, ts in rows]

    def count_unchained_audit_rows(self) -> int:
        """Rows written before the hash chain existed (seq NULL): the chain can't vouch for them."""
        return self._fetchall("SELECT count(*) FROM audit_log WHERE seq IS NULL")[0][0]

    def get_audit_rows(self, limit: int = 100, incident_id: Optional[str] = None) -> list:
        """Newest audit rows for display (of one incident if given):
        (entry_id, ts in UTC, incident_id, event, actor, detail)."""
        rows = self._fetchall(
            "SELECT entry_id, ts, incident_id, event, actor, detail FROM audit_log "
            + ("WHERE incident_id = ? " if incident_id is not None else "")
            + "ORDER BY seq DESC NULLS LAST, ts DESC LIMIT ?",
            [incident_id, limit] if incident_id is not None else [limit],
        )
        return [(r[0], to_utc(r[1]), *r[2:]) for r in rows]  # DuckDB returns this computer's zone

    def last_audit_hash(self) -> Optional[str]:
        """The hash of the newest chained audit entry; None before the first."""
        rows = self._fetchall("SELECT hash FROM audit_log WHERE seq IS NOT NULL ORDER BY seq DESC LIMIT 1")
        return rows[0][0] if rows else None

    def change_token(self) -> str:
        """Changes whenever a screen would: a new audit entry (decisions, reports, actions), run or
        metric, or any incident changing status (a failed report writes no audit entry). (No
        ``created_at`` is stored with metrics, so their count and newest ``ts_run`` stand in for
        "the newest metric".)"""
        parts = self._fetchall(
            "SELECT (SELECT COUNT(*) FROM runs), "
            "(SELECT COUNT(*) FROM run_metrics), (SELECT MAX(ts_run) FROM run_metrics)")[0]
        statuses = sorted(self._fetchall("SELECT status, COUNT(*) FROM incidents GROUP BY status"))
        return hashlib.sha256(repr((self.last_audit_hash(), *parts, statuses)).encode()).hexdigest()[:16]

    # ── SuppressionRules ───────────────────────────────────────────────────

    def save_suppression_rule(self, r: SuppressionRule) -> None:
        """Persist a new suppression rule."""
        self._execute(
            """
            INSERT INTO suppression_rules (rule_id, dataset, metric, check_type, effect, data)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [r.rule_id, r.dataset, r.match.metric, r.match.check_type, r.effect.value,
             r.model_dump_json(by_alias=True)],
        )

    def get_active_suppressions(self, dataset: str) -> List[SuppressionRule]:
        """Return all suppression rules that apply to *dataset*."""
        rows = self._fetchall("SELECT data FROM suppression_rules WHERE dataset = ?", [dataset])
        return [SuppressionRule.model_validate_json(row[0]) for row in rows]

    # ── Resolution / Outcome ───────────────────────────────────────────────

    def save_resolution(self, r: Resolution) -> None:
        """Append a Resolution decision (an incident may have many over time)."""
        self._execute(
            "INSERT INTO resolution_log (resolution_id, incident_id, decision, reason, decided_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [r.resolution_id, r.incident_id, r.decision.value, r.reason.value, r.decided_at,
             r.model_dump_json(by_alias=True)],
        )

    def get_resolutions(self, incident_id: str) -> List[Resolution]:
        """Decision history for an incident, oldest first."""
        rows = self._fetchall(
            "SELECT data FROM resolution_log WHERE incident_id = ? ORDER BY decided_at", [incident_id]
        )
        return [Resolution.model_validate_json(r[0]) for r in rows]

    def save_outcome(self, o: Outcome) -> None:
        """Insert or replace the (single, current) Outcome of an incident."""
        self._execute(
            """
            INSERT INTO outcomes (incident_id, resolved, data) VALUES (?, ?, ?)
            ON CONFLICT (incident_id) DO UPDATE SET resolved = EXCLUDED.resolved, data = EXCLUDED.data
            """,
            [o.incident_id, o.resolved, o.model_dump_json(by_alias=True)],
        )

    # ── Runs ───────────────────────────────────────────────────────────────

    def record_run(self, run_id: str, dataset: str, period_end: datetime, *,
                   delivery_id: Optional[str] = None, probe: bool = False,
                   fault_injected: bool = False, day: Optional[int] = None,
                   source: Optional[dict] = None, stages: Optional[dict] = None) -> bool:
        """Record a run before it is processed; the only place attempts are decided.

        Returns False when this delivery is already stored (the caller does nothing). A probe
        (test fault, "late" placeholder) gets no attempt and replaces nothing. Any other run is
        the next attempt of its period: earlier attempts are superseded, and ``rerun_of`` is
        the attempt it replaces. ``seq`` records the processing order. *stages* is
        ``{"data": [...], "signals": [...], "kept": bool}``: what actions may target.
        """
        period_end = to_utc(period_end)
        with self.transaction():  # checks and insert as one step (the web app's threads share a store)
            # A probe and a real delivery never share a token: neither may hide the other.
            # Asked first: a stored delivery replayed is a no-op even if its tables changed hands.
            if delivery_id is not None and self._fetchall(
                    "SELECT 1 FROM runs WHERE dataset = ? AND period_end = ? AND delivery_id = ? "
                    "AND COALESCE(probe, FALSE) = ?", [dataset, period_end, delivery_id, probe]):
                return False
            if stages and stages.get("kept"):
                for stage in stages["data"]:
                    table = self._safe_table(stage)  # kept rows live in a table named after the stage
                    # The rows themselves say whose table it is: a run that saved none claims nothing.
                    # This check keeps a table to one dataset, so the first recorded run's row tells the owner.
                    if any(self._has_table(t) and self._fetchall(
                            f"SELECT 1 FROM (SELECT run_id FROM {t} WHERE run_id IN (SELECT run_id FROM runs) "
                            "LIMIT 1) x JOIN runs r USING (run_id) WHERE r.dataset <> ?",
                            [dataset]) for t in (table, f"{table}_quarantine")):  # table names ignore case
                        raise ValueError(f"Stage table '{stage}' already keeps another dataset's rows; "
                                         "rename the stage or don't keep rows")
            attempt, rerun_of = None, None
            if not probe:
                last = self._fetchall(
                    "SELECT run_id, attempt FROM runs WHERE dataset = ? AND period_end = ? "
                    "AND attempt IS NOT NULL ORDER BY attempt DESC LIMIT 1", [dataset, period_end])
                attempt = last[0][1] + 1 if last else 1
                rerun_of = last[0][0] if last else None
            seq = self._fetchall("SELECT COALESCE(MAX(seq), 0) + 1 FROM runs")[0][0]
            self._execute(
                "INSERT INTO runs (run_id, dataset, day, fault_injected, rerun_of, period_end, delivery_id, "
                "attempt, seq, probe, superseded, source, stages) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, FALSE, ?, ?)",
                [run_id, dataset, day, fault_injected, rerun_of, period_end, delivery_id, attempt, seq,
                 probe, json.dumps(source or {}),
                 json.dumps(stages or {"data": [], "signals": [], "kept": False})])
            if rerun_of:
                self._mark_superseded(dataset, period_end)
            return True

    def delivered_elsewhere(self, dataset: str, delivery_id: str, period_end: datetime) -> bool:
        """True when *delivery_id* is recorded for *dataset* at a period other than *period_end*."""
        return bool(self._fetchall(
            "SELECT 1 FROM runs WHERE dataset = ? AND delivery_id = ? AND period_end <> ? LIMIT 1",
            [dataset, delivery_id, to_utc(period_end)]))

    def is_probe(self, run_id: str) -> bool:
        """True for a recorded test fault or "late" placeholder (an unrecorded run is not one)."""
        return bool((self.get_run(run_id) or {}).get("probe"))

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        k = ("run_id", "dataset", "day", "fault_injected", "rerun_of", "period_end", "delivery_id",
             "attempt", "seq", "probe", "superseded", "source")
        rows = self._fetchall(f"SELECT {', '.join(k)} FROM runs WHERE run_id = ?", [run_id])
        if not rows:
            return None
        run = dict(zip(k, rows[0]))
        run["source"] = json.loads(run["source"]) if run["source"] else {}
        run["period_end"] = run["period_end"] and to_utc(run["period_end"])
        return run

    def last_runs(self) -> List[Dict[str, Any]]:
        """Each dataset's newest run (probes left out), the dataset with the newest run first:
        ``{dataset, run_id, recorded_at}``. *recorded_at* is the newest time the run's metrics and
        job signals carry, else its period end (``runs.recorded_at`` is no
        older than the upgrade that added it)."""
        rows = self._fetchall(
            "SELECT dataset, run_id, period_end FROM (SELECT dataset, run_id, period_end, seq, "
            "ROW_NUMBER() OVER (PARTITION BY dataset ORDER BY seq DESC NULLS LAST) AS n FROM runs "
            "WHERE COALESCE(probe, FALSE) = FALSE) x WHERE n = 1 ORDER BY seq DESC NULLS LAST, dataset")
        out = []
        for dataset, run_id, period_end in rows:
            times = [t for (t,) in self._fetchall("SELECT MAX(ts_run) FROM run_metrics WHERE run_id = ?", [run_id])
                     if t is not None]
            times += [t for s in self.get_ops_signals(run_id) for t in (s.started_at, s.ended_at) if t is not None]
            times = [to_utc(t) for t in times]
            out.append({"dataset": dataset, "run_id": run_id,
                        "recorded_at": max(times) if times else period_end and to_utc(period_end)})
        return out

    def last_delivery(self, dataset: str) -> Optional[Dict[str, Any]]:
        """The newest attempt of the newest period delivered: ``{recorded_at, seq, source}``. A backfill of
        an older period is not it, however recently it ran."""
        rows = self._fetchall(
            "SELECT recorded_at, seq, source FROM runs WHERE dataset = ? AND COALESCE(probe, FALSE) = FALSE "
            "ORDER BY period_end DESC NULLS LAST, seq DESC LIMIT 1", [dataset])
        return {"recorded_at": to_utc(rows[0][0]), "seq": rows[0][1],
                "source": json.loads(rows[0][2]) if rows[0][2] else {}} if rows else None

    def max_run_day(self, dataset: str) -> Optional[int]:
        """The highest demo day recorded (``source.day``): the web app's next PaySim day follows it."""
        rows = self._fetchall(
            "SELECT MAX(CAST(source->>'day' AS INTEGER)) FROM runs WHERE dataset = ?",
            [dataset])
        return rows[0][0] if rows else None

    def has_period(self, dataset: str, start: datetime, end: Optional[datetime] = None) -> bool:
        """True when a delivered (eligible) run's period ends in ``(start, end]`` (no end: any later)."""
        end = to_utc(end) if end is not None else None
        return bool(self._fetchall(
            f"SELECT 1 FROM runs r WHERE r.dataset = ? AND r.period_end > ? "
            f"AND (CAST(? AS TIMESTAMPTZ) IS NULL OR r.period_end <= ?) AND {_ELIGIBLE} LIMIT 1",
            [dataset, to_utc(start), end, end]))

    def count_runs(self, dataset: Optional[str] = None) -> int:
        """Delivered (eligible) runs of *dataset*, or of every dataset."""
        return self._fetchall(f"SELECT COUNT(*) FROM runs r WHERE COALESCE(r.dataset = ?, TRUE) AND {_ELIGIBLE}",
                              [dataset])[0][0]

    def mark_rows_not_kept(self, run_id: str, *, kept: bool = False, lost: Sequence[str] = ()) -> None:
        """*run_id* asked to keep rows but couldn't in every stage: *lost* names the ones that didn't
        fit. With none kept at all (*kept* false) it claims no table and offers no quarantine."""
        with self.transaction():
            stages = self.run_stages(run_id)
            if stages is not None:
                self._execute("UPDATE runs SET stages = ? WHERE run_id = ?",
                              [json.dumps({**stages, "kept": kept, **({"lost": list(lost)} if lost else {})}), run_id])

    def run_stages(self, run_id: str) -> Optional[Dict[str, Any]]:
        """``{"data": [...], "signals": [...], "kept": bool}`` recorded for *run_id*, None if unknown;
        with ``"lost": [...]`` when it could not keep the rows of some stages."""
        rows = self._fetchall("SELECT stages FROM runs WHERE run_id = ?", [run_id])
        return json.loads(rows[0][0]) if rows and rows[0][0] else None

    def run_row_counts(self, run_id: str) -> Dict[str, int]:
        """Rows in each data stage of *run_id*."""
        return {m.stage: m.row_count for (d,) in self._fetchall(
            "SELECT data FROM run_metrics WHERE run_id = ?", [run_id]) for m in [RunMetrics.model_validate_json(d)]}

    def previous_run(self, run_id: str) -> Optional[str]:
        """The run whose open incidents a recurring symptom of *run_id* joins.

        A re-run's previous run is the attempt it replaced; any other run's is the latest
        eligible run of an earlier period. A probe has none (its symptoms join nothing).
        """
        run = self._fetchall("SELECT dataset, period_end, probe, rerun_of FROM runs WHERE run_id = ?",
                             [run_id])
        if not run or run[0][2]:
            return None
        dataset, period_end, _, rerun_of = run[0]
        if rerun_of:
            return rerun_of
        rows = self._fetchall(
            f"SELECT r.run_id FROM runs r WHERE r.dataset = ? AND r.period_end < ? AND {_ELIGIBLE} "
            "ORDER BY r.period_end DESC, r.attempt DESC LIMIT 1", [dataset, period_end])
        return rows[0][0] if rows else None

    # ── Anomaly streaks (debounce, Section 11) ──────────────────────────────

    def get_anomaly_streaks(self, dataset: str, stage: str,
                            replacing: Optional[str] = None) -> dict[str, int]:
        """Return ``{metric: streak}`` for a (dataset, stage) pair.

        *replacing*: the attempt a re-run replaces. A count left by any attempt of that period is
        taken back off (also through a signals-only attempt between), so the re-run takes its
        place instead of counting as the next period.
        """
        rows = self._fetchall(
            "SELECT s.metric, s.streak - CASE WHEN r.period_end = "
            "(SELECT period_end FROM runs WHERE run_id = ?) THEN 1 ELSE 0 END "
            "FROM anomaly_streaks s LEFT JOIN runs r ON r.run_id = s.last_run_id "
            "WHERE s.dataset = ? AND s.stage = ?",
            [replacing, dataset, stage],
        )
        return {metric: streak for metric, streak in rows}

    def set_anomaly_streak(
        self, dataset: str, stage: str, metric: str, streak: int, run_id: str
    ) -> None:
        """Upsert the consecutive-anomaly streak for a metric."""
        self._execute(
            """
            INSERT INTO anomaly_streaks (dataset, stage, metric, streak, last_run_id)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (dataset, stage, metric)
            DO UPDATE SET streak = EXCLUDED.streak, last_run_id = EXCLUDED.last_run_id
            """,
            [dataset, stage, metric, streak, run_id],
        )

    def clear_anomaly_streaks(
        self, dataset: str, stage: str, keep_metrics: List[str]
    ) -> None:
        """Reset streaks for metrics in (dataset, stage) that are NOT in
        *keep_metrics* — i.e. metrics that were not anomalous this run, so
        their consecutive streak is broken."""
        if keep_metrics:
            placeholders = ", ".join("?" for _ in keep_metrics)
            self._execute(
                f"DELETE FROM anomaly_streaks WHERE dataset = ? AND stage = ? "
                f"AND metric NOT IN ({placeholders})",
                [dataset, stage, *keep_metrics],
            )
        else:
            self._execute(
                "DELETE FROM anomaly_streaks WHERE dataset = ? AND stage = ?",
                [dataset, stage],
            )


def copy_store(src: str, dst: str) -> Dict[str, int]:
    """Copy Sentinel's own tables from the store at *src* into the empty store at *dst* (e.g. a
    DuckDB file into Postgres). Rows a run kept (the PaySim demo's) are not copied, so no copied
    run offers a quarantine. Returns the rows copied per table."""
    if not is_postgres_url(src) and not Path(src).is_file():  # opening it would create an empty store
        raise ValueError(f"{src}: no such file")
    source, target = SentinelStore(src), SentinelStore(dst)  # opening the source upgrades an old file
    try:
        if target._fetchall("SELECT (SELECT COUNT(*) FROM runs) + (SELECT COUNT(*) FROM audit_log)")[0][0]:
            raise ValueError(f"{display_db(dst)} already holds runs or audit entries; copy into an empty store")
        counts: Dict[str, int] = {}
        with target.transaction():
            for table in sorted(_OWN_TABLES - {"sentinel_schema"}):
                if not source._has_table(table) or not target._has_table(table):
                    continue
                columns = "SELECT column_name FROM information_schema.columns WHERE table_name = ? " \
                          "AND table_schema = current_schema() ORDER BY ordinal_position"
                have = {c for (c,) in source._fetchall(columns, [table])}
                cols = [c for (c,) in target._fetchall(columns, [table]) if c in have]
                names = ", ".join(quote_ident(c) for c in cols)
                rows = source._fetchall(f"SELECT {names} FROM {table}")
                if table == "runs" and "stages" in cols:  # the kept rows stay behind
                    at = cols.index("stages")
                    rows = [(*r[:at], json.dumps({**json.loads(r[at]), "kept": False}) if r[at] else r[at],
                             *r[at + 1:]) for r in rows]
                insert = f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(cols))})"
                for i in range(0, len(rows), 1000):
                    target._executemany(insert, [list(r) for r in rows[i:i + 1000]])
                counts[table] = len(rows)
        return counts
    finally:
        source.close()
        target.close()
