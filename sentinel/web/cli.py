"""``sentinel web``: run the web app, and manage its accounts."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException

from sentinel import orchestrator, schedule
from sentinel.config import config
from sentinel.observability.store import SentinelStore, StoreBusy, is_postgres_url
from sentinel.web.accounts import NAME_RE, Accounts
from sentinel.web.server import WebSettings, create_app
from sentinel.web.storeaccess import write_store

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
USERS = {"add-user", "remove-user", "reset-password", "list-users", "new-key"}
NO_TLS = (
    "Refusing to serve plain HTTP on a network. Pass one of: --cert and --key (serve HTTPS), "
    "--public-url https://... (HTTPS ends at your proxy), or --insecure (you accept the risk)."
)
NO_BUILD = (
    "The web app's files are not built. From a source checkout run: cd web && npm ci && npm run build "
    "(a pip install from a release has them already)."
)


def accounts_path() -> Path:
    """web-users.sqlite lives in Sentinel's data folder ($SENTINEL_HOME/data), whatever the store is."""
    return config.DATA_DIR / "web-users.sqlite"


def _accounts() -> Accounts:
    path = accounts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return Accounts(path)


def _flush(accounts: Accounts) -> None:
    store = None
    try:
        store = SentinelStore(config.DB_URL)
        accounts.flush_events(store)
    except StoreBusy:
        print("warning: the store is busy; the audit entries stay queued and are written next time.", file=sys.stderr)
    finally:
        if store:
            store.close()


def _password(name_args: argparse.Namespace) -> str | None:
    if name_args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Password again: "):
        print("The two passwords differ.", file=sys.stderr)
        return None
    return first


def users(args: list[str]) -> int:
    command, rest = args[0], args[1:]
    parser = argparse.ArgumentParser(prog=f"sentinel web {command}")
    if command != "list-users" and command != "new-key":
        parser.add_argument("name")
    if command in ("add-user", "reset-password"):
        parser.add_argument("--password-stdin", action="store_true")
    ns = parser.parse_args(rest)
    accounts = _accounts()
    if command == "list-users":
        for name, created in accounts.list_users():
            print(f"{name}\t{created.isoformat()}")
        return 0
    if command == "new-key":
        if accounts.mode() == "accounts" or accounts.accounts_were_used():
            print("Accounts are on, so there is no private link.", file=sys.stderr)
            return 2
        key = accounts.new_link_key()  # the running server reads the key hash from the file
        print("The old link and its sessions stopped working. Add this to your server's address to open it:")
        print(f"/?key={key}")
        return 0
    if command == "remove-user" and ns.name not in {n for n, _ in accounts.list_users()}:
        print(f"No such user: {ns.name}", file=sys.stderr)
        return 1
    try:
        if command == "remove-user":
            accounts.remove_user(ns.name)
        else:
            password = _password(ns)
            if password is None:
                return 1
            (accounts.add_user if command == "add-user" else accounts.reset_password)(ns.name, password)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    _flush(accounts)
    return 0


def look_for_missing_runs(app) -> None:
    """One round of ``sentinel check-late`` on the app's own store; never raises."""
    db = app.state.settings.db_url
    if not is_postgres_url(db) and not Path(db).is_file():  # nothing recorded yet, and opening it would create it
        return
    try:
        with write_store(app) as store:
            incidents = schedule.check_late(store)
        orchestrator._post_to_slack(incidents, config.SLACK_WEBHOOK_URL)  # the store is free again by now
    except HTTPException:
        logger.info("The store is busy; looking for missing runs again in a few minutes.")
    except Exception:
        logger.exception("Could not look for missing runs")


def _keep_looking(app, every_seconds: int = 300) -> None:
    while True:
        look_for_missing_runs(app)
        time.sleep(every_seconds)


def run(args: list[str]) -> int:
    p = argparse.ArgumentParser(prog="sentinel web", description="Run the Sentinel web app.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8600)
    p.add_argument("--name", help="the name shown on decisions made through the private link")
    p.add_argument("--public-url", help="the address people use, when a proxy sits in front")
    p.add_argument("--allowed-host", action="append", default=[])
    p.add_argument("--cert")
    p.add_argument("--key")
    p.add_argument("--insecure", action="store_true", help="serve plain HTTP on a network")
    p.add_argument("--no-accounts", action="store_true", help="use the private link again after removing every account")
    ns = p.parse_args(args)

    local = ns.host in LOCAL_HOSTS
    https_proxy = (ns.public_url or "").startswith("https://")
    if bool(ns.cert) != bool(ns.key):
        print("Give --cert and --key together.", file=sys.stderr)
        return 2
    if not (local or ns.cert or https_proxy or ns.insecure):
        print(NO_TLS, file=sys.stderr)
        return 2
    if ns.name is not None and not NAME_RE.fullmatch(ns.name):
        print("--name: use 1-64 lowercase letters, digits, dot, dash or underscore.", file=sys.stderr)
        return 2

    accounts = _accounts()
    if ns.no_accounts and accounts.accounts_were_used():
        try:
            accounts.allow_link_mode()
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        _flush(accounts)
    if accounts.mode() == "link" and accounts.accounts_were_used():
        print("Every account was removed. To use the private link again, start with --no-accounts.", file=sys.stderr)
        return 2
    if not (STATIC_DIR / "index.html").is_file():
        print(NO_BUILD, file=sys.stderr)
        return 1

    allowed = {ns.host, *ns.allowed_host}
    if local:
        allowed |= {"localhost", "127.0.0.1"}
    if ns.public_url:
        allowed.add(urlsplit(ns.public_url).hostname or "")
    app = create_app(WebSettings(
        accounts_path=accounts.path, db_url=config.DB_URL, static_dir=STATIC_DIR, link_name=ns.name,
        allowed_hosts={h for h in allowed if h}, public_url=ns.public_url, https=bool(ns.cert) or https_proxy,
    ))
    host_part = f"[{ns.host}]" if ":" in ns.host else ns.host
    base = ns.public_url.rstrip("/") if ns.public_url else f"{'https' if ns.cert else 'http'}://{host_part}:{ns.port}"
    if accounts.mode() == "link":
        link = f"{base}/?key={accounts.new_link_key()}"
        print("Mode: private link", flush=True)
        print(f"Open {link}", flush=True)
        if local and not os.path.exists("/.dockerenv"):
            webbrowser.open(link)
    else:
        print("Mode: accounts", flush=True)
        print(f"Sign in at {base}/", flush=True)
    import uvicorn

    threading.Thread(target=_keep_looking, args=(app,), daemon=True).start()

    extra: dict = {"proxy_headers": True, "forwarded_allow_ips": "127.0.0.1"} if ns.public_url else {}
    if ns.cert:
        extra.update(ssl_certfile=ns.cert, ssl_keyfile=ns.key)
    uvicorn.run(app, host=ns.host, port=ns.port, workers=1, access_log=False, **extra)
    return 0


def main(args: list[str]) -> int:
    return users(args) if args and args[0] in USERS else run(args)
