"""Checks the runner makes itself: the planted fault, whether Sentinel caught it, key removal, busy ports."""

import json
import os
import socket
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath

import duckdb


@dataclass(frozen=True)
class Planted:
    dataset: str
    stage: str
    column: str
    day: date
    store: str  # the Sentinel DuckDB file as the tester saw it, under /out/


@dataclass(frozen=True)
class Catch:
    caught: bool | None  # None: the runner could not check
    detail: str


def _host_path(out_dir: Path, container_path: str) -> Path | None:
    """/out/... inside the container is out_dir/... on the host; anything else (or ..) is refused."""
    p = PurePosixPath(container_path)
    if p.parts[:2] != ("/", "out") or ".." in p.parts or len(p.parts) < 3:
        return None
    return out_dir.joinpath(*p.parts[2:])


def read_planted(out_dir: Path) -> Planted | None:
    try:
        raw = json.loads((out_dir / "planted.json").read_text(encoding="utf-8"))
        planted = Planted(str(raw["dataset"]), str(raw["stage"]), str(raw["column"]),
                          date.fromisoformat(raw["day"]), str(raw["store"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return planted if _host_path(out_dir, planted.store) else None


def caught(out_dir: Path, planted: Planted) -> Catch:
    """An incident on the planted stage for a run whose period ends on or after the planted day."""
    path = _host_path(out_dir, planted.store)
    try:
        if path is None or path.is_symlink() or not path.is_file():
            raise FileNotFoundError(planted.store)
        con = duckdb.connect(str(path), read_only=True)
        try:
            con.execute("SET TimeZone='UTC'")  # Sentinel's days are UTC days, whatever this host's zone
            # period_end is the exclusive end (the next midnight), so step back a microsecond for its day
            rows = con.execute(
                "SELECT i.incident_id FROM incidents i JOIN runs r ON r.run_id = i.run_id"
                " WHERE i.dataset = ? AND i.stage = ? AND CAST(r.period_end - INTERVAL 1 MICROSECOND AS DATE) >= ?"
                " ORDER BY r.period_end",
                [planted.dataset, planted.stage, planted.day]).fetchall()
        finally:
            con.close()
    except Exception as e:  # a newer DuckDB file, a missing table: report it, never stop the round
        return Catch(None, f"could not check: {type(e).__name__}: {e}")
    if rows:
        return Catch(True, f"{len(rows)} incident(s) on {planted.stage} from {planted.day}, first {rows[0][0]}")
    return Catch(False, f"no incident on {planted.stage} from {planted.day}")


def redact_tree(folder: Path, secrets: list[str]) -> int:
    """Replace every secret with *** in each UTF-8 text file under folder; return the count.
    Symlinks are skipped: a tester could point one at a file of the user's."""
    secrets = [s for s in secrets if s]
    count = 0
    files = [Path(d, n) for d, _, names in os.walk(folder) for n in names]  # walk doesn't enter linked folders
    for f in files:
        if f.is_symlink() or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        found = sum(text.count(s) for s in secrets)
        if found:
            for s in secrets:
                text = text.replace(s, "***")
            f.write_text(text, encoding="utf-8")
            count += found
    return count


def busy_ports(ports: tuple[int, ...] = (8080, 8501)) -> list[int]:
    """Ports on 127.0.0.1 that accept a connection (the NYC 311 example's Airflow and dashboard)."""
    busy = []
    for port in ports:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                busy.append(port)
        except OSError:
            pass
    return busy
