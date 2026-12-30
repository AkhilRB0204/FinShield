"""FastAPI surface for FinShield.

Everything the API returns is display-facing, so this module is the mapping
layer: rule keys and category values are snake_case internally and are converted
to human labels in the routers (``app/routers/``) and ``app/deps.py``, which
this module assembles. ``is_fraud`` is evaluation ground truth and never
appears in a response — the request models reject it outright.

The routes depend on the ``TransactionRepository`` protocol, not on
``InMemoryRepository``, and the repository is supplied as a dependency so tests
and a future Postgres store can swap it.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import platform
import sqlite3
import time
from contextlib import asynccontextmanager
from typing import Optional

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from . import auth, limits, memdebug, monitoring
from .deps import get_shadow
from .routers import ask, cases, customers, health, messages, reviews, transactions

# Names tests read from app.main, which now live in app.deps and the routers.
# ``explain`` stays here because tests patch it on this module (app.deps looks it up here).
from .deps import (  # noqa: F401
    _EXPLANATION_CACHE,
    _EXPLANATION_CACHE_MAX,
    _EXPLANATION_LOCKS,
    _EXPLANATION_LOCKS_MAX,
    MAX_REVIEW_NOTE,
    _default_repository,
    _default_shadow,
    get_repository,
)
from .explainer import explain  # noqa: F401
from .routers.transactions import KNOWN_CITY_RADIUS_MILES, MAX_AMOUNT  # noqa: F401

load_dotenv()

# uvicorn configures this logger before importing the app, so its INFO lines
# reach the console locally and Render's log stream in production.
logger = logging.getLogger("uvicorn.error")


# The Vite dev server: the only origins allowed when ALLOWED_ORIGINS is unset.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def parse_origins(raw: Optional[str]) -> list[str]:
    """ALLOWED_ORIGINS as an exact allow-list: comma-separated, whitespace
    stripped, empties dropped. Unset, or set to nothing but commas and spaces,
    means the local dev server only. A wildcard is never accepted: every origin
    must be named."""
    origins = [origin.strip().rstrip("/") for origin in (raw or "").split(",") if origin.strip()]
    if "*" in origins:
        logger.error("ALLOWED_ORIGINS may not contain '*'; it is ignored. Name each origin.")
        origins = [o for o in origins if o != "*"]
    return origins or list(DEV_ORIGINS)


# Deployments set ALLOWED_ORIGINS to their frontend's origin exactly.
_origins = parse_origins(os.environ.get("ALLOWED_ORIGINS"))
# Optional pattern for origins that are not known in advance, such as Vercel's
# per-branch and per-deployment preview addresses. Matched against the whole origin.
_origin_regex = os.environ.get("ALLOWED_ORIGIN_REGEX") or None


@asynccontextmanager
async def lifespan(_: FastAPI):
    if os.environ.get("LOG_FORMAT", "json").strip().lower() != "plain":
        monitoring.configure_logging()
    if monitoring.init_sentry():
        logger.info("Error tracking is on: errors are reported with their type, endpoint and request id only.")
    # The SQLite library the sqlite3 module was built against: Render's Python ships its own.
    logger.info(
        "SQLite %s (sqlite3 module from %s), storage %s, Python %s",
        sqlite3.sqlite_version, os.path.dirname(getattr(sqlite3, "__file__", "") or "") or "built in",
        os.environ.get("STORAGE", "sqlite"), platform.python_version(),
    )
    memdebug.log_memory("startup, before the store is built")
    # Logged at startup so a CORS failure can be checked against what the server
    # actually parsed, not what the dashboard was believed to say.
    logger.info("CORS allowed origins: %s", _origins)
    logger.info("CORS allowed origin pattern: %s", _origin_regex or "none")
    # How many keys, never the keys.
    counts = auth.keyring().counts()
    if auth.keyring().configured:
        logger.info("API keys: %d full, %d demo.", counts["full"], counts["demo"])
    else:
        logger.warning("No API keys are configured (API_KEYS, DEMO_API_KEYS): protected endpoints will refuse every request.")
    shadow = get_shadow()
    if shadow.mode is not None:
        logger.info("Shadow mode is on: %s, which never affects a decision.", shadow.mode.registry.source.name)
    yield


# Every request body FinShield accepts is a flat JSON object. Anything nested
# deeper than this is refused before parsing, so a pathological body cannot
# reach the JSON parser's recursion limit or the validators.
MAX_JSON_DEPTH = 32


def _nested_deeper_than(body: bytes, limit: int) -> bool:
    """Whether ``body``'s brackets nest deeper than ``limit``, ignoring brackets
    inside strings. A byte scan: the body is not parsed."""
    depth = 0
    in_string = escaped = False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # closing quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):  # [ {
            depth += 1
            if depth > limit:
                return True
        elif byte in (0x5D, 0x7D):  # ] }
            depth -= 1
    return False


# The largest body any endpoint needs: a 20,000-character message, even if every
# character were sent as a JSON escape, fits well inside this.
MAX_BODY_BYTES = 256 * 1024


class _JsonDepthLimit:
    """ASGI middleware: a 413 for bodies over ``MAX_BODY_BYTES`` and a 400 for
    bodies nested deeper than ``MAX_JSON_DEPTH``.

    A declared ``Content-Length`` over the limit is refused before reading; a
    body without one is read only until it passes the limit. Otherwise reads the
    body once, checks it, and replays it to the app unchanged.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return
        too_large = JSONResponse(status_code=413, content={"detail": "The request body is too large."})
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
            await too_large(scope, receive, send)
            return
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                await too_large(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        if _nested_deeper_than(body, MAX_JSON_DEPTH):
            response = JSONResponse(status_code=400, content={"detail": "The request body is nested too deeply."})
            await response(scope, receive, send)
            return

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


# Headers on every response. The API serves JSON only, so its pages need no
# scripts, styles or frames; the interactive docs are the one exception.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
}
# FastAPI's docs pages load their scripts and styles from a CDN.
DOCS_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
)
DOCS_PATHS = ("/docs", "/docs/oauth2-redirect", "/redoc")

