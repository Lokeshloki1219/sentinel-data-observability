"""OpenAI-style provider: same report contract as Claude, no network."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

openai = pytest.importorskip("openai")
import httpx  # noqa: E402  (openai's own HTTP library)

from sentinel.config import config  # noqa: E402
from sentinel.reasoning.openai_reporter import OpenAIReporter  # noqa: E402
from sentinel.reasoning.reporter import make_reporter  # noqa: E402

logging.disable(logging.WARNING)

_REPORT = {
    "severity": "high", "likely_root_cause": "partial batch", "caused_by": "data_source",
    "differential": [], "evidence": [], "confidence": 0.8,
    "suggested_action": {"type": "quarantine_batch", "target": "raw_transactions", "rationale": "x"},
}


def _error(cls, status, message="no"):
    return cls(message, response=httpx.Response(status, request=httpx.Request("POST", "http://x")), body=None)


def _reply(content, finish="stop", refusal=None):
    msg = SimpleNamespace(content=content, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])


class _Completions:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def create(self, **kw):
        self.calls.append(kw)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def reporter(monkeypatch):
    monkeypatch.setattr(config, "LLM_MODEL", "some-model")

    def make(*replies):
        completions = _Completions(replies)
        rep = OpenAIReporter("groq", client=SimpleNamespace(chat=SimpleNamespace(completions=completions)))
        return rep, completions
    return make


def test_valid_json_becomes_a_report_asked_with_the_schema(reporter):
    rep, comp = reporter(_reply(json.dumps(_REPORT)))
    out = rep._try_call("ctx")
    assert out.caused_by.value == "data_source"
    (call,) = comp.calls
    assert call["model"] == "some-model" and call["response_format"]["type"] == "json_schema"
    assert call["max_tokens"] == config.LLM_MAX_TOKENS and "max_completion_tokens" not in call  # groq, ollama, ...
    assert [m["role"] for m in call["messages"]] == ["system", "user"]


def test_server_without_json_schema_is_asked_again_without_it(reporter):
    no_schema = _error(openai.BadRequestError, 400, "response_format json_schema is not supported")
    rep, comp = reporter(no_schema, _reply(json.dumps(_REPORT)), _reply(json.dumps(_REPORT)))
    assert rep._try_call("a") is not None and rep._try_call("b") is not None
    assert ["response_format" in c for c in comp.calls] == [True, False, False]  # remembered


def test_another_bad_request_keeps_the_schema_for_later_calls(reporter):
    rep, comp = reporter(_error(openai.BadRequestError, 400, "prompt is too long"), _reply(json.dumps(_REPORT)))
    assert rep._try_call("a") is None and "too long" in rep.last_error
    assert rep._try_call("b") is not None
    assert ["response_format" in c for c in comp.calls] == [True, True]


def test_errors_refusals_and_garbage_return_none_never_raise(reporter):
    rep, _ = reporter(_error(openai.RateLimitError, 429), _reply("x", finish="length"),
                      _reply(None, refusal="no"), _reply("not json"), _reply(""))
    assert rep._try_call("a") is None and rep.last_error
    for msg in "bcde":
        assert rep._try_call(msg) is None
    assert rep.last_error is None


def test_provider_settings(monkeypatch):
    for name, value in {"LLM_PROVIDER": "groq", "LLM_MODEL": "", "LLM_API_KEY": "", "LLM_BASE_URL": ""}.items():
        monkeypatch.setattr(config, name, value)
    with pytest.raises(RuntimeError, match="SENTINEL_LLM_MODEL"):
        make_reporter()
    monkeypatch.setattr(config, "LLM_MODEL", "llama")
    with pytest.raises(RuntimeError, match="SENTINEL_LLM_API_KEY"):  # no fallback to OPENAI_API_KEY
        make_reporter()
    monkeypatch.setattr(config, "LLM_PROVIDER", "azure")
    with pytest.raises(RuntimeError, match="SENTINEL_LLM_BASE_URL"):
        make_reporter()
    monkeypatch.setattr(config, "LLM_PROVIDER", "ollama")  # local: no key needed
    assert str(make_reporter()._client.base_url) == "http://localhost:11434/v1/"
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://gpu-box:9000/v1")
    assert str(make_reporter()._client.base_url) == "http://gpu-box:9000/v1/"
    # "openai" pointed at another host, by SENTINEL_LLM_BASE_URL or the SDK's OPENAI_BASE_URL: the SDK
    # would send OPENAI_API_KEY there, so a key of its own is required.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    with pytest.raises(RuntimeError, match="gpu-box needs SENTINEL_LLM_API_KEY"):
        make_reporter()
    monkeypatch.setattr(config, "LLM_BASE_URL", "")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example/v1")
    with pytest.raises(RuntimeError, match="proxy.example needs SENTINEL_LLM_API_KEY"):
        make_reporter()
    monkeypatch.delenv("OPENAI_BASE_URL")
    openai_rep = make_reporter()  # OpenAI itself: the SDK's own OPENAI_API_KEY is fine
    assert openai_rep._client.api_key == "sk-from-env"
    monkeypatch.setattr(config, "LLM_PROVIDER", "mistral")
    with pytest.raises(ValueError, match="openrouter"):
        make_reporter()


def test_eval_cache_keeps_providers_apart_and_stops_on_an_openai_quota_error(tmp_path, monkeypatch):
    from evaluation import llm_cache
    from sentinel.reasoning import reporter as base
    for module in (llm_cache, base):
        monkeypatch.setattr(module, "build_user_message", lambda ctx: "same incident")
    monkeypatch.setattr(config, "LLM_MODEL", "llama3")

    def cached(provider, url):
        monkeypatch.setattr(config, "LLM_BASE_URL", url)
        rep = OpenAIReporter(provider, client=SimpleNamespace())
        return llm_cache.CachedReporter(rep, str(tmp_path)), rep
    (ollama, _), (vllm, _) = cached("ollama", ""), cached("vllm", "")
    assert ollama._key(None) != vllm._key(None)  # same model name, another server
    assert "sk" not in cached("groq", "")[1].cache_scope  # no key in the cache identity

    quota = _error(openai.RateLimitError, 429, "Error code: 429 - {'error': {'code': 'insufficient_quota'}}")
    cache, rep = cached("openai", "")
    rep._client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions([quota, quota])))
    with pytest.raises(llm_cache.OutOfCredits):
        cache.generate_report(SimpleNamespace(dataset="d"))
