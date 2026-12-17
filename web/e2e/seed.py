"""Seed a scratch store with one awaiting-approval incident, then (with --serve) run `sentinel web` on it.

Usage: python web/e2e/seed.py <db_path> [--serve]. SENTINEL_HOME must point at a scratch folder.
The server runs from here so the test can read the private link: the real one is printed to the
terminal and opened in a browser, and neither suits a test run.
"""

import shutil
import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sentinel.intent.parser import load_intent  # noqa: E402
from sentinel.memory.store import MemoryStore  # noqa: E402
from sentinel.observability.store import SentinelStore  # noqa: E402
from tests.helpers import seed_incident  # noqa: E402


def seed(db_path: Path) -> None:
    shutil.rmtree(db_path.parent, ignore_errors=True)  # a fresh store every run
    db_path.parent.mkdir(parents=True)
    store = SentinelStore(str(db_path))
    try:
        seed_incident(store, MemoryStore(str(db_path.with_suffix(".chroma"))), load_intent("transactions"))
    finally:
        store.close()


class Tee:
    """stdout, also written to a file the test reads the link from."""

    def __init__(self, out, path: Path):
        self.out, self.file = out, path.open("w", encoding="utf-8")

    def write(self, text):
        self.file.write(text)
        self.file.flush()
        return self.out.write(text)

    def flush(self):
        self.file.flush()
        self.out.flush()

    def __getattr__(self, name):  # isatty and the rest, for uvicorn's logging
        return getattr(self.out, name)


if __name__ == "__main__":
    db = Path(sys.argv[1]).resolve()
    seed(db)
    if "--serve" in sys.argv:
        from sentinel.web.cli import main

        webbrowser.open = lambda *a, **k: False  # no browser window during a test run
        sys.stdout = Tee(sys.stdout, db.parent / "server.out")
        sys.exit(main(["--port", "8611", "--name", "e2e"]))