_KEY_MISSING = "This endpoint needs a valid API key in the X-API-Key header."
_KEYS_UNCONFIGURED = "This endpoint needs an API key, and the server has none configured."
# Machine-readable companions to the two messages above, so the frontend can say
# what happened in plain words without matching on the wording. Never displayed.
KEY_REJECTED_CODE = "api_key_rejected"
KEYS_UNCONFIGURED_CODE = "api_keys_unconfigured"
_DEMO_LIMITED = {
    "visitor": "The demo key allows a limited number of requests a minute. Try again shortly.",
    "daily": "The demo key has used today's requests. It will work again tomorrow.",
    "visitor_daily": "Daily demo limit reached for your connection. Try again tomorrow.",
}
# The frontend shows a refusal with this code exactly as the server wrote it.
VISITOR_DAILY_LIMIT_CODE = "visitor_daily_limit"


def _seconds_to_utc_midnight(now: Optional[float] = None) -> int:
    now = time.time() if now is None else now
    return max(1, 86_400 - int(now) % 86_400)


class _Security:
    """ASGI middleware: API keys for protected routes, and security headers.

    Runs before the body is read, so a request without a valid key is refused
    without buffering or parsing anything it sent. A valid key's tier is left
    in ``request.state.api_key_tier`` (``None`` without one) for the routes.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        csp = DOCS_CSP if path in DOCS_PATHS else SECURITY_HEADERS["Content-Security-Policy"]
        extra = [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items() if k != "Content-Security-Policy"]
        extra.append((b"content-security-policy", csp.encode()))

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                names = {name.lower() for name, _ in message.get("headers", [])}
                message = {**message, "headers": [*message.get("headers", []), *(h for h in extra if h[0] not in names)]}
            await send(message)

        headers = dict(scope.get("headers") or [])
        presented = headers.get(auth.HEADER.lower().encode())
        ring = auth.keyring()
        tier = ring.tier(presented.decode("latin-1")) if presented else None
        state = scope.setdefault("state", {})
        state["api_key_tier"] = tier
        # The visitor's address is believed only from the site's proxy (see limits.visitor).
        state.pop("visitor", None)
        if tier is not None and ring.is_proxy(presented.decode("latin-1")):
            vouched = _valid_ip(headers.get(auth.VISITOR_HEADER.lower().encode()))
            if vouched:
                state["visitor"] = vouched

        if scope["method"] != "OPTIONS" and auth.is_protected(scope["method"], path):
            denial = None
            if not ring.configured:
                denial = JSONResponse(
                    status_code=503, content={"detail": _KEYS_UNCONFIGURED, "code": KEYS_UNCONFIGURED_CODE}
                )
            elif tier is None:
                denial = JSONResponse(
                    status_code=401,
                    content={"detail": _KEY_MISSING, "code": KEY_REJECTED_CODE},
                    headers={"WWW-Authenticate": "ApiKey"},
                )
            elif tier == "demo":
                limited = auth.DEMO_REQUESTS.take(limits.visitor(Request(scope)))
                if limited == "visitor_daily":
                    denial = JSONResponse(
                        status_code=429,
                        content={"detail": _DEMO_LIMITED[limited], "code": VISITOR_DAILY_LIMIT_CODE},
                        headers={"Retry-After": str(_seconds_to_utc_midnight())},
                    )
                elif limited is not None:
                    denial = JSONResponse(
                        status_code=429, content={"detail": _DEMO_LIMITED[limited]}, headers={"Retry-After": "60"}
                    )
            if denial is not None:
                await denial(scope, receive, send_with_headers)
                return
        await self.app(scope, receive, send_with_headers)


def _valid_ip(raw: Optional[bytes]) -> Optional[str]:
    """The header's value as a normalised IP address, or ``None`` when it is not one."""
    if not raw or len(raw) > 45:
        return None
    try:
        return str(ipaddress.ip_address(raw.decode("ascii").strip()))
    except (UnicodeDecodeError, ValueError):
        return None


