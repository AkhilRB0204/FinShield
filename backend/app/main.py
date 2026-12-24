"""FastAPI surface for FinShield.

Everything the API returns is display-facing, so this module is the mapping
layer: rule keys and category values are snake_case internally and are converted
to human labels here. ``is_fraud`` is evaluation ground truth and never appears
in a response — the request models reject it outright.

The routes depend on the ``TransactionRepository`` protocol, not on
``InMemoryRepository``, and the repository is supplied as a dependency so tests
and a future Postgres store can swap it.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import queue
import re
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Annotated, Any, Literal, Mapping, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from . import agent, cases, confirmations
from .ask import AskUnavailable
from .ask import answer as answer_question
from .detection import assess, category_label, compound_multiplier, transaction_subject
from . import auth, limits, llm
from .explainer import Explanation, explain, indicator_label
from .generator import CITIES, haversine_miles
from .message_detection import assess_message, message_subject
from .message_rules import MESSAGE_RULES
from .message_rules import REVIEW_THRESHOLD as MESSAGE_REVIEW_THRESHOLD
from . import memdebug, monitoring
from .lru import LockTable, LRUCache
from .audit import record_explanation
from .models import (
    Case,
    Confirmation,
    ConfirmationStatus,
    LabelSource,
    CaseStatus,
    CaseSummary,
    AuditRecord,
    Category,
    FraudFlag,
    Review,
    ReviewDecision,
    RiskAssessment,
    RiskLevel,
    Transaction,
    UserProfile,
)
from .registry_version import UNRELEASED, label_for
from .replay import Replay, replay
from .replay import rule_label as replay_rule_label
from .repository import InMemoryRepository, TransactionRepository
from .reviews import review_stats
from .sql_repository import SqliteRepository
from .rules import MAX_SCORE, UNCORROBORATED_MAX_SCORE, RuleConfig
from .scoring import score_cap
from .shadow import DEFAULT_EXAMPLES, MAX_EXAMPLES, SHADOW_ENV, ShadowSetting, ShadowSummary, shadow_from_env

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
}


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
        scope.setdefault("state", {})["api_key_tier"] = tier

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
                if limited is not None:
                    denial = JSONResponse(
                        status_code=429, content={"detail": _DEMO_LIMITED[limited]}, headers={"Retry-After": "60"}
                    )
            if denial is not None:
                await denial(scope, receive, send_with_headers)
                return
        await self.app(scope, receive, send_with_headers)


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


@lru_cache(maxsize=1)
def _default_repository() -> TransactionRepository:
    """The store chosen by ``STORAGE``: ``sqlite`` (the default) keeps the data in
    SQL tables; ``memory`` keeps it in Python lists and dicts. Both hold the same
    generated dataset and return the same results. ``SQLITE_PATH`` optionally
    puts the SQLite database in a file instead of memory: the first start builds
    it, and later starts open it as it is, so reviews and the audit trail survive
    a restart and a rule change."""
    storage = os.environ.get("STORAGE", "sqlite").strip().lower()
    # DEMO_TRANSFERS=1 adds account-to-account transfers and mule episodes to the demo
    # data (off by default, so the served dataset and its scores are unchanged).
    generated = {"transfers": os.environ.get("DEMO_TRANSFERS", "").strip().lower() in ("1", "true", "yes")}
    if storage == "memory":
        return InMemoryRepository.from_generated(**generated)
    if storage == "sqlite":
        return SqliteRepository.from_generated(path=os.environ.get("SQLITE_PATH", ":memory:"), **generated)
    raise RuntimeError(f"Unknown STORAGE {storage!r}: use 'sqlite' or 'memory'.")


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


def get_repository() -> TransactionRepository:
    """Dependency override point: tests and other stores replace this."""
    return _default_repository()


@lru_cache(maxsize=1)
def _default_shadow() -> ShadowSetting:
    """Shadow mode from ``SHADOW_REGISTRY``: off by default."""
    return shadow_from_env()


def get_shadow() -> ShadowSetting:
    """Dependency override point for shadow mode, like ``get_repository``."""
    return _default_shadow()


def _shadow_check(shadow: ShadowSetting, repo: TransactionRepository, txn, profile, history, assessment) -> None:
    """Shadow a live check after it is scored. Never raises: shadow mode cannot
    change or fail a live answer."""
    if shadow.mode is None:
        return
    try:
        shadow.mode.observe(txn, profile, history, assessment, repo.review_threshold, repo.registry_version.version_id)
    except Exception:
        logger.exception("Shadow scoring failed; the live answer is unaffected.")


# --- Views ---------------------------------------------------------------------
#
# Reader-facing shapes. No snake_case identifiers, no ground truth.


class IndicatorView(BaseModel):
    indicator: str
    severity: float
    weight: float
    points: float
    detail: str

    @classmethod
    def of(cls, flag: FraudFlag, rules: Mapping[str, RuleConfig]) -> "IndicatorView":
        """``rules`` is the registry the flag came from, for its label."""
        return cls(
            indicator=indicator_label(flag.rule, rules),
            severity=flag.severity,
            weight=flag.weight,
            points=flag.points,
            detail=flag.detail,
        )


class ScoreBreakdown(BaseModel):
    """How the indicator points become the score, so the client can draw the
    decomposition without recomputing anything. Uses the same compound and cap
    rules as ``detection.assess``."""

    indicator_points: float
    compound_multiplier: float
    # Points added by the compound multiplier; 0 when fewer than the minimum fire.
    compound_bonus: float
    # indicator_points * compound_multiplier, before the cap.
    uncapped_score: float
    # The most this assessment may score: MAX_SCORE, or less when no corroborating
    # signal fired. ``capped`` is whether the cap took effect.
    cap: float
    capped: bool
    # Why a cap below the maximum applies, for display; None otherwise.
    cap_reason: Optional[str] = None
    # The full length of the score scale, for drawing the bar.
    max_score: float
    review_threshold: float

    @classmethod
    def of(
        cls, assessment: RiskAssessment, review_threshold: float, rules: Optional[Mapping[str, RuleConfig]] = None
    ) -> "ScoreBreakdown":
        points = sum(f.points for f in assessment.flags)
        multiplier = compound_multiplier(len(assessment.flags))
        uncapped = points * multiplier
        cap = score_cap(assessment.flags, rules)
        return cls(
            indicator_points=points,
            compound_multiplier=multiplier,
            compound_bonus=uncapped - points,
            uncapped_score=uncapped,
            cap=cap,
            capped=uncapped > cap,
            cap_reason=(
                f"Held at {UNCORROBORATED_MAX_SCORE:g} because only the purchase itself stands out: "
                "a higher score needs another signal, such as an unusual place, hour or pace."
                if cap < MAX_SCORE and uncapped > cap
                else None
            ),
            max_score=MAX_SCORE,
            review_threshold=review_threshold,
        )


def not_triggered(assessment: RiskAssessment, rules: Mapping[str, RuleConfig]) -> list[str]:
    """Labels of the rules that were checked and did not fire, in registry order."""
    fired = {f.rule for f in assessment.flags}
    return [indicator_label(rule, rules) for rule in rules if rule not in fired]


class AssessmentView(BaseModel):
    transaction_id: str
    risk_score: float
    risk_level: RiskLevel
    flagged_for_review: bool
    indicators: list[IndicatorView]
    indicators_not_triggered: list[str]
    breakdown: ScoreBreakdown

    @classmethod
    def of(
        cls, assessment: RiskAssessment, review_threshold: float, rules: Mapping[str, RuleConfig]
    ) -> "AssessmentView":
        return cls(
            transaction_id=assessment.transaction_id,
            risk_score=assessment.risk_score,
            risk_level=assessment.risk_level,
            flagged_for_review=assessment.risk_score >= review_threshold,
            indicators=[IndicatorView.of(f, rules) for f in assessment.flags],
            indicators_not_triggered=not_triggered(assessment, rules),
            breakdown=ScoreBreakdown.of(assessment, review_threshold, rules),
        )


class TransactionView(BaseModel):
    transaction_id: str
    user_id: str
    amount: float
    merchant: str
    # Human label: the underlying category value is snake_case.
    category: str
    timestamp: datetime
    city: str
    state: str
    risk_score: float
    risk_level: RiskLevel
    flagged_for_review: bool
    indicator_count: int
    # Label of the indicator that contributed the most points; None when none fired.
    top_indicator: Optional[str] = None

    @classmethod
    def of(
        cls, txn: Transaction, assessment: RiskAssessment, review_threshold: float
    ) -> "TransactionView":
        return cls(
            transaction_id=txn.transaction_id,
            user_id=txn.user_id,
            amount=txn.amount,
            merchant=txn.merchant,
            category=category_label(txn.category),
            timestamp=txn.timestamp,
            city=txn.city,
            state=txn.state,
            risk_score=assessment.risk_score,
            risk_level=assessment.risk_level,
            flagged_for_review=assessment.risk_score >= review_threshold,
            indicator_count=len(assessment.flags),
            # Flags arrive most points first (see ``detection.assess``).
            top_indicator=indicator_label(assessment.flags[0].rule) if assessment.flags else None,
        )


# Where an explanation came from: "model", or why the deterministic fallback was
# used ("no_indicators", "no_api_key", "model_unavailable"). An enum like
# ``risk_level``: the client maps it to display text through a fixed lookup.
ExplanationSource = Literal[
    "model",
    "no_indicators",
    "no_api_key",
    "model_unavailable",
    "schema_invalid",
    "unfired_indicator",
    "action_mismatch",
    "model_rejected",
    "contradicts_assessment",
    "rate_limited",
    "key_required",
]


class ExplanationParts(BaseModel):
    """The structured fields an explanation is built from. ``explanation`` is
    their plain-text form. Indicators are labels, never rule ids."""

    summary: str
    indicators_mentioned: list[str]
    caveats: list[str]

    @classmethod
    def of(cls, written: Explanation) -> "ExplanationParts":
        return cls(summary=written.summary, indicators_mentioned=written.indicators_mentioned, caveats=written.caveats)


def explanation_source(written: Explanation) -> ExplanationSource:
    return "model" if written.source == "model" else written.fallback_reason or "model_unavailable"


# Model-written explanations of stored transactions, keyed by transaction and by
# the provider and model that wrote them. Stored assessments never change, so an
# explanation written once can be served again without another model call.
# Fallbacks are not kept: the next request should get a chance at the model.
# Model-written explanations of stored transactions, least recently used
# evicted first once full (the old cache emptied itself at the limit).
_EXPLANATION_CACHE_MAX = 10_000
_EXPLANATION_CACHE: LRUCache = LRUCache(_EXPLANATION_CACHE_MAX)

# One lock per cache key, so readers who open the same transaction at the same
# moment wait for the first explanation instead of each calling the model.
# Bounded too; a lock that is held is never evicted.
_EXPLANATION_LOCKS_MAX = 1_024
_EXPLANATION_LOCKS = LockTable(_EXPLANATION_LOCKS_MAX)


def _explanation_lock(key: tuple[str, str, str]) -> threading.Lock:
    return _EXPLANATION_LOCKS.lock_for(key)


def _explain(
    http_request: Request,
    subject: Any,
    assessment: RiskAssessment,
    rules: Any,
    cache_id: Optional[str] = None,
) -> Explanation:
    """``explain``, with the cache for stored transactions and the demo's model
    budget. A budget is only spent when the model would actually be called."""
    key = (cache_id, llm.provider(), llm.model_name()) if cache_id else None
    if key is None:
        return _explain_now(http_request, subject, assessment, rules)
    if key in _EXPLANATION_CACHE:
        return _EXPLANATION_CACHE[key]

    with _explanation_lock(key):
        if key in _EXPLANATION_CACHE:  # written while this request waited
            return _EXPLANATION_CACHE[key]
        written = _explain_now(http_request, subject, assessment, rules)
        if written.source == "model":
            _EXPLANATION_CACHE[key] = written
    return written


def _explain_now(http_request: Request, subject: Any, assessment: RiskAssessment, rules: Any) -> Explanation:
    """Only a request with an API key can reach the model: public read-only
    routes (a transaction's detail page) get the template without one."""
    if assessment.flags and llm.is_configured():
        if getattr(http_request.state, "api_key_tier", None) is None:
            return explain(subject, assessment, rules, allow_model=False, denied_reason="key_required")
        if limits.EXPLANATIONS.take(limits.visitor(http_request)) is not None:
            return explain(subject, assessment, rules, allow_model=False)
    return explain(subject, assessment, rules)


class ReviewView(BaseModel):
    """The current analyst decision. ``decision`` is an enum value the client maps
    to display text; ``note`` is analyst-written text, to be rendered as text only."""

    transaction_id: str
    decision: ReviewDecision
    note: str
    reviewed_at: datetime
    # Who gave the label: "analyst" or "customer". An enum value; the client maps it.
    source: LabelSource = "analyst"

    @classmethod
    def of(cls, review: Review) -> "ReviewView":
        return cls(**review.model_dump())


class RulesVersionView(BaseModel):
    """Which rules made this decision, and whether the current rules agree.
    Labels come from the rules changelog; "unreleased" when it has none."""

    scored_with: str
    scored_with_id: str
    current: str
    current_id: str
    # Whether re-scoring with the current rules gives a different decision.
    rescored_differently: bool
    # The current rules' decision, exactly as computed.
    current_risk_score: float
    current_risk_level: RiskLevel
    current_flagged_for_review: bool


class ConfirmationView(BaseModel):
    """A simulated customer confirmation, as analysts see it: no token. ``status``
    is an enum value; ``status_label`` is its display text."""

    confirmation_id: str
    transaction_id: str
    user_id: str
    message: str
    status: ConfirmationStatus
    status_label: str
    created_at: datetime
    expires_at: datetime
    answered_at: Optional[datetime] = None
    # Expired, or the customer said it wasn't them: an analyst should look.
    needs_follow_up: bool

    @classmethod
    def of(cls, c: Confirmation) -> "ConfirmationView":
        return cls(
            **c.model_dump(),
            status_label=confirmations.STATUS_LABELS[c.status],
            needs_follow_up=confirmations.needs_follow_up(c),
        )


class TransactionDetail(TransactionView):
    indicators: list[IndicatorView]
    # Labels of the rules that were checked and did not fire, in registry order.
    indicators_not_triggered: list[str]
    breakdown: ScoreBreakdown
    explanation: Optional[str] = None
    action: Optional[str] = None
    explanation_source: Optional[ExplanationSource] = None
    explanation_parts: Optional[ExplanationParts] = None
    # The analyst's current decision, if any. Never shown to the model.
    review: Optional[ReviewView] = None
    # The customer's answer to a simulated confirmation, stored as a label, and
    # the confirmation itself. Never shown to the model.
    customer_label: Optional[ReviewView] = None
    confirmation: Optional[ConfirmationView] = None
    # The registry version of the recorded decision, and a replay with today's rules.
    rules_version: Optional[RulesVersionView] = None


class AuditIndicatorView(BaseModel):
    indicator: str
    severity: float
    weight: float
    points: float
    detail: str


class AuditRecordView(BaseModel):
    sequence: int
    recorded_at: datetime
    rules_version: str
    rules_version_id: str
    review_threshold: float
    risk_score: float
    risk_level: RiskLevel
    flagged_for_review: bool
    indicators: list[AuditIndicatorView]
    # "model" or "template"; null when the decision was recorded without an explanation.
    explanation_source: Optional[Literal["model", "template"]] = None

    @classmethod
    def of(cls, record: AuditRecord) -> "AuditRecordView":
        return cls(
            sequence=record.sequence,
            recorded_at=record.recorded_at,
            rules_version=_version_label(record.registry_version, record.registry_label),
            rules_version_id=record.registry_version,
            review_threshold=record.review_threshold,
            risk_score=record.risk_score,
            risk_level=record.risk_level,
            flagged_for_review=record.flagged_for_review,
            indicators=[
                AuditIndicatorView(
                    indicator=replay_rule_label(f.rule), severity=f.severity, weight=f.weight, points=f.points, detail=f.detail
                )
                for f in record.flags
            ],
            explanation_source=record.explanation_source,
        )


class IndicatorComparisonView(BaseModel):
    indicator: str
    status: Literal["unchanged", "changed", "now fires", "no longer fires"]
    original_points: Optional[float]
    current_points: Optional[float]
    original_weight: Optional[float]
    current_weight: Optional[float]
    original_severity: Optional[float]
    current_severity: Optional[float]


class RegistryChangeView(BaseModel):
    # The indicator the setting belongs to; null for a setting outside the rules.
    indicator: Optional[str]
    setting: str
    before: str
    after: str


class ReplayView(BaseModel):
    original: AuditRecordView
    current_rules_version: str
    current_rules_version_id: str
    current_risk_score: float
    current_risk_level: RiskLevel
    current_flagged_for_review: bool
    score_changed: bool
    level_changed: bool
    flagged_changed: bool
    differs: bool
    indicators: list[IndicatorComparisonView]
    # Null when the store kept no copy of the original registry version.
    registry_changes: Optional[list[RegistryChangeView]]
    summary: str

    @classmethod
    def of(cls, result: Replay) -> "ReplayView":
        return cls(
            original=AuditRecordView.of(result.original),
            current_rules_version=result.current_version.label,
            current_rules_version_id=result.current_version.version_id,
            current_risk_score=result.current.risk_score,
            current_risk_level=result.current.risk_level,
            current_flagged_for_review=result.current_flagged,
            score_changed=result.score_changed,
            level_changed=result.level_changed,
            flagged_changed=result.flagged_changed,
            differs=result.differs,
            indicators=[
                IndicatorComparisonView(indicator=replay_rule_label(i.rule), **{k: v for k, v in i.__dict__.items() if k != "rule"})
                for i in result.indicators
            ],
            registry_changes=None if result.registry_changes is None else [
                RegistryChangeView(
                    indicator=replay_rule_label(c.rule) if c.rule else None, setting=c.setting, before=c.before, after=c.after
                )
                for c in result.registry_changes
            ],
            summary=result.explain_difference(),
        )


class AuditView(BaseModel):
    transaction_id: str
    # Oldest first. The first record is the original decision.
    records: list[AuditRecordView]
    # The original decision re-scored with the current rules.
    replay: ReplayView


def _version_label(version_id: str, recorded_label: str) -> str:
    label = label_for(version_id)
    return recorded_label if label == UNRELEASED else label


class CustomerView(BaseModel):
    user_id: str
    home_city: str
    home_state: str
    average_amount: float
    typical_categories: list[str]
    active_hours: str
    transaction_count: int

    @classmethod
    def of(cls, profile: UserProfile, transaction_count: int) -> "CustomerView":
        return cls(
            user_id=profile.user_id,
            home_city=profile.home_city,
            home_state=profile.home_state,
            average_amount=profile.avg_amount,
            typical_categories=[category_label(c) for c in profile.typical_categories],
            active_hours=f"{profile.active_hour_start:02d}:00-{profile.active_hour_end:02d}:59",
            transaction_count=transaction_count,
        )


class CategoryStat(BaseModel):
    category: str
    count: int
    total_amount: float


class IndicatorStat(BaseModel):
    indicator: str
    count: int


class Stats(BaseModel):
    total_transactions: int
    total_amount: float
    total_customers: int
    flagged_for_review: int
    flagged_rate: float
    risk_levels: dict[RiskLevel, int]
    by_category: list[CategoryStat]
    indicators_triggered: list[IndicatorStat]


class CategoryOption(BaseModel):
    # ``value`` is the snake_case enum value to submit; it is never displayed.
    value: Category
    label: str


class CityOption(BaseModel):
    city: str
    state: str
    latitude: float
    longitude: float


class Reference(BaseModel):
    categories: list[CategoryOption]
    cities: list[CityOption]


def _encodable(text: str) -> str:
    """Refuse text that cannot be written as UTF-8, such as half of an emoji's
    surrogate pair sent as a JSON escape. It would otherwise fail later, when a
    rule or the response tries to encode it."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("contains a character that is not valid text") from None
    return text


Text = Annotated[str, AfterValidator(_encodable)]


# How far ahead of now a transaction's time may be. Allows for clock skew and
# time zones, but not for a transaction that has not happened yet.
MAX_FUTURE = timedelta(days=1)
# A transaction placed in a city FinShield knows must have coordinates this close
# to it, so an explanation never measures a city's distance from itself.
KNOWN_CITY_RADIUS_MILES = 50.0
KNOWN_CITIES = {(city.casefold(), state.casefold()): (lat, lon) for city, state, lat, lon in CITIES}
MAX_AMOUNT = 1_000_000


class AnalyzeRequest(BaseModel):
    """A transaction to score. ``is_fraud`` is deliberately absent and rejected.

    Numbers must be finite (Python's JSON parser accepts ``NaN`` and
    ``Infinity``) and coordinates must be on Earth: a score built from anything
    else would be meaningless.

    Timestamps are naive UTC. One sent with an offset ("Z", "-05:00") is converted
    to UTC and the offset dropped; one without an offset is taken to be UTC. A time
    more than a day in the future is refused.

    Coordinates may be left out for a city FinShield knows, and are then taken
    from it. When they are given for a known city, they must be within
    ``KNOWN_CITY_RADIUS_MILES`` of it.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    user_id: Text = Field(max_length=64)
    amount: float = Field(gt=0, le=MAX_AMOUNT)
    merchant: Text = Field(max_length=200)
    category: Category
    timestamp: datetime = Field(
        description=(
            "When the transaction happened. FinShield works in naive UTC: a time with an offset "
            "(\"Z\" or \"-05:00\") is converted to UTC and the offset dropped; a time without "
            "one is taken to be UTC already."
        )
    )
    city: Text = Field(max_length=100)
    state: Text = Field(max_length=100)
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    transaction_id: Text = Field("unassigned", max_length=64)

    @field_validator("merchant", "city", "state")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("timestamp")
    @classmethod
    def _naive_utc(cls, value: datetime) -> datetime:
        # Stored history is naive and read as UTC, so every incoming time is made
        # naive UTC here, at the boundary, before it is compared with that history.
        if value.tzinfo is not None:
            try:
                value = value.astimezone(timezone.utc).replace(tzinfo=None)
            except OverflowError:  # e.g. 0001-01-01T00:00:00+05:00 falls before year 1 in UTC
                raise ValueError("is out of range once converted to UTC") from None
        if value > datetime.now(timezone.utc).replace(tzinfo=None) + MAX_FUTURE:
            raise ValueError("is more than a day in the future")
        return value

    @model_validator(mode="after")
    def _coordinates_match_city(self) -> "AnalyzeRequest":
        known = KNOWN_CITIES.get((self.city.casefold(), self.state.casefold()))
        if self.latitude is None or self.longitude is None:
            if self.latitude is not None or self.longitude is not None:
                raise ValueError("give both latitude and longitude, or neither")
            if known is None:
                raise ValueError("give latitude and longitude, or a city FinShield knows")
            self.latitude, self.longitude = known
            return self
        if known is not None:
            distance = haversine_miles(known[0], known[1], self.latitude, self.longitude)
            if distance > KNOWN_CITY_RADIUS_MILES:
                raise ValueError(
                    f"the coordinates are {distance:,.0f} miles from {self.city}, {self.state}; give "
                    f"coordinates within {KNOWN_CITY_RADIUS_MILES:g} miles of it, or leave them out"
                )
        return self


MAX_REVIEW_NOTE = 1000


class ReviewRequest(BaseModel):
    """An analyst's decision on a flagged transaction, with an optional note."""

    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecision
    note: Text = Field("", max_length=MAX_REVIEW_NOTE)

    @field_validator("note")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip()


class ReviewGroupView(BaseModel):
    # Labels of the indicators that fired, in registry order.
    indicators: list[str]
    count: int


class ReviewStatsView(BaseModel):
    reviewed: int
    confirmed: int
    false_positives: int
    # confirmed / reviewed; null when nothing has been reviewed.
    precision: Optional[float]
    false_positives_by_indicators: list[ReviewGroupView]
    # Precision by who gave the label. ``source`` is an enum value the client maps.
    by_source: list["SourceStatsView"] = []


class SourceStatsView(BaseModel):
    source: LabelSource
    labelled: int
    confirmed: int
    false_positives: int
    precision: Optional[float]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Room for a pasted message (up to 20,000 characters, as on /analyze-message) and a question.
    question: Text = Field(min_length=1, max_length=21_000)


class ToolArgumentView(BaseModel):
    name: str
    value: str


class ToolCallView(BaseModel):
    """One lookup the answer was built from, labelled for display."""

    tool: str
    arguments: list[ToolArgumentView]


class AskResponse(BaseModel):
    # Model output with citations removed; render as text only.
    answer: str
    # Ids of the transactions the answer cites, in order of first citation. Each
    # appeared in a tool result for this question.
    transaction_ids: list[str]
    # The same transactions, for linking.
    transactions: list[TransactionView]
    checked: list[ToolCallView]


class AnalyzeResponse(BaseModel):
    assessment: AssessmentView
    explanation: Optional[str] = None
    action: Optional[str] = None
    explanation_source: Optional[ExplanationSource] = None
    explanation_parts: Optional[ExplanationParts] = None


# --- Routes --------------------------------------------------------------------


@app.get("/")
def root() -> dict[str, str]:
    """What this service is, for anyone who opens the API's address in a browser."""
    return {"service": app.title, "version": app.version, "docs": "/docs"}


@app.get("/health")
def health(request: Request) -> JSONResponse:
    """For an external uptime monitor: checks that the store answers and reports
    what is deployed. 200 when healthy, 503 when the store fails. Reads nothing
    personal, calls no model and needs no key."""
    from .message_eval import registry_hash
    from .registry_version import current_version

    store_ok, decisions_made_with = True, None
    try:
        factory = request.app.dependency_overrides.get(get_repository, get_repository)
        repo = factory()
        repo.list_transactions(limit=1)
        decisions_made_with = repo.registry_version.version_id
    except Exception as exc:  # noqa: BLE001 - reported as a failed check, logged without its message
        store_ok = False
        logger.error("Health check: the store did not answer", exc_info=exc)
    live = current_version()
    commit = os.environ.get("RENDER_GIT_COMMIT") or os.environ.get("GIT_COMMIT") or None
    body = {
        "status": "ok" if store_ok else "degraded",
        "checks": {"store": "ok" if store_ok else "failed"},
        "version": {
            "app": app.version,
            "commit": commit[:12] if commit else None,
            "transaction_rules": live.version_id,
            "transaction_rules_label": live.label,
            "store_decisions_made_with": decisions_made_with,
            "message_rules": registry_hash(MESSAGE_RULES),
            "sqlite": sqlite3.sqlite_version,
        },
        "error_tracking": "on" if monitoring.error_tracking_active() else "off",
    }
    return JSONResponse(status_code=200 if store_ok else 503, content=body)


@app.post("/analyze", response_model=AnalyzeResponse)
def analyze(
    request: AnalyzeRequest,
    http_request: Request,
    explanation: bool = Query(True, description="Include a plain-English explanation."),
    repo: TransactionRepository = Depends(get_repository),
    shadow: ShadowSetting = Depends(get_shadow),
) -> AnalyzeResponse:
    """Score one transaction against the customer's profile and prior activity.

    Scoring is deterministic and happens before any explanation is requested, so
    the response is identical whether or not an explanation is included. In
    shadow mode the proposed rules score it too, afterwards; that score is kept
    for the shadow summary and never returned here.
    """
    profile = repo.get_profile(request.user_id)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"No customer profile for '{request.user_id}'")

    txn = Transaction(**request.model_dump())
    history = repo.get_user_transactions(request.user_id)
    assessment = assess(txn, profile, history)
    view = AssessmentView.of(assessment, repo.review_threshold, repo.rules)
    _shadow_check(shadow, repo, txn, profile, history, assessment)
    if not explanation:
        return AnalyzeResponse(assessment=view)

    written = _explain(http_request, transaction_subject(txn, repo.review_threshold), assessment, repo.rules)
    return AnalyzeResponse(
        assessment=view,
        explanation=written.explanation,
        action=written.action,
        explanation_source=explanation_source(written),
        explanation_parts=ExplanationParts.of(written),
    )


