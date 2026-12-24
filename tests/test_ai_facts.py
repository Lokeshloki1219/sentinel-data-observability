"""What the AI is told about an incident, and the re-runs Sentinel doesn't pass on."""

import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from sentinel import IntentConfig, OperationalSignals, SentinelStore, observe_run
from sentinel.integrations.dbt import load_dbt_run
from sentinel.reasoning.prompts import build_user_message
from sentinel.reasoning.reporter import Reporter
from sentinel.schemas import ReasoningOutput

DAY = datetime(2026, 12, 1, tzinfo=timezone.utc)
CLEAN = pd.DataFrame({"id": range(40), "amount": [99.0, 101.0] * 20, "region": ["n", "s"] * 20})


def _told(last, *, signals=None, **contract):
    """The message for the AI about the *last* run. Eleven clean ones: a shorter history holds a drift alert back."""
    store = SentinelStore(":memory:")
    intent = IntentConfig(dataset="orders", owner="x", criticality="high", **contract)
    for i in range(11):
        assert observe_run(store, intent, period_end=DAY + timedelta(days=i), stages=dict.fromkeys(last, CLEAN)) == []
    [inc] = observe_run(store, intent, period_end=DAY + timedelta(days=11), stages=last, signals=signals)
    return json.loads(build_user_message(inc.context_used))


def _job(**kw):
    return OperationalSignals(job_name="mart", status="failed", started_at=DAY, **kw)


def test_the_ai_reads_the_error_of_a_failed_job():
    told = _told({"mart": CLEAN}, signals=[_job(exit_code=28, error_message="No space left on device")])
    assert told["context"]["operational"][0]["error_message"] == "No space left on device"


def test_dbt_gives_the_error_of_a_model_that_failed_and_only_of_that():
    signals = {s.job_name: s for s in load_dbt_run("tests/fixtures/dbt/fail").signals}
    assert "no_such_table does not exist" in signals["broken"].error_message
    assert not any(s.error_message for s in signals.values() if s.status.value == "success")


def test_a_long_error_keeps_both_ends_and_no_error_keeps_a_password():
    text = _job(error_message="Traceback: " + "x" * 9000 + " KeyError: 'region'").error_message
    assert len(text) <= 510 and text.startswith("Traceback") and text.endswith("KeyError: 'region'")
    text = "can't reach postgresql://etl:s3cr3t@db:5432/x (host=db password=hunter2 user=etl)"
    text = _job(error_message=text).error_message
    assert "s3cr3t" not in text and "hunter2" not in text and "@db:5432/x" in text and "user=etl" in text


def test_a_password_cut_in_half_is_hidden_too():
    long = "a" * 240 + " postgresql://etl:" + "s3cr3t" * 60 + "@db/x " + "b" * 300
    assert "s3cr3t" not in _job(error_message=long).error_message


def test_with_one_measured_stage_the_ai_is_not_told_that_the_data_arrived_this_way():
    origin = _told({"raw": CLEAN.head(10)})["signal_digest"]["origin"]
    assert "only raw was measured" in origin and "arrived this way" not in origin


def test_a_changed_column_is_not_called_a_transform_bug():
    told = _told({"raw": CLEAN, "mart": CLEAN.astype({"amount": int})})
    origin = told["signal_digest"]["origin"]
    assert origin.startswith("first appears at mart; upstream stages raw show no anomaly")
    assert "the columns changed at mart" in origin and "introduced by the mart transform" not in origin


def test_the_ai_sees_the_affected_column_at_every_stage():
    told = _told({"raw": CLEAN, "mart": CLEAN.assign(amount=CLEAN.amount * 10)}, key_columns=["amount", "region"])
    assert told["signal_digest"]["columns_by_stage"] == {
        "amount": "raw: median=100, empty=0% → mart: median=1000, empty=0%"}
    told = _told({"raw": CLEAN, "mart": CLEAN.assign(region=["n"] * 39 + [None])}, key_columns=["region"])
    line = told["signal_digest"]["columns_by_stage"]["region"]
    assert line.startswith("raw: top n 50%, s 50%, empty=0% → mart: top n ")
    # one stage: nothing to compare with
    assert "columns_by_stage" not in _told({"raw": CLEAN.assign(amount=-1.0)}, key_columns=["amount"])["signal_digest"]


def _answer(caused_by, action):
    return ReasoningOutput.model_validate({
        "severity": "high", "likely_root_cause": "x", "caused_by": caused_by, "confidence": 0.8,
        "suggested_action": {"type": action, "target": "mart", "rationale": "fix the filter, then rerun"}})


@pytest.mark.parametrize("caused_by, action, passed_on", [
    ("pipeline_logic", "rerun_job", ("manual", "")),
    ("schema_change", "rerun_job", ("manual", "")),
    ("pipeline_logic", "quarantine_batch", ("quarantine_batch", "mart")),
    ("upstream_job", "rerun_job", ("rerun_job", "mart")),
    ("infrastructure", "rerun_job", ("rerun_job", "mart")),
])
@pytest.mark.parametrize("bad_first", [False, True])  # the second try's answer is checked too
def test_a_rerun_of_broken_code_becomes_a_fix_by_hand(caused_by, action, passed_on, bad_first):
    replies = [None] * bad_first + [_answer(caused_by, action)]

    class Fake(Reporter):
        def _try_call(self, message):
            return replies.pop(0)

    told = _told({"mart": CLEAN}, signals=[_job()])
    from sentinel.schemas import ReasoningContext
    report, ok = Fake(client=object()).generate_report(ReasoningContext.model_validate(told["context"]))
    assert ok and (report.suggested_action.type.value, report.suggested_action.target) == passed_on
    assert report.suggested_action.rationale == "fix the filter, then rerun"


@pytest.mark.parametrize("stages", [["raw"], ["raw", "mart"]])
def test_the_ai_is_not_told_that_the_data_arrived_broken_when_the_first_stages_job_failed(stages):
    jobs = [OperationalSignals(job_name="raw", status="failed", started_at=DAY, exit_code=1),
            OperationalSignals(job_name="mart", status="success", started_at=DAY, upstream_jobs=["raw"])]
    origin = _told(dict.fromkeys(stages, CLEAN.head(6)), signals=jobs[:len(stages)])["signal_digest"]["origin"]
    assert origin == "present from the first stage (raw), whose own job failed: the data is what that job left behind"
