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


# --- Task 3: results --------------------------------------------------------------------------

from stranger_tests.checks import Catch  # noqa: E402
from stranger_tests.results import (  # noqa: E402
    TesterResult,
    assemble_report,
    harness_problems,
    parse_claude_json,
    summary_line,
)


def test_parse_result_with_cost():
    out = 'warming up\n{"type":"result","total_cost_usd":1.23,"is_error":false}\n'
    assert parse_claude_json(out) == (1.23, False, None)


def test_parse_result_without_json():
    assert parse_claude_json("Killed\n") == (None, True, None)


def _results():
    planted = PLANTED
    return [
        TesterResult(ROLES[2], "finished", 30.0, 1.0, planted, Catch(True, "1 incident")),
        TesterResult(ROLES[3], "finished", 40.0, 2.0, planted, Catch(False, "no incident")),
        TesterResult(ROLES[4], "finished", 41.0, None, planted, Catch(None, "could not check: IOException: x")),
        TesterResult(ROLES[1], "stuck", 12.5, 0.5, None, None),
    ]


def test_summary_line_counts():
    assert summary_line(_results(), 0.25) == (
        "4 testers: 3 finished, 1 stuck. Faults planted 3, caught 1 (1 could not be checked). "
        "Cost at least 3.75 dollars (1 cost unknown).")


def test_summary_line_known_cost():
    r = [TesterResult(ROLES[1], "finished", 10.0, 1.5, None, None)]
    assert summary_line(r, 0.5) == "1 tester: 1 finished. Faults planted 0, caught 0. Cost 2.00 dollars."


def test_report_mentions_redactions():
    md = assemble_report("SUMMARY", _results(), "## Findings\n1. x", 2, [])
    assert md.startswith("SUMMARY")
    assert "## Findings" in md and "Key values removed from round files: 2" in md
    assert "could not check: IOException: x" in md and "2-dbt-postgres/report.md" in md
    assert "Key values removed" not in assemble_report("S", _results(), "", 0, [])


def test_harness_problems_gemini_quota():
    assert harness_problems("429 from generativelanguage.googleapis.com") == ["Gemini quota ran out"]
    assert harness_problems("google.api_core RESOURCE_EXHAUSTED") == ["Gemini quota ran out"]
    assert harness_problems("all fine, HTTP 429 from somewhere else") == []


# --- Task 4: role files -----------------------------------------------------------------------

from pathlib import Path  # noqa: E402

ROLE_DIR = Path(__file__).resolve().parents[1] / "stranger_tests" / "roles"
HOW_IT_WORKS = ("sentinel try", "observe_run", "observe-dbt", "sentinel_airflow", "docs/")


def test_role_files_name_no_commands():
    files = [ROLE_DIR / "_rules.md"] + [ROLE_DIR / f"{r.id}-{r.slug}.md" for r in ROLES.values()]
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert "$SENTINEL_LINK" in text or "the link" in text, f.name
        for word in HOW_IT_WORKS:
            assert word not in text, f"{f.name} tells the tester how Sentinel works: {word}"
    merge = (ROLE_DIR / "merge.md").read_text(encoding="utf-8")
    assert all(w in merge for w in ("blocking", "confusing", "minor"))


# --- Task 5: containers -----------------------------------------------------------------------

import subprocess  # noqa: E402

from stranger_tests import containers  # noqa: E402
from stranger_tests.containers import Round, run_tester  # noqa: E402


def ok(stdout=""):
    return subprocess.CompletedProcess([], 0, stdout, "")


def test_tester_args_mount_only_out(tmp_path):
    args = containers.tester_args("r1", ROLES[1], tmp_path, "stranger-r1", {"ANTHROPIC_API_KEY": "sk-x"}, "do it", 1.75)
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    assert mounts == [f"{tmp_path}:/out"]
    assert "sk-x" not in " ".join(args)  # values travel in the environment, not on the command line
    assert "/var/run/docker.sock" not in " ".join(args)
    assert args[args.index("-e") + 1] == "ANTHROPIC_API_KEY"
    assert args[-8:] == ["--permission-mode", "bypassPermissions", "--output-format", "json",
                         "--max-budget-usd", "1.75", "--model", "claude-sonnet-5-5"]


def test_cleanup_runs_on_interrupt(monkeypatch):
    calls = []
    monkeypatch.setattr(containers, "_docker", lambda *a, **k: calls.append(a) or ok())
    with pytest.raises(KeyboardInterrupt):
        with Round("r1") as rnd:
            rnd.start_postgres("pw", rnd.new_network("2"))
            rnd.track("stranger-r1-1")
            raise KeyboardInterrupt
    assert ("rm", "-f", "stranger-r1-pg") in calls and ("rm", "-f", "stranger-r1-1") in calls
    assert calls[-1] == ("network", "rm", "stranger-r1-2")