class AnalyzeMessageRequest(BaseModel):
    """A message to screen: raw text, optionally opening with From, Reply-To and
    Subject header lines."""

    model_config = ConfigDict(extra="forbid")

    text: Text = Field(min_length=1, max_length=20_000)


@app.post("/analyze-message", response_model=AnalyzeResponse)
def analyze_message(
    request: AnalyzeMessageRequest,
    http_request: Request,
    explanation: bool = Query(True, description="Include a plain-English explanation."),
) -> AnalyzeResponse:
    """Score one message with the message rules. The response has the same shape
    as ``/analyze``: the same scoring, breakdown and explainer, with the message
    registry in place of the transaction registry."""
    assessment = assess_message(request.text)
    view = AssessmentView.of(assessment, MESSAGE_REVIEW_THRESHOLD, MESSAGE_RULES)
    if not explanation:
        return AnalyzeResponse(assessment=view)

    written = _explain(http_request, message_subject(request.text, MESSAGE_REVIEW_THRESHOLD), assessment, MESSAGE_RULES)
    return AnalyzeResponse(
        assessment=view,
        explanation=written.explanation,
        action=written.action,
        explanation_source=explanation_source(written),
        explanation_parts=ExplanationParts.of(written),
    )


@app.get("/reference", response_model=Reference)
def reference() -> Reference:
    """Choices for the analyze form, so the client keeps no copy of either list."""
    return Reference(
        categories=[CategoryOption(value=c.value, label=category_label(c)) for c in Category],
        cities=[
            CityOption(city=city, state=state, latitude=lat, longitude=lon)
            for city, state, lat, lon in CITIES
        ],
    )


