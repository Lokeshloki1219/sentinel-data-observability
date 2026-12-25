"""Client rules in the data contract, plus the intent/metrics audit leftovers."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from sentinel.intent.parser import load_intent
from sentinel.observability.detection.rules import check_freshness, check_validity
from sentinel.observability.metrics import compute_metrics
from sentinel.observability.store import SentinelStore
from sentinel.orchestrator import observe_run
from sentinel.schemas import IntentConfig, RowRule

logging.disable(logging.WARNING)


def _batch(n=200):
    from sentinel.pipeline.flows import run_pipeline
    return run_pipeline(1, num_rows=max(n, 1000))["batches"]["raw_transactions"].head(n).copy()


def _metrics(df, intent):
    return compute_metrics("r", intent.dataset, "raw_transactions", df, intent.key_columns, intent=intent)


def _fired(df, intent):
    return {a.metric for a in check_validity(_metrics(df, intent), intent)}


def test_clean_batch_breaks_no_rule():
    intent = load_intent("transactions")
    assert _fired(_batch(), intent) == set()


@pytest.mark.parametrize("mutate,metric", [
    (lambda d: d.__setitem__("newbalanceOrig", d["oldbalanceOrg"]), "rule.orig_balance_consistent"),
    (lambda d: d.__setitem__("oldbalanceDest", d["newbalanceDest"]), "rule.dest_balance_consistent"),
    (lambda d: d.__setitem__("type", ["WIRE"] * 5 + list(d["type"].iloc[5:])), "accepted_values.type"),
    (lambda d: d.__setitem__("isFraud", d["isFraud"] * 0), "mean_range.isFraud"),
])
def test_each_client_rule_is_reported_by_name(mutate, metric):
    intent = load_intent("transactions")
    df = _batch()
    mutate(df)
    assert metric in _fired(df, intent)


def test_rule_that_cannot_run_is_a_finding_and_missing_column_is_skipped():
    intent = IntentConfig(dataset="t", owner="o", row_rules=[
        RowRule(name="bad", expr="amount <<>> 1"), RowRule(name="absent", expr="no_such_col > 0")])
    m = _metrics(pd.DataFrame({"amount": [1.0, 2.0]}), intent)
    assert m.rule_violations == {"rule.bad": None}
    (a,) = check_validity(m, intent)
    assert a.metric == "rule.bad" and a.severity_hint.value in ("high", "critical")


def test_where_limits_the_rows_checked():
    intent = IntentConfig(dataset="t", owner="o", row_rules=[
        RowRule(name="pos", expr="amount > 0", where="kind == 'debit'")])
    df = pd.DataFrame({"amount": [-1.0, 5.0], "kind": ["credit", "debit"]})
    assert _metrics(df, intent).rule_violations["rule.pos"] == 0.0


@pytest.mark.parametrize("bad", [
    {"freshness_sla_minutes": -5},
    {"accepted_null_pct": {"amount": 1.5}},
    {"expected_volume": {"min_rows": 100, "max_rows": 10}},
    {"expected_ranges": {"amount": {"min": 5, "max": 1}}},
    {"row_rules": [{"name": "x", "expr": "a > 0"}, {"name": "x", "expr": "a > 1"}]},
    {"row_rules": [{"name": "x", "expr": "a > 0", "max_violation_pct": 2}]},
])
def test_nonsense_intent_is_rejected(bad):
    with pytest.raises(ValidationError):
        IntentConfig(dataset="t", owner="o", **bad)


def test_null_limit_on_unwatched_column_is_enforced():
    intent = load_intent("transactions")
    assert "oldbalanceDest" not in intent.key_columns
    df = _batch()
    df.loc[df.index[:100], "oldbalanceDest"] = None
    m = _metrics(df, intent)
    assert m.null_rate["oldbalanceDest"] == 0.5


def test_flooded_category_column_stays_watched():
    intent = IntentConfig(dataset="t", owner="o", key_columns=["type"])
    df = pd.DataFrame({"type": [f"junk{i}" for i in range(200)]})
    dist = _metrics(df, intent).categorical_dist["type"]
    assert len(dist) == 50 and "__other__" in dist


def test_time_column_is_never_guessed_from_its_name():
    intent = IntentConfig(dataset="t", owner="o")
    assert _metrics(pd.DataFrame({"amounts": [1, 2]}), intent).event_time_max is None
    named = IntentConfig(dataset="t", owner="o", event_time_column="created")
    ts = datetime(2024, 1, 2, tzinfo=timezone.utc)
    assert _metrics(pd.DataFrame({"created": [ts]}), named).event_time_max == ts


def test_future_event_times_are_flagged():
    intent = IntentConfig(dataset="t", owner="o", event_time_column="t", freshness_sla_minutes=60)
    now = datetime(2024, 1, 1, tzinfo=timezone.utc)
    df = pd.DataFrame({"t": [now + timedelta(hours=10)], "x": [1]})
    m = compute_metrics("r", "t", "s", df, [], reference_now=now, intent=intent)
    a = check_freshness(m, intent)
    assert a is not None and a.metric == "event_time_in_future"


# ── DECIMAL columns (money from Spark or Postgres) ─────────────────────────────

@pytest.mark.parametrize("arrow", [False, True])
def test_a_shift_in_a_decimal_column_is_found(arrow):
    # pandas keeps decimals as objects, like text: a x1.6 shift in one was missed without a word.
    import pyarrow as pa
    store, found = SentinelStore(":memory:"), []
    contract = IntentConfig(dataset="orders", owner="t", criticality="high", key_columns=["amount"])
    for day in range(14):  # a single-run alert needs 10 clean earlier runs
        amounts = np.random.default_rng(day).gamma(3, 20, 2000) * (1.6 if day == 13 else 1)
        values = [None, *(Decimal(f"{a:.2f}") for a in amounts)]  # a missing amount, as real tables have
        column = pd.Series(values, dtype=pd.ArrowDtype(pa.decimal128(12, 2)) if arrow else object)
        incidents = observe_run(store, contract, stages={"orders": pd.DataFrame({"amount": column})},
                                period_end=datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(days=day))
        found.append([a.metric for i in incidents for a in i.anomalies])
    assert found == [[]] * 13 + [["distribution.amount"]]


def test_a_rule_on_decimal_columns_stays_exact():
    # 0.1 + 0.2 == 0.3 holds for decimals and not for floats: only the statistics may be rounded.
    rows = pd.DataFrame({"net": [Decimal("0.1")], "tax": [Decimal("0.2")], "total": [Decimal("0.3")]})
    contract = IntentConfig(dataset="d", owner="t", criticality="low", key_columns=["net", "tax", "total"],
                            row_rules=[{"name": "adds_up", "expr": "net + tax == total"}])
    m = compute_metrics("r", "d", "s", rows, contract.key_columns, intent=contract)
    assert m.rule_violations == {"rule.adds_up": 0.0} and m.numeric_stats["total"].p50 == 0.3