def test_run_tester_timeout_kills(monkeypatch, tmp_path):
    calls = []

    def fake(*a, **k):
        calls.append(a)
        if a[0] == "run":
            raise subprocess.TimeoutExpired(a, 1, output="partial", stderr="")
        return ok()

    monkeypatch.setattr(containers, "_docker", fake)
    args = containers.tester_args("r1", ROLES[1], tmp_path, "stranger-r1", {}, "p", 1.0)
    stdout, outcome = run_tester(args, {}, 1, tmp_path / "log.txt")
    assert outcome == "stopped at the limit"
    assert ("kill", "stranger-r1-1") in calls
    assert "partial" in (tmp_path / "log.txt").read_text()


# --- Task 6: run_round ------------------------------------------------------------------------

from stranger_tests import run_round  # noqa: E402


def _no_docker(monkeypatch):
    calls = []
    monkeypatch.setattr(containers, "_docker", lambda *a, **k: calls.append(a) or ok())
    return calls


def test_refuses_without_stranger_key(monkeypatch, tmp_path, capsys):
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=main-key\n")
    monkeypatch.setattr(run_round, "ROOT", tmp_path)
    calls = _no_docker(monkeypatch)
    assert run_round.main([]) == 2
    assert calls == []
    err = capsys.readouterr().err
    assert "STRANGER_ANTHROPIC_API_KEY" in err and "main-key" not in err


def test_refuses_when_ports_busy(monkeypatch, tmp_path, capsys):
    (tmp_path / ".env").write_text("STRANGER_ANTHROPIC_API_KEY=k\n")
    monkeypatch.setattr(run_round, "ROOT", tmp_path)
    monkeypatch.setattr(run_round, "busy_ports", lambda: [8080])
    calls = _no_docker(monkeypatch)
    assert run_round.main([]) == 2
    assert calls == []
    assert "NYC 311" in capsys.readouterr().err


def test_harness_problems_claude_api_error():
    log = '{"total_cost_usd":0,"terminal_reason":"api_error","is_error":true}'
    assert harness_problems(log) == ["Claude couldn't reach the Anthropic API (check STRANGER_ANTHROPIC_API_KEY)"]


def test_tester_error_still_redacts_and_cleans_up(monkeypatch, tmp_path, capsys):
    (tmp_path / ".env").write_text("STRANGER_ANTHROPIC_API_KEY=sk-secret-123\n")
    monkeypatch.setattr(run_round, "ROOT", tmp_path)
    monkeypatch.setattr(run_round, "busy_ports", lambda: [])
    calls = _no_docker(monkeypatch)

    def boom(rnd, role_id, budget, round_dir, *rest):
        (round_dir / "leak.txt").write_text("key sk-secret-123")
        raise RuntimeError("docker died")

    monkeypatch.setattr(run_round, "_run_one", boom)
    assert run_round.main(["--testers", "1"]) == 1
    (leak,) = (tmp_path / "stranger_tests" / "rounds").glob("*/leak.txt")
    assert "sk-secret-123" not in leak.read_text()
    assert any(a[:2] == ("network", "rm") for a in calls)
    assert "docker died" in capsys.readouterr().err


# --- Final review fixes -----------------------------------------------------------------------

from stranger_tests.results import decide_outcome, read_tester_report  # noqa: E402


def test_parse_result_returns_subtype():
    out = '{"type":"result","subtype":"error_max_budget_usd","total_cost_usd":1.75,"is_error":true}'
    assert parse_claude_json(out) == (1.75, True, "error_max_budget_usd")


def test_outcome_budget_spent_is_stopped_at_the_limit():
    assert decide_outcome("ran", 1.75, True, "error_max_budget_usd", None, False) == "stopped at the limit"


def test_outcome_follows_testers_own_report():
    assert decide_outcome("ran", 1.0, False, "success", "stuck", True) == "stuck"
    assert decide_outcome("ran", 1.0, False, "success", None, True) == "finished"
    assert decide_outcome("stopped at the limit", None, True, None, "finished", True) == "stopped at the limit"
    assert decide_outcome("ran", None, True, None, None, False) == "stopped"


def test_read_tester_report(tmp_path):
    (tmp_path / "report.md").write_text("# Breaker\nOutcome: stuck\nSetup time: 12 minutes\n\n"
                                        "## Planted fault\nCaught by Sentinel: Yes\n")
    assert read_tester_report(tmp_path) == ("stuck", "12 minutes", True)
    assert read_tester_report(tmp_path / "none") == (None, "", None)


def test_report_shows_testers_answer_and_flags_a_difference():
    r = TesterResult(ROLES[2], "finished", 30.0, 1.0, PLANTED, Catch(False, "no incident"),
                     setup="9 minutes", tester_says=True)
    md = assemble_report("S", [r], "", 0, [])
    assert "9 minutes" in md and "yes (differs)" in md


