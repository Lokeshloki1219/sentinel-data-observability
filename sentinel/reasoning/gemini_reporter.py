"""
Sentinel — Gemini report generator (development only).

Same contract as :class:`sentinel.reasoning.reporter.Reporter` (one call + one stricter
retry, ``None`` on any failure, never raises), but calls Google's Gemini API
through the official ``google-genai`` SDK. Selected with
``SENTINEL_LLM_PROVIDER=gemini``; Claude stays the default and is what the
published numbers are measured on. Gemini scores do not stand in for Claude's.

Install with ``pip install -e ".[gemini]"`` and set ``SENTINEL_LLM_API_KEY`` (or ``GEMINI_API_KEY``).
"""

from __future__ import annotations

import json
import logging
import time
from typing import Optional

from pydantic import ValidationError

from sentinel.config import config
from sentinel.reasoning.prompts import SYSTEM_PROMPT
from sentinel.reasoning.reporter import Reporter, _parse_response
from sentinel.schemas import ReasoningOutput

logger = logging.getLogger(__name__)

_RATE_LIMIT_WAITS = (20, 40, 60)  # seconds; free tier allows only a few requests a minute
_RETRYABLE = (429, 503)  # per-minute limit; model temporarily overloaded


class GeminiReporter(Reporter):
    def __init__(self, client=None) -> None:
        try:  # optional dependency: imported only when selected
            from google import genai
            from google.genai import errors, types
        except ImportError as exc:
            raise ImportError("Gemini reports need google-genai: "
                              "pip install 'sentinel-observability[gemini]'") from exc

        self._errors, self._types = errors, types
        if client is None:
            key = config.LLM_API_KEY or config.GEMINI_API_KEY
            if not key:
                raise RuntimeError("SENTINEL_LLM_PROVIDER=gemini needs SENTINEL_LLM_API_KEY "
                                   "(or GEMINI_API_KEY) in .env")
            client = genai.Client(
                api_key=key,
                http_options=types.HttpOptions(timeout=int(config.LLM_TIMEOUT_SECONDS * 1000)),
            )
        self._client = client
        self._model: str = config.LLM_MODEL or config.GEMINI_MODEL
        self.last_error: Optional[str] = None
        self._schema = ReasoningOutput.model_json_schema()

    def _try_call(self, user_message: str) -> Optional[ReasoningOutput]:
        cfg = self._types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_json_schema=self._schema,
            max_output_tokens=config.LLM_MAX_TOKENS,
        )
        self.last_error = None  # only this call's error may stop an eval
        for wait in (*_RATE_LIMIT_WAITS, None):
            try:
                response = self._client.models.generate_content(
                    model=self._model, contents=user_message, config=cfg)
                self.last_error = None  # an earlier retried error no longer applies
                text = response.text or ""
                if not text:
                    logger.warning("Gemini returned no text (finish_reason=%s)",
                                   getattr((response.candidates or [None])[0], "finish_reason", None))
                    return None
                return _parse_response(text)
            except (json.JSONDecodeError, ValidationError) as exc:
                logger.warning("Failed to parse Gemini response: %s", exc)
                return None
            except self._errors.APIError as exc:
                self.last_error = str(exc)
                daily = "PerDay" in str(exc)  # daily quota: waiting minutes won't help
                if exc.code in _RETRYABLE and not daily and wait is not None:
                    logger.warning("Gemini %s; retrying in %ss", exc.code, wait)
                    time.sleep(wait)
                    continue
                logger.error("Gemini API error: %s", exc)
                return None
            except Exception:
                logger.exception("Unexpected error calling Gemini")
                return None
        return None
