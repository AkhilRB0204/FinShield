"""Simulated customer confirmations: the "did you make this purchase?" text a
bank sends when a purchase looks unusual.

Nothing is ever sent. There is no SMS, email or phone number anywhere: the demo
inbox is the only place a confirmation appears, and it is labelled a simulation.

- A stored transaction scoring at or above the confirmation threshold (the
  high-risk boundary by default, ``CONFIRMATION_THRESHOLD``) gets one
  confirmation. Its message comes from a fixed template, never from a model.
- The customer answers once, with the confirmation's token. "Yes, this was me"
  labels the transaction legitimate; "No, this wasn't me" labels the risk
  confirmed and escalates the transaction's case. Both are stored as labels with
  source "customer", next to any analyst review, for review stats and the
  tuning agent. Neither changes a score.
- A confirmation not answered within ``CONFIRMATION_EXPIRY_HOURS`` (default 24)
  expires and is flagged for analyst follow-up.

Tokens are not stored. Each is an HMAC of the confirmation id under a server
secret (``CONFIRMATION_SECRET``, or a random one per process), so the store
holds nothing that could answer a confirmation, and a token cannot be guessed
or carried over to another confirmation. The demo inbox shows the token to
stand in for the link a real message would carry.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta
from enum import Enum
from typing import Mapping, Optional

from .cases import ensure_cases
from .detection import _money
from .models import Case, Confirmation, ConfirmationStatus, Review, ReviewDecision, Transaction
from .repository import TransactionRepository
from .rules import CONFIRMATION_THRESHOLD

THRESHOLD_ENV = "CONFIRMATION_THRESHOLD"
EXPIRY_ENV = "CONFIRMATION_EXPIRY_HOURS"
SECRET_ENV = "CONFIRMATION_SECRET"
DEFAULT_EXPIRY_HOURS = 24.0
MIN_SECRET_LENGTH = 32


def _positive(environ: Mapping[str, str], name: str, default: float, allow_zero: bool = False) -> float:
    raw = environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, not {raw!r}") from None
    if not (value >= 0 if allow_zero else value > 0) or value == float("inf"):
        raise ValueError(f"{name} must be a positive number, not {raw!r}")
    return value


def threshold_from_env(environ: Mapping[str, str] = os.environ) -> float:
    """``CONFIRMATION_THRESHOLD``, or the registry's (the high-risk boundary)."""
    return _positive(environ, THRESHOLD_ENV, CONFIRMATION_THRESHOLD)


def expiry_from_env(environ: Mapping[str, str] = os.environ) -> float:
    return _positive(environ, EXPIRY_ENV, DEFAULT_EXPIRY_HOURS)


# --- Tokens -------------------------------------------------------------------------

_PROCESS_SECRET = secrets.token_bytes(32)


def _secret(environ: Mapping[str, str] = os.environ) -> bytes:
    configured = environ.get(SECRET_ENV, "")
    if configured:
        if len(configured) < MIN_SECRET_LENGTH:
            raise ValueError(f"{SECRET_ENV} must be at least {MIN_SECRET_LENGTH} characters")
        return configured.encode("utf-8")
    return _PROCESS_SECRET


def token_for(confirmation: Confirmation, secret: Optional[bytes] = None) -> str:
    """The confirmation's answer token: 256 bits of HMAC over its id, customer
    and creation time, so it fits that confirmation and no other."""
    key = secret if secret is not None else _secret()
    message = f"{confirmation.confirmation_id}|{confirmation.user_id}|{confirmation.created_at.isoformat()}"
    digest = hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def token_matches(confirmation: Confirmation, presented: str, secret: Optional[bytes] = None) -> bool:
    """Constant-time comparison: the time taken does not reveal how much matched."""
    return hmac.compare_digest(token_for(confirmation, secret).encode("ascii"), presented.encode("utf-8", "replace"))


# --- Building ------------------------------------------------------------------------


def confirmation_id_for(transaction_id: str) -> str:
    """One confirmation per transaction: "txn_000123" -> "conf-000123"."""
    return "conf-" + transaction_id.removeprefix("txn_")


def _clock_time(ts: datetime) -> str:
    hour = ts.hour % 12 or 12
    return f"{hour}:{ts.minute:02d} {'AM' if ts.hour < 12 else 'PM'}"


def message_for(txn: Transaction) -> str:
    """The message text, from a fixed template only. Times are UTC: the store
    keeps no customer time zone."""
    return (
        f"FinShield (simulated message): Did you spend {_money(txn.amount)} at {txn.merchant} in {txn.city} "
        f"on {txn.timestamp:%b} {txn.timestamp.day} at {_clock_time(txn.timestamp)} UTC? "
        "Answer Yes if this was you, or No if it wasn't. We will never ask for your card number, PIN or password."
    )


def new_confirmation(txn: Transaction, at: datetime, expiry_hours: float) -> Confirmation:
    return Confirmation(
        confirmation_id=confirmation_id_for(txn.transaction_id),
        transaction_id=txn.transaction_id,
        user_id=txn.user_id,
        message=message_for(txn),
        created_at=at,
        expires_at=at + timedelta(hours=expiry_hours),
    )


