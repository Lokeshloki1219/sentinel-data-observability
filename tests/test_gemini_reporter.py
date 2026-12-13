"""Gemini development provider: same report contract as Claude, no network."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

pytest.importorskip("google.genai")

from google.genai import errors  # noqa: E402

import sentinel.reasoning.gemini_reporter as gr  # noqa: E402
from sentinel.reasoning.gemini_reporter import GeminiReporter  # noqa: E402

logging.disable(logging.WARNING)

_REPORT = {
    "severity": "high", "likely_root_cause": "partial batch", "caused_by": "data_source",
    "differential": [], "evidence": [], "confidence": 0.8,
    "suggested_action": {"type": "patch_data", "target": "raw_transactions", "rationale": "x"},
}


class _Models:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0

    def generate_content(self, model, contents, config):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return SimpleNamespace(text=r, candidates=[])


def _reporter(*replies):
    rep = GeminiReporter(client=SimpleNamespace(models=_Models(replies)))
    return rep, rep._client.models


def test_valid_json_becomes_a_report_and_unknown_action_is_downgraded():
    rep, _ = _reporter(json.dumps(_REPORT))
    out = rep._try_call("ctx")
    assert out.caused_by.value == "data_source" and out.suggested_action.type.value == "manual"


def test_rate_limit_waits_then_retries(monkeypatch):
    monkeypatch.setattr(gr.time, "sleep", lambda s: None)
    limited = errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "slow"}})
    rep, models = _reporter(limited, json.dumps(_REPORT))
    assert rep._try_call("ctx") is not None and models.calls == 2


def test_errors_and_garbage_return_none_never_raise():
    bad = errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "no"}})
    rep, _ = _reporter(bad, "not json", "")
    assert rep._try_call("a") is None and "INVALID_ARGUMENT" in rep.last_error
    assert rep._try_call("b") is None
    assert rep._try_call("c") is None


def test_provider_switch(monkeypatch):
    from sentinel.config import config
    from sentinel.reasoning.reporter import Reporter, make_reporter
    monkeypatch.setattr(config, "LLM_PROVIDER", "mistral")
    with pytest.raises(ValueError):
        make_reporter()
    monkeypatch.setattr(config, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        make_reporter()
    monkeypatch.setattr(config, "LLM_PROVIDER", "claude")
    assert type(make_reporter()) is Reporter


def test_overloaded_model_is_retried_but_daily_quota_is_not(monkeypatch):
    slept = []
    monkeypatch.setattr(gr.time, "sleep", slept.append)
    busy = errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}})
    rep, models = _reporter(busy, json.dumps(_REPORT))
    assert rep._try_call("ctx") is not None and rep.last_error is None
    daily = errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                                               "message": "quotaId GenerateRequestsPerDayPerProjectPerModel-FreeTier"}})
    rep, models = _reporter(daily)
    assert rep._try_call("ctx") is None and models.calls == 1 and len(slept) == 1
    assert "RESOURCE_EXHAUSTED" in rep.last_error
