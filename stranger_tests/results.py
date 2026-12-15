"""A tester's result, the round's summary line and the round report."""

import json
from collections import Counter
from dataclasses import dataclass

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


def folder(role: Role) -> str:
    """The tester's folder name inside the round, e.g. 2-dbt-postgres."""
    return f"{role.id}-{role.slug}"


def parse_claude_json(stdout: str) -> tuple[float | None, bool]:
    """(total_cost_usd, is_error) from the last JSON object line of `claude -p --output-format json`."""
    for line in reversed(stdout.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            cost = data.get("total_cost_usd")
            return (float(cost) if isinstance(cost, (int, float)) else None), bool(data.get("is_error", False))
    return None, True


def harness_problems(log_text: str) -> list[str]:
    """Problems of the test setup, not of Sentinel, kept apart in the report."""
    quota = "RESOURCE_EXHAUSTED" in log_text or ("429" in log_text and "generativelanguage" in log_text)
    problems = ["Gemini quota ran out"] if quota else []
    if '"terminal_reason":"api_error"' in log_text.replace(" ", ""):
        problems.append("Claude couldn't reach the Anthropic API (check STRANGER_ANTHROPIC_API_KEY)")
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
             "| Tester | Outcome | Minutes | Cost | Planted fault | Caught (runner's check) | Report |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        cost = f"{r.cost:.2f}" if r.cost is not None else "unknown"
        planted = f"{r.planted.stage}.{r.planted.column} on {r.planted.day}" if r.planted else (
            "none recorded" if r.role.builder else "")
        catch = r.catch.detail if r.catch else ""
        f = folder(r.role)
        lines.append(f"| {r.role.name} | {r.outcome} | {r.minutes:.0f} | {cost} | {planted} | {catch} "
                     f"| [{f}/report.md]({f}/report.md), [log]({f}/log.txt) |")
    lines += ["", merged_md.strip() or "No merged findings (the merge step wrote nothing).", ""]
    if harness:
        lines += ["## Harness problems", "", *[f"- {h}" for h in harness], ""]
    if redactions:
        lines += [f"Key values removed from round files: {redactions}", ""]
    return "\n".join(lines)