@app.get("/users", response_model=list[CustomerView])
def list_users(repo: TransactionRepository = Depends(get_repository)) -> list[CustomerView]:
    return [
        CustomerView.of(profile, len(repo.get_user_transactions(profile.user_id)))
        for profile in repo.list_profiles()
    ]


@app.get("/transactions", response_model=list[TransactionView])
def list_transactions(
    user_id: Optional[str] = None,
    flagged_only: bool = False,
    limit: int = Query(100, ge=1, le=1000),
    order: Literal["newest", "risk"] = Query(
        "newest", description="'newest' first, or highest 'risk' score first."
    ),
    repo: TransactionRepository = Depends(get_repository),
) -> list[TransactionView]:
    """Transactions newest first, or highest risk score first, optionally narrowed
    to one customer or to those flagged for review."""
    if user_id is not None and repo.get_profile(user_id) is None:
        raise HTTPException(status_code=404, detail=f"No customer profile for '{user_id}'")

    # Ordering by risk needs every match before the limit applies.
    fetch_limit = None if order == "risk" else limit
    views = []
    for txn in repo.list_transactions(user_id=user_id, flagged_only=flagged_only, limit=fetch_limit):
        assessment = repo.get_assessment(txn.transaction_id)
        if assessment is None:
            continue
        views.append(TransactionView.of(txn, assessment, repo.review_threshold))
    if order == "risk":
        # Ties break on id so the order is the same on every request.
        views.sort(key=lambda v: (-v.risk_score, v.transaction_id))
        views = views[:limit]
    return views


