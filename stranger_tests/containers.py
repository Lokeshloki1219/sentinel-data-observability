"""Docker for a round: each tester's `docker run` arguments, a network per tester, Postgres, the time
limit, and cleanup. Every docker call goes through _docker so tests can replace it."""

import os
import subprocess
import time
from pathlib import Path

from stranger_tests.settings import Role

IMAGE = "sentinel-stranger:latest"
MODEL = "claude-sonnet-5-5"


def _docker(*args: str, env: dict[str, str] | None = None, timeout: float | None = None,
            check: bool = False) -> subprocess.CompletedProcess:
    # Keys reach docker through its environment; `-e NAME` (no value) passes them on.
    full_env = {**os.environ, **env} if env else None
    return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=full_env, timeout=timeout, check=check)


def container_name(round_id: str, role: Role) -> str:
    return f"stranger-{round_id}-{role.id}"


def tester_args(round_id: str, role: Role, out_dir: Path, network: str, env: dict[str, str], prompt: str,
                budget: float) -> list[str]:
    """`docker run` arguments for one tester: only /out is shared, env values never on the command line."""
    args = ["run", "--rm", "--init", "--name", container_name(round_id, role), "--network", network,
            "-v", f"{out_dir}:/out"]
    for name in env:
        args += ["-e", name]
    return args + [IMAGE, "claude", "-p", prompt, "--permission-mode", "bypassPermissions",
                   "--output-format", "json", "--max-budget-usd", f"{budget:g}", "--model", MODEL]


class Round:
    """The round's networks (one per tester, so testers can't reach each other) and every container
    started in it; all removed on exit, Ctrl+C included."""

    def __init__(self, round_id: str):
        self.round_id = round_id
        self.networks: list[str] = []
        self.containers: list[str] = []

    def __enter__(self) -> "Round":
        return self

    def new_network(self, suffix: str) -> str:
        name = f"stranger-{self.round_id}-{suffix}"
        self.networks.append(name)
        _docker("network", "create", name, check=True)
        return name

    def track(self, name: str) -> None:
        self.containers.append(name)

    def remove_containers(self) -> None:
        for name in list(self.containers):
            _docker("rm", "-f", name)

    def start_postgres(self, password: str, network: str) -> str:
        """Postgres 17 on one tester's network; returns its host name for that tester."""
        name = f"stranger-{self.round_id}-pg"
        self.track(name)
        _docker("run", "-d", "--name", name, "--network", network, "-e", "POSTGRES_PASSWORD",
                "-e", "POSTGRES_USER=tester", "-e", "POSTGRES_DB=warehouse", "postgres:17",
                env={"POSTGRES_PASSWORD": password}, check=True)
        for _ in range(30):  # up to 60 s for the server to accept connections
            if _docker("exec", name, "pg_isready", "-U", "tester").returncode == 0:
                break
            time.sleep(2)
        return name

    def __exit__(self, *exc) -> bool:
        self.remove_containers()
        for name in self.networks:
            _docker("network", "rm", name)
        return False


def run_tester(args: list[str], env: dict[str, str], minutes: int, log: Path) -> tuple[str, str]:
    """Run one tester; returns (stdout, outcome). Past the time limit the container is killed."""
    name = args[args.index("--name") + 1]
    try:
        done = _docker(*args, env=env, timeout=minutes * 60)
        stdout, stderr, outcome = done.stdout or "", done.stderr or "", "ran"
        stderr += f"\n--- docker exit code {done.returncode} ---"
    except subprocess.TimeoutExpired as e:
        _docker("kill", name)
        stdout = e.output.decode("utf-8", "replace") if isinstance(e.output, bytes) else (e.output or "")
        stderr = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        outcome = "stopped at the limit"
    log.write_text(f"{stdout}\n--- stderr ---\n{stderr}", encoding="utf-8")
    return stdout, outcome
