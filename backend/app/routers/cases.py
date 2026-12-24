"""Routes: case investigation (list, detail, summary, close). Moved from app/main.py."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import cases, confirmations, limits, llm
from ..deps import (
    ConfirmationView,
    CustomerView,
    get_repository,
    IndicatorView,
    MAX_REVIEW_NOTE,
    ReviewView,
    Text,
    TransactionView,
)
from ..models import Case, CaseStatus, CaseSummary
from ..repository import TransactionRepository


router = APIRouter()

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


@router.get("/cases", response_model=list[CaseView])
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


@router.get("/cases/{case_id}", response_model=CaseDetail)
def get_case(
    case_id: str = Path(pattern=_CASE_ID), repo: TransactionRepository = Depends(get_repository)
) -> CaseDetail:
    return _case_detail(_open_case(case_id, repo), repo)


@router.post("/cases/{case_id}/summary", response_model=CaseDetail)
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


@router.post("/cases/{case_id}/close", response_model=CaseDetail)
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