@app.get("/transactions/{transaction_id}/neighborhood")
def transaction_neighborhood(
    transaction_id: str = Path(..., max_length=64),
    repo: TransactionRepository = Depends(get_repository),
) -> dict:
    """The accounts around a transaction in the 7 days before it: who else paid the
    same payee and who else the customer paid. Uses only earlier transactions. Read-only;
    it changes no score."""
    from .graph import neighborhood

    result = neighborhood(repo, transaction_id)
    if result is None:
        raise HTTPException(status_code=404, detail="No such transaction.")
    return result


@app.get("/transactions/{transaction_id}", response_model=TransactionDetail)
def get_transaction(
    transaction_id: str,
    http_request: Request,
    explanation: bool = Query(True, description="Include a plain-English explanation."),
    repo: TransactionRepository = Depends(get_repository),
) -> TransactionDetail:
    """One transaction with its full score decomposition. The explanation is
    written after scoring and never affects it; pass ``explanation=false`` to skip
    it and answer without waiting on the model."""
    txn = repo.get_transaction(transaction_id)
    assessment = repo.get_assessment(transaction_id) if txn is not None else None
    if txn is None or assessment is None:
        raise HTTPException(status_code=404, detail=f"No transaction '{transaction_id}'")

    base = TransactionView.of(txn, assessment, repo.review_threshold)
    detail = TransactionDetail(
        **base.model_dump(),
        indicators=[IndicatorView.of(f, repo.rules) for f in assessment.flags],
        indicators_not_triggered=not_triggered(assessment, repo.rules),
        breakdown=ScoreBreakdown.of(assessment, repo.review_threshold, repo.rules),
    )
    if explanation:
        written = _explain(
            http_request,
            transaction_subject(txn, repo.review_threshold),
            assessment,
            repo.rules,
            cache_id=transaction_id,
        )
        detail.explanation = written.explanation
        detail.action = written.action
        detail.explanation_source = explanation_source(written)
        detail.explanation_parts = ExplanationParts.of(written)
        record_explanation(repo, assessment, "model" if written.source == "model" else "template")
    # Read after the explanation, which never sees it, so it is as fresh as possible.
    review = repo.get_review(transaction_id)
    detail.review = ReviewView.of(review) if review is not None else None
    confirmations.ensure_confirmations(repo)
    customer = repo.get_review(transaction_id, "customer")
    detail.customer_label = ReviewView.of(customer) if customer is not None else None
    confirmation = repo.get_confirmation(confirmations.confirmation_id_for(transaction_id))
    detail.confirmation = ConfirmationView.of(confirmation) if confirmation is not None else None

    trail = repo.list_audit(transaction_id)
    if trail:
        result = replay(trail[0], repo)
        detail.rules_version = RulesVersionView(
            scored_with=_version_label(trail[0].registry_version, trail[0].registry_label),
            scored_with_id=trail[0].registry_version,
            current=result.current_version.label,
            current_id=result.current_version.version_id,
            rescored_differently=result.differs,
            current_risk_score=result.current.risk_score,
            current_risk_level=result.current.risk_level,
            current_flagged_for_review=result.current_flagged,
        )
    return detail


