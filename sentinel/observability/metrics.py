"""
Sentinel — RunMetrics computation.

Derives :class:`~sentinel.schemas.RunMetrics` from a raw ``pandas.DataFrame`` batch,
computing row counts, freshness, schema fingerprints, null rates, numeric
distribution summaries, and categorical frequency tables.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from sentinel.intent.parser import other_case
from sentinel.schemas import ColumnSchema, IntentConfig, NumericStats, RunMetrics

logger = logging.getLogger(__name__)


def compute_metrics(
    run_id: str,
    dataset: str,
    stage: str,
    batch: pd.DataFrame,
    key_columns: List[str],
    reference_now: Optional[datetime] = None,
    unique_key: Optional[List[str]] = None,
    intent: Optional[IntentConfig] = None,
) -> RunMetrics:
    """Compute a full :class:`RunMetrics` snapshot for *batch*.

    Parameters
    ----------
    run_id : str
        Unique identifier for this pipeline run.
    dataset : str
        Logical dataset name (must match ``IntentConfig.dataset``).
    stage : str
        Pipeline stage / step that produced *batch*.
    batch : pd.DataFrame
        The data to profile.
    key_columns : list[str]
        Columns to include in null-rate, numeric-stats, and categorical-dist
        profiling.  Typically sourced from ``IntentConfig.key_columns``.
    reference_now : datetime, optional
        The "now" against which freshness is measured.  The pipeline passes a
        synthetic clock derived from the batch's ``step`` axis so freshness is
        deterministic and reproducible.  Defaults to wall-clock UTC.

    Returns
    -------
    RunMetrics
        Fully populated metrics snapshot.
    """
    now = reference_now or datetime.now(tz=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # ── Row count ──────────────────────────────────────────────────────
    row_count: int = len(batch)

    # ── Schema fingerprint ─────────────────────────────────────────────
    schema_cols: List[ColumnSchema] = [
        ColumnSchema(name=col, dtype=str(dtype), without_gaps=_without_gaps(batch[col]))
        for col, dtype in batch.dtypes.items()
    ]
    schema_hash = RunMetrics.compute_schema_hash(schema_cols)

    # From here on, every column is also there under the contract's spelling (AMOUNT as amount).
    if intent and (names := other_case(intent, batch.columns)):
        batch = batch.assign(**{name: batch[col] for name, col in names.items()})

    # ── Event-time freshness ───────────────────────────────────────────
    # None when the batch carries no event-time at all: freshness is then
    # unknown (the check is skipped), never silently "0 minutes old".
    event_time_max = _compute_event_time_max(batch, intent.event_time_column if intent else None,
                                             intent.event_time_hours_since if intent else None)
    freshness_minutes = (
        (now - event_time_max).total_seconds() / 60.0 if event_time_max else None
    )

    # ── Null rates: key columns and every column with a declared null limit ──
    null_rate: Dict[str, float] = {}
    null_cols = list(dict.fromkeys(list(key_columns) + list(intent.accepted_null_pct if intent else [])))
    for col in null_cols:
        if col in batch.columns and len(batch) > 0:
            null_rate[col] = float(batch[col].isna().mean())

    # ── Numeric stats for numeric key columns and every column with a declared range ──
    # (drift checks read only key columns; the range check reads min/max of its own columns)
    numeric_stats: Dict[str, NumericStats] = {}
    for col in dict.fromkeys(list(key_columns) + list(intent.expected_ranges if intent else [])):
        if col not in batch.columns:
            continue
        values = batch[col]
        if pd.api.types.infer_dtype(values) == "decimal":  # money from Spark or Postgres; pandas types it as object
            values = pd.to_numeric(values.astype(object), errors="coerce").astype("float64")
        elif intent and col in intent.expected_ranges and (
                pd.api.types.is_object_dtype(values) or pd.api.types.is_string_dtype(values)):
            values = pd.to_numeric(values, errors="coerce")  # numbers kept as text or Decimal
        if pd.api.types.is_numeric_dtype(values):
            series = values.dropna()
            if pd.api.types.is_bool_dtype(series):
                series = series.astype(float)  # mean = share of true
            if len(series) == 0:
                continue
            numeric_stats[col] = NumericStats(
                mean=float(series.mean()),
                std=float(series.std(ddof=0)),
                p05=float(np.percentile(series, 5)),
                p50=float(np.percentile(series, 50)),
                p95=float(np.percentile(series, 95)),
                min=float(series.min()),
                max=float(series.max()),
            )

    # ── Duplicate rate on the uniqueness key (0.0 if not configured) ───
    duplicate_rate: float = 0.0
    # Part of a key may repeat: a stage without every key column isn't checked.
    if unique_key and len(batch) > 0 and set(unique_key) <= set(batch.columns):
        n_dups = int(batch.duplicated(subset=list(unique_key), keep="first").sum())
        duplicate_rate = n_dups / len(batch)

    # ── Categorical distributions for low-cardinality columns ──────────
    categorical_dist: Dict[str, Dict[str, float]] = {}
    for col in key_columns:
        if col not in batch.columns or col in numeric_stats:
            continue
        if batch[col].dtype in ("object", "category") or pd.api.types.is_string_dtype(
            batch[col]
        ):
            freq = batch[col].value_counts(normalize=True, dropna=True)
            if len(freq) >= _MAX_CATEGORIES:
                # Keep watching a flooded column: top values plus one "other" bucket.
                top = freq.iloc[: _MAX_CATEGORIES - 1]
                freq = pd.concat([top, pd.Series({_OTHER: float(1.0 - top.sum())})])
            categorical_dist[col] = {str(k): float(v) for k, v in freq.items()}

    rule_violations, column_means = _contract_metrics(batch, intent) if intent else ({}, {})
    for col in intent.expected_ranges if intent else []:
        if col in batch.columns and col not in numeric_stats and batch[col].notna().any():
            rule_violations[f"validity.{col}"] = None  # values, but none a number: the range can't be checked

    return RunMetrics(
        run_id=run_id,
        dataset=dataset,
        stage=stage,
        ts_run=now,
        event_time_max=event_time_max,
        row_count=row_count,
        freshness_minutes=freshness_minutes,
        schema_hash=schema_hash,
        schema_=schema_cols,
        null_rate=null_rate,
        numeric_stats=numeric_stats,
        categorical_dist=categorical_dist,
        duplicate_rate=duplicate_rate,
        rule_violations=rule_violations,
        column_means=column_means,
    )


_MAX_CATEGORIES = 50
_OTHER = "__other__"


def _without_gaps(col: pd.Series) -> str:
    """The type pandas would have used had the column no empty values, when empty values changed it:
    whole numbers become float64, true/false becomes object. "any" when there are no rows to tell from.
    A column with rows but no values keeps its new type: that everything vanished is worth an alert."""
    if col.dtype not in ("float64", "object"):
        return ""
    if col.empty:
        return "any"
    values = col.dropna()
    if values.empty or len(values) == len(col):
        return ""
    if col.dtype == "float64":
        return "int64" if (values % 1 == 0).all() else ""
    return "bool" if pd.api.types.infer_dtype(values) == "boolean" else ""


def _true(result):
    """A rule's result as plain booleans. In a nullable column (dbt tables), comparing an empty value
    gives <NA>: not true, as in ordinary pandas columns."""
    if isinstance(result, pd.Series) and pd.api.types.is_bool_dtype(result):
        result = result.fillna(False)
    return result.astype(bool)


def _contract_metrics(batch: pd.DataFrame, intent: IntentConfig):
    """Violating fraction per client rule, and column means for ``mean_ranges``."""
    out: Dict[str, Optional[float]] = {}
    for rule in intent.row_rules:
        key = f"rule.{rule.name}"
        try:
            rows = batch[_true(batch.eval(rule.where))] if rule.where else batch
            out[key] = float((~_true(rows.eval(rule.expr))).mean()) if len(rows) else 0.0
        except pd.errors.UndefinedVariableError:
            # A referenced column is absent here (another stage / a schema change,
            # which the schema check reports): nothing to evaluate.
            continue
        except Exception as exc:  # a rule that can't run is a blind spot: report it
            logger.warning("Rule %s could not be evaluated: %s", rule.name, exc)
            out[key] = None
    for col, allowed in intent.accepted_values.items():
        if col in batch.columns:
            vals = batch[col].dropna()
            ok = vals.astype(str).isin({str(a) for a in allowed})
            if pd.api.types.is_numeric_dtype(vals):  # one empty value makes pandas keep 1 as 1.0
                ok |= vals.isin(pd.to_numeric(pd.Series(allowed, dtype=object), errors="coerce").dropna())
            out[f"accepted_values.{col}"] = float((~ok).mean()) if len(vals) else 0.0
    means = {col: float(pd.to_numeric(batch[col], errors="coerce").mean())
             for col in intent.mean_ranges if col in batch.columns and len(batch) > 0}
    return out, {k: v for k, v in means.items() if not np.isnan(v)}


def _compute_event_time_max(batch: pd.DataFrame, column: Optional[str] = None,
                            hours_since: Optional[datetime] = None) -> Optional[datetime]:
    """Determine the maximum business event-time in *batch*.

    1. The column the data contract names (``event_time_column``). With
       ``event_time_hours_since`` it counts hours since that moment (PaySim's ``step``,
       which the ``stale_data`` fault shifts backwards).
    2. Otherwise the first column that is actually a datetime.
    3. ``None`` when neither applies (freshness unknown).
    """
    if column:
        if column not in batch.columns:
            return None
        if hours_since is not None:
            hours = pd.to_numeric(batch[column], errors="coerce").dropna()
            return None if hours.empty else hours_since + timedelta(hours=float(hours.max()))
        parsed = pd.to_datetime(batch[column], errors="coerce", utc=True).max()
        return parsed.to_pydatetime() if pd.notna(parsed) else None

    # Columns that are actually datetimes (never guessed from the name:
    #    "amounts" contains "ts").
    candidate_cols = [c for c in batch.columns if pd.api.types.is_datetime64_any_dtype(batch[c])]
    for col in candidate_cols:
        try:
            parsed = pd.to_datetime(batch[col], errors="coerce", utc=True)
            max_val = parsed.max()
            if pd.notna(max_val):
                return max_val.to_pydatetime()
        except Exception:
            continue

    return None
