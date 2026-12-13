"""Disk cache for the LLM eval: a re-run never pays twice for the same answer.

Keyed by model + system prompt + user message (with run ids, uuids and wall-clock
timestamps masked, since they change every run but not the question) + sample
number, so the 3 samples per arm stay independent. Eval-only: the live
orchestrator always calls the model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Optional, Tuple

from sentinel.reasoning.prompts import SYSTEM_PROMPT, build_user_message
from sentinel.reasoning.reporter import Reporter
from sentinel.schemas import ReasoningContext, ReasoningOutput

logger = logging.getLogger(__name__)

_VOLATILE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"   # uuids
    r"|\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:?\d{2}|Z)?"  # timestamps
    r"|\b[0-9a-f]{12,}\b"                                               # hex run ids / hashes
    r"|\b[0-9a-f]{8}-[0-9a-f]{3,4}\b",                                  # shortened run ids
    re.IGNORECASE,
)
# Real sub-second stage timings jitter run to run; injected faults (timeouts) are seconds+.
_TIMING = re.compile(r"((?:duration|\\u2248|≈)[^0-9,}]{0,12})(\d+)\.\d+")


def mask(text: str) -> str:
    # Keep whole seconds (a 90 s timeout stays 90), drop the jittering fraction.
    return _TIMING.sub(lambda m: m.group(1) + ("#" if m.group(2) == "0" else m.group(2)),
                       _VOLATILE.sub("#", text))


# Anthropic out of credit; Gemini daily quota spent (429 after the per-minute retries); OpenAI
# out of quota (a 429 like a rate limit, told apart by its code); OpenRouter out of credit (402).
_QUOTA_SIGNS = ("credit balance", "RESOURCE_EXHAUSTED", "insufficient_quota", "Error code: 402")


class OutOfCredits(RuntimeError):
    """The API refused for billing; stop instead of writing half-empty results."""


class CachedReporter:
    def __init__(self, reporter: Reporter, cache_dir: str = "data/llm_cache") -> None:
        self._reporter = reporter
        self._dir = Path(cache_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self.sample = 0          # set by the caller before each sampled call
        self.model = reporter._model  # in the cache key, so providers/models never mix
        self.hits = self.calls = 0

    def _key(self, ctx: ReasoningContext) -> str:
        msg = mask(build_user_message(ctx))
        raw = f"{self._reporter._model}\n{SYSTEM_PROMPT}\n{msg}\n{self.sample}"
        scope = getattr(self._reporter, "cache_scope", "")  # provider + address: Ollama and vLLM may share a model name
        raw = f"{scope}\n{raw}" if scope else raw  # Claude's and Gemini's keys unchanged, so their answers stay cached
        return hashlib.sha256(raw.encode()).hexdigest()

    def generate_report(self, ctx: ReasoningContext) -> Tuple[Optional[ReasoningOutput], bool]:
        path = self._dir / f"{self._key(ctx)}.json"
        if path.exists():
            self.hits += 1
            return ReasoningOutput.model_validate_json(path.read_text(encoding="utf-8")), True
        self.calls += 1
        report, ok = self._reporter.generate_report(ctx)
        if report is not None:
            path.write_text(report.model_dump_json(), encoding="utf-8")
        elif any(s in (self._reporter.last_error or "") for s in _QUOTA_SIGNS):
            raise OutOfCredits(f"API quota/credit exhausted ({self.model}); answers so far are "
                               f"cached in {self._dir}; re-run later to resume.")
        return report, ok


def _selfcheck() -> None:
    m = mask(r'duration=0.0012s (baseline≈0.0s) "duration_seconds": 0.004 x=3600.0 run 753ab49d-95f duration=90.18s')
    assert m == r'duration=#s (baseline≈#s) "duration_seconds": # x=3600.0 run # duration=90s', m
    a = _VOLATILE.sub("#", 'run 3f2a9c1b7d4e at 2026-12-09T10:00:01.5+00:00 id 1b4e28ba-2fa1-11d2-883f-0016d3cca427')
    assert a == "run # at # id #", a
    assert json.dumps(_VOLATILE.sub("#", "amount 1234.5 step 12")) == '"amount 1234.5 step 12"'


_selfcheck()