@app.get("/audit/{transaction_id}", response_model=AuditView)
def get_audit(transaction_id: str, repo: TransactionRepository = Depends(get_repository)) -> AuditView:
    """A transaction's audit trail, oldest first, and its original decision
    re-scored with the current rules. Read-only: audit records are append-only,
    and no route changes or removes one."""
    trail = repo.list_audit(transaction_id) if repo.get_transaction(transaction_id) is not None else []
    if not trail:
        raise HTTPException(status_code=404, detail=f"No recorded decision for transaction '{transaction_id}'")
    return AuditView(
        transaction_id=transaction_id,
        records=[AuditRecordView.of(r) for r in trail],
        replay=ReplayView.of(replay(trail[0], repo)),
    )


_REVIEW_LIMITED = {
    "visitor": "You've saved several reviews in the last minute. Try again shortly.",
    "daily": "The demo has used today's review budget. Reviews will be available again tomorrow.",
}


@app.post("/transactions/{transaction_id}/review", response_model=ReviewView)
def review_transaction(
    transaction_id: str,
    request: ReviewRequest,
    http_request: Request,
    repo: TransactionRepository = Depends(get_repository),
) -> ReviewView:
    """Record an analyst's decision on a transaction flagged for review,
    replacing any earlier decision. The score and indicators never change."""
    if repo.get_transaction(transaction_id) is None:
        raise HTTPException(status_code=404, detail=f"No transaction '{transaction_id}'")
    if not repo.is_flagged(transaction_id):
        raise HTTPException(status_code=409, detail="Only transactions flagged for review can be reviewed.")
    denied = limits.REVIEWS.take(limits.visitor(http_request))
    if denied is not None:
        raise HTTPException(status_code=429, detail=_REVIEW_LIMITED[denied], headers={"Retry-After": "60"})
    review = Review(
        transaction_id=transaction_id,
        decision=request.decision,
        note=request.note,
        reviewed_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    return ReviewView.of(repo.save_review(review))


@app.get("/reviews", response_model=list[ReviewView])
def list_reviews(repo: TransactionRepository = Depends(get_repository)) -> list[ReviewView]:
    """Every current review, most recent first: the export the tuning agent reads
    (``python -m app.tuning_agent --reviews FILE``)."""
    return [ReviewView.of(r) for r in repo.list_reviews()]


@app.get("/reviews/stats", response_model=ReviewStatsView)
def get_review_stats(repo: TransactionRepository = Depends(get_repository)) -> ReviewStatsView:
    """How many flags were reviewed, the share confirmed, and the false positives
    grouped by which indicators fired. Computed on every request: reviews change."""
    result = review_stats(repo.list_reviews(), repo.get_assessment, repo.rules)
    return ReviewStatsView(
        reviewed=result.reviewed,
        confirmed=result.confirmed,
        false_positives=result.false_positives,
        precision=result.precision,
        false_positives_by_indicators=[
            ReviewGroupView(indicators=[indicator_label(rule, repo.rules) for rule in group], count=count)
            for group, count in result.false_positives_by_rules
        ],
        by_source=[SourceStatsView(**vars(b)) for b in result.by_source],
    )


# --- Case investigation ------------------------------------------------------------------


class CaseIndicatorView(IndicatorView):
    # How a case summary cites this indicator: "Indicator 2".
    reference: str


class CaseTimelineEntry(TransactionView):
    # Whether the transaction is one of the case's flagged transactions.
    in_case: bool
    # How a case summary cites it: "Transaction 000123".
    reference: str
    # Numbered across the case for transactions in it; empty for the others.
    indicators: list[CaseIndicatorView]


class CaseSummaryView(BaseModel):
    """The narrative. Citations read "[Transaction 000123]" or "[Indicator 2]"
    and refer to ``reference`` on the timeline. Never sent anywhere automatically."""

    text: str
    source: Literal["model", "template", "analyst"]
    fallback_reason: Optional[str] = None
    approved: bool
    updated_at: datetime


class CaseView(BaseModel):
    case_id: str
    # Display text: "Case 003709".
    label: str
    user_id: str
    # ``status`` is an enum value; ``status_label`` is its display text.
    status: CaseStatus
    status_label: str
    transaction_count: int
    first_activity_at: datetime
    last_activity_at: datetime
    highest_risk_score: float
    summary_approved: bool
    # A customer said a transaction in the case was not theirs.
    escalated: bool = False

    @classmethod
    def of(cls, case: Case, repo: TransactionRepository) -> "CaseView":
        scores = [a.risk_score for a in map(repo.get_assessment, case.transaction_ids) if a is not None]
        return cls(
            case_id=case.case_id,
            label=cases.case_label(case.case_id),
            user_id=case.user_id,
            status=case.status,
            status_label=cases.STATUS_LABELS[case.status],
            transaction_count=len(case.transaction_ids),
            first_activity_at=case.first_activity_at,
            last_activity_at=case.last_activity_at,
            highest_risk_score=max(scores, default=0.0),
            summary_approved=case.summary is not None and case.summary.approved,
            escalated=case.escalated_at is not None,
        )


class CaseDetail(CaseView):
    window_hours: float
    # The customer's transactions from one window before the case to one window
    # after it, oldest first.
    timeline: list[CaseTimelineEntry]
    # The customer's normal behaviour, for comparison.
    profile: CustomerView
    # Labels on transactions on the timeline: analyst reviews and customer answers.
    reviews: list[ReviewView]
    # Simulated customer confirmations for the timeline's transactions.
    confirmations: list[ConfirmationView] = []
    escalated_at: Optional[datetime] = None
    summary: Optional[CaseSummaryView] = None
    closed_at: Optional[datetime] = None
    close_note: str = ""


MAX_CASE_TIMELINE = 200


def _case_detail(case: Case, repo: TransactionRepository) -> CaseDetail:
    entries = {e.transaction.transaction_id: e for e in cases.case_entries(case, repo)}
    margin = timedelta(hours=case.window_hours)
    start, end = case.first_activity_at - margin, case.last_activity_at + margin
    around = [t for t in repo.get_user_transactions(case.user_id) if start <= t.timestamp <= end]
    if len(around) > MAX_CASE_TIMELINE:
        # Keep every case transaction and as much context as fits, nearest first.
        mid = case.first_activity_at + (case.last_activity_at - case.first_activity_at) / 2
        keep = set(entries) | {
            t.transaction_id
            for t in sorted(around, key=lambda t: (abs(t.timestamp - mid), t.transaction_id))[:MAX_CASE_TIMELINE]
        }
        around = [t for t in around if t.transaction_id in keep]
    timeline = []
    for txn in around:
        assessment = repo.get_assessment(txn.transaction_id)
        if assessment is None:
            continue
        entry = entries.get(txn.transaction_id)
        base = TransactionView.of(txn, assessment, repo.review_threshold).model_dump()
        timeline.append(CaseTimelineEntry(
            **base,
            in_case=entry is not None,
            reference=cases.transaction_ref(txn.transaction_id),
            indicators=[
                CaseIndicatorView(**IndicatorView.of(i.flag, repo.rules).model_dump(), reference=i.reference)
                for i in (entry.indicators if entry else ())
            ],
        ))
    on_timeline = {t.transaction_id for t in around}
    reviews = [r for r in repo.list_reviews() if r.transaction_id in on_timeline]
    found = [c for c in repo.list_confirmations(case.user_id) if c.transaction_id in on_timeline]
    profile = repo.get_profile(case.user_id)
    assert profile is not None
    return CaseDetail(
        **CaseView.of(case, repo).model_dump(),
        window_hours=case.window_hours,
        timeline=timeline,
        profile=CustomerView.of(profile, len(repo.get_user_transactions(case.user_id))),
        reviews=[ReviewView.of(r) for r in reviews],
        confirmations=[ConfirmationView.of(c) for c in found],
        escalated_at=case.escalated_at,
        summary=CaseSummaryView(**case.summary.model_dump()) if case.summary else None,
        closed_at=case.closed_at,
        close_note=case.close_note,
    )


_CASE_ID = r"^case-[0-9]{1,12}$"
MAX_CASE_SUMMARY = 4000


class CaseSummaryRequest(BaseModel):
    """With no ``text``: draft a summary (model, or the template). With ``text``:
    save the analyst's edit. ``approve`` marks the resulting summary approved."""

    model_config = ConfigDict(extra="forbid")

    text: Optional[Text] = Field(None, max_length=MAX_CASE_SUMMARY)
    approve: bool = False

    @field_validator("text")
    @classmethod
    def _not_blank_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = " ".join(value.split())
        if not value:
            raise ValueError("must not be blank")
        return value


class CaseCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal[CaseStatus.CLOSED_FRAUD, CaseStatus.CLOSED_LEGITIMATE]
    note: Text = Field("", max_length=MAX_REVIEW_NOTE)

    @field_validator("note")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip()


_CASE_LIMITED = {
    "visitor": "You've made several case changes in the last minute. Try again shortly.",
    "daily": "The demo has used today's case budget. Case changes will be available again tomorrow.",
}


def _open_case(case_id: str, repo: TransactionRepository) -> Case:
    cases.ensure_cases(repo)
    confirmations.ensure_confirmations(repo)
    case = repo.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"No {cases.case_label(case_id).lower()}")
    return case


