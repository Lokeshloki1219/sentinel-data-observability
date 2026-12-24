"""
Sentinel — LLM Report Generator (Section 9).

Calls the Anthropic API with an assembled ``ReasoningContext``,
validates the structured JSON response against ``ReasoningOutput``,
and returns the parsed report.

Cost control note: the *caller* is responsible for ensuring only
escalated, non-suppressed anomalies reach ``Reporter.generate_report``.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Optional, Tuple

from pydantic import ValidationError

from sentinel.config import config
from sentinel.reasoning.prompts import RETRY_INSTRUCTION, SYSTEM_PROMPT, build_user_message
from sentinel.schemas import ActionType, CausedBy, JobStatus, ReasoningContext, ReasoningOutput

try:
    import anthropic
    _APIError = anthropic.APIError
except ImportError:  # the [llm] extra: needed only when a Claude Reporter is made
    anthropic, _APIError = None, ()

logger = logging.getLogger(__name__)

# Regex to strip markdown code fences (```json ... ``` or ``` ... ```)
_FENCE_RE = re.compile(
    r"^```(?:json)?\s*\n?(.*?)\n?\s*```$",
    re.DOTALL | re.MULTILINE,
)


def _strip_fences(text: str) -> str:
    """Remove markdown code fences from LLM output, if present."""
    text = text.strip()
    match = _FENCE_RE.search(text)
    if match:
        return match.group(1).strip()
    return text


def _parse_response(raw_text: str) -> ReasoningOutput:
    """Strip fences → json.loads → validate against ReasoningOutput.

    Raises
    ------
    ValueError
        If the text is not valid JSON.
    pydantic.ValidationError
        If the JSON does not match the ``ReasoningOutput`` schema.
    """
    cleaned = _strip_fences(raw_text)
    data = json.loads(cleaned)
    act = data.get("suggested_action") if isinstance(data, dict) else None
    if isinstance(act, dict) and act.get("type") not in {t.value for t in ActionType}:
        # An action outside the registry (e.g. "patch_data") → manual, keep the diagnosis.
        logger.warning("Unknown action %r downgraded to manual", act.get("type"))
        act["type"], act["target"] = ActionType.manual.value, ""
    return ReasoningOutput.model_validate(data)


def _no_pointless_rerun(report: ReasoningOutput, ctx: ReasoningContext) -> ReasoningOutput:
    """Running the same code on a code bug or a changed column gives the same result: fix it by hand first.
    Checked here, not asked for in the prompt: there it also stopped good re-runs. A "code bug" in a job
    that failed without saying why is only a guess, so that re-run stays."""
    act = report.suggested_action
    guess = any(o.status == JobStatus.failed and not o.error_message for o in ctx.operational)
    if act.type == ActionType.rerun_job and (
            report.caused_by == CausedBy.schema_change or report.caused_by == CausedBy.pipeline_logic and not guess):
        act.type, act.target = ActionType.manual, ""
        act.rationale = ("Sentinel turned the AI's re-run into a fix by hand, since the same code would give the "
                         f"same result. {act.rationale}")
    return report


class Reporter:
    """LLM-backed incident report generator.

    Calls the Anthropic messages API with structured outputs
    (``output_format=ReasoningOutput``) so the reply is schema-constrained,
    then re-validates it with pydantic.  Any failure — API error, refusal,
    truncation, malformed output — yields ``None`` for that call, never an
    exception, so one bad LLM response cannot abort ``process_run`` halfway.
    """

    def __init__(self, client: Optional[anthropic.Anthropic] = None) -> None:
        """Initialize the client (injectable for tests)."""
        if client is None and anthropic is None:
            raise ImportError("LLM reports need the Anthropic SDK: pip install 'sentinel-observability[llm]'")
        self._client = client or anthropic.Anthropic(
            api_key=config.LLM_API_KEY or config.ANTHROPIC_API_KEY or None,
            timeout=config.LLM_TIMEOUT_SECONDS,
            max_retries=2,
        )
        self._model: str = config.LLM_MODEL or config.ANTHROPIC_MODEL
        self.last_error: Optional[str] = None  # last API error text, for callers that must stop

    def generate_report(
        self, ctx: ReasoningContext
    ) -> Tuple[Optional[ReasoningOutput], bool]:
        """Generate a structured incident report from reasoning context.

        One call, plus one retry with a stricter instruction if the first
        produced nothing valid.  Returns ``(report, True)`` on success and
        ``(None, False)`` otherwise (the caller marks ``report_invalid``).
        """
        try:
            user_message = build_user_message(ctx)
        except Exception:
            logger.exception("Could not serialise reasoning context")
            return None, False

        report = self._try_call(user_message)
        if report is not None:
            return _no_pointless_rerun(report, ctx), True
        if self.last_error:  # the API refused (bad key, quota): a stricter prompt won't change that
            return None, False

        logger.warning("First LLM attempt produced no valid report; retrying once.")
        report = self._try_call(user_message + RETRY_INSTRUCTION)
        if report is not None:
            return _no_pointless_rerun(report, ctx), True

        logger.error("LLM failed to produce valid ReasoningOutput after retry.")
        return None, False

    # ── Internal helpers ───────────────────────────────────────────────

    def _try_call(self, user_message: str) -> Optional[ReasoningOutput]:
        """One API call → validated report, or ``None`` on any failure."""
        self.last_error = None  # only this call's error may stop an eval
        try:
            response = self._client.messages.parse(
                model=self._model,
                max_tokens=config.LLM_MAX_TOKENS,
                # Stable system prompt as a cacheable prefix.
                system=[{"type": "text", "text": SYSTEM_PROMPT,
                         "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user_message}],
                output_format=ReasoningOutput,
            )
            if response.stop_reason in ("refusal", "max_tokens"):
                logger.warning("LLM stopped with %s; no report", response.stop_reason)
                return None
            parsed = getattr(response, "parsed_output", None)
            if isinstance(parsed, ReasoningOutput):
                return ReasoningOutput.model_validate(parsed.model_dump())
            # Fallback: parse whatever text came back.
            text = next((b.text for b in response.content
                         if getattr(b, "type", None) == "text"), "")
            return _parse_response(text) if text else None
        except (json.JSONDecodeError, ValidationError) as exc:
            logger.warning("Failed to parse LLM response: %s", exc)
            return None
        except _APIError as exc:
            self.last_error = str(exc)
            logger.error("Anthropic API error: %s", exc)
            return None
        except Exception:
            logger.exception("Unexpected error during LLM call")
            return None


def make_reporter() -> Reporter:
    """The reporter for ``config.LLM_PROVIDER``: Claude, Gemini, or an OpenAI-style API."""
    from sentinel.reasoning.openai_reporter import BASE_URLS, OpenAIReporter
    if config.LLM_PROVIDER == "gemini":
        from sentinel.reasoning.gemini_reporter import GeminiReporter
        return GeminiReporter()
    if config.LLM_PROVIDER in BASE_URLS:
        return OpenAIReporter(config.LLM_PROVIDER)
    if config.LLM_PROVIDER != "claude":
        raise ValueError(f"SENTINEL_LLM_PROVIDER must be claude, gemini or one of {', '.join(BASE_URLS)}, "
                         f"not {config.LLM_PROVIDER!r}")
    return Reporter()

