"""The ``sentinel`` command."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

USAGE = """usage: sentinel <command> [options]

commands:
  try nyc311|wiki_rc ...   run Sentinel on a public sample (sentinel try --help)
  observe-dbt ...          observe one dbt build (sentinel observe-dbt --help)
  dashboard [options]      open the dashboard (extra options go to streamlit run)
  web [options]            run the web app, and manage its accounts (sentinel web --help)
  copy-store --from FILE   copy a DuckDB store into SENTINEL_DB_URL (or --to URL), e.g. Postgres

Sentinel keeps .env, data/ and memory in $SENTINEL_HOME, else in the current folder."""

# Passed as flags so they apply from any folder: the dashboard's look, and this computer only
# (it can approve actions; share it with --server.address=0.0.0.0 plus SENTINEL_DASHBOARD_PASSWORD).
THEME = {
    "server.address": "localhost",
    "theme.base": "dark",
    "theme.primaryColor": "#818cf8",
    "theme.backgroundColor": "#0e1117",
    "theme.secondaryBackgroundColor": "#161b26",
    "theme.textColor": "#e2e8f0",
    "theme.borderColor": "#243044",
    "theme.showWidgetBorder": "true",
    "theme.baseRadius": "0.6rem",
    "client.toolbarMode": "minimal",
}


def dashboard(args: list[str]) -> int:
    if importlib.util.find_spec("streamlit") is None:
        print("The dashboard needs Streamlit: pip install 'sentinel-observability[dashboard]'", file=sys.stderr)
        return 1
    app = Path(__file__).resolve().parent / "dashboard" / "app.py"
    flags = [f"--{key}={value}" for key, value in THEME.items()]
    try:
        return subprocess.call([sys.executable, "-m", "streamlit", "run", str(app), *flags, *args])
    except KeyboardInterrupt:  # subprocess.call stops Streamlit when Ctrl+C interrupts the wait
        return 130


def copy_store(args: list[str]) -> int:
    import argparse

    from sentinel.config import config
    from sentinel.governance.audit import verify_audit_chain
    from sentinel.observability.store import SentinelStore, copy_store, display_db

    parser = argparse.ArgumentParser(prog="sentinel copy-store",
                                     description="Copy a Sentinel store (e.g. its DuckDB file) into an empty one.")
    parser.add_argument("--from", dest="src", required=True, help="the store to copy, e.g. data/sentinel.duckdb")
    parser.add_argument("--to", dest="dst", default=config.DB_URL, help="the empty store (default: SENTINEL_DB_URL)")
    opts = parser.parse_args(args)
    if opts.src == opts.dst:
        parser.error("--from and --to are the same store")
    try:
        counts = copy_store(opts.src, opts.dst)
    except (ValueError, RuntimeError) as exc:
        print(f"Nothing copied: {exc}", file=sys.stderr)
        return 1
    for table, n in counts.items():
        print(f"{table:20} {n:>7} rows")
    store = SentinelStore(opts.dst)
    try:
        ok, broken = verify_audit_chain(store)
    finally:
        store.close()
    print(f"Copied into {display_db(opts.dst)}. Audit chain: "
          + ("intact." if ok else f"broken at entry {broken}."))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    if command == "try":
        from sentinel import samples
        return samples.main(rest)
    if command == "observe-dbt":
        from sentinel.integrations import dbt
        return dbt.main(rest)
    if command == "dashboard":
        return dashboard(rest)
    if command == "copy-store":
        return copy_store(rest)
    if command == "web":
        if importlib.util.find_spec("fastapi") is None:
            print("The web app needs its extra: pip install 'sentinel-observability[web]'", file=sys.stderr)
            return 1
        from sentinel.web import cli as web_cli
        return web_cli.main(rest)
    print(USAGE, file=sys.stdout if command in ("-h", "--help") else sys.stderr)
    return 0 if command in ("-h", "--help") else 2


if __name__ == "__main__":
    sys.exit(main())