def _take_case_budget(http_request: Request) -> None:
    denied = limits.REVIEWS.take(limits.visitor(http_request))
    if denied is not None:
        raise HTTPException(status_code=429, detail=_CASE_LIMITED[denied], headers={"Retry-After": "60"})


@app.get("/cases", response_model=list[CaseView])
def list_cases(
    status: Optional[CaseStatus] = None,
    user_id: Optional[str] = Query(None, pattern=r"^user_[0-9]{1,6}$"),
    limit: int = Query(100, ge=1, le=1000),
    repo: TransactionRepository = Depends(get_repository),
) -> list[CaseView]:
    """Cases, most recent activity first, optionally narrowed by status or customer."""
    cases.ensure_cases(repo)
    selected = [
        c for c in repo.list_cases()
        if (status is None or c.status is status) and (user_id is None or c.user_id == user_id)
    ]
    return [CaseView.of(c, repo) for c in selected[:limit]]


@app.get("/cases/{case_id}", response_model=CaseDetail)
def get_case(
    case_id: str = Path(pattern=_CASE_ID), repo: TransactionRepository = Depends(get_repository)
) -> CaseDetail:
    return _case_detail(_open_case(case_id, repo), repo)


@app.post("/cases/{case_id}/summary", response_model=CaseDetail)
def case_summary(
    request: CaseSummaryRequest,
    http_request: Request,
    case_id: str = Path(pattern=_CASE_ID),
    repo: TransactionRepository = Depends(get_repository),
) -> CaseDetail:
    """Draft, edit or approve the case summary. Never changes a score, and the
    summary is never sent anywhere."""
    case = _open_case(case_id, repo)
    if case.status.closed:
        raise HTTPException(status_code=409, detail="A closed case's summary can no longer change.")
    if request.text is None and request.approve and case.summary is None:
        raise HTTPException(status_code=409, detail="There is no summary to approve yet. Draft one first.")
    _take_case_budget(http_request)
    now = repo.now()

    if request.text is not None:
        summary = CaseSummary(text=request.text, source="analyst", approved=request.approve, updated_at=now)
    elif request.approve:
        summary = case.summary.model_copy(update={"approved": True, "updated_at": now})
    else:
        entries = cases.case_entries(case, repo)
        # Only a draft that would reach the model spends from the model budget.
        allow_model = not (
            entries and llm.is_configured() and limits.EXPLANATIONS.take(limits.visitor(http_request)) is not None
        )
        summary = cases.draft_summary(case, entries, now, allow_model=allow_model)

    updated = cases.start_review(case).model_copy(update={"summary": summary})
    return _case_detail(repo.save_case(updated), repo)


@app.post("/cases/{case_id}/close", response_model=CaseDetail)
def close_case(
    request: CaseCloseRequest,
    http_request: Request,
    case_id: str = Path(pattern=_CASE_ID),
    repo: TransactionRepository = Depends(get_repository),
) -> CaseDetail:
    """Record the analyst's decision and write it as a review label on every
    flagged transaction in the case. Scores never change."""
    case = _open_case(case_id, repo)
    if case.status.closed:
        raise HTTPException(status_code=409, detail=f"{cases.case_label(case_id)} is already closed.")
    _take_case_budget(http_request)
    closed = cases.close_case(repo, case, request.decision, request.note, repo.now())
    return _case_detail(closed, repo)


# --- Simulated customer confirmations --------------------------------------------------


class InboxMessage(BaseModel):
    """One message in a customer's simulated inbox. ``token`` stands in for the
    link a real message would carry; nothing is ever sent anywhere."""

    confirmation_id: str
    transaction_id: str
    message: str
    created_at: datetime
    expires_at: datetime
    token: str


class Inbox(BaseModel):
    user_id: str
    # Always true: there is no SMS, email or phone number behind this.
    simulated: bool = True
    pending: list[InboxMessage]
    # Answered or expired, newest first, without tokens.
    past: list[ConfirmationView]


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(pattern=r"^user_[0-9]{1,6}$")
    token: str = Field(min_length=1, max_length=128)
    answer: confirmations.Answer


