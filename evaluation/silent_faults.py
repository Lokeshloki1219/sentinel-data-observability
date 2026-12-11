"""
Silent bad-data probe: faults that keep the schema, the volume and the
freshness intact — the data a client opens and finds wrong.

Each fault mutates the raw batch of one run on top of a clean baseline and
records which checks (if any) fire.  No LLM.  Run:

    python -m evaluation.silent_faults
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import numpy as np
import pandas as pd

from sentinel.intent.parser import load_intent
from sentinel.observability.store import SentinelStore
from sentinel.orchestrator import process_run
from sentinel.pipeline.flows import run_pipeline

STAGE = "raw_transactions"
BASELINE_DAYS = 15


def _rows(df: pd.DataFrame, pct: float, seed: int) -> pd.Index:
    return df.sample(frac=pct, random_state=seed).index


def _broken_balance(df):    # newbalanceOrig no longer = oldbalanceOrg - amount
    i = _rows(df, 0.2, 1)
    df.loc[i, "newbalanceOrig"] = df.loc[i, "oldbalanceOrg"]


def _zero_fill(df):         # missing balances written as 0 instead of null
    df.loc[_rows(df, 0.15, 2), "oldbalanceOrg"] = 0.0


def _partial_unit_bug(df):  # 30% of amounts in cents
    i = _rows(df, 0.3, 3)
    df.loc[i, "amount"] = df.loc[i, "amount"] * 100


def _swapped_columns(df):   # dest balances swapped
    df[["oldbalanceDest", "newbalanceDest"]] = df[["newbalanceDest", "oldbalanceDest"]].to_numpy()


def _relabel_category(df):  # TRANSFER rows labelled PAYMENT
    df.loc[df["type"] == "TRANSFER", "type"] = "PAYMENT"


def _labels_lost(df):       # fraud labels all 0
    df["isFraud"] = df["isFraud"] * 0  # same dtype: only the values change


def _rounded_amounts(df):   # precision lost upstream
    df["amount"] = (df["amount"] / 1000).round() * 1000


def _small_row_loss(df):    # 5% of rows silently dropped
    df.drop(index=_rows(df, 0.05, 4), inplace=True)


def _negative_balances(df):  # impossible values in a column with no declared range
    i = _rows(df, 0.05, 6)
    df.loc[i, "oldbalanceOrg"] = -df.loc[i, "oldbalanceOrg"].abs() - 1


FAULTS: List[Tuple[str, str, Callable]] = [
    ("broken_balance_arithmetic", "cross-column rule", _broken_balance),
    ("zeros_instead_of_nulls", "default-value fill", _zero_fill),
    ("partial_unit_bug_30pct", "scale bug on a subset", _partial_unit_bug),
    ("swapped_dest_balances", "column swap", _swapped_columns),
    ("transfer_relabelled_payment", "category relabel", _relabel_category),
    ("fraud_labels_lost", "column not monitored", _labels_lost),
    ("amounts_rounded_to_1000", "precision loss", _rounded_amounts),
    ("small_row_loss_5pct", "small volume loss", _small_row_loss),
    ("near_duplicates_10pct", "dupes that dodge the key", None),
    ("negative_balances_5pct", "range not declared", _negative_balances),
]


def _apply(name: str, fn, df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    if name == "near_duplicates_10pct":
        d = df.loc[_rows(df, 0.10, 5)].copy()
        d["step"] = d["step"] + 1
        return pd.concat([df, d], ignore_index=True)
    fn(df)
    return df.reset_index(drop=True)


def _probe(name, fn, intent, volume_noise: float) -> List[str]:
    rng = np.random.default_rng(0)
    store = SentinelStore(":memory:")
    for d in range(BASELINE_DAYS):
        rows = int(10_000 * (1 + rng.uniform(-volume_noise, volume_noise)))
        process_run(run_pipeline(d, num_rows=rows), store, intent, auto_resolve=False)
    m = run_pipeline(BASELINE_DAYS)
    m["batches"][STAGE] = _apply(name, fn, m["batches"][STAGE])
    incs = process_run(m, store, intent, auto_resolve=False)
    return sorted({f"{a.check_type.value}:{a.metric}" for i in incs for a in i.anomalies
                   if a.stage == STAGE})


def run_silent_probe(output_path: str = "data/silent_faults.json") -> Dict:
    """Two baselines: the generator's steady volume, and a realistic ±20% daily swing."""
    intent = load_intent("transactions")
    result: Dict = {}
    for label, noise in (("steady_volume", 0.0), ("volume_noise_20pct", 0.20)):
        out = []
        for name, kind, fn in FAULTS:
            hits = _probe(name, fn, intent, noise)
            out.append({"fault": name, "kind": kind, "detected": bool(hits), "checks": hits})
        result[label] = {"caught": sum(r["detected"] for r in out), "total": len(out), "faults": out}
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    logging.disable(logging.WARNING)
    np.seterr(all="ignore")
    for label, r in run_silent_probe().items():
        print(f"\n== {label}: {r['caught']}/{r['total']} caught")
        for f in r["faults"]:
            print(f"{'CAUGHT' if f['detected'] else 'missed':7} {f['fault']:30} {', '.join(f['checks'])}")
