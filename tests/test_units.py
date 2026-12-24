"""Fast, no-network unit tests for Sentinel's core primitives.

These reuse the existing functions directly (no pipeline, no LLM, no DB) so the
suite stays quick and deterministic.  Run with:  pytest tests/test_units.py
"""

import sys

import pytest

from sentinel.action.registry import get_action, is_blocked
from sentinel.governance.policy import evaluate_gate
from sentinel.observability.detection.rules import _severity_from_deviation
from sentinel.observability.detection.statistical import compute_psi, compute_zscore
from sentinel.schemas import ActionType, ColumnSchema, Criticality, GateType, RiskTier, RunMetrics, SeverityLevel

# ── schema hash (schemas.py) ───────────────────────────────────────────────

def test_schema_hash_is_order_independent_and_stable():
    a = [ColumnSchema(name="amount", dtype="float64"),
         ColumnSchema(name="type", dtype="object")]
    b = [ColumnSchema(name="type", dtype="object"),
         ColumnSchema(name="amount", dtype="float64")]
    # Same columns in different order → identical hash (sorted by name internally).
    assert RunMetrics.compute_schema_hash(a) == RunMetrics.compute_schema_hash(b)
    # A dtype change → different hash.
    c = [ColumnSchema(name="amount", dtype="int64"),
         ColumnSchema(name="type", dtype="object")]
    assert RunMetrics.compute_schema_hash(a) != RunMetrics.compute_schema_hash(c)


# ── z-score (statistical.py) ───────────────────────────────────────────────

def test_zscore_normal_case():
    z = compute_zscore(10.0, [0.0, 1.0, 2.0, 1.0, 0.0])
    assert z > 3.0  # 10 is far above a low-mean, low-variance history


def test_zscore_zero_variance_uses_sigma_floor():
    # Constant history: sigma floored at 1% of the mean → proportionate, finite z.
    z = compute_zscore(2000.0, [5000.0] * 6)
    assert z == -60.0
    # a 0.1% wobble on a constant series is not an anomaly
    assert abs(compute_zscore(5005.0, [5000.0] * 6)) < 3


def test_zscore_zero_variance_no_change():
    assert compute_zscore(5000.0, [5000.0] * 6) == 0.0


def test_zscore_too_short_history():
    assert compute_zscore(99.0, [1.0]) == 0.0


# ── PSI (statistical.py) ───────────────────────────────────────────────────

def test_psi_detects_categorical_shift():
    baseline = {"PAYMENT": 0.5, "CASH_OUT": 0.5}
    shifted = {"PAYMENT": 0.95, "CASH_OUT": 0.05}
    assert compute_psi(shifted, baseline) >= 0.2


def test_psi_identical_is_near_zero():
    d = {"PAYMENT": 0.5, "CASH_OUT": 0.5}
    assert compute_psi(d, d) < 0.01


# ── severity mapping (rules.py) ────────────────────────────────────────────

def test_severity_scales_with_criticality():
    # ratio = |deviation| / threshold; 1.2× threshold:
    #   low (×0.75 → 0.9) → low, critical (×1.5 → 1.8) → high
    assert _severity_from_deviation(1.2, Criticality.low) == SeverityLevel.low
    assert _severity_from_deviation(1.2, Criticality.critical) == SeverityLevel.high
    # a marginal z=3 breach (ratio 1.0) on a high dataset is not escalated
    assert _severity_from_deviation(1.0, Criticality.high) == SeverityLevel.medium
    assert _severity_from_deviation(3.0, Criticality.medium) == SeverityLevel.critical


# ── gate policy (policy.py + registry.py) ──────────────────────────────────

def test_gate_safe_action_high_dataset_is_one_click():
    assert evaluate_gate(get_action(ActionType.rerun_job), Criticality.high) == GateType.one_click


def test_gate_safe_action_critical_dataset_escalates():
    assert evaluate_gate(get_action(ActionType.rerun_job), Criticality.critical) == GateType.typed_confirmation


def test_gate_medium_action_high_dataset_is_typed_confirmation():
    medium = get_action(ActionType.rerun_job).model_copy(update={"risk_tier": RiskTier.medium})
    assert evaluate_gate(medium, Criticality.high) == GateType.typed_confirmation