_CONFIRMATION_ID = r"^conf-[0-9]{1,12}$"

_CONFIRMATION_LIMITED = {
    "visitor": "You've answered several confirmations in the last minute. Try again shortly.",
    "daily": "The demo has used today's confirmation budget. Answers will be accepted again tomorrow.",
}

# One message for a wrong customer and a wrong token, so neither can be probed.
_ANSWER_REFUSED = {
    "not_found": (404, "There is no such confirmation."),
    "wrong_customer": (403, "This confirmation cannot be answered with these details."),
    "already_answered": (409, "This confirmation has already been answered."),
    "expired": (410, "This confirmation expired before it was answered. An analyst will follow up."),
}


@app.get("/customers/{user_id}/inbox", response_model=Inbox)
def customer_inbox(
    user_id: str = Path(pattern=r"^user_[0-9]{1,6}$"),
    repo: TransactionRepository = Depends(get_repository),
) -> Inbox:
    """The demo customer inbox: a simulation. Needs an API key, because it hands
    out answer tokens."""
    if repo.get_profile(user_id) is None:
        raise HTTPException(status_code=404, detail="No such customer.")
    confirmations.ensure_confirmations(repo)
    mine = repo.list_confirmations(user_id)
    return Inbox(
        user_id=user_id,
        pending=[
            InboxMessage(
                confirmation_id=c.confirmation_id, transaction_id=c.transaction_id, message=c.message,
                created_at=c.created_at, expires_at=c.expires_at, token=confirmations.token_for(c),
            )
            for c in mine if c.status is ConfirmationStatus.PENDING
        ],
        past=[ConfirmationView.of(c) for c in mine if c.status is not ConfirmationStatus.PENDING],
    )


@app.get("/confirmations", response_model=list[ConfirmationView])
def list_confirmations(
    status: Optional[ConfirmationStatus] = None,
    follow_up: bool = Query(False, description="Only those an analyst should look at."),
    limit: int = Query(100, ge=1, le=1000),
    repo: TransactionRepository = Depends(get_repository),
) -> list[ConfirmationView]:
    """Every confirmation, newest first, for analysts. Never includes tokens."""
    confirmations.ensure_confirmations(repo)
    found = [
        c for c in repo.list_confirmations()
        if (status is None or c.status is status) and (not follow_up or confirmations.needs_follow_up(c))
    ]
    return [ConfirmationView.of(c) for c in found[:limit]]


@app.post("/confirmations/{confirmation_id}/answer", response_model=ConfirmationView)
def answer_confirmation(
    request: AnswerRequest,
    http_request: Request,
    confirmation_id: str = Path(pattern=_CONFIRMATION_ID),
    repo: TransactionRepository = Depends(get_repository),
) -> ConfirmationView:
    """The customer's answer, accepted once, only with that customer's token.
    Stored as a customer label; "no" escalates the case. Never changes a score."""
    # Spent before the token is checked, so guessing costs budget too.
    denied = limits.CONFIRMATIONS.take(limits.visitor(http_request))
    if denied is not None:
        raise HTTPException(status_code=429, detail=_CONFIRMATION_LIMITED[denied], headers={"Retry-After": "60"})
    confirmations.ensure_confirmations(repo)
    try:
        answered = confirmations.answer(repo, confirmation_id, request.user_id, request.token, request.answer)
    except confirmations.AnswerRefused as refused:
        code, detail = _ANSWER_REFUSED[refused.reason]
        raise HTTPException(status_code=code, detail=detail) from None
    return ConfirmationView.of(answered)


_ASK_UNAVAILABLE = {
    # Visitors see only that questions are unavailable; the configuration detail
    # is logged for the operator (see ``ask``).
    "no_api_key": "Questions are temporarily unavailable.",
    "model_unavailable": "The question could not be answered because the language model could not be reached.",
    "model_rejected": (
        "The answer was withheld because its wording did not meet FinShield's rules. "
        "Try asking the question another way."
    ),
}


_ASK_LIMITED = {
    "visitor": "You've asked several questions in the last minute. Try again shortly.",
    "daily": "The demo has used today's question budget. Questions will be available again tomorrow.",
}


@app.post("/ask", response_model=AskResponse)
def ask(
    request: AskRequest,
    http_request: Request,
    repo: TransactionRepository = Depends(get_repository),
) -> AskResponse:
    """Answer a question about the dataset from lookups only.

    The model reads transactions, assessments, aggregates and the rule registry
    through read-only tools and reports what they return. It never scores
    anything. ``checked`` lists every lookup it made.
    """
    # Only a question that would reach a model spends from the budget.
    if llm.is_configured():
        denied = limits.QUESTIONS.take(limits.visitor(http_request))
        if denied is not None:
            raise HTTPException(status_code=429, detail=_ASK_LIMITED[denied], headers={"Retry-After": "60"})
    try:
        result = answer_question(request.question, repo)
    except AskUnavailable as err:
        reason = str(err)
        if reason == "no_api_key":
            logger.warning(
                "Question refused: no language model is configured (LLM_PROVIDER=%s). Set GEMINI_API_KEY.",
                llm.provider(),
            )
        raise HTTPException(status_code=503, detail=_ASK_UNAVAILABLE.get(reason, _ASK_UNAVAILABLE["model_unavailable"]))

    transactions = []
    for transaction_id in result.transaction_ids:
        txn = repo.get_transaction(transaction_id)
        assessment = repo.get_assessment(transaction_id)
        if txn is not None and assessment is not None:
            transactions.append(TransactionView.of(txn, assessment, repo.review_threshold))
    return AskResponse(
        answer=result.text,
        transaction_ids=[t.transaction_id for t in transactions],
        transactions=transactions,
        checked=[
            ToolCallView(
                tool=call.tool,
                arguments=[ToolArgumentView(name=name, value=value) for name, value in call.arguments],
            )
            for call in result.calls
        ],
    )


# --- The analyst chat -----------------------------------------------------------------


class ChatLookup(BaseModel):
    """A lookup an earlier answer made. The server re-runs it; the client never
    supplies a result."""

    model_config = ConfigDict(extra="forbid")
    tool: Literal[
        "get_transaction", "search_transactions", "explain_score", "get_account_history",
        "get_case", "list_cases", "get_stats", "what_if",
    ]
    args: dict[str, Any] = Field(default_factory=dict, max_length=10)


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    text: Text = Field(max_length=agent.MAX_TURN_CHARS)
    lookups: list[ChatLookup] = Field(default_factory=list, max_length=agent.MAX_STEPS * 2)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Text = Field(min_length=1, max_length=4_000)
    # Earlier turns, oldest first. Context for the model, never evidence: only
    # ids a tool returns for this question can be cited.
    history: list[ChatTurn] = Field(default_factory=list, max_length=2 * agent.MAX_TURNS)
    # The transaction or case the page was opened about ("Ask about this").
    context: Optional[str] = Field(None, pattern=r"^(?:txn_\d{1,12}|case-\d{1,12})$")
    # Which starter question this is, so it can be answered from the rules
    # engine when the model is unavailable.
    starter: Optional[Literal["top_flagged", "open_cases", "below_review", "dashboard"]] = None


