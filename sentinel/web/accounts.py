"""Accounts, sessions and the private-link key, in their own SQLite file."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Literal, Optional

from sentinel.schemas import ActorType, AuditEvent

NAME_RE = re.compile(r"[a-z0-9._-]{1,64}")
MIN_PASSWORD = 12
SESSION_HOURS = 12
_WINDOW = timedelta(minutes=15)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (name TEXT PRIMARY KEY, hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    sid_hash TEXT PRIMARY KEY, name TEXT, mode TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS failures (name TEXT NOT NULL, client TEXT NOT NULL, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

Mode = Literal["link", "accounts"]


@dataclass
class Session:
    name: Optional[str]
    mode: Mode
    created_at: datetime


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _scrypt(password: str, salt: bytes, n: int = 2**14, r: int = 8, p: int = 1) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)


def _hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt$16384$8$1${b64(salt)}${b64(_scrypt(password, salt))}"


def _verify(stored: str, password: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    got = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
    return hmac.compare_digest(got, base64.b64decode(digest))


class Accounts:
    def __init__(self, path: Path, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.path = Path(path)
        self._now = now
        fresh = not self.path.exists()
        with self._db() as db:
            db.executescript(_SCHEMA)
        if fresh:
            os.chmod(self.path, 0o600)  # Windows ignores this
        self._dummy = _hash_password(secrets.token_urlsafe(16))

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _meta(self, db, key: str) -> Optional[str]:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _set_meta(self, db, key: str, value: str) -> None:
        db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def _mode(self, db) -> Mode:
        return "accounts" if db.execute("SELECT 1 FROM users LIMIT 1").fetchone() else "link"

    def _event(self, db, event: AuditEvent, detail: dict) -> None:
        db.execute("INSERT INTO events (event, detail) VALUES (?,?)", (event.value, json.dumps(detail)))

    def mode(self) -> Mode:
        with self._db() as db:
            return self._mode(db)

    def accounts_were_used(self) -> bool:
        with self._db() as db:
            return self._meta(db, "accounts_used") == "1"

    # ── users ──────────────────────────────────────────────────────────────

    def add_user(self, name: str, password: str) -> None:
        if not NAME_RE.fullmatch(name):
            raise ValueError("name must be 1-64 characters from a-z, 0-9, '.', '_' and '-'")
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"password must have at least {MIN_PASSWORD} characters")
        stored = _hash_password(password)
        with self._db() as db:
            before = self._mode(db)
            try:
                db.execute("INSERT INTO users VALUES (?,?,?)", (name, stored, self._now().isoformat()))
            except sqlite3.IntegrityError:
                raise ValueError("that name is already taken") from None
            self._set_meta(db, "accounts_used", "1")
            if before == "link":  # the old link key and link sessions must not return later
                db.execute("DELETE FROM sessions WHERE mode='link'")
                db.execute("DELETE FROM meta WHERE key='link_key_hash'")
            self._event(db, AuditEvent.user_added, {"name": name})
            if before == "link":
                self._event(db, AuditEvent.mode_changed, {"mode": "accounts"})

    def remove_user(self, name: str) -> None:
        with self._db() as db:
            if not db.execute("DELETE FROM users WHERE name=?", (name,)).rowcount:
                return
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
            self._event(db, AuditEvent.user_removed, {"name": name})
            if self._mode(db) == "link":
                self._event(db, AuditEvent.mode_changed, {"mode": "link"})

    def reset_password(self, name: str, password: str) -> None:
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"password must have at least {MIN_PASSWORD} characters")
        stored = _hash_password(password)
        with self._db() as db:
            if not db.execute("UPDATE users SET hash=? WHERE name=?", (stored, name)).rowcount:
                raise ValueError("no such user")
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
            self._event(db, AuditEvent.password_reset, {"name": name})

    def list_users(self) -> list[tuple[str, datetime]]:
        with self._db() as db:
            rows = db.execute("SELECT name, created_at FROM users ORDER BY name").fetchall()
        return [(n, datetime.fromisoformat(c)) for n, c in rows]

    # ── sign-in throttle ───────────────────────────────────────────────────

    def check_password(self, name: str, password: str, client: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT hash FROM users WHERE name=?", (name,)).fetchone()
            ok = _verify(row[0] if row else self._dummy, password) and row is not None
            now = self._now()
            db.execute("DELETE FROM failures WHERE ts < ?", ((now - _WINDOW).isoformat(),))
            if ok:
                db.execute("DELETE FROM failures WHERE name=? AND client=?", (name, client))
            else:
                db.execute("INSERT INTO failures VALUES (?,?,?)", (name, client, now.isoformat()))
        return ok

    def delay_for(self, name: str, client: str) -> float:
        now = self._now()
        with self._db() as db:
            fails = db.execute(
                "SELECT COUNT(*) FROM failures WHERE name=? AND client=? AND ts >= ?",
                (name, client, (now - _WINDOW).isoformat()),
            ).fetchone()[0]
            burst = db.execute(
                "SELECT COUNT(*) FROM failures WHERE ts >= ?", ((now - timedelta(minutes=1)).isoformat(),)
            ).fetchone()[0]
        delay = 0.0 if fails <= 3 else float(min(2 ** (fails - 3), 30))
        return max(delay, 5.0) if burst > 100 else delay

    # ── private-link key ───────────────────────────────────────────────────

    def new_link_key(self) -> str:
        key = secrets.token_urlsafe(32)
        with self._db() as db:
            self._set_meta(db, "link_key_hash", _sha(key))
            db.execute("DELETE FROM sessions WHERE mode='link'")
        return key

    def link_key_ok(self, key: str) -> bool:
        with self._db() as db:
            stored = self._meta(db, "link_key_hash")
            if self._mode(db) == "accounts" or self._meta(db, "accounts_used") == "1":
                return False
        return stored is not None and hmac.compare_digest(_sha(key), stored)

    def allow_link_mode(self) -> None:
        with self._db() as db:
            if self._mode(db) == "accounts":
                raise ValueError("Remove every account first.")
            db.execute("DELETE FROM sessions")
            self._set_meta(db, "accounts_used", "0")
            self._event(db, AuditEvent.mode_changed, {"mode": "link"})

    # ── sessions ───────────────────────────────────────────────────────────

    def new_session(self, name: Optional[str], mode: Mode) -> str:
        raw = secrets.token_urlsafe(32)
        with self._db() as db:
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (_sha(raw), name, mode, self._now().isoformat()))
        return raw

    def session(self, raw: str) -> Optional[Session]:
        with self._db() as db:
            row = db.execute(
                "SELECT name, mode, created_at FROM sessions WHERE sid_hash=?", (_sha(raw),)
            ).fetchone()
            if not row:
                return None
            name, mode, created = row
            created_at = datetime.fromisoformat(created)
            if self._now() - created_at >= timedelta(hours=SESSION_HOURS) or mode != self._mode(db):
                return None
            if mode == "link" and self._meta(db, "accounts_used") == "1":
                return None
            if mode == "accounts" and not db.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                return None
        return Session(name, mode, created_at)

    def set_session_name(self, raw: str, name: str) -> None:
        if not NAME_RE.fullmatch(name):
            raise ValueError("name must be 1-64 characters from a-z, 0-9, '.', '_' and '-'")
        with self._db() as db:
            if not db.execute(
                "UPDATE sessions SET name=? WHERE sid_hash=? AND mode='link'", (name, _sha(raw))
            ).rowcount:
                raise ValueError("no such link session")

    def end_session(self, raw: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM sessions WHERE sid_hash=?", (_sha(raw),))

    # ── audit hand-off ─────────────────────────────────────────────────────

    def record_event(self, event: AuditEvent, detail: dict) -> None:
        with self._db() as db:
            self._event(db, event, detail)

    def record_sign_in_failure(self, name: Optional[str], client: str) -> None:
        """Queue a failed sign-in. The typed name is kept only when it is an existing account (a
        password typed into the name box must never reach the permanent audit log), and repeats from
        one client collapse into a single queued entry with a count, so a flood stays one row."""
        with self._db() as db:
            known = name is not None and db.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone()
            row = db.execute(
                "SELECT id, detail FROM events WHERE event=? AND json_extract(detail, '$.client')=?",
                (AuditEvent.sign_in_failed.value, client[:64])).fetchone()
            if row:
                detail = json.loads(row[1])
                detail["count"] = detail.get("count", 1) + 1
                if known and "name" not in detail:
                    detail["name"] = name
                db.execute("UPDATE events SET detail=? WHERE id=?", (json.dumps(detail), row[0]))
            else:
                detail = {"client": client[:64], "count": 1, **({"name": name} if known else {})}
                self._event(db, AuditEvent.sign_in_failed, detail)

    def flush_events(self, store, limit: int = 500) -> int:
        from sentinel.governance.audit import log_event

        # One row per transaction: an entry is deleted only after it is in the audit log,
        # and a second flusher waits on BEGIN IMMEDIATE instead of re-reading the same row.
        db = sqlite3.connect(self.path, isolation_level=None)
        flushed = 0
        try:
            while flushed < limit:  # a bounded batch: the rest goes with the next decision
                db.execute("BEGIN IMMEDIATE")
                try:
                    row = db.execute("SELECT id, event, detail FROM events ORDER BY id LIMIT 1").fetchone()
                    if row:
                        log_event(store, AuditEvent(row[1]), None, json.loads(row[2]), actor=ActorType.human)
                        db.execute("DELETE FROM events WHERE id=?", (row[0],))
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                if not row:
                    return flushed
                flushed += 1
            return flushed
        finally:
            db.close()