def test_unimplemented_backfill_is_blocked():
    assert is_blocked(ActionType.backfill)
    backfill = get_action(ActionType.rerun_job).model_copy(update={"action_type": ActionType.backfill})
    assert evaluate_gate(backfill, Criticality.high) == GateType.blocked


def test_destructive_actions_are_not_registered():
    # patch_data / alter_schema are not even ActionType members → can't enter the system.
    assert not hasattr(ActionType, "patch_data")
    assert not hasattr(ActionType, "alter_schema")
    # none / manual are no-ops, not blocked; unknown registered actions only via registry.
    assert is_blocked(ActionType.none) is False


# ── extended coverage: validity / uniqueness / operational ─────────────────

from datetime import datetime, timezone

from sentinel.observability.detection.operational import check_operational
from sentinel.observability.detection.rules import check_uniqueness, check_validity
from sentinel.schemas import (
    ColumnRange,
    IntentConfig,
    JobStatus,
    NumericStats,
    OperationalSignals,
)


def _metrics(numeric_stats=None, duplicate_rate=0.0):
    now = datetime.now(timezone.utc)
    return RunMetrics(
        run_id="r1", dataset="transactions", stage="raw_transactions", ts_run=now,
        event_time_max=now, row_count=100, freshness_minutes=1.0, schema_hash="abc",
        schema=[ColumnSchema(name="amount", dtype="float64")],
        numeric_stats=numeric_stats or {}, duplicate_rate=duplicate_rate,
    )


def _intent(**kw):
    base = dict(dataset="transactions", owner="x", criticality="high")
    base.update(kw)
    return IntentConfig(**base)


def _ns(mn, mx):
    return NumericStats(mean=0, std=1, p05=0, p50=0, p95=0, min=mn, max=mx)


def test_validity_fires_on_out_of_range():
    intent = _intent(expected_ranges={"amount": ColumnRange(min=0, max=1e9)})
    # min below 0 → fires
    anoms = check_validity(_metrics({"amount": _ns(-5.0, 100.0)}), intent)
    assert len(anoms) == 1 and anoms[0].check_type.value == "validity"
    # within range → no fire
    assert check_validity(_metrics({"amount": _ns(10.0, 100.0)}), intent) == []


def test_validity_silent_when_unconfigured():
    assert check_validity(_metrics({"amount": _ns(-5.0, 100.0)}), _intent()) == []


def test_uniqueness_fires_above_threshold():
    intent = _intent(unique_key=["nameOrig", "amount"])
    assert check_uniqueness(_metrics(duplicate_rate=0.3), intent).check_type.value == "uniqueness"
    assert check_uniqueness(_metrics(duplicate_rate=0.0), intent) is None
    # no key configured → never fires
    assert check_uniqueness(_metrics(duplicate_rate=0.9), _intent()) is None


def _op(status, exit_code=0, duration=3.0, retries=0):
    now = datetime.now(timezone.utc)
    return OperationalSignals(run_id="r1", job_name="enriched", status=JobStatus(status),
                              started_at=now, ended_at=now, duration_seconds=duration,
                              retries=retries, exit_code=exit_code)


def test_operational_classifies_oom_and_timeout():
    intent = _intent(max_duration_seconds=30, max_retries=2)
    hist = [_op("success")] * 6
    oom = check_operational(_op("failed", exit_code=137), hist, "transactions", intent)
    assert any(a.metric == "operational.oom" for a in oom)
    to = check_operational(_op("failed", exit_code=124, duration=180), hist, "transactions", intent)
    assert any(a.metric == "operational.timeout" for a in to)


def test_operational_retry_storm_and_clean():
    intent = _intent(max_duration_seconds=30, max_retries=2)
    hist = [_op("success")] * 6
    rs = check_operational(_op("success", retries=5), hist, "transactions", intent)
    assert any(a.metric == "operational.retry_storm" for a in rs)
    # healthy job → no operational anomalies
    assert check_operational(_op("success"), hist, "transactions", intent) == []


