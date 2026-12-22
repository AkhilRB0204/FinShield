"""Production monitoring: request ids, structured JSON logs and error tracking.

**Request ids.** Every request gets an id: the caller's ``X-Request-ID`` when it is
a safe token, otherwise a new one. It is on every log line written while the
request is handled, on the response (``X-Request-ID``) and on every error report,
so one id ties a user's report, the logs and an error together.

**Logs.** One JSON object per line: time, level, logger, message, request id and,
for an exception, its type and stack frames. An exception's *message* is never
logged: it can carry the input that caused it (a validation error repeats the
request body; a provider error can repeat a prompt). Configured secrets (API
keys, the model key, the confirmation secret, the Sentry DSN) are replaced with
``[redacted]`` wherever they appear.

**Error tracking (Sentry).** Off unless ``SENTRY_DSN`` is set. No integration
runs automatically, so nothing collects requests, bodies, headers, local
variables or model prompts, and ``scrub_event`` rebuilds every event from
scratch, keeping only the error type, its stack frames (file, function, line),
the endpoint's route template and the request id. Message text, names, amounts,
merchants and exception messages never leave the server.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

REQUEST_ID_HEADER = "X-Request-ID"
# A caller's id is kept only if it is a short, plain token; anything else is replaced.
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
# Environment variables whose values must never appear in a log line or report.
SECRET_ENV_VARS = ("API_KEYS", "DEMO_API_KEYS", "GEMINI_API_KEY", "CONFIRMATION_SECRET", "SENTRY_DSN")
REDACTED = "[redacted]"

SCOPE_KEY = "finshield.request_id"

_request_id: ContextVar[Optional[str]] = ContextVar("request_id", default=None)
_endpoint: ContextVar[Optional[str]] = ContextVar("endpoint", default=None)


def current_request_id() -> Optional[str]:
    return _request_id.get()


def bind_request_id(request_id: Optional[str]) -> None:
    """Set the request id for the rest of the current context (the error handler)."""
    _request_id.set(request_id)


def request_id_from(header_value: Optional[str]) -> str:
    """The caller's id when it is safe to echo and log, else a new one."""
    if header_value and _SAFE_ID.match(header_value):
        return header_value
    return uuid.uuid4().hex


# --- Request ids -----------------------------------------------------------------------


class RequestIdMiddleware:
    """ASGI middleware: sets the request id for the request's duration and adds
    it to the response. Outermost, so every response carries it, refusals too."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Mapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = None
        for name, value in scope.get("headers", []):
            if name.lower() == REQUEST_ID_HEADER.lower().encode():
                incoming = value.decode("latin-1")
                break
        rid = request_id_from(incoming)
        # Also on the scope, which outer layers share: the catch-all error handler
        # runs outside every middleware, after this one has finished.
        scope[SCOPE_KEY] = rid  # type: ignore[index]
        token = _request_id.set(rid)

        async def send_with_id(message: Mapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = [h for h in message.get("headers", []) if h[0].lower() != REQUEST_ID_HEADER.lower().encode()]
                headers.append((REQUEST_ID_HEADER.encode(), rid.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            _request_id.reset(token)


# --- Logs --------------------------------------------------------------------------------


def _secrets(environ: Mapping[str, str]) -> list[str]:
    values: list[str] = []
    for name in SECRET_ENV_VARS:
        raw = environ.get(name, "")
        # Key lists are comma-separated; redact each key and the whole value.
        values += [v.strip() for v in raw.split(",") if len(v.strip()) >= 6]
        if len(raw.strip()) >= 6:
            values.append(raw.strip())
    return sorted(set(values), key=len, reverse=True)


def redact(text: str, environ: Optional[Mapping[str, str]] = None) -> str:
    for secret in _secrets(os.environ if environ is None else environ):
        text = text.replace(secret, REDACTED)
    return text


def _frames(tb: Any) -> list[str]:
    out = []
    while tb is not None:
        code = tb.tb_frame.f_code
        out.append(f"{os.path.basename(code.co_filename)}:{tb.tb_lineno} {code.co_name}")
        tb = tb.tb_next
    return out


class JsonFormatter(logging.Formatter):
    """One JSON object per line. An exception contributes its type and frames,
    never its message."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": redact(record.getMessage()),
            "request_id": current_request_id(),
        }
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, _, tb = record.exc_info
            entry["exception"] = {"type": exc_type.__name__, "frames": _frames(tb)}
        return json.dumps(entry, ensure_ascii=False)


