"""Routes: demo customers, the customer inbox and simulated confirmations. Moved from app/main.py."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .. import confirmations, limits
from ..deps import ConfirmationView, CustomerView, get_repository
from ..models import ConfirmationStatus
from ..repository import TransactionRepository


router = APIRouter()

@router.get("/users", response_model=list[CustomerView])
def list_users(repo: TransactionRepository = Depends(get_repository)) -> list[CustomerView]:
    return [
        CustomerView.of(profile, len(repo.get_user_transactions(profile.user_id)))
        for profile in repo.list_profiles()
    ]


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


@router.get("/customers/{user_id}/inbox", response_model=Inbox)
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


@router.get("/confirmations", response_model=list[ConfirmationView])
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


@router.post("/confirmations/{confirmation_id}/answer", response_model=ConfirmationView)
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
