"""
Sentinel — DuckDB Persistence Layer.

Provides :class:`SentinelStore`, the single read/write gateway for every
persistent artefact in the Sentinel observability system.  All tables use a
``data`` JSON column that holds the full Pydantic-serialised model so that
the schema can evolve without DDL migrations.

All SQL goes through :meth:`SentinelStore._execute`, which holds a re-entrant
lock: one connection is shared by every Streamlit session thread, and DuckDB
connections are not safe for concurrent use from several threads.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Sequence

import duckdb
import pandas as pd

from schemas import (
    AuditEntry,
    Incident,
    OperationalSignals,
    Outcome,
    Resolution,
    RunMetrics,
    SuppressionRule,
)

logger = logging.getLogger(__name__)

# Seed for the first link of the audit hash chain.
AUDIT_GENESIS_HASH = "0" * 64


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
    """

    # ── lifecycle ──────────────────────────────────────────────────────────

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._tx_depth = 0  # transaction() nesting: only the outermost one commits
        self._tx_failed = False  # a nested step raised: the outermost must not commit
        try:
            self.con = duckdb.connect(db_path)
        except duckdb.IOException as exc:
            # DuckDB allows one writing process per file (e.g. the dashboard
            # holds it while seed/eval scripts try to open it).
            raise RuntimeError(
                f"Cannot open Sentinel DB '{db_path}': it is locked by another "
                f"process (stop the dashboard or the running script first). {exc}"
            ) from exc
        self._init_tables()

    @property
    def conn(self) -> duckdb.DuckDBPyConnection:
        """Raw connection — for tests/diagnostics only; app code uses store methods."""
        return self.con

    def _execute(self, sql: str, params: Optional[Sequence[Any]] = None):
        """Run one statement under the store lock (the only SQL entry point)."""
        with self._lock:
            return self.con.execute(sql, params) if params is not None else self.con.execute(sql)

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
                        raise RuntimeError("a nested step failed; the transaction was rolled back")
            finally:
                self._tx_depth = 0

    @contextmanager
    def _own_transaction(self):
        with self._lock:
            self.con.execute("BEGIN TRANSACTION")
            try:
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
                ts_run    TIMESTAMP NOT NULL,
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
                ts          TIMESTAMP NOT NULL,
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
            # 6. resolutions
            """
            CREATE TABLE IF NOT EXISTS resolutions (
                incident_id VARCHAR NOT NULL PRIMARY KEY,
                decision    VARCHAR NOT NULL,
                reason      VARCHAR NOT NULL,
                data        JSON NOT NULL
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
            # 6b. resolution_log — full decision history (replaces one-row `resolutions`)
            """
            CREATE TABLE IF NOT EXISTS resolution_log (
                resolution_id VARCHAR NOT NULL PRIMARY KEY,
                incident_id   VARCHAR NOT NULL,
                decision      VARCHAR NOT NULL,
                reason        VARCHAR NOT NULL,
                decided_at    TIMESTAMP NOT NULL,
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
        for ddl in ddl_statements:
            self._execute(ddl)
        logger.info("SentinelStore tables initialised at %s", self.db_path)

    # ── Batch data (warehouse tables) ──────────────────────────────────────

    @staticmethod
    def _safe_table(name: str) -> str:
        """Whitelist a stage name to a safe DuckDB identifier.

        Callers additionally restrict names to the pipeline's stage list; this
        regex guarantees a dynamic identifier can never be an injection vector.
        """
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError(f"Unsafe table name: {name!r}")
        return name

    def save_batch(self, stage: str, run_id: str, batch: "pd.DataFrame") -> None:
        """Persist a stage's batch rows to a warehouse table tagged with run_id.

        Each stage gets its own table (named after the stage).  A ``run_id``
        column is added so a later :class:`~action.executor.ActionExecutor`
        can quarantine exactly the rows produced by one run.
        """
        table = self._safe_table(stage)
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
            q = '"' + str(col).replace('"', '""') + '"'
            if self.con.execute(f"SELECT count(*) FROM _incoming_batch WHERE {q} IS NOT NULL "
                                f"AND TRY_CAST({q} AS {types[col]}) IS NULL").fetchone()[0]:
                raise ValueError(f"values in {col} don't fit {table}.{col} ({types[col]})")

    def get_batch(self, stage: str, run_id: str) -> "pd.DataFrame":
        """Return the rows of *stage* produced by *run_id* (empty if none)."""
        table = self._safe_table(stage)
        try:
            with self._lock:
                return self._execute(f"SELECT * FROM {table} WHERE run_id = ?", [run_id]).fetchdf()
        except duckdb.CatalogException:
            return pd.DataFrame()

    def count_batch_rows(self, stage: str, run_id: str, quarantined: bool = False) -> int:
        """Rows of *run_id* in the stage table (or its quarantine table); 0 if absent."""
        table = self._safe_table(stage) + ("_quarantine" if quarantined else "")
        try:
            return int(self._fetchall(f"SELECT COUNT(*) FROM {table} WHERE run_id = ?", [run_id])[0][0])
        except duckdb.CatalogException:
            return 0

    def _has_table(self, table: str) -> bool:
        return bool(self.con.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [table]).fetchone()[0])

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
                self.con.execute(f"CREATE TABLE IF NOT EXISTS {qtable} AS SELECT * FROM {table} WHERE 1=0")
                total += int(self.con.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id = ?",
                                              [run_id]).fetchone()[0])
                self.con.execute(f"INSERT INTO {qtable} SELECT * FROM {table} WHERE run_id = ?", [run_id])
                self.con.execute(f"DELETE FROM {table} WHERE run_id = ?", [run_id])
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
                total += int(self.con.execute(f"SELECT COUNT(*) FROM {qtable} WHERE run_id = ?",
                                              [run_id]).fetchone()[0])
                self.con.execute(f"INSERT INTO {table} SELECT * FROM {qtable} WHERE run_id = ?", [run_id])
                self.con.execute(f"DELETE FROM {qtable} WHERE run_id = ?", [run_id])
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
        self, dataset: str, stage: str, n: int = 30, baseline_only: bool = False
    ) -> List[RunMetrics]:
        """Return the *n* most recent RunMetrics for a (dataset, stage) pair.

        Results are ordered newest-first so ``history[0]`` is the latest
        previous run.  ``baseline_only`` skips runs that raised anomalies.
        """
        rows = self._fetchall(
            "SELECT data FROM run_metrics WHERE dataset = ? AND stage = ? "
            + ("AND baseline_ok IS NOT FALSE " if baseline_only else "")
            + "ORDER BY ts_run DESC LIMIT ?",
            [dataset, stage, n],
        )
        return [RunMetrics.model_validate_json(row[0]) for row in rows]

    def known_columns(self, dataset: str, n: int = 30) -> set:
        """Every column seen in the last *n* runs of any stage of *dataset*."""
        stages = [r[0] for r in self._fetchall(
            "SELECT DISTINCT stage FROM run_metrics WHERE dataset = ?", [dataset])]
        return {c.name for st in stages for m in self.get_recent_metrics(dataset, st, n)
                for c in m.schema_}

    def get_metrics_before(self, dataset: str, stage: str, ts, n: int = 30,
                           baseline_only: bool = False) -> List[RunMetrics]:
        """Up to *n* runs strictly before *ts* (synthetic run clock), newest first."""
        rows = self._fetchall(
            "SELECT data FROM run_metrics WHERE dataset = ? AND stage = ? AND ts_run < ? "
            + ("AND baseline_ok IS NOT FALSE " if baseline_only else "")
            + "ORDER BY ts_run DESC LIMIT ?",
            [dataset, stage, ts, n],
        )
        return [RunMetrics.model_validate_json(r[0]) for r in rows]

    def get_metrics_after(self, dataset: str, stage: str, ts, limit: Optional[int] = None) -> List[RunMetrics]:
        """Runs strictly after *ts*, newest first (the newest *limit* when given)."""
        rows = self._fetchall(
            "SELECT data FROM run_metrics WHERE dataset = ? AND stage = ? AND ts_run > ? "
            "ORDER BY ts_run DESC" + (" LIMIT ?" if limit else ""),
            [dataset, stage, ts] + ([limit] if limit else []),
        )
        return [RunMetrics.model_validate_json(r[0]) for r in rows]

    # ── OperationalSignals ─────────────────────────────────────────────────

    def save_ops_signals(self, s: OperationalSignals) -> None:
        """Persist an OperationalSignals record."""
        self._execute(
            """
            INSERT INTO ops_signals (run_id, job_name, status, data)
            VALUES (?, ?, ?, ?)
            """,
            [s.run_id, s.job_name, s.status.value, s.model_dump_json(by_alias=True)],
        )

    def get_ops_signals(self, run_id: str) -> List[OperationalSignals]:
        """Return all operational signals for a given run."""
        rows = self._fetchall("SELECT data FROM ops_signals WHERE run_id = ?", [run_id])
        return [OperationalSignals.model_validate_json(row[0]) for row in rows]

    def get_recent_ops(self, job_name: str, n: int = 30) -> List[OperationalSignals]:
        """Return recent OperationalSignals for a job, newest-first.

        Used as the rolling baseline for operational anomaly detection
        (duration spikes, etc.).  Ordered by ``started_at`` descending.
        """
        rows = self._fetchall(
            "SELECT data FROM ops_signals WHERE job_name = ? "
            "ORDER BY CAST(json_extract_string(data, '$.started_at') AS TIMESTAMPTZ) DESC LIMIT ?",
            [job_name, n],
        )
        return [OperationalSignals.model_validate_json(r[0]) for r in rows]

    def get_ops_for_runs(self, job_name: str, run_ids) -> List[OperationalSignals]:
        """A job's signals for exactly these runs, newest-first (filter first, so none are cut off)."""
        ids = list(run_ids)
        if not ids:
            return []
        rows = self._fetchall(
            "SELECT data FROM ops_signals WHERE job_name = ? AND run_id IN ("
            + ",".join("?" * len(ids)) + ") "
            "ORDER BY CAST(json_extract_string(data, '$.started_at') AS TIMESTAMPTZ) DESC",
            [job_name, *ids],
        )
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

    def get_incidents_for_run(self, run_id: str) -> List[Incident]:
        """Return all incidents created from a given pipeline run."""
        rows = self._fetchall("SELECT data FROM incidents WHERE run_id = ?", [run_id])
        return [Incident.model_validate_json(r[0]) for r in rows]

    def get_incidents_with_run(self, run_id: str) -> List[Incident]:
        """Every incident holding a symptom from *run_id*, including runs attached later."""
        rows = self._fetchall(
            "SELECT data FROM incidents "
            "WHERE list_contains(json_extract_string(data, '$.anomalies[*].run_id'), ?)",
            [run_id],
        )
        out: List[Incident] = []
        for (data,) in rows:
            try:
                out.append(Incident.model_validate_json(data))
            except Exception:
                logger.warning("Skipping unreadable incident row")
        return out

    def list_incidents(self, limit: int = 500) -> List[Incident]:
        """Return the newest *limit* incidents (by ``created_at``), newest first."""
        rows = self._fetchall(
            """
            SELECT data FROM incidents
            ORDER BY CAST(json_extract_string(data, '$.created_at') AS TIMESTAMPTZ) DESC
            LIMIT ?
            """,
            [limit],
        )
        out: List[Incident] = []
        for (data,) in rows:
            try:
                out.append(Incident.model_validate_json(data))
            except Exception:
                logger.warning("Skipping unreadable incident row")
        return out

    def get_recent_run_ids(self, dataset: str, n: int = 25) -> List[str]:
        """Return recent distinct run_ids for a dataset, newest-first."""
        rows = self._fetchall(
            """
            SELECT run_id, MAX(ts_run) AS last_ts
            FROM run_metrics
            WHERE dataset = ?
            GROUP BY run_id
            ORDER BY last_ts DESC
            LIMIT ?
            """,
            [dataset, n],
        )
        return [r[0] for r in rows]

    # ── AuditEntry (hash-chained, append-only) ─────────────────────────────

    def save_audit(self, e: AuditEntry) -> str:
        """Append an entry to the audit log, linking it into the hash chain.

        Returns the entry's hash.  Read-last-link and insert happen under the
        lock so concurrent writers can never fork the chain.
        """
        entry_json = e.model_dump_json(by_alias=True)
        with self._lock:
            last = self.con.execute(
                "SELECT seq, hash FROM audit_log WHERE seq IS NOT NULL ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq = (last[0] + 1) if last else 1
            prev_hash = last[1] if last else AUDIT_GENESIS_HASH
            h = audit_entry_hash(prev_hash, entry_json)
            self.con.execute(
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
            "SELECT seq, detail, prev_hash, hash, event, actor, incident_id FROM audit_log "
            "WHERE seq IS NOT NULL ORDER BY seq"
        )
        return [{"seq": s, "detail": d, "prev_hash": p, "hash": h, "event": ev, "actor": ac, "incident_id": i}
                for s, d, p, h, ev, ac, i in rows]

    def count_unchained_audit_rows(self) -> int:
        """Rows written before the hash chain existed (seq NULL): the chain can't vouch for them."""
        return self._fetchall("SELECT count(*) FROM audit_log WHERE seq IS NULL")[0][0]

    def get_audit_rows(self, limit: int = 100) -> list:
        """Newest audit rows for display: (entry_id, ts, incident_id, event, actor, detail)."""
        return self._fetchall(
            "SELECT entry_id, ts, incident_id, event, actor, detail "
            "FROM audit_log ORDER BY seq DESC NULLS LAST, ts DESC LIMIT ?",
            [limit],
        )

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

    def save_run(self, run_id: str, dataset: str, day: Optional[int],
                 fault_injected: bool, rerun_of: Optional[str] = None) -> None:
        self._execute(
            "INSERT INTO runs (run_id, dataset, day, fault_injected, rerun_of) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (run_id) DO NOTHING",
            [run_id, dataset, day, fault_injected, rerun_of],
        )

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        rows = self._fetchall(
            "SELECT run_id, dataset, day, fault_injected, rerun_of FROM runs WHERE run_id = ?", [run_id]
        )
        if not rows:
            return None
        k = ("run_id", "dataset", "day", "fault_injected", "rerun_of")
        return dict(zip(k, rows[0]))

    def max_run_day(self, dataset: str) -> Optional[int]:
        rows = self._fetchall("SELECT max(day) FROM runs WHERE dataset = ?", [dataset])
        return rows[0][0] if rows else None

    def run_days(self, dataset: str) -> set:
        """Days already processed (membership, not max: a late day can arrive after later ones)."""
        return {r[0] for r in self._fetchall(
            "SELECT day FROM runs WHERE dataset = ? AND day IS NOT NULL", [dataset])}

    # ── Anomaly streaks (debounce, Section 11) ──────────────────────────────

    def get_anomaly_streaks(self, dataset: str, stage: str) -> dict[str, int]:
        """Return ``{metric: streak}`` for a (dataset, stage) pair."""
        rows = self._fetchall(
            "SELECT metric, streak FROM anomaly_streaks WHERE dataset = ? AND stage = ?",
            [dataset, stage],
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
