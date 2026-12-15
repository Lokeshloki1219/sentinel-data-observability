import io
import logging
import re

import pytest
import uvicorn

from sentinel import cli as root_cli
from sentinel.config import config
from sentinel.web import cli
from sentinel.web.accounts import Accounts


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A scratch store, a built static folder, and no real server or browser."""
    monkeypatch.setattr(config, "DB_URL", str(tmp_path / "s.duckdb"))
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html></html>")
    monkeypatch.setattr(cli, "STATIC_DIR", static)
    runs, opened = [], []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: runs.append(kw))
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    monkeypatch.setattr(cli.os.path, "exists", lambda p: False)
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


def test_list_users_and_new_key(capsys, monkeypatch, home):
    monkeypatch.setattr("sys.stdin", io.StringIO("a long enough password\n"))
    cli.main(["add-user", "ada", "--password-stdin"])
    capsys.readouterr()
    assert cli.main(["list-users"]) == 0 and capsys.readouterr().out.startswith("ada\t")
    assert cli.main(["new-key"]) == 0 and "?key=" in capsys.readouterr().out


def test_missing_static_says_how_to_build(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "STATIC_DIR", tmp_path / "nothing")
    assert cli.main([]) == 1
    assert "npm ci && npm run build" in capsys.readouterr().err


def test_sentinel_web_listed_in_usage_and_dispatched(monkeypatch):
    assert "web [options]" in root_cli.USAGE
    monkeypatch.setattr(cli, "main", lambda args: 7)
    assert root_cli.main(["web", "--port", "1"]) == 7
