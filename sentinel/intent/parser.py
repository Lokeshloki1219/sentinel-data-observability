"""
Sentinel — Intent Configuration Parser (Section 7.1 / 8).

Loads YAML intent files from ``intent/datasets/`` and returns validated
``IntentConfig`` Pydantic models.  This module is the sole entry-point
for reading intent; no other module should parse intent YAML directly.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

import pandas as pd
import yaml
from pydantic import BaseModel

from sentinel.config import config
from sentinel.schedule import next_run
from sentinel.schemas import IntentConfig

logger = logging.getLogger(__name__)


def _intent_dir() -> Path:
    """Return the resolved path to the intent datasets directory."""
    return config.INTENT_DIR


def _unknown_settings(raw, parsed, path: str = "") -> List[str]:
    """Keys of *raw* that *parsed*, the model made from it, has no field for, as dotted paths."""
    if isinstance(parsed, BaseModel):
        fields = type(parsed).model_fields
        return [f"{path}{k}" for k in raw if k not in fields] + [
            u for k in raw if k in fields for u in _unknown_settings(raw[k], getattr(parsed, k), f"{path}{k}.")]
    if isinstance(parsed, dict):
        return [u for k, v in raw.items() for u in _unknown_settings(v, parsed.get(k), f"{path}{k}.")]
    if isinstance(parsed, list):
        return [u for i, v in enumerate(raw) for u in _unknown_settings(v, parsed[i], f"{path}{i}.")]
    return []


def _parse_yaml(path: Path) -> IntentConfig:
    """Parse a single YAML file and return a validated IntentConfig.

    Parameters
    ----------
    path : Path
        Absolute or relative path to a ``.yaml`` intent file.

    Returns
    -------
    IntentConfig
        Validated Pydantic model.

    Raises
    ------
    FileNotFoundError
        If *path* does not exist.
    yaml.YAMLError
        If the file is not valid YAML.
    pydantic.ValidationError
        If the parsed dict does not satisfy the ``IntentConfig`` schema.
    ValueError
        If the file holds no settings, or a setting Sentinel doesn't know.
    """
    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} holds no settings; a contract needs at least 'dataset' and 'owner'")

    intent = IntentConfig(**raw)
    # Only the file is this strict: a contract stored by another version must still open.
    if unknown := _unknown_settings(raw, intent):
        raise ValueError(f"{path} has unknown settings (misspelled?): {', '.join(unknown)}")
    if intent.expected_schedule_cron:
        try:
            next_run(intent.expected_schedule_cron, datetime.now(timezone.utc), intent.schedule_tz)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from None
    logger.info("Loaded intent for dataset=%s from %s", intent.dataset, path)
    return intent


def load_contract(store, dataset: str, run_id: Optional[str] = None) -> IntentConfig:
    """The contract *run_id* was observed with, else the latest one *dataset*'s runs stored
    (a team's file may live anywhere), else a built-in one."""
    return (run_id and store.get_run_contract(run_id)) or store.get_contract(dataset) or load_intent(dataset)


def load_intent(dataset: str) -> IntentConfig:
    """Load a data contract by file path, or by name.

    Parameters
    ----------
    dataset : str
        A path to a ``.yaml``/``.yml`` file, or a dataset name: ``<name>.yaml`` is looked up in
        ``$SENTINEL_CONTRACTS_DIR`` (default ``contracts/`` in Sentinel's home), then in the built-in contracts.

    Returns
    -------
    IntentConfig
        Validated intent configuration for the requested dataset.

    Raises
    ------
    FileNotFoundError
        If ``intent/datasets/{dataset}.yaml`` does not exist.
    """
    if dataset.endswith((".yaml", ".yml")) or "/" in dataset or "\\" in dataset:
        path = Path(dataset)
        if not path.exists():
            raise FileNotFoundError(f"Contract file not found: {path}")
        return _parse_yaml(path)
    dirs = [Path(os.environ.get("SENTINEL_CONTRACTS_DIR") or config.HOME / "contracts"), _intent_dir()]
    for d in dirs:
        if (d / f"{dataset}.yaml").exists():
            return _parse_yaml(d / f"{dataset}.yaml")
    raise FileNotFoundError(
        f"No contract named '{dataset}' in {', '.join(map(str, dirs))}"
    )


def _named_columns(intent: IntentConfig) -> Dict[str, List[str]]:
    """Contract section -> the columns it names (row rules apart: theirs are inside expressions)."""
    return {
        "key_columns": intent.key_columns,
        "accepted_null_pct": list(intent.accepted_null_pct),
        "expected_ranges": list(intent.expected_ranges),
        "accepted_values": list(intent.accepted_values),
        "mean_ranges": list(intent.mean_ranges),
        "unique_key": intent.unique_key,
        "event_time_column": [intent.event_time_column] if intent.event_time_column else [],
    }


def other_case(intent: IntentConfig, columns: Iterable[str]) -> Dict[str, str]:
    """Contract name -> the one column of *columns* that differs from it only in case.

    Snowflake names every column in capitals, so a contract in lowercase would check nothing.
    A name that two columns could match is left out, so :func:`unknown_columns` reports it.
    """
    rules = " ".join(filter(None, (part for r in intent.row_rules for part in (r.expr, r.where))))
    words = [a or b for a, b in re.findall(r"`([^`]+)`|([^\W\d]\w*)", rules)]
    by_case: Dict[str, List[str]] = {}
    for c in columns:
        by_case.setdefault(str(c).casefold(), []).append(c)
    names = {n for cols in _named_columns(intent).values() for n in cols} | set(words)
    found = {n: by_case.get(n.casefold(), []) for n in names}
    return {n: cols[0] for n, cols in found.items() if len(cols) == 1 and cols[0] != n}


def unknown_columns(intent: IntentConfig, known: Set[str]) -> List[str]:
    """Contract entries that name a column the dataset doesn't have (likely typos).

    *known* is every column seen in this run or the stored history, so a column
    removed by a schema change is the schema check's finding, not a typo.
    """
    problems: List[str] = []
    known = known | set(other_case(intent, known))
    for section, cols in _named_columns(intent).items():
        problems += [f"{section}: unknown column '{c}'" for c in cols if c not in known]
    empty = pd.DataFrame(columns=sorted(known))
    for rule in intent.row_rules:
        for part in filter(None, (rule.expr, rule.where)):
            try:
                empty.eval(part)  # pandas names the first undefined column for us
            except pd.errors.UndefinedVariableError as exc:
                problems.append(f"row_rules.{rule.name}: {exc}")
            except Exception:
                pass  # bad syntax is reported per batch by the rule check itself
    return problems
