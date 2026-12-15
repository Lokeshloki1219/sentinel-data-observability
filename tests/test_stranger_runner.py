"""Unit tests for the stranger-tester runner (stranger_tests/). None of them needs Docker."""

import pytest

from stranger_tests.settings import ROLES, install_line, read_env, split_budget


def test_read_env(tmp_path):
    p = tmp_path / ".env"
    p.write_text('# c\nSTRANGER_ANTHROPIC_API_KEY="sk-x"\n\nGEMINI_API_KEY=g\n')
    assert read_env(p) == {"STRANGER_ANTHROPIC_API_KEY": "sk-x", "GEMINI_API_KEY": "g"}
    assert read_env(tmp_path / "missing") == {}


def test_split_budget_default_round():
    assert split_budget(15, [1, 2, 3, 4, 5]) == {1: 1.75, 2: 3.5, 3: 3.5, 4: 3.5, 5: 1.75}


def test_split_budget_two_testers_floors_to_cents():
    assert split_budget(15, [2, 5]) == {2: 9.33, 5: 4.66}


def test_split_budget_rejects():
    for args in ((1, [1]), (15, [9])):
        with pytest.raises(ValueError):
            split_budget(*args)


def test_install_line():
    assert install_line("github") == (
        'pip install "sentinel-observability[all] @ '
        'git+https://github.com/Lokeshloki1219/sentinel-data-observability@main"')
    with pytest.raises(ValueError, match="testpypi"):
        install_line("testpypi")


def test_roles():
    assert [r.id for r in ROLES.values() if r.builder] == [2, 3, 4]
    assert [r.id for r in ROLES.values() if r.needs_postgres] == [2]


# --- Task 2: checks ---------------------------------------------------------------------------

import json  # noqa: E402
import socket  # noqa: E402
from datetime import date  # noqa: E402

import duckdb  # noqa: E402

from stranger_tests.checks import Planted, busy_ports, caught, read_planted, redact_tree  # noqa: E402


def make_store(path, runs, incidents):
    """A DuckDB file with the incidents and runs columns SentinelStore uses."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE incidents (incident_id VARCHAR, dataset VARCHAR, stage VARCHAR, run_id VARCHAR,"
                " status VARCHAR, data JSON)")
    con.execute("CREATE TABLE runs (run_id VARCHAR, dataset VARCHAR, day INTEGER, fault_injected BOOLEAN,"
                " rerun_of VARCHAR, period_end TIMESTAMPTZ)")
    for run_id, dataset, day in runs:
        con.execute("INSERT INTO runs VALUES (?, ?, NULL, false, NULL, CAST(? AS TIMESTAMPTZ))", [run_id, dataset, day])
    for incident_id, dataset, stage, run_id in incidents:
        con.execute("INSERT INTO incidents VALUES (?, ?, ?, ?, 'open', '{}')", [incident_id, dataset, stage, run_id])
    con.close()
    return path


RUNS = [("r1", "orders", "2026-11-02"), ("r2", "orders", "2026-11-04")]
PLANTED = Planted("orders", "cleaned", "amount", date(2026, 11, 3), "/out/sentinel-data/s.duckdb")


def test_caught_after_planted_day(tmp_path):
    make_store(tmp_path / "sentinel-data" / "s.duckdb", RUNS, [("i1", "orders", "cleaned", "r2")])
    c = caught(tmp_path, PLANTED)
    assert c.caught is True and "i1" in c.detail


def test_not_caught_when_incident_before_day_or_other_stage(tmp_path):
    make_store(tmp_path / "sentinel-data" / "s.duckdb", RUNS,
               [("i1", "orders", "cleaned", "r1"), ("i2", "orders", "raw", "r2")])
    assert caught(tmp_path, PLANTED).caught is False


def test_caught_unreadable_store(tmp_path):
    (tmp_path / "bad.duckdb").write_bytes(b"not a database")
    c = caught(tmp_path, Planted("orders", "cleaned", "x", date(2026, 11, 3), "/out/bad.duckdb"))
    assert c.caught is None and c.detail.startswith("could not check:")


def test_read_planted_missing_or_bad(tmp_path):
    assert read_planted(tmp_path) is None
    (tmp_path / "planted.json").write_text("{not json")
    assert read_planted(tmp_path) is None
    (tmp_path / "planted.json").write_text(json.dumps(
        {"dataset": "d", "stage": "s", "column": "c", "day": "2026-11-03", "store": "/etc/x"}))
    assert read_planted(tmp_path) is None  # store outside /out
    (tmp_path / "planted.json").write_text(json.dumps(
        {"dataset": "d", "stage": "s", "column": "c", "day": "2026-11-03", "store": "/out/x.duckdb"}))
    assert read_planted(tmp_path) == Planted("d", "s", "c", date(2026, 11, 3), "/out/x.duckdb")


def test_redact_tree_replaces_and_counts(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "log.txt").write_text("key=sk-secret and sk-secret")
    (tmp_path / "img.bin").write_bytes(b"\xff\xfe\x00sk-secret")
    assert redact_tree(tmp_path, ["sk-secret", ""]) == 2
    assert "sk-secret" not in (tmp_path / "a" / "log.txt").read_text()


def test_busy_ports_finds_a_listener():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
        assert busy_ports((port,)) == [port]
