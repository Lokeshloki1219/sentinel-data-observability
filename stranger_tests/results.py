"""A tester's result, the round's summary line and the round report."""

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from stranger_tests.checks import Catch, Planted
from stranger_tests.settings import Role

OUTCOMES = ("finished", "stuck", "stopped at the limit", "stopped")


@dataclass
class TesterResult:
    __test__ = False  # not a pytest test class, despite the name
    role: Role
    outcome: str  # one of OUTCOMES
    minutes: float
    cost: float | None  # None: claude -p reported no cost
    planted: Planted | None
    catch: Catch | None
    setup: str = ""  # the tester's own "Setup time:" line
    tester_says: bool | None = None  # the tester's own "Caught by Sentinel:" answer


def folder(role: Role) -> str:
    """The tester's folder name inside the round, e.g. 2-dbt-postgres."""
    return f"{role.id}-{role.slug}"


def parse_claude_json(stdout: str) -> tuple[float | None, bool, str | None]:
    """(total_cost_usd, is_error, subtype) from the last JSON object line of `claude -p --output-format json`."""
    for line in reversed(stdout.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            cost = data.get("total_cost_usd")
            return ((float(cost) if isinstance(cost, (int, float)) else None), bool(data.get("is_error", False)),
                    data.get("subtype"))
    return None, True, None


def read_tester_report(out_dir: Path) -> tuple[str | None, str, bool | None]:
    """(Outcome, Setup time, Caught by Sentinel) from the tester's own report.md, where it wrote them."""
    try:
        text = (out_dir / "report.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, "", None
    outcome = re.search(r"^Outcome:\s*(finished|stuck|stopped at the limit)\s*$", text, re.M | re.I)
    setup = re.search(r"^Setup time:\s*(.+?)\s*$", text, re.M | re.I)
    said = re.search(r"^Caught by Sentinel:\s*(yes|no)\b", text, re.M | re.I)
    return (outcome.group(1).lower() if outcome else None, setup.group(1) if setup else "",
            said.group(1).lower() == "yes" if said else None)


def decide_outcome(ran: str, cost: float | None, is_error: bool, subtype: str | None,
                   report_outcome: str | None, has_report: bool) -> str:
    """The runner's own limits first, then the tester's own word, then what claude -p returned."""
    if ran == "stopped at the limit" or subtype == "error_max_budget_usd":
        return "stopped at the limit"
    if has_report:
        return report_outcome or ("stuck" if is_error else "finished")
    return "stopped" if cost is None and is_error else "stuck"


def harness_problems(log_text: str) -> list[str]:
    """Problems of the test setup, not of Sentinel, kept apart in the report."""
    quota = "RESOURCE_EXHAUSTED" in log_text or ("429" in log_text and "generativelanguage" in log_text)
    problems = ["Gemini quota ran out"] if quota else []
    if '"terminal_reason":"api_error"' in log_text.replace(" ", ""):
        problems.append("Claude couldn't reach the Anthropic API (check STRANGER_ANTHROPIC_API_KEY)")
    if "--- docker exit code 125 ---" in log_text:
        problems.append("Docker could not start a container (see that tester's log.txt)")
    return problems


def summary_line(results: list[TesterResult], merge_cost: float | None) -> str:
    n = len(results)
    counts = Counter(r.outcome for r in results)
    outcomes = ", ".join(f"{counts[o]} {o}" for o in OUTCOMES if counts[o])
    planted = [r for r in results if r.planted]
    caught = sum(1 for r in planted if r.catch and r.catch.caught)
    unchecked = sum(1 for r in planted if not r.catch or r.catch.caught is None)
    faults = f"Faults planted {len(planted)}, caught {caught}"
    if unchecked:
        faults += f" ({unchecked} could not be checked)"
    costs = [r.cost for r in results] + [merge_cost]
    known = sum(c for c in costs if c is not None)
    unknown = sum(1 for c in costs if c is None)
    cost = f"Cost {known:.2f} dollars." if not unknown else (
        f"Cost at least {known:.2f} dollars ({unknown} cost{'s' if unknown > 1 else ''} unknown).")
    return f"{n} tester{'s' if n != 1 else ''}: {outcomes}. {faults}. {cost}"


def assemble_report(summary: str, results: list[TesterResult], merged_md: str, redactions: int,
                    harness: list[str]) -> str:
    lines = [summary, "", "## Testers", "",
             "| Tester | Outcome | Minutes | Setup | Cost | Planted fault | Caught (runner's check) | Tester says "
             "| Report |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        cost = f"{r.cost:.2f}" if r.cost is not None else "unknown"
        planted = f"{r.planted.stage}.{r.planted.column} on {r.planted.day}" if r.planted else (
            "none recorded" if r.role.builder else "")
        catch = r.catch.detail if r.catch else ""
        says = "" if r.tester_says is None else ("yes" if r.tester_says else "no")
        if says and r.catch and r.catch.caught is not None and r.catch.caught != r.tester_says:
            says += " (differs)"
        f = folder(r.role)
        lines.append(f"| {r.role.name} | {r.outcome} | {r.minutes:.0f} | {r.setup} | {cost} | {planted} | {catch} "
                     f"| {says} "
                     f"| [{f}/report.md]({f}/report.md), [log]({f}/log.txt) |")
    lines += ["", merged_md.strip() or "No merged findings (the merge step wrote nothing).", ""]
    if harness:
        lines += ["## Harness problems", "", *[f"- {h}" for h in harness], ""]
    if redactions:
        lines += [f"Key values removed from round files: {redactions}", ""]
    return "\n".join(lines)
