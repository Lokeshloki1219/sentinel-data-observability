"""Settings for a round: the .env, the five testers, the budget split and the install line."""

import math
from dataclasses import dataclass
from pathlib import Path

REPO_URL = "https://github.com/Lokeshloki1219/sentinel-data-observability"


@dataclass(frozen=True)
class Role:
    id: int
    slug: str
    name: str
    weight: int
    builder: bool
    needs_postgres: bool = False


ROLES: dict[int, Role] = {
    1: Role(1, "first-timer", "First-timer", 1, False),
    2: Role(2, "dbt-postgres", "dbt on Postgres", 2, True, needs_postgres=True),
    3: Role(3, "airflow", "Airflow user", 2, True),
    4: Role(4, "plain-python", "Plain Python", 2, True),
    5: Role(5, "breaker", "Breaker", 1, False),
}


def read_env(path: Path) -> dict[str, str]:
    """KEY=value lines; blanks and # comments skipped; one pair of matching quotes stripped."""
    if not path.exists():
        return {}
    env = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():  # -sig: PowerShell 5.1 writes a BOM
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        env[key.strip()] = value
    return env


def split_budget(total: float, ids: list[int], reserve: float = 1.0) -> dict[int, float]:
    """Split (total - reserve) dollars by role weight; each share floored to cents."""
    if total <= reserve:
        raise ValueError(f"the budget must be more than the {reserve} dollars kept for the merge")
    unknown = [i for i in ids if i not in ROLES]
    if unknown:
        raise ValueError(f"unknown tester(s): {unknown}; choose from {sorted(ROLES)}")
    weights = sum(ROLES[i].weight for i in ids)
    per_share = (total - reserve) / weights
    # round() first so 1.75 * 2 = 3.4999999 doesn't floor to 3.49
    return {i: math.floor(round(per_share * ROLES[i].weight * 100, 6)) / 100 for i in ids}


def install_line(source: str, ref: str = "main") -> str:
    if source != "github":
        raise ValueError(f"source {source!r} isn't available: only 'github' until testpypi is published")
    return f'pip install "sentinel-observability[all] @ git+{REPO_URL}@{ref}"'
