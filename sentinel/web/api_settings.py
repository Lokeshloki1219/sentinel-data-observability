"""AI settings, read-only, and a connection test. The key itself is never sent."""

from __future__ import annotations

import threading
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from sentinel.config import config
from sentinel.reasoning.openai_reporter import BASE_URLS
from sentinel.reasoning.ping import key_set, ping_provider, safe_base_url
from sentinel.web.deps import current_session

router = APIRouter(prefix="/api/settings/ai", dependencies=[Depends(current_session)])
_lock = threading.Lock()
_WAIT = 60.0


@router.get("")
async def ai_settings():
    provider = config.LLM_PROVIDER
    model = config.LLM_MODEL or {"claude": config.ANTHROPIC_MODEL, "gemini": config.GEMINI_MODEL}.get(provider, "")
    return {"provider": provider, "model": model,
            "base_url": safe_base_url(config.LLM_BASE_URL or BASE_URLS.get(provider) or ""), "key_set": key_set()}


@router.post("/test")
async def test_connection(request: Request):
    now = time.monotonic()
    with _lock:  # one test a minute for the whole app, errors included
        last: Optional[float] = getattr(request.app.state, "ping_at", None)
        if last is not None and now - last < _WAIT:
            raise HTTPException(429, "Try again in a minute.")
        request.app.state.ping_at = now
    result, status = await run_in_threadpool(ping_provider)
    return {"result": result, "status": status}
