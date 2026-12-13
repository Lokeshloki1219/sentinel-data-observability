"""
Sentinel — report generator for any OpenAI-style chat completions API.

One adapter for OpenAI, Azure OpenAI, Groq, OpenRouter, and local models served by Ollama or
vLLM, through the official ``openai`` SDK. Set ``SENTINEL_LLM_PROVIDER`` to one of
:data:`BASE_URLS`, plus ``SENTINEL_LLM_MODEL`` and ``SENTINEL_LLM_API_KEY``;
``SENTINEL_LLM_BASE_URL`` overrides the provider's address (Azure needs it).

Same contract as :class:`sentinel.reasoning.reporter.Reporter`: one call plus one stricter retry,
``None`` on any failure, never raises.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Optional
from urllib.parse import urlparse

from pydantic import ValidationError

from sentinel.config import config
from sentinel.reasoning.prompts import SYSTEM_PROMPT
from sentinel.reasoning.reporter import Reporter, _parse_response
from sentinel.schemas import ReasoningOutput

logger = logging.getLogger(__name__)

# Each provider's address; None is the SDK's default (OpenAI) or one the user must give (Azure).
BASE_URLS = {
    "openai": None,
    "azure": None,  # https://<resource>.openai.azure.com/openai/v1/
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://localhost:11434/v1",
    "vllm": "http://localhost:8000/v1",
}
_LOCAL = {"ollama", "vllm"}  # served on the user's machine: no key needed


class OpenAIReporter(Reporter):
    def __init__(self, provider: str = "openai", client=None) -> None:
        try:  # optional dependency: imported only when selected
            import openai
        except ImportError as exc:
            raise ImportError("OpenAI-style reports need the openai SDK: "
                              "pip install 'sentinel-observability[openai]'") from exc

        self._api_error, self._bad_request = openai.APIError, openai.BadRequestError
        if not config.LLM_MODEL:
            raise RuntimeError(f"SENTINEL_LLM_PROVIDER={provider} needs SENTINEL_LLM_MODEL in .env")
        if provider == "azure" and not config.LLM_BASE_URL:
            raise RuntimeError("SENTINEL_LLM_PROVIDER=azure needs SENTINEL_LLM_BASE_URL "
                               "(https://<resource>.openai.azure.com/openai/v1/)")
        # The address the SDK will call: OPENAI_BASE_URL is the SDK's own fallback for "openai".
        base_url = config.LLM_BASE_URL or BASE_URLS[provider] or os.getenv("OPENAI_BASE_URL") or None
        if client is None:
            key = config.LLM_API_KEY or ("not-needed" if provider in _LOCAL else None)
            host = urlparse(base_url or "https://api.openai.com").hostname
            if not key and not (provider == "openai" and host == "api.openai.com"):
                # with no key the SDK would send OPENAI_API_KEY to this other host
                raise RuntimeError(f"SENTINEL_LLM_PROVIDER={provider} at {host} needs SENTINEL_LLM_API_KEY in .env")
            client = openai.OpenAI(api_key=key, base_url=base_url,
                                   timeout=config.LLM_TIMEOUT_SECONDS, max_retries=2)
        self._client = client
        self._provider = provider
        self.cache_scope = f"{provider} {base_url or 'https://api.openai.com/v1'}"  # eval cache: no key in it
        self._model: str = config.LLM_MODEL
        self.last_error: Optional[str] = None
        self._format: Optional[dict] = {"type": "json_schema", "json_schema": {
            "name": "ReasoningOutput", "schema": ReasoningOutput.model_json_schema()}}

    def _try_call(self, user_message: str) -> Optional[ReasoningOutput]:
        self.last_error = None  # only this call's error may stop an eval
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_message}]
        try:
            try:
                response = self._create(messages)
            except self._bad_request as exc:
                said = f"{exc.param} {exc}".lower()
                if self._format is None or not ("schema" in said or "response_format" in said):
                    raise  # another 400 (e.g. a prompt too long): keep asking with the schema
                # A server or model without JSON-schema output: the prompt alone asks for the JSON.
                logger.warning("%s rejected the JSON schema; asking without it from now on", self._model)
                self._format = None
                response = self._create(messages)
            choice = response.choices[0]
            if choice.finish_reason in ("length", "content_filter") or getattr(choice.message, "refusal", None):
                logger.warning("LLM stopped with %s; no report", choice.finish_reason)
                return None
            text = choice.message.content or ""
            return _parse_response(text) if text else None
        except (json.JSONDecodeError, ValidationError) as exc:
            logger.warning("Failed to parse LLM response: %s", exc)
            return None
        except self._api_error as exc:
            self.last_error = str(exc)
            logger.error("LLM API error: %s", exc)
            return None
        except Exception:
            logger.exception("Unexpected error during LLM call")
            return None

    def _create(self, messages):
        kw = {"response_format": self._format} if self._format else {}
        # OpenAI's reasoning models refuse max_tokens; Ollama and others read only max_tokens.
        kw["max_completion_tokens" if self._provider in ("openai", "azure") else "max_tokens"] = config.LLM_MAX_TOKENS
        return self._client.chat.completions.create(model=self._model, messages=messages, **kw)
