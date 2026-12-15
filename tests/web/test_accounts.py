import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

from sentinel.governance.audit import verify_audit_chain
from sentinel.observability.store import SentinelStore
from sentinel.schemas import AuditEvent
from sentinel.web.accounts import Accounts

PW = "correct horse battery"


@pytest.fixture
def acc(tmp_path):
    return Accounts(tmp_path / "web-users.sqlite")


def _events(acc):
    with sqlite3.connect(acc.path) as db:
        return [r[0] for r in db.execute("SELECT event FROM events ORDER BY id")]


def test_password_roundtrip_and_hash_format(acc):
    acc.add_user("ana", PW)
    with sqlite3.connect(acc.path) as db:
        stored = db.execute("SELECT hash FROM users").fetchone()[0]
    assert stored.startswith("scrypt$16384$8$1$") and PW not in stored
    assert acc.check_password("ana", PW, "c") and not acc.check_password("ana", "wrong password!!", "c")


def test_rejects_bad_names_and_short_passwords(acc):
    for bad in ["", "Ana", "a b", "x" * 65, "a/b"]:
        with pytest.raises(ValueError):
            acc.add_user(bad, PW)
    with pytest.raises(ValueError):
        acc.add_user("ana", "short")
    acc.add_user("ana", PW)
    with pytest.raises(ValueError):
        acc.add_user("ana", PW)


def test_unknown_name_takes_scrypt_time(acc):
    acc.add_user("ana", PW)

    def avg(name):
        t = time.perf_counter()
        for _ in range(5):
            acc.check_password(name, "wrong password!!", "c")
        return time.perf_counter() - t

    assert avg("nobody") >= 0.5 * avg("ana")


def test_delay_is_per_name_and_client(acc):
    acc.add_user("ana", PW)
    for _ in range(5):
        acc.check_password("ana", "wrong password!!", "A")
    assert acc.delay_for("ana", "A") == 4  # 2 ** (5 - 3)
    assert acc.delay_for("ana", "B") == 0


def test_mode_switches_and_old_sessions_die(acc):
    sid = acc.new_session(None, "link")
    assert acc.session(sid).mode == "link" and acc.mode() == "link"
    acc.add_user("ana", PW)
    assert acc.mode() == "accounts" and acc.accounts_were_used()
    assert acc.session(sid) is None
    assert "mode_changed" in _events(acc)
    acc.remove_user("ana")
    n = _events(acc).count("mode_changed")
    assert acc.accounts_were_used()
    acc.allow_link_mode()
    assert acc.mode() == "link" and not acc.accounts_were_used()
    assert _events(acc).count("mode_changed") == n + 1


def test_allow_link_mode_refuses_while_accounts_exist(acc):
    acc.add_user("ana", PW)
    n = len(_events(acc))
    with pytest.raises(ValueError, match="Remove every account first."):
        acc.allow_link_mode()
    assert [u for u, _ in acc.list_users()] == ["ana"] and acc.accounts_were_used()
    assert len(_events(acc)) == n


def test_remove_and_reset_end_sessions(acc):
    acc.add_user("ana", PW)
    acc.add_user("bo", PW)
    a, b = acc.new_session("ana", "accounts"), acc.new_session("bo", "accounts")
    acc.reset_password("ana", "another long password")
    assert acc.session(a) is None and acc.session(b)
    acc.remove_user("bo")
    assert acc.session(b) is None
    assert [n for n, _ in acc.list_users()] == ["ana"]


def test_new_link_key_ends_link_sessions(acc):
    key = acc.new_link_key()
    sid = acc.new_session(None, "link")
    assert acc.link_key_ok(key) and not acc.link_key_ok("nope")
    key2 = acc.new_link_key()
    assert acc.session(sid) is None and acc.link_key_ok(key2) and not acc.link_key_ok(key)


def test_session_expires_after_12h(tmp_path):
    t = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    acc = Accounts(tmp_path / "u.sqlite", now=lambda: t[0])
    sid = acc.new_session("x", "link")
    t[0] += timedelta(hours=11, minutes=59)
    assert acc.session(sid)
    t[0] += timedelta(minutes=2)
    assert acc.session(sid) is None


def test_session_id_stored_hashed(acc):
    sid = acc.new_session("x", "link")
    assert sid.encode() not in acc.path.read_bytes()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ignores chmod")
def test_file_mode_0600(acc):
    assert os.stat(acc.path).st_mode & 0o777 == 0o600


def test_events_flush_into_audit_chain(acc):
    store = SentinelStore(":memory:")
    acc.add_user("ana", PW)
    acc.record_event(AuditEvent.signed_in, {"name": "ana"})
    assert acc.flush_events(store) == 3 and acc.flush_events(store) == 0
    assert verify_audit_chain(store)[0] is True
    assert len(store.get_audit_chain()) == 3