def test_a_short_job_is_slow_only_when_it_takes_five_seconds_more():
    # Warehouse steps of 1-2 s jump to 3-6 s by themselves: that paged people (trial of 0.1.4).
    hist = [_op("success", duration=d) for d in (1.2, 1.3, 1.35, 1.4, 1.5, 1.6)]

    def slow(duration, history=hist):
        return [a.metric for a in check_operational(_op("success", duration=duration), history, "t", _intent())]
    assert slow(2.96) == slow(5.92) == []
    assert slow(6.6) == ["operational.slow"]
    long = [_op("success", duration=d) for d in (100, 101, 102, 103, 104, 105)]
    assert slow(190, long) == [] and slow(210, long) == ["operational.slow"]  # long jobs: twice the usual, as before


# ── evaluation: earned true positives (matched check-type) ─────────────────

from evaluation.detection_metrics import DetectionResult, evaluate_detection


def test_detection_tp_requires_matching_check():
    # row_drop expects a 'volume' anomaly. A 'schema' anomaly must NOT earn a TP.
    right = DetectionResult("r1", "row_drop", "", ["row_count"], ["volume"], True)
    wrong = DetectionResult("r2", "row_drop", "", ["schema_hash"], ["schema"], True)
    assert right.matched is True
    assert wrong.matched is False


def test_evaluate_detection_units_are_per_run():
    results = [
        DetectionResult("r1", "row_drop", "", ["row_count"], ["volume"], True),          # TP
        DetectionResult("r2", "column_null", "amount", ["schema_hash"], ["schema"], True),  # wrong check → FN
    ]
    # A clean run with 3 spurious anomalies is ONE false positive (per-run), not 3.
    m = evaluate_detection(results, clean_runs_detected=[["a", "b", "c"], []])
    assert m.true_positives == 1 and m.false_negatives == 1
    assert m.false_positives == 1 and m.true_negatives == 1


# ── LLM contract failure path (no API tokens: client is mocked) ────────────

from types import SimpleNamespace

from sentinel.reasoning.reporter import Reporter
from sentinel.schemas import Anomaly, ReasoningContext
from sentinel.schemas import CheckType as _CT
from sentinel.schemas import SeverityLevel as _SV


class _FakeMessages:
    def create(self, **_kw):
        # The model rambles instead of returning the strict JSON object.
        return SimpleNamespace(content=[SimpleNamespace(text="Sure! Here is my analysis...")])


class _FakeClient:
    def __init__(self):
        self.messages = _FakeMessages()


def test_reporter_returns_report_invalid_on_malformed_json():
    r = Reporter.__new__(Reporter)          # bypass __init__ (no key / network)
    r._client, r._model = _FakeClient(), "test-model"
    ctx = ReasoningContext(
        anomaly=Anomaly(anomaly_id="a1", run_id="r1", dataset="transactions",
                        stage="enriched", metric="row_count", check_type=_CT.volume,
                        observed=1500, expected=10000, deviation=-20.0,
                        severity_hint=_SV.critical,
                        detected_at=datetime.now(timezone.utc)),
        intent=_intent(),
    )
    report, valid = r.generate_report(ctx)
    # Non-JSON after the single retry → (None, False) → orchestrator marks report_invalid.
    assert report is None and valid is False


def test_reasoning_output_parses_differential():
    from sentinel.schemas import ReasoningOutput
    data = {
        "severity": "high", "likely_root_cause": "runaway logging exhausted memory",
        "caused_by": "infrastructure",
        "differential": [
            {"cause": "runaway logging", "likelihood": "high",
             "signal": "memory grew with stable row_count", "fix": "cap/rotate logs"},
            {"cause": "input volume spike", "likelihood": "low",
             "signal": "row_count near baseline", "fix": "chunk the batch"},
        ],
        "evidence": ["enriched exit_code 137", "row_count 9980 vs ~10000 baseline"],
        "suggested_action": {"type": "manual", "target": "enriched", "rationale": "cap logs"},
        "confidence": 0.7,
    }
    out = ReasoningOutput.model_validate(data)
    assert len(out.differential) == 2
    assert out.differential[0].likelihood.value == "high"
    assert "cap/rotate logs" in out.differential[0].fix


def test_build_user_message_includes_signal_digest():
    from sentinel.reasoning.prompts import build_user_message
    ctx = ReasoningContext(
        anomaly=Anomaly(anomaly_id="a1", run_id="r1", dataset="transactions",
                        stage="enriched", metric="operational.oom", check_type=_CT.operational,
                        observed={"exit_code": 137}, expected="success", deviation=1.0,
                        severity_hint=_SV.critical, detected_at=datetime.now(timezone.utc)),
        intent=_intent(),
    )
    msg = build_user_message(ctx)
    assert "signal_digest" in msg and "anomaly" in msg


