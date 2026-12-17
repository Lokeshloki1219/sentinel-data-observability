"""Run a round of stranger testers: python stranger_tests/run_round.py --help"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so `python stranger_tests/run_round.py` works

import argparse  # noqa: E402
import hashlib  # noqa: E402
import secrets  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from concurrent.futures import Future, ThreadPoolExecutor  # noqa: E402
from datetime import datetime  # noqa: E402

from stranger_tests import containers  # noqa: E402
from stranger_tests.checks import busy_ports, caught, read_planted, redact_tree  # noqa: E402
from stranger_tests.results import (  # noqa: E402
    TesterResult,
    assemble_report,
    decide_outcome,
    folder,
    harness_problems,
    parse_claude_json,
    read_tester_report,
    summary_line,
)
from stranger_tests.settings import REPO_URL, ROLES, install_line, read_env, split_budget  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
MERGE_RESERVE = 1.0


def _say(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run a round of stranger testers against Sentinel.")
    p.add_argument("--testers", default="1,2,3,4,5", help="comma-separated tester numbers (default all five)")
    p.add_argument("--budget", type=float, default=15.0, help="dollars for the whole round (default 15)")
    p.add_argument("--parallel", type=int, default=2, help="testers running at once (default 2)")
    p.add_argument("--minutes", type=int, default=45, help="time limit per tester (default 45)")
    p.add_argument("--source", default="github", help="where testers install Sentinel from (default github)")
    p.add_argument("--ref", default="main", help="git ref to install (default main)")
    p.add_argument("--check-isolation", action="store_true",
                   help="only prove a tester's container can't see what it shouldn't")
    return p.parse_args(argv)


def _tail(text: str, lines: int = 15) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def _ensure_image() -> str | None:
    """None when Docker is up and the image exists (built here the first time); else what went wrong."""
    if containers._docker("version").returncode != 0:
        return "Docker isn't running. Start Docker Desktop, then start the round again."
    if containers._docker("image", "inspect", containers.IMAGE).returncode != 0:
        _say(f"building {containers.IMAGE} (first time only, a few minutes)")
        built = containers._docker("build", "-t", containers.IMAGE, str(HERE))
        if built.returncode != 0:
            return f"Building {containers.IMAGE} failed:\n{_tail(built.stderr or built.stdout)}"
    return None


def _prompt(role_file: str) -> str:
    return (HERE / "roles" / role_file).read_text(encoding="utf-8") + "\n\n" + (
        HERE / "roles" / "_rules.md").read_text(encoding="utf-8")


def _check_isolation(round_id: str, rounds: Path, key: str) -> int:
    out = rounds / f"isolation-{round_id}"
    out.mkdir(parents=True)
    env = {"ANTHROPIC_API_KEY": key, "EXPECTED_KEY_SHA": hashlib.sha256(key.encode()).hexdigest()}
    with containers.Round(round_id) as rnd:
        name = f"stranger-{round_id}-isolation"
        rnd.track(name)
        done = containers._docker("run", "--rm", "--init", "--name", name, "--network", rnd.new_network("isolation"),
                                  "-v", f"{out}:/out", "-e", "ANTHROPIC_API_KEY", "-e", "EXPECTED_KEY_SHA",
                                  containers.IMAGE, "check_isolation.sh", env=env)
    print(done.stdout, end="")
    return done.returncode


def _run_one(rnd: containers.Round, role_id: int, budget: float, round_dir: Path, base_env: dict[str, str],
             pg_env: dict[str, str], minutes: int, network: str) -> TesterResult:
    role = ROLES[role_id]
    out = round_dir / folder(role)
    out.mkdir(parents=True, exist_ok=True)
    env = {**base_env, **(pg_env if role.needs_postgres else {})}
    args = containers.tester_args(rnd.round_id, role, out, network, env, _prompt(f"{folder(role)}.md"), budget)
    rnd.track(containers.container_name(rnd.round_id, role))
    _say(f"{role.name}: started (budget {budget:.2f} dollars, {minutes} min)")
    start = time.monotonic()
    stdout, ran = containers.run_tester(args, env, minutes, out / "log.txt")
    took = (time.monotonic() - start) / 60
    cost, is_error, subtype = parse_claude_json(stdout)
    said_outcome, setup, tester_says = read_tester_report(out)
    outcome = decide_outcome(ran, cost, is_error, subtype, said_outcome, (out / "report.md").is_file())
    planted = read_planted(out) if role.builder else None
    catch = caught(out, planted) if planted else None
    _say(f"{role.name}: {outcome} after {took:.0f} min, cost "
         f"{'unknown' if cost is None else f'{cost:.2f} dollars'}"
         + (f", fault {'caught' if catch.caught else 'not caught' if catch.caught is False else 'unchecked'}"
            if catch else ""))
    return TesterResult(role, outcome, took, cost, planted, catch, setup, tester_says)


def _wait_for(futures: list[Future]) -> list[TesterResult]:
    """Results in order; sleeps in short steps so Ctrl+C reaches the main thread on Windows too."""
    while not all(f.done() for f in futures):
        if any(f.done() and not f.cancelled() and f.exception() for f in futures):
            break  # one tester failed: stop the rest now, not after they finish
        time.sleep(0.5)
    return [f.result() for f in futures]


def _stop_testers(rnd: containers.Round, futures: list[Future]) -> None:
    """Ctrl+C or a failure: remove the containers until no tester is left running. Removing a container
    ends its `docker run`; repeating catches a tester that was starting at that moment.
    (Not futures.wait: it never returns for a future cancelled before a worker took it.)"""
    while not all(f.done() for f in futures):
        rnd.remove_containers()
        time.sleep(2)


def _merge(rnd: containers.Round, round_dir: Path, results: list[TesterResult], key: str) -> tuple[str, float | None]:
    out = round_dir / "merge"
    out.mkdir(exist_ok=True)
    name = f"stranger-{rnd.round_id}-merge"
    rnd.track(name)
    args = ["run", "--rm", "--init", "--name", name, "--network", rnd.new_network("merge"), "-v", f"{out}:/out"]
    for r in results:
        args += ["-v", f"{round_dir / folder(r.role)}:/in/{folder(r.role)}:ro"]
    args += ["-e", "ANTHROPIC_API_KEY", containers.IMAGE, "claude", "-p",
             (HERE / "roles" / "merge.md").read_text(encoding="utf-8"),
             "--permission-mode", "bypassPermissions", "--output-format", "json",
             "--max-budget-usd", f"{MERGE_RESERVE:g}", "--model", containers.MODEL]
    _say("merging the reports")
    stdout, _ = containers.run_tester(args, {"ANTHROPIC_API_KEY": key}, 20, out / "log.txt")
    cost, _, _ = parse_claude_json(stdout)
    merged = out / "merged.md"
    return (merged.read_text(encoding="utf-8") if merged.is_file() else ""), cost


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    env_file = read_env(ROOT / ".env")
    key = env_file.get("STRANGER_ANTHROPIC_API_KEY", "")
    if not key or key == env_file.get("ANTHROPIC_API_KEY"):
        print("Set STRANGER_ANTHROPIC_API_KEY in .env: a separate Anthropic key (not your ANTHROPIC_API_KEY) "
              "with a monthly spend limit, used only by testers (see stranger_tests/README.md).", file=sys.stderr)
        return 2
    busy = busy_ports()
    if busy:
        print(f"Something is listening on 127.0.0.1 port(s) {busy}. Stop the NYC 311 example "
              "(docker compose down) or whatever uses them, then start the round again.", file=sys.stderr)
        return 2
    try:
        ids = [int(i) for i in args.testers.split(",")]
        shares = split_budget(args.budget, ids, MERGE_RESERVE)
        install = install_line(args.source, args.ref)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2

    round_id = f"{datetime.now():%Y%m%d-%H%M%S}"
    rounds = ROOT / "stranger_tests" / "rounds"
    problem = _ensure_image()
    if problem:
        print(problem, file=sys.stderr)
        return 2
    if args.check_isolation:
        return _check_isolation(round_id, rounds, key)

    round_dir = rounds / round_id
    round_dir.mkdir(parents=True)
    gemini = env_file.get("GEMINI_API_KEY", "")
    base_env = {"ANTHROPIC_API_KEY": key, "SENTINEL_LINK": REPO_URL, "SENTINEL_INSTALL": install,
                "DISABLE_AUTOUPDATER": "1"}
    if gemini:
        base_env |= {"GEMINI_API_KEY": gemini, "SENTINEL_LLM_PROVIDER": "gemini"}
    else:
        _say("no GEMINI_API_KEY in .env: Sentinel's own AI reports will use the stranger key, "
             "and their cost is not in the round's total")
    pg_password = secrets.token_urlsafe(16)
    hide = [key, gemini, pg_password, env_file.get("ANTHROPIC_API_KEY", "")]
    _say(f"round {round_id}: testers {ids}, budget {args.budget:.2f} dollars, report in {round_dir}")
    redactions = 0
    try:
        with containers.Round(round_id) as rnd, ThreadPoolExecutor(max_workers=args.parallel) as pool:
            networks = {i: rnd.new_network(str(i)) for i in ids}  # one each: testers can't reach each other
            pg_env = {}
            pg_ids = [i for i in ids if ROLES[i].needs_postgres]
            if pg_ids:
                host = rnd.start_postgres(pg_password, networks[pg_ids[0]])
                for i in pg_ids[1:]:
                    containers._docker("network", "connect", networks[i], host, check=True)
                pg_env = {"PGHOST": host, "PGUSER": "tester", "PGPASSWORD": pg_password, "PGDATABASE": "warehouse"}
            futures = [pool.submit(_run_one, rnd, i, shares[i], round_dir, base_env, pg_env, args.minutes,
                                   networks[i]) for i in ids]
            try:
                results = _wait_for(futures)
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                _stop_testers(rnd, futures)
                raise
            redactions += redact_tree(round_dir, hide)  # before the merge reads the reports
            merged, merge_cost = _merge(rnd, round_dir, results, key)
    except KeyboardInterrupt:
        _stopped(round_dir, hide, "Stopped.")
        return 130
    except Exception as e:  # docker or a check failed: the logs still get redacted
        detail = f"{e}\n{_tail(e.stderr)}" if isinstance(e, subprocess.CalledProcessError) else str(e)
        _stopped(round_dir, hide, f"The round failed: {detail}\n")
        return 1
    harness = sorted({p for r in results for p in harness_problems(
        (round_dir / folder(r.role) / "log.txt").read_text(encoding="utf-8", errors="replace"))})
    redactions += redact_tree(round_dir, hide)
    summary = summary_line(results, merge_cost)
    report = round_dir / "report.md"
    report.write_text(assemble_report(summary, results, merged, redactions, harness), encoding="utf-8")
    redact_tree(round_dir, hide)
    print(summary)
    print(f"Report: {report}")
    return 0


def _stopped(round_dir: Path, hide: list[str], first: str) -> None:
    removed = redact_tree(round_dir, hide)
    print(f"{first} The round's containers and networks were removed; partial output is in {round_dir}"
          + (f" ({removed} key values blanked out)" if removed else ""), file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