def configure_logging(level: int = logging.INFO, stream: Any = None) -> logging.Handler:
    """Send the app's and uvicorn's logs through one JSON handler. Idempotent."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.set_name("finshield-json")
    root = logging.getLogger()
    # Other handlers on the root (a test's log capture) are kept; ours is replaced.
    root.handlers = [h for h in root.handlers if h.get_name() != "finshield-json"] + [handler]
    root.setLevel(level)
    # Uvicorn's own handlers print plain text; its loggers send to the root instead.
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
    # Access lines repeat the full URL, query string included; the endpoint and
    # request id are on every other line, so access logs are not kept.
    logging.getLogger("uvicorn.access").disabled = True
    return handler


# --- Error tracking ------------------------------------------------------------------------


def set_endpoint(route_template: Optional[str]) -> None:
    _endpoint.set(route_template)


def scrub_event(event: Mapping[str, Any], hint: Any = None) -> Optional[dict[str, Any]]:
    """A new event holding only what may leave the server: the error type, stack
    frames (file, function, line), the endpoint's route template and the request
    id. Everything else in ``event`` is dropped, whatever an SDK put there."""
    values = (event.get("exception") or {}).get("values") or []
    if not values:
        return None  # only errors are reported; log messages are not
    exceptions = []
    for value in values:
        frames = [
            {k: f[k] for k in ("filename", "function", "lineno", "module", "in_app") if k in f}
            for f in ((value.get("stacktrace") or {}).get("frames") or [])
        ]
        exceptions.append({"type": str(value.get("type", "Error")), "stacktrace": {"frames": frames}})
    tags = event.get("tags") or {}
    endpoint = tags.get("endpoint") if isinstance(tags, dict) else None
    request_id = tags.get("request_id") if isinstance(tags, dict) else None
    clean: dict[str, Any] = {
        "level": "error",
        "exception": {"values": exceptions},
        "tags": {"endpoint": str(endpoint or "unknown"), "request_id": str(request_id or "none")},
        "transaction": str(endpoint or "unknown"),
    }
    for key in ("event_id", "timestamp", "platform", "release", "environment", "sdk"):
        if key in event:
            clean[key] = event[key]
    return clean


def init_sentry(environ: Optional[Mapping[str, str]] = None, transport: Any = None) -> bool:
    """Start error tracking when ``SENTRY_DSN`` is set. Returns whether it started."""
    environ = os.environ if environ is None else environ
    dsn = environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
    except ImportError:
        logging.getLogger("uvicorn.error").warning("SENTRY_DSN is set but sentry-sdk is not installed; errors are not reported.")
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=environ.get("SENTRY_ENVIRONMENT", "production"),
        release=environ.get("RENDER_GIT_COMMIT") or environ.get("GIT_COMMIT") or None,
        default_integrations=False,
        auto_enabling_integrations=False,
        integrations=[],
        max_breadcrumbs=0,
        traces_sample_rate=0.0,
        send_client_reports=False,
        data_collection={
            "user_info": False, "http_bodies": [], "database_query_data": False,
            "stack_frame_variables": False, "frame_context_lines": 0,
        },
        before_send=scrub_event,
        before_breadcrumb=lambda crumb, hint: None,
        **({"transport": transport} if transport is not None else {}),
    )
    return True


def error_tracking_active() -> bool:
    try:
        import sentry_sdk
    except ImportError:
        return False
    return sentry_sdk.get_client().is_active()


def capture_exception(exc: BaseException) -> None:
    """Report ``exc`` with the endpoint and request id, if error tracking is on."""
    try:
        import sentry_sdk
    except ImportError:
        return
    if not sentry_sdk.get_client().is_active():
        return
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("endpoint", _endpoint.get() or "unknown")
        scope.set_tag("request_id", current_request_id() or "none")
        sentry_sdk.capture_exception(exc)