# ── install without extras ─────────────────────────────────────────────────

def test_the_core_runs_without_any_extra_and_names_the_extra_it_needs():
    import subprocess
    from pathlib import Path
    code = """
import sys
for name in ("chromadb", "anthropic", "fastapi"):
    sys.modules[name] = None  # as if the extra were not installed: importing it fails
from datetime import datetime, timezone
import sentinel
from sentinel.memory.store import MemoryStore
from sentinel.pipeline.ingest import generate_batch
from sentinel.reasoning.reporter import Reporter
store = sentinel.SentinelStore(":memory:")
for day in range(8):
    sentinel.observe_run(store, "transactions", period_end=datetime(2026, 1, 1 + day, tzinfo=timezone.utc),
                         stages={"raw": generate_batch(day, 300)})
print(len(store._fetchall("SELECT run_id FROM runs")))
for make in (lambda: MemoryStore("unused"), Reporter):
    try:
        make()
    except ImportError as exc:
        print(exc)
"""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).resolve().parent.parent).stdout.splitlines()
    assert out[0] == "8"
    assert "pip install 'sentinel-observability[memory]'" in out[1]
    assert "pip install 'sentinel-observability[llm]'" in out[2]


def test_a_same_named_table_in_another_schema_is_not_a_stage_table():
    from sentinel.observability.store import SentinelStore
    s = SentinelStore(":memory:")
    s.conn.execute("CREATE SCHEMA other")
    s.conn.execute("CREATE TABLE other.orders (run_id VARCHAR)")
    with s.transaction():  # the read must not fail (DuckDB 2 would abort the transaction)
        assert s.count_batch_rows("orders", "r1") == 0


# ── Boolean key columns ──────────────────────────────────────────────────

def _bool_stats(series):
    import pandas as pd

    from sentinel.observability.metrics import compute_metrics

    m = compute_metrics("r1", "d", "s", pd.DataFrame({"flag": series}), ["flag"])
    return m.numeric_stats.get("flag")


def test_bool_key_column_mean_is_share_true():
    import pandas as pd

    st = _bool_stats(pd.Series([True, True, False, True]))
    assert (st.mean, st.min, st.max) == (0.75, 0.0, 1.0)


def test_nullable_bool_ignores_missing():
    import pandas as pd

    st = _bool_stats(pd.Series([True, None, False, True], dtype="boolean"))
    assert st.mean == 2 / 3


def test_all_missing_bool_has_no_stats():
    import pandas as pd

    assert _bool_stats(pd.Series([None, None], dtype="boolean")) is None


# -- Slack incident link ------------------------------------------------------

def _slack_text(monkeypatch, web_url):
    from datetime import datetime, timezone

    import sentinel.routing.slack as slack
    from sentinel.schemas import Incident
    monkeypatch.setattr(slack.config, "WEB_URL", web_url)  # the object slack holds, even after a config reload
    inc = Incident(incident_id="a b/1", created_at=datetime.now(timezone.utc), dataset="d", stage="s", run_id="r")
    return str(slack._build_blocks(inc))


def test_slack_message_links_incident_when_web_url_set(monkeypatch):
    assert "<http://h:8080/incidents/a%20b%2F1|Open in Sentinel>" in _slack_text(monkeypatch, "http://h:8080/")
    assert "/incidents/" not in _slack_text(monkeypatch, "")
    assert "/incidents/" not in _slack_text(monkeypatch, "javascript:alert(1)")


def test_validity_checks_a_range_column_that_is_not_a_key_column():
    """A contract with expected_ranges but no key_columns still checks the range (the README's example)."""
    import pandas as pd

    from sentinel.observability.metrics import compute_metrics

    intent = _intent(expected_ranges={"amount": {"min": 0, "max": 100}})
    assert intent.key_columns == []
    metrics = compute_metrics("r1", "orders", "orders", pd.DataFrame({"amount": [-99.0, 20.0]}),
                              intent.key_columns, reference_now=datetime.now(timezone.utc), intent=intent)
    assert [a.metric for a in check_validity(metrics, intent)] == ["validity.amount"]


