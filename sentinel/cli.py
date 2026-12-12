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
    print(USAGE, file=sys.stdout if command in ("-h", "--help") else sys.stderr)
    return 0 if command in ("-h", "--help") else 2


if __name__ == "__main__":
    sys.exit(main())
