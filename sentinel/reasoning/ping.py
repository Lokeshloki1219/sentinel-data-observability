"""One cheap call to the configured LLM provider, to tell a person whether their settings work.

Nothing from the provider is ever returned or logged: its errors can echo the key or an address
with credentials, so only a category and the HTTP status leave this module.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

from sentinel.config import config
from sentinel.reasoning.openai_reporter import BASE_URLS
from sentinel.reasoning.reporter import make_reporter

logger = logging.getLogger(__name__)
_LOCAL = {"ollama", "vllm"}  # served on the user's machine: no key needed


def safe_base_url(url: Optional[str]) -> str:
    """scheme://host[:port]/path only: no user info, query or fragment; '' when empty or unparseable."""
    try:
        parts = urlsplit((url or "").strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return ""
    if not host or parts.scheme not in ("http", "https"):
        return ""
    if ":" in host:
        host = f"[{host}]"
    return urlunsplit((parts.scheme, f"{host}:{port}" if port else host, parts.path, "", ""))


def key_set() -> bool:
    """Whether a key is configured for the provider (a bool, never any part of the key)."""
    provider = config.LLM_PROVIDER
    if provider in _LOCAL:
        return bool(config.LLM_API_KEY)
    own = {"claude": config.ANTHROPIC_API_KEY, "gemini": config.GEMINI_API_KEY}.get(provider, "")
    if provider == "openai":  # the SDK reads OPENAI_API_KEY itself, but only ever sends it to api.openai.com
        base = config.LLM_BASE_URL or BASE_URLS["openai"] or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com"
        if urlsplit(base).hostname == "api.openai.com":
            own = os.getenv("OPENAI_API_KEY", "")
    return bool(config.LLM_API_KEY or own)


def _client_and_model() -> tuple[Any, str]:
    """The reporter's own client and model, so the test uses exactly what a report would."""
    reporter = make_reporter()
    return reporter._client, reporter._model


def _category(exc: BaseException) -> tuple[str, Optional[int]]:
    """Map an SDK error by its status code or its class names (anthropic, openai, google-genai, httpx)."""
    status = next((v for v in (getattr(exc, "status_code", None), getattr(exc, "code", None))
                   if isinstance(v, int) and 100 <= v <= 599), None)
    if status in (401, 403):
        return "key_refused", status
    if status == 404:
        return "model_not_found", status
    names = " ".join(c.__name__ for c in type(exc).__mro__)
    if "Timeout" in names:
        return "timeout", status
    if "Connect" in names or "Connection" in names:
        return "unreachable", status
    return "error", status


def ping_provider(timeout: float = 10.0) -> tuple[str, Optional[int]]:
    """(category, HTTP status): works, key_refused, unreachable, model_not_found, timeout or error.

    Without a key for a provider that needs one, answers key_refused and calls nothing. A provider
    that is not set up (for example "none") or whose SDK is missing answers error, also without a call.
    """
    provider = config.LLM_PROVIDER
    if provider not in {"claude", "gemini", "openai", "azure", "groq", "openrouter"} | _LOCAL:
        return "error", None
    if provider not in _LOCAL | {"openai"} and not key_set():  # openai may use the SDK's own key
        return "key_refused", None
    try:
        client, model = _client_and_model()
    except Exception:  # noqa: BLE001 - missing SDK or setting; the text may hold config, so it is dropped
        logger.warning("AI connection test: the provider could not be set up")
        return "error", None
    try:
        if hasattr(client, "with_options"):  # anthropic and openai: no retries, a short timeout
            client = client.with_options(timeout=timeout, max_retries=0)
        if provider == "gemini":
            client.models.get(model=model)
        else:
            client.models.retrieve(model)
    except Exception as exc:  # noqa: BLE001 - mapped to a category; the text is never kept
        result = _category(exc)
        logger.warning("AI connection test failed: %s (status %s)", *result)
        return result
    return "works", 200