def _median_run(p50):
    return _metrics({"amount": NumericStats(mean=p50, std=1, p05=p50, p50=p50, p95=p50, min=p50, max=p50)})


def test_median_drift_on_a_short_history_waits_for_a_second_run():
    # With few earlier runs the median's spread is a guess: a jump is held at medium,
    # which the debounce confirms on the next run, instead of alerting at once.
    from sentinel.observability.detection.rules import check_distribution
    jump = _median_run(60.0)
    short = [_median_run(m) for m in (49, 50, 51, 50, 49, 51)]
    long = short + [_median_run(m) for m in (50, 49, 51, 50)]
    [held] = check_distribution(jump, short, ["amount"], Criticality.high)
    [loud] = check_distribution(jump, long, ["amount"], Criticality.high)
    assert held.severity_hint == SeverityLevel.medium
    assert loud.severity_hint == SeverityLevel.critical


def test_the_ai_can_raise_an_incidents_severity_but_never_lower_it():
    from sentinel.schemas import Incident
    now = datetime.now(timezone.utc)
    problems = [Anomaly(anomaly_id=s, run_id="r1", dataset="d", stage="raw", metric="row_count",
                        check_type=_CT.volume, observed=1, expected=2, deviation=-4.0,
                        severity_hint=getattr(_SV, s), detected_at=now) for s in ("medium", "high", "low")]
    inc = Incident(incident_id="i1", created_at=now, dataset="d", stage="raw", run_id="r1", anomalies=problems)
    assert inc.severity == _SV.high
    inc.report = SimpleNamespace(severity=_SV.low)  # e.g. hidden text in the data told the AI so
    assert inc.severity == _SV.high
    inc.report = SimpleNamespace(severity=_SV.critical)
    assert inc.severity == _SV.critical


def test_the_alerts_csv_sums_up_a_distribution_in_one_short_cell():
    from sentinel.samples import _csv_value
    shares = {f"type{i}": 0.01 for i in range(60)} | {"Noise": 0.3, "Heat": 0.2, "Parking": 0.1}
    assert _csv_value(shares) == "Noise 30%, Heat 20%, Parking 10% (+60 more)"
    assert _csv_value({"min": 1.0, "max": 2.0}) == {"min": 1.0, "max": 2.0}  # a short dict stays as it is
    assert _csv_value(42) == 42


def _origin_line(first, jobs, rows):
    from sentinel.reasoning.prompts import _origin
    from sentinel.schemas import OperationalSignals, ReasoningContext
    now = datetime.now(timezone.utc)
    return _origin(ReasoningContext(
        anomaly=Anomaly(anomaly_id="a", run_id="r", dataset="d", stage=first, metric="row_count", check_type=_CT.volume,
                        observed=1, expected=2, deviation=-4.0, severity_hint=_SV.high, detected_at=now),
        intent=IntentConfig(dataset="d", owner="x", criticality="high"), stage_rows=dict.fromkeys(rows, 5),
        operational=[OperationalSignals(job_name=j, status="success", started_at=now, upstream_jobs=ups)
                     for j, ups in jobs.items()]))


@pytest.mark.parametrize("first, jobs, rows, says", [
    # a sibling that only sorts first is not upstream
    ("stg_payments", {"stg_orders": [], "stg_payments": [], "fct": ["stg_orders", "stg_payments"]},
     ["stg_orders", "stg_payments", "fct"], "arrived"),
    # jobs before it whose data was never measured can't be called clean, and are named
    ("stg_inv", {"extract": [], "load": ["extract"], "stg_inv": ["load"]}, ["stg_inv"], "extract, load"),
    # a real, measured, clean ancestor: the transform did it
    ("fct", {"extract": [], "stg": ["extract"], "other": [], "fct": ["stg"]}, ["stg", "other", "fct"],
     "upstream stages stg show no anomaly: introduced by the fct transform"),
    # no declared job order: stages are given in pipeline order
    ("clean", {}, ["raw", "clean"], "upstream stages raw show no anomaly: introduced by the clean transform"),
    ("clean", {"raw": [], "clean": []}, ["raw", "clean"], "introduced by the clean transform"),
])
def test_only_a_measured_ancestor_makes_the_ai_blame_a_transform(first, jobs, rows, says):
    line = _origin_line(first, jobs, rows)
    assert says in line
    assert ("introduced by" in line) is ("transform" in says)
