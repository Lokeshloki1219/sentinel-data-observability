"""
Sentinel — Intent Configuration Parser (Section 7.1 / 8).

Loads YAML intent files from ``intent/datasets/`` and returns validated
``IntentConfig`` Pydantic models.  This module is the sole entry-point
for reading intent; no other module should parse intent YAML directly.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Dict, List, Set

import pandas as pd
import yaml

from sentinel.config import config
from sentinel.schemas import ExpectedVolume, IntentConfig

logger = logging.getLogger(__name__)


def _intent_dir() -> Path:
    """Return the resolved path to the intent datasets directory."""
    return config.INTENT_DIR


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
    """
    with open(path, "r", encoding="utf-8") as fh:
        raw: dict = yaml.safe_load(fh)

    # Convert nested expected_volume dict → ExpectedVolume model if present
    if "expected_volume" in raw and isinstance(raw["expected_volume"], dict):
        raw["expected_volume"] = ExpectedVolume(**raw["expected_volume"])

    intent = IntentConfig(**raw)
    logger.info("Loaded intent for dataset=%s from %s", intent.dataset, path)
    return intent


def load_contract(store, dataset: str) -> IntentConfig:
    """The contract *dataset*'s runs stored (a team's file may live anywhere), else a built-in one."""
    return store.get_contract(dataset) or load_intent(dataset)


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


def load_all_intents() -> Dict[str, IntentConfig]:
    """Load every ``*.yaml`` file in the intent datasets directory.

    Returns
    -------
    Dict[str, IntentConfig]
        Mapping from dataset name → validated ``IntentConfig``.
        The dataset name is taken from the ``dataset`` field inside the YAML
        (not from the filename) for consistency.

    Raises
    ------
    FileNotFoundError
        If the intent datasets directory does not exist.
    """
    intent_dir = _intent_dir()
    if not intent_dir.exists():
        raise FileNotFoundError(
            f"Intent datasets directory not found: {intent_dir}"
        )

    intents: Dict[str, IntentConfig] = {}
    for yaml_path in sorted(intent_dir.glob("*.yaml")):
        try:
            intent = _parse_yaml(yaml_path)
            intents[intent.dataset] = intent
        except Exception:
            logger.exception("Failed to parse intent file %s", yaml_path)
            raise

    logger.info("Loaded %d intent configuration(s)", len(intents))
    return intents


def unknown_columns(intent: IntentConfig, known: Set[str]) -> List[str]:
    """Contract entries that name a column the dataset doesn't have (likely typos).

    *known* is every column seen in this run or the stored history, so a column
    removed by a schema change is the schema check's finding, not a typo.
    """
    problems: List[str] = []
    named = {
        "key_columns": intent.key_columns,
        "accepted_null_pct": list(intent.accepted_null_pct),
        "expected_ranges": list(intent.expected_ranges),
        "accepted_values": list(intent.accepted_values),
        "mean_ranges": list(intent.mean_ranges),
        "unique_key": intent.unique_key,
        "event_time_column": [intent.event_time_column] if intent.event_time_column else [],
    }
    for section, cols in named.items():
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
