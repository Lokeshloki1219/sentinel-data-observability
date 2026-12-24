"""The web app: JSON API under /api/, the built React files everywhere else."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from sentinel.schemas import AuditEvent
from sentinel.web.accounts import NAME_RE, SESSION_HOURS, Accounts, Session
from sentinel.web.api_decide import router as decide_router
from sentinel.web.api_demo import router as demo_router
from sentinel.web.api_read import router as read_router
from sentinel.web.api_settings import router as settings_router
from sentinel.web.deps import clean, current_session, raw_session_id

logger = logging.getLogger(__name__)
CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
BAD_NAME = "Use 1-64 lowercase letters, digits, dot, dash or underscore."
_PLAIN = {404: "Not found.", 405: "Method not allowed."}


@dataclass
class WebSettings:
    accounts_path: Path
    db_url: str
    static_dir: Optional[Path] = None
    link_name: Optional[str] = None  # name given to private-link sessions up front
    allowed_hosts: Optional[set[str]] = None
    public_url: Optional[str] = None
    https: bool = False


class SignIn(BaseModel):
    name: str = Field(max_length=64)  # a longer name can't be an account, so it never reaches the throttle table
    password: str = Field(max_length=1024)


class NameBody(BaseModel):
    name: str


def _error(status: int, body: object) -> JSONResponse:
    return JSONResponse(body if isinstance(body, dict) else {"error": body}, status_code=status)


def _origin(url: str) -> str:
    """scheme://host[:port], lowercased, without the default port; '' when it has no host."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if not host or scheme not in ("http", "https"):
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port and port != {"http": 80, "https": 443}[scheme]:
        host += f":{port}"
    return f"{scheme}://{host}"


def create_app(settings: WebSettings) -> FastAPI:
    app = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None)
    accounts = Accounts(settings.accounts_path)
    https = settings.https or (settings.public_url or "").startswith("https://")
    hosts = {h.lower() for h in (settings.allowed_hosts or set())} | {"localhost", "127.0.0.1"}
    if settings.public_url:
        hosts.add((urlsplit(settings.public_url).hostname or "").lower())
    scheme = "https" if https else "http"
    app.state.accounts, app.state.settings = accounts, settings
    app.state.cookie_name = "__Host-sentinel_session" if https else "sentinel_session"
    sign_in_slots = asyncio.Semaphore(4)
    signing_in: set[tuple[str, str]] = set()  # (name, client) of each try being answered

    def set_cookie(response: Response, raw: str) -> None:
        response.set_cookie(app.state.cookie_name, raw, max_age=SESSION_HOURS * 3600, path="/",
                            httponly=True, samesite="strict", secure=https)

    @app.middleware("http")
    async def checks(request: Request, call_next):
        response: Optional[Response] = None
        try:
            host = urlsplit("//" + request.headers.get("host", "")).hostname
        except ValueError:  # a malformed Host such as "["
            host = None
        if (host or "").lower() not in hosts:
            response = _error(403, "This address is not allowed.")
        elif request.method == "POST":
            origin = _origin(request.headers.get("origin", ""))
            # the Host this request arrived on (already checked above), plus the public URL's origin
            allowed = {_origin(f"{scheme}://{request.headers['host']}"), _origin(settings.public_url or "")} - {""}
            if origin not in allowed or request.headers.get("x-sentinel") != "1":
                response = _error(403, "This request did not come from the app.")
        if response is None:
            try:
                response = await call_next(request)
            except Exception:  # answered here so the headers below still go on
                # path only: the query string can hold the private-link key
                logger.exception("Unhandled error in %s %s", request.method, request.url.path)
                response = _error(500, "Something went wrong.")
        response.headers["Content-Security-Policy"] = CSP
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e["loc"][0] == "body" and len(e["loc"]) > 1})
        return _error(422, "Invalid fields: " + ", ".join(fields) if fields else "Invalid request.")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return _error(exc.status_code, _PLAIN.get(exc.status_code, exc.detail))

    @app.exception_handler(Exception)
    async def crashed(request: Request, exc: Exception):
        return _error(500, "Something went wrong.")

    private = {"dependencies": [Depends(current_session)]}  # every /api route but sign-in

    @app.post("/api/sign-in")
    async def sign_in(body: SignIn, request: Request):
        client = request.client.host if request.client else "unknown"
        name, password = clean(body.name), clean(body.password)
        if name is not None and password is not None:
            # One try at a time: tries sent together would all read the same count of failures.
            if (name, client) in signing_in:
                raise HTTPException(429, "Another sign-in with this name is still running. Try again in a moment.")
            signing_in.add((name, client))
            try:
                await asyncio.sleep(accounts.delay_for(name, client))
                async with sign_in_slots:
                    ok = await run_in_threadpool(accounts.check_password, name, password, client)
            finally:
                signing_in.discard((name, client))
        else:
            ok = False
        if not ok:
            await run_in_threadpool(accounts.record_sign_in_failure, name, client)
            raise HTTPException(401, "Wrong name or password.")
        old = raw_session_id(request)
        if old:
            accounts.end_session(old)
        response = JSONResponse({"name": name})
        set_cookie(response, accounts.new_session(name, "accounts"))
        accounts.record_event(AuditEvent.signed_in, {"name": name, "client": client})  # name is the account's
        return response

    @app.post("/api/sign-out", **private)
    async def sign_out(request: Request):
        accounts.end_session(raw_session_id(request) or "")
        response = JSONResponse({"ok": True})
        response.delete_cookie(app.state.cookie_name, path="/")
        return response

    @app.get("/api/me", **private)
    async def me(session: Session = Depends(current_session)):
        return {"name": session.name, "mode": session.mode}

    @app.post("/api/me/name", **private)
    async def set_name(body: NameBody, request: Request, session: Session = Depends(current_session)):
        name = clean(body.name)
        if session.mode != "link":
            raise HTTPException(403, "Your name comes from your account.")
        try:
            if name is None or not NAME_RE.fullmatch(name):
                raise ValueError
            accounts.set_session_name(raw_session_id(request) or "", name)
        except ValueError:
            raise HTTPException(422, BAD_NAME) from None
        return {"name": name}

    app.include_router(decide_router)
    app.include_router(settings_router)
    app.include_router(demo_router)
    app.include_router(read_router)  # before the catch-all page route below

    static = settings.static_dir.resolve() if settings.static_dir else None

    @app.get("/{path:path}")
    async def front(path: str, key: Optional[str] = None):
        # no page is ever rendered with a key in its URL
        if key is not None and not (path == "api" or path.startswith("api/")):
            good = clean(key)
            if good is None or not accounts.link_key_ok(good):  # read per request: new-key rotates it
                raise HTTPException(403, "This link is not valid.")
            response = RedirectResponse("/", status_code=302)
            set_cookie(response, accounts.new_session(settings.link_name, "link"))
            return response
        if static is None or path == "api" or path.startswith("api/"):
            raise HTTPException(404)
        target = (static / path).resolve()
        if path and target.is_relative_to(static) and target.is_file():
            return FileResponse(target)
        index = static / "index.html"
        if not index.is_file():
            raise HTTPException(404)
        return FileResponse(index)

    return app
