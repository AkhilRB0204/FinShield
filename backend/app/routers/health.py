"""Routes: the service root and the health check. Moved from app/main.py."""

from __future__ import annotations

import logging
import os
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .. import monitoring
from ..deps import get_repository
from ..message_rules import MESSAGE_RULES


# The same logger main.py uses, so log lines are unchanged.
logger = logging.getLogger("uvicorn.error")
router = APIRouter()

# --- Routes --------------------------------------------------------------------


@router.get("/")
def root(request: Request) -> dict[str, str]:
    """What this service is, for anyone who opens the API's address in a browser."""
    return {"service": request.app.title, "version": request.app.version, "docs": "/docs"}


@router.get("/health")
def health(request: Request) -> JSONResponse:
    """For an external uptime monitor: checks that the store answers and reports
    what is deployed. 200 when healthy, 503 when the store fails. Reads nothing
    personal, calls no model and needs no key."""
    from ..message_eval import registry_hash
    from ..registry_version import current_version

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
            "app": request.app.version,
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