_CHAT_UNAVAILABLE = {
    "no_api_key": (
        "The AI analyst isn't set up on this server, so it can't answer free-form questions. "
        "The starter questions are answered from the rules engine instead."
    ),
    "budget": (
        "Demo limit reached for today. The AI analyst will be back tomorrow; the starter questions are "
        "answered from the rules engine until then."
    ),
    "visitor": "You've asked several questions in the last minute. Wait a moment and ask again.",
    "model_unavailable": (
        "The AI analyst couldn't be reached just now. Try again in a minute; the starter questions are "
        "answered from the rules engine meanwhile."
    ),
    "model_rejected": (
        "The answer was withheld because it didn't meet FinShield's rules, for example by citing something "
        "the lookups didn't return. Try asking another way."
    ),
}
# Reasons the model cannot answer at all, where a starter gets its template.
_CHAT_FALLBACK_REASONS = {"no_api_key", "budget", "model_unavailable"}


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _answer_events(reply: "agent.Reply", cached: bool = False):
    """The answer after it has passed every check, streamed in short pieces."""
    yield _sse("state", {"state": "answering"})
    for segment in reply.segments:
        if segment["type"] == "text":
            words = re.split(r"(?<=\s)", segment["text"])
            for i in range(0, len(words), 4):
                yield _sse("answer", {"type": "text", "text": "".join(words[i : i + 4])})
        else:
            yield _sse("answer", segment)
    yield _sse("suggestions", {"suggestions": reply.suggestions})
    yield _sse("done", {
        "source": reply.source,
        "incomplete": reply.incomplete,
        "review_link": reply.review_link,
        "cited": reply.cited,
        "cached": cached,
        # The model the provider reports for this answer; None for fixed and rules-engine replies.
        "model": reply.model,
    })


def _template_events(
    question: str, starter: Optional[str], repo: TransactionRepository, reason: str, problem: Any = None
):
    message = _CHAT_UNAVAILABLE[reason]
    if reason == "model_rejected" and problem is not None:
        message = f"The answer was withheld. {problem.reason()}"
    yield _sse("unavailable", {"reason": reason, "message": message})
    if reason in _CHAT_FALLBACK_REASONS:
        # A starter, or a simple pattern ("why was 003360 flagged", "show open cases").
        reply = agent.fallback_answer(question, starter, repo)
        if reply is not None:
            for step in reply.steps:
                yield _sse("step", {"label": step.label, "ok": step.ok, "summary": step.summary, "tool": step.tool, "args": step.args})
            yield from _answer_events(reply)
            return
    yield _sse("done", {"source": None, "incomplete": False, "review_link": None, "cited": [], "cached": False})


@app.post("/ask/chat")
def ask_chat(
    request: ChatRequest,
    http_request: Request,
    repo: TransactionRepository = Depends(get_repository),
) -> StreamingResponse:
    """The analyst chat, as server-sent events: ``state``, one ``step`` per tool
    call as it runs, then the ``answer`` in pieces (only after it has passed
    every check), ``suggestions`` and ``done``; or ``unavailable`` with a
    reason, followed by a rules-engine answer for a starter question.

    The model reads through read-only tools and never decides anything.
    """
    cases.ensure_cases(repo)  # Cases are built here, never by a tool.
    history = [
        agent.Turn(t.role, t.text, [lookup.model_dump() for lookup in t.lookups]) for t in request.history
    ]

    def events():
        # With or without the model: requests to act always get the same fixed reply.
        if agent.is_request_to_act(request.question):
            yield from _answer_events(agent.act_reply(request.question, repo, request.context))
            return
        if not llm.is_configured():
            yield from _template_events(request.question, request.starter, repo, "no_api_key")
            return
        key = agent.AnswerCache.key(request.question, history, request.context, repo, llm.model_name())
        cached = agent.CACHE.get(key)
        if cached is not None:
            for step in cached.steps:
                yield _sse("step", {"label": step.label, "ok": step.ok, "summary": step.summary, "tool": step.tool, "args": step.args})
            yield from _answer_events(cached, cached=True)
            return
        budget = limits.ASK_CHAT_ANSWERS if getattr(http_request.state, "api_key_tier", None) == "demo" else limits.QUESTIONS
        denied = budget.take(limits.visitor(http_request))
        if denied is not None:
            yield from _template_events(request.question, request.starter, repo, "budget" if denied == "daily" else "visitor")
            return

        yield _sse("state", {"state": "thinking"})
        updates: "queue.Queue[tuple[str, Any]]" = queue.Queue()

        def work() -> None:
            try:
                reply = agent.chat(
                    request.question, history, repo, context=request.context,
                    on_step=lambda step: updates.put(("step", step)),
                    spend_call=lambda: limits.ASK_CHAT_MODEL_CALLS.take("all") is None,
                )
                updates.put(("reply", reply))
            except agent.AgentUnavailable as err:
                updates.put(("unavailable", (str(err), err.problem)))
            except Exception:  # Never a 500 mid-stream: the client gets a plain reason.
                logger.warning("Analyst chat failed", exc_info=True)
                updates.put(("unavailable", "model_unavailable"))

        threading.Thread(target=work, daemon=True).start()
        while True:
            kind, value = updates.get()
            if kind == "step":
                yield _sse("step", {"label": value.label, "ok": value.ok, "summary": value.summary, "tool": value.tool, "args": value.args})
            elif kind == "reply":
                if value.source == "model" and not value.incomplete:
                    agent.CACHE.put(key, value)
                yield from _answer_events(value)
                return
            else:
                reason, problem = value if isinstance(value, tuple) else (value, None)
                if reason == "no_api_key":
                    logger.warning("Analyst chat refused: no language model is configured. Set GEMINI_API_KEY.")
                yield from _template_events(request.question, request.starter, repo, reason, problem)
                return

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.get("/shadow/summary", response_model=ShadowSummary)
def shadow_summary(
    examples: int = Query(DEFAULT_EXAMPLES, ge=0, le=MAX_EXAMPLES, description="Examples of each kind of changed decision."),
    repo: TransactionRepository = Depends(get_repository),
    shadow: ShadowSetting = Depends(get_shadow),
) -> ShadowSummary:
    """What the proposed rules would decide differently from the live ones.
    Read-only, and only in shadow mode: the proposal never affects a decision."""
    if shadow.mode is None:
        if shadow.problem is not None:
            # The reason can name a file on the server: it is in the server log, not here.
            raise HTTPException(status_code=503, detail="Shadow mode is off because the proposal could not be loaded. The server log says why.")
        raise HTTPException(status_code=404, detail=f"Shadow mode is off. Set {SHADOW_ENV} to a proposal file to turn it on.")
    return shadow.mode.summary(repo, examples=examples)


@app.get("/stats", response_model=Stats)
def stats(repo: TransactionRepository = Depends(get_repository)) -> Stats:
    return _stats_for(repo)


# Transactions and assessments are read-only once a store is built (only reviews
# change, and they are not part of these figures), so the figures never change. Computing
# them reads every assessment, which on the SQL store means thousands of queries
# behind one lock, so they are computed once per store and reused.
@lru_cache(maxsize=4)
def _stats_for(repo: TransactionRepository) -> Stats:
    transactions = repo.list_transactions(limit=None)

    risk_levels = {level: 0 for level in RiskLevel}
    category_counts: dict[Category, int] = {}
    category_amounts: dict[Category, float] = {}
    indicator_counts: dict[str, int] = {}
    flagged = 0

    for txn in transactions:
        assessment = repo.get_assessment(txn.transaction_id)
        if assessment is None:
            continue
        risk_levels[assessment.risk_level] += 1
        if assessment.risk_score >= repo.review_threshold:
            flagged += 1
        category_counts[txn.category] = category_counts.get(txn.category, 0) + 1
        category_amounts[txn.category] = category_amounts.get(txn.category, 0.0) + txn.amount
        for flag in assessment.flags:
            indicator_counts[flag.rule] = indicator_counts.get(flag.rule, 0) + 1

    total = len(transactions)
    by_category = sorted(
        (
            CategoryStat(
                category=category_label(category),
                count=count,
                total_amount=category_amounts[category],
            )
            for category, count in category_counts.items()
        ),
        key=lambda s: (-s.total_amount, s.category),
    )
    indicators = sorted(
        (
            IndicatorStat(indicator=indicator_label(rule), count=count)
            for rule, count in indicator_counts.items()
        ),
        key=lambda s: (-s.count, s.indicator),
    )
    return Stats(
        total_transactions=total,
        total_amount=sum(category_amounts.values()),
        total_customers=len(repo.list_profiles()),
        flagged_for_review=flagged,
        flagged_rate=flagged / total if total else 0.0,
        risk_levels=risk_levels,
        by_category=by_category,
        indicators_triggered=indicators,
    )