app = FastAPI(
    title="FinShield",
    version="0.1.0",
    description="Transaction risk assessment. Scores are produced by a deterministic rules engine.",
    lifespan=lifespan,
)

# Order, outermost first: CORS, then keys and headers, then body limits, then
# the app. Added in reverse. CORS outermost so every refusal (401, 413, 400)
# still carries the CORS headers the browser needs to read it; keys before body
# limits so a request without a key is never buffered.
app.add_middleware(_JsonDepthLimit)
app.add_middleware(_Security)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_origin_regex=_origin_regex,
    # The API uses no cookies, so cross-origin credentials are never needed. The
    # API key is an ordinary header, which CORS allows below.
    allow_credentials=False,
    # The client only reads and posts JSON.
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", auth.HEADER],
    # Browsers may cache a preflight for ten minutes.
    max_age=600,
    # The frontend reads the request id to attach it to its own error reports.
    expose_headers=[monitoring.REQUEST_ID_HEADER],
)
# Outermost of all: every response, refusals and CORS preflights included, carries
# a request id, and every log line written while handling it has the same id.
app.add_middleware(monitoring.RequestIdMiddleware)


@app.exception_handler(Exception)
async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Any error no route handled: logged in full on the server, and answered
    with a fixed sentence. No stack trace, exception text, path or setting ever
    reaches the client."""
    route = request.scope.get("route")
    request_id = request.scope.get(monitoring.SCOPE_KEY)
    monitoring.bind_request_id(request_id)
    monitoring.set_endpoint(getattr(route, "path", None) or "unknown")
    logger.error("Unhandled error on %s %s", request.method, getattr(route, "path", "unknown"), exc_info=exc)
    monitoring.capture_exception(exc)
    return JSONResponse(
        status_code=500,
        content={"detail": "Something went wrong on the server. The error has been logged."},
        headers={monitoring.REQUEST_ID_HEADER: request_id} if request_id else None,
    )


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Say where each problem is and why, never the rejected value.

    FastAPI's default response echoes every bad value. A ``NaN`` or half of a
    surrogate pair cannot be written as JSON, so echoing one turns a 422 into a
    500; and an oversized value would be sent straight back to the client.

    A body that is not valid JSON at all is a 400; valid JSON of the wrong shape
    is a 422.
    """
    errors = exc.errors()
    if any(error.get("type") == "json_invalid" for error in errors):
        return JSONResponse(status_code=400, content={"detail": "The request body is not valid JSON."})
    problems = [{"loc": list(error.get("loc", ())), "msg": error.get("msg", "")} for error in errors]
    return JSONResponse(status_code=422, content={"detail": problems})