def test_caught_ignores_the_day_before_on_a_utc_host(tmp_path, monkeypatch):
    # Sentinel's run for day D-1 ends at D 00:00 UTC; it must not count for a fault planted on D.
    make_store(tmp_path / "sentinel-data" / "s.duckdb", [("r0", "orders", "2026-11-03 00:00:00+00")],
               [("i0", "orders", "cleaned", "r0")])
    real = duckdb.connect

    def utc_host(*a, **k):
        con = real(*a, **k)
        con.execute("SET TimeZone='UTC'")
        return con

    monkeypatch.setattr(duckdb, "connect", utc_host)
    assert caught(tmp_path, PLANTED).caught is False


def test_read_env_with_bom(tmp_path):
    p = tmp_path / ".env"
    p.write_bytes("﻿STRANGER_ANTHROPIC_API_KEY=sk-x\n".encode("utf-8"))
    assert read_env(p) == {"STRANGER_ANTHROPIC_API_KEY": "sk-x"}


def test_redact_tree_leaves_symlink_targets_alone(tmp_path):
    outside = tmp_path / "user.env"
    outside.write_text("KEY=sk-secret")
    inside = tmp_path / "round"
    inside.mkdir()
    try:
        (inside / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("this Windows account can't create symlinks")
    redact_tree(inside, ["sk-secret"])
    assert outside.read_text() == "KEY=sk-secret"


def test_harness_problem_when_docker_cannot_start_a_container():
    assert harness_problems("\n--- stderr ---\ndocker: Error\n--- docker exit code 125 ---") == [
        "Docker could not start a container (see that tester's log.txt)"]


def test_refuses_the_main_key_as_the_stranger_key(monkeypatch, tmp_path, capsys):
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=same\nSTRANGER_ANTHROPIC_API_KEY=same\n")
    monkeypatch.setattr(run_round, "ROOT", tmp_path)
    monkeypatch.setattr(run_round, "busy_ports", lambda: [])
    calls = _no_docker(monkeypatch)
    assert run_round.main([]) == 2
    assert calls == [] and "separate" in capsys.readouterr().err


def test_says_start_docker_when_docker_is_down(monkeypatch, tmp_path, capsys):
    (tmp_path / ".env").write_text("STRANGER_ANTHROPIC_API_KEY=sk-s\n")
    monkeypatch.setattr(run_round, "ROOT", tmp_path)
    monkeypatch.setattr(run_round, "busy_ports", lambda: [])
    monkeypatch.setattr(containers, "_docker", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "pipe not found"))
    assert run_round.main([]) == 2
    assert "Docker Desktop" in capsys.readouterr().err


def test_round_isolates_testers_and_counts_redactions(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("STRANGER_ANTHROPIC_API_KEY=sk-secret-123\n")
    monkeypatch.setattr(run_round, "ROOT", tmp_path)
    monkeypatch.setattr(run_round, "busy_ports", lambda: [])
    calls = []

    def fake(*a, **k):
        calls.append(a)
        if a[0] == "run" and "claude" in a:
            return ok('{"total_cost_usd":0.5,"is_error":false}\nleaked sk-secret-123')
        return ok()

    monkeypatch.setattr(containers, "_docker", fake)
    assert run_round.main(["--testers", "1,2"]) == 0
    runs = {a[a.index("--name") + 1]: a for a in calls if a[0] == "run"}
    net = {name: a[a.index("--network") + 1] for name, a in runs.items()}
    rid = next(n for n in net if n.endswith("-pg"))[len("stranger-"):-len("-pg")]
    assert net[f"stranger-{rid}-1"] != net[f"stranger-{rid}-2"]
    assert net[f"stranger-{rid}-pg"] == net[f"stranger-{rid}-2"]
    assert "--init" in runs[f"stranger-{rid}-1"]
    created = {a[2] for a in calls if a[:2] == ("network", "create")}
    removed = {a[2] for a in calls if a[:2] == ("network", "rm")}
    assert len(created) >= 3 and created == removed
    round_dir = tmp_path / "stranger_tests" / "rounds" / rid
    assert "Key values removed from round files: " in (round_dir / "report.md").read_text()
    assert not any("sk-secret-123" in f.read_text(errors="replace") for f in round_dir.rglob("*") if f.is_file())


def test_stop_testers_removes_running_and_cancels_queued():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    removed, first_started, second_started = threading.Event(), threading.Event(), []

    class FakeRound:
        def remove_containers(self):
            removed.set()  # like `docker rm -f`: the blocked `docker run` returns

    pool = ThreadPoolExecutor(max_workers=1)
    futures = [pool.submit(lambda: first_started.set() or removed.wait()),
               pool.submit(lambda: second_started.append(1))]
    assert first_started.wait(5)
    pool.shutdown(wait=False, cancel_futures=True)
    run_round._stop_testers(FakeRound(), futures)
    pool.shutdown(wait=True)
    assert removed.is_set() and second_started == []