def ensure_confirmations(
    repo: TransactionRepository,
    threshold: Optional[float] = None,
    expiry_hours: Optional[float] = None,
) -> None:
    """Create a confirmation for every stored transaction at or above the
    threshold that has none, created now, then expire any past due. Idempotent:
    a confirmation already stored is never recreated or reset."""
    threshold = threshold_from_env() if threshold is None else threshold
    expiry_hours = expiry_from_env() if expiry_hours is None else expiry_hours
    now = repo.now()
    stored = {c.transaction_id for c in repo.list_confirmations()}
    for txn in repo.list_transactions(flagged_only=True):
        if txn.transaction_id in stored:
            continue
        assessment = repo.get_assessment(txn.transaction_id)
        if assessment is not None and assessment.risk_score >= threshold:
            repo.add_confirmation(new_confirmation(txn, now, expiry_hours))
    expire_due(repo, now)


def expire_due(repo: TransactionRepository, now: datetime) -> list[Confirmation]:
    """Expire pending confirmations past their deadline; returns those expired now."""
    expired = []
    for c in repo.list_confirmations():
        if c.status is ConfirmationStatus.PENDING and now >= c.expires_at:
            settled = repo.settle_confirmation(c.confirmation_id, ConfirmationStatus.EXPIRED, None)
            if settled is not None:
                expired.append(settled)
    return expired


def needs_follow_up(confirmation: Confirmation) -> bool:
    """An expired confirmation, or a customer saying it wasn't them, needs an analyst."""
    return confirmation.status in (ConfirmationStatus.EXPIRED, ConfirmationStatus.CUSTOMER_DENIED)


# --- Answering -------------------------------------------------------------------------


class Answer(str, Enum):
    YES = "yes"  # "Yes, this was me"
    NO = "no"  # "No, this wasn't me"


class AnswerRefused(Exception):
    """Why an answer was not accepted: ``reason`` is "not_found", "wrong_customer",
    "already_answered" or "expired"."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


_OUTCOMES = {
    Answer.YES: (ConfirmationStatus.CUSTOMER_CONFIRMED, ReviewDecision.FALSE_POSITIVE, "Customer confirmed the transaction was theirs."),
    Answer.NO: (ConfirmationStatus.CUSTOMER_DENIED, ReviewDecision.CONFIRMED, "Customer said the transaction was not theirs."),
}


def case_for(repo: TransactionRepository, transaction_id: str) -> Optional[Case]:
    ensure_cases(repo)
    return next((c for c in repo.list_cases() if transaction_id in c.transaction_ids), None)


def answer(
    repo: TransactionRepository,
    confirmation_id: str,
    user_id: str,
    token: str,
    reply: Answer,
    secret: Optional[bytes] = None,
) -> Confirmation:
    """Record the customer's answer. Raises ``AnswerRefused``. The customer and
    token are checked together, and a mismatch in either is the same refusal,
    so a caller learns nothing about which one was wrong."""
    now = repo.now()
    confirmation = repo.get_confirmation(confirmation_id)
    if confirmation is None:
        raise AnswerRefused("not_found")
    customer_ok = hmac.compare_digest(confirmation.user_id.encode(), user_id.encode("utf-8", "replace"))
    if not (token_matches(confirmation, token, secret) and customer_ok):
        raise AnswerRefused("wrong_customer")
    if confirmation.status is ConfirmationStatus.PENDING and now >= confirmation.expires_at:
        repo.settle_confirmation(confirmation_id, ConfirmationStatus.EXPIRED, None)
        raise AnswerRefused("expired")
    if confirmation.status is ConfirmationStatus.EXPIRED:
        raise AnswerRefused("expired")

    status, decision, note = _OUTCOMES[reply]
    settled = repo.settle_confirmation(confirmation_id, status, now)
    if settled is None:  # answered already, possibly a moment ago by a concurrent request
        raise AnswerRefused("already_answered")

    repo.save_review(Review(
        transaction_id=confirmation.transaction_id, decision=decision, note=note, reviewed_at=now, source="customer",
    ))
    if reply is Answer.NO:
        case = case_for(repo, confirmation.transaction_id)
        if case is not None and not case.status.closed and case.escalated_at is None:
            repo.save_case(case.model_copy(update={"escalated_at": now}))
    return settled


# --- Labels ---------------------------------------------------------------------------

STATUS_LABELS = {
    ConfirmationStatus.PENDING: "Waiting for the customer",
    ConfirmationStatus.CUSTOMER_CONFIRMED: "Customer confirmed it was them",
    ConfirmationStatus.CUSTOMER_DENIED: "Customer said it wasn't them",
    ConfirmationStatus.EXPIRED: "No answer in time: analyst follow-up needed",
}

_ID_RE = re.compile(r"^conf-[0-9]{1,12}$")


def valid_id(confirmation_id: str) -> bool:
    return bool(_ID_RE.fullmatch(confirmation_id))
