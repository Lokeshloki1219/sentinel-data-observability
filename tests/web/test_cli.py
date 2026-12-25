import io
import logging
import re

import pytest
import uvicorn

from sentinel import cli as root_cli
from sentinel.config import config
from sentinel.observability.store import SentinelStore
from sentinel.web import cli
from sentinel.web.accounts import Accounts


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A scratch store, a built static folder, and no real server or browser."""
    monkeypatch.setattr(config, "DB_URL", str(tmp_path / "s.duckdb"))
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html></html>")
    monkeypatch.setattr(cli, "STATIC_DIR", static)
    runs, opened = [], []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: runs.append(kw))
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    real_exists = cli.os.path.exists  # only /.dockerenv: Python 3.14's Path.exists() calls os.path.exists too
    monkeypatch.setattr(cli.os.path, "exists", lambda p: False if p == "/.dockerenv" else real_exists(p))
    return type("Home", (), {"runs": runs, "opened": opened, "accounts": Accounts(tmp_path / "web-users.sqlite")})


def test_refuses_public_host_without_tls(capsys):
    assert cli.main(["--host", "0.0.0.0"]) == 2
    err = capsys.readouterr().err
    assert "--cert" in err and "--public-url https://" in err and "--insecure" in err


def test_accepts_public_host_with_public_url(home):
    assert cli.main(["--host", "0.0.0.0", "--public-url", "https://s.example.com"]) == 0
    (kw,) = home.runs
    assert kw["workers"] == 1 and kw["access_log"] is False
    assert kw["proxy_headers"] is True and kw["forwarded_allow_ips"] == "127.0.0.1"
    assert home.opened == []  # not a local host


def test_prints_link_with_key_and_no_key_in_logs(capsys, caplog, home):
    caplog.set_level(logging.DEBUG)
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    (key,) = re.findall(r"\?key=(\S+)", out)
    assert out.count(key) == 1 and "private link" in out
    assert home.opened == [f"http://127.0.0.1:8600/?key={key}"]
    assert key not in caplog.text and home.accounts.link_key_ok(key)


def test_add_user_password_stdin(monkeypatch, home):
    monkeypatch.setattr("sys.stdin", io.StringIO("a long enough password\n"))
    assert cli.main(["add-user", "ada", "--password-stdin"]) == 0
    assert [n for n, _ in home.accounts.list_users()] == ["ada"]
    assert home.accounts.check_password("ada", "a long enough password", "c")


def test_add_user_asks_twice(monkeypatch, home):
    answers = iter(["a long enough password", "a different password!"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    assert cli.main(["add-user", "ada"]) == 1 and home.accounts.list_users() == []


def test_bad_password_is_an_error_not_a_traceback(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert cli.main(["add-user", "ada", "--password-stdin"]) == 1
    assert "at least 12" in capsys.readouterr().err


def test_remove_user_unknown_name(capsys):
    assert cli.main(["remove-user", "nobody"]) == 1
    assert "No such user" in capsys.readouterr().err


def test_needs_no_accounts_flag_to_go_back(monkeypatch, capsys, home):
    monkeypatch.setattr("sys.stdin", io.StringIO("a long enough password\n"))
    cli.main(["add-user", "ada", "--password-stdin"])
    assert cli.main([]) == 0 and "accounts" in capsys.readouterr().out  # accounts mode, no key
    assert cli.main(["--no-accounts"]) == 2 and "Remove every account first." in capsys.readouterr().err
    assert cli.main(["remove-user", "ada"]) == 0
    assert cli.main([]) == 2 and "--no-accounts" in capsys.readouterr().err
    assert cli.main(["--no-accounts"]) == 0 and "private link" in capsys.readouterr().out


def test_list_users_and_new_key_refused_with_accounts(capsys, monkeypatch, home):
    monkeypatch.setattr("sys.stdin", io.StringIO("a long enough password\n"))
    cli.main(["add-user", "ada", "--password-stdin"])
    capsys.readouterr()
    assert cli.main(["list-users"]) == 0 and capsys.readouterr().out.startswith("ada\t")
    assert cli.main(["new-key"]) == 2 and "no private link" in capsys.readouterr().err
    cli.main(["remove-user", "ada"])
    assert cli.main(["new-key"]) == 2  # accounts were used: still no link without --no-accounts


def test_new_key_in_link_mode(capsys, home):
    old = home.accounts.new_link_key()
    assert cli.main(["new-key"]) == 0
    (key,) = re.findall(r"^/\?key=(\S+)$", capsys.readouterr().out, re.M)
    assert home.accounts.link_key_ok(key) and not home.accounts.link_key_ok(old)


def test_accounts_file_is_in_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "d")
    monkeypatch.setattr(config, "DB_URL", "postgresql://x/y")
    assert cli.accounts_path() == tmp_path / "d" / "web-users.sqlite"


def _add_ada(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("a long enough password\n"))
    return cli.main(["add-user", "ada", "--password-stdin"])


def test_add_user_writes_an_audit_row(monkeypatch, home):
    from sentinel.observability.store import SentinelStore
    assert _add_ada(monkeypatch) == 0
    store = SentinelStore(config.DB_URL, read_only=True)
    try:
        assert "user_added" in str(store.get_audit_rows())
    finally:
        store.close()


def test_busy_store_keeps_the_event_queued(monkeypatch, capsys, home):
    def busy(*a, **k):
        raise cli.StoreBusy("held")
    monkeypatch.setattr(cli, "SentinelStore", busy)
    assert _add_ada(monkeypatch) == 0
    assert "busy" in capsys.readouterr().err
    monkeypatch.undo()  # a real store again
    from sentinel.observability.store import SentinelStore
    store = SentinelStore(str(home.accounts.path.parent / "s.duckdb"))
    try:
        assert home.accounts.flush_events(store) == 2  # user_added + mode_changed, still queued
    finally:
        store.close()


def test_no_browser_inside_docker(monkeypatch, home):
    monkeypatch.setattr(cli.os.path, "exists", lambda p: p == "/.dockerenv")
    assert cli.main([]) == 0 and home.opened == []


def test_tls_refusals_and_insecure(home, capsys):
    assert cli.main(["--host", "0.0.0.0", "--public-url", "http://x"]) == 2
    assert cli.main(["--cert", "c.pem"]) == 2
    assert home.runs == []
    assert cli.main(["--host", "0.0.0.0", "--insecure"]) == 0 and len(home.runs) == 1


def test_missing_static_says_how_to_build(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "STATIC_DIR", tmp_path / "nothing")
    assert cli.main([]) == 1
    assert "npm ci && npm run build" in capsys.readouterr().err


def test_sentinel_web_listed_in_usage_and_dispatched(monkeypatch):
    assert "web [options]" in root_cli.USAGE
    monkeypatch.setattr(cli, "main", lambda args: 7)
    assert root_cli.main(["web", "--port", "1"]) == 7


def test_the_link_is_flushed_for_a_piped_stdout(monkeypatch):
    """Docker and journals pipe stdout, which is block-buffered: the line must be flushed before the server starts."""
    class Pipe(io.StringIO):
        flushed = ""

        def flush(self):
            self.flushed = self.getvalue()

    pipe = Pipe()
    monkeypatch.setattr("sys.stdout", pipe)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: setattr(pipe, "at_start", pipe.flushed))
    assert cli.main([]) == 0
    assert "Mode: private link" in pipe.at_start and "?key=" in pipe.at_start


def test_the_running_app_looks_for_missing_runs_and_survives_a_busy_store(tmp_path, monkeypatch):
    """A dead pipeline can't report itself, so the app asks. It never creates a store to do so."""
    from types import SimpleNamespace

    from fastapi import HTTPException
    path = tmp_path / "s.duckdb"
    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(db_url=str(path))))
    posted = []
    monkeypatch.setattr("sentinel.schedule.check_late", lambda store: ["incident"])
    monkeypatch.setattr("sentinel.orchestrator._post_to_slack", lambda incidents, url: posted.extend(incidents))
    cli.look_for_missing_runs(app)
    assert not path.exists() and posted == []
    SentinelStore(str(path)).close()
    cli.look_for_missing_runs(app)
    assert posted == ["incident"]

    def busy(app):
        raise HTTPException(503, "busy")
    monkeypatch.setattr(cli, "write_store", busy)
    cli.look_for_missing_runs(app)  # logged, tried again next time
    assert posted == ["incident"]
