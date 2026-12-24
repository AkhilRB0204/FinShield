"""Routes: analyst reviews, review statistics, dashboard statistics and the shadow summary. Moved from app/main.py."""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import limits
from ..deps import get_repository, get_shadow, MAX_REVIEW_NOTE, ReviewView, Text
from ..detection import category_label
from ..explainer import indicator_label
from ..models import Category, LabelSource, Review, ReviewDecision, RiskLevel
from ..repository import TransactionRepository
from ..reviews import review_stats
from ..shadow import DEFAULT_EXAMPLES, MAX_EXAMPLES, SHADOW_ENV, ShadowSetting, ShadowSummary


router = APIRouter()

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


_REVIEW_LIMITED = {
    "visitor": "You've saved several reviews in the last minute. Try again shortly.",
    "daily": "The demo has used today's review budget. Reviews will be available again tomorrow.",
}


@router.post("/transactions/{transaction_id}/review", response_model=ReviewView)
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


@router.get("/reviews", response_model=list[ReviewView])
def list_reviews(repo: TransactionRepository = Depends(get_repository)) -> list[ReviewView]:
    """Every current review, most recent first: the export the tuning agent reads
    (``python -m app.tuning_agent --reviews FILE``)."""
    return [ReviewView.of(r) for r in repo.list_reviews()]


@router.get("/reviews/stats", response_model=ReviewStatsView)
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


@router.get("/shadow/summary", response_model=ShadowSummary)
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


@router.get("/stats", response_model=Stats)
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