# The routes, in the order they were registered before the split. Each router
# groups one area's endpoints; they are registered here one by one with the
# public ``app.add_api_route`` so the app's route list stays flat and in this order.
ROUTES = [
    (health.router, "GET", "/"),
    (health.router, "GET", "/health"),
    (transactions.router, "POST", "/analyze"),
    (messages.router, "POST", "/analyze-message"),
    (messages.router, "GET", "/reference"),
    (customers.router, "GET", "/users"),
    (transactions.router, "GET", "/transactions"),
    (transactions.router, "GET", "/transactions/{transaction_id}/neighborhood"),
    (transactions.router, "GET", "/transactions/{transaction_id}"),
    (transactions.router, "GET", "/audit/{transaction_id}"),
    (reviews.router, "POST", "/transactions/{transaction_id}/review"),
    (reviews.router, "GET", "/reviews"),
    (reviews.router, "GET", "/reviews/stats"),
    (cases.router, "GET", "/cases"),
    (cases.router, "GET", "/cases/{case_id}"),
    (cases.router, "POST", "/cases/{case_id}/summary"),
    (cases.router, "POST", "/cases/{case_id}/close"),
    (customers.router, "GET", "/customers/{user_id}/inbox"),
    (customers.router, "GET", "/confirmations"),
    (customers.router, "POST", "/confirmations/{confirmation_id}/answer"),
    (ask.router, "POST", "/ask"),
    (ask.router, "POST", "/ask/chat"),
    (reviews.router, "GET", "/shadow/summary"),
    (reviews.router, "GET", "/stats"),
]


def _register(router: APIRouter, method: str, path: str) -> None:
    route = next(r for r in router.routes if isinstance(r, APIRoute) and r.path == path and method in r.methods)
    app.add_api_route(
        route.path,
        route.endpoint,
        methods=list(route.methods),
        response_model=route.response_model,
        status_code=route.status_code,
        tags=route.tags,
        dependencies=route.dependencies,
        summary=route.summary,
        description=route.description,
        response_description=route.response_description,
        responses=route.responses,
        deprecated=route.deprecated,
        operation_id=route.operation_id,
        response_model_include=route.response_model_include,
        response_model_exclude=route.response_model_exclude,
        response_model_by_alias=route.response_model_by_alias,
        response_model_exclude_unset=route.response_model_exclude_unset,
        response_model_exclude_defaults=route.response_model_exclude_defaults,
        response_model_exclude_none=route.response_model_exclude_none,
        include_in_schema=route.include_in_schema,
        response_class=route.response_class,
        name=route.name,
        openapi_extra=route.openapi_extra,
        generate_unique_id_function=route.generate_unique_id_function,
        max_body_size=route.max_body_size,
        form_limits=route.form_limits,
    )


for _router, _method, _path in ROUTES:
    _register(_router, _method, _path)
