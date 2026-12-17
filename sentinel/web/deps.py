"""Request dependencies: who is signed in, and which name a decision is recorded under."""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException, Request

from sentinel.web.accounts import Session


def clean(text: object) -> Optional[str]:
    """The string itself, or None when it is not text or holds a lone surrogate (valid JSON, not valid UTF-8)."""
    if not isinstance(text, str):
        return None
    try:
        text.encode()
    except UnicodeEncodeError:
        return None
    return text


def raw_session_id(request: Request) -> Optional[str]:
    return clean(request.cookies.get(request.app.state.cookie_name))


def current_session(request: Request) -> Session:
    raw = raw_session_id(request)
    found = request.app.state.accounts.session(raw) if raw else None
    if found is None:
        raise HTTPException(401, "Sign in first.")
    return found


def require_name(session: Session) -> str:
    if not session.name:
        raise HTTPException(409, {"error": "Enter your name first.", "need_name": True})
    return session.name
