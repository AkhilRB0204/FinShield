"""Routes: scoring a transaction, the transaction list, a transaction's detail, neighbourhood and audit. Moved from app/main.py."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .. import baseline, confirmations
from ..audit import record_explanation
from ..deps import (
    _explain,
    AnalyzeResponse,
    AssessmentView,
    ConfirmationView,
    explanation_source,
    ExplanationParts,
    ExplanationSource,
    get_repository,
    get_shadow,
    IndicatorView,
    not_triggered,
    ReviewView,
    ScoreBreakdown,
    Text,
    TransactionView,
)
from ..detection import assess, transaction_subject
from ..generator import CITIES, haversine_miles
from ..models import AuditRecord, Category, RiskLevel, Transaction
from ..registry_version import label_for, UNRELEASED
from ..replay import Replay, replay, rule_label as replay_rule_label
from ..repository import TransactionRepository
from ..shadow import ShadowSetting


# The same logger main.py uses, so log lines are unchanged.
logger = logging.getLogger("uvicorn.error")
router = APIRouter()

def _shadow_check(shadow: ShadowSetting, repo: TransactionRepository, txn, profile, history, assessment) -> None:
    """Shadow a live check after it is scored. Never raises: shadow mode cannot
    change or fail a live answer."""
    if shadow.mode is None:
        return
    try:
        shadow.mode.observe(txn, profile, history, assessment, repo.review_threshold, repo.registry_version.version_id)
    except Exception:
        logger.exception("Shadow scoring failed; the live answer is unaffected.")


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


@router.post("/analyze", response_model=AnalyzeResponse)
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
    # Display only, counted after scoring from the same history (see baseline.py).
    prior = baseline.prior_count(txn, history)
    context = {"prior_transactions": prior, "baseline_strength": baseline.strength(prior)}
    if not explanation:
        return AnalyzeResponse(assessment=view, **context)

    written = _explain(http_request, transaction_subject(txn, repo.review_threshold), assessment, repo.rules)
    return AnalyzeResponse(
        assessment=view,
        **context,
        explanation=written.explanation,
        action=baseline.recommended_action(written.action, assessment.risk_level, view.flagged_for_review, prior),
        explanation_source=explanation_source(written),
        explanation_parts=ExplanationParts.of(written),
    )


@router.get("/transactions", response_model=list[TransactionView])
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
    priors = baseline.PriorCounter(repo.get_user_transactions)
    for txn in repo.list_transactions(user_id=user_id, flagged_only=flagged_only, limit=fetch_limit):
        assessment = repo.get_assessment(txn.transaction_id)
        if assessment is None:
            continue
        views.append(TransactionView.of(txn, assessment, repo.review_threshold, priors(txn)))
    if order == "risk":
        # Ties break on id so the order is the same on every request.
        views.sort(key=lambda v: (-v.risk_score, v.transaction_id))
        views = views[:limit]
    return views


@router.get("/transactions/{transaction_id}/neighborhood")
def transaction_neighborhood(
    transaction_id: str = Path(..., max_length=64),
    repo: TransactionRepository = Depends(get_repository),
) -> dict:
    """The accounts around a transaction in the 7 days before it: who else paid the
    same payee and who else the customer paid. Uses only earlier transactions. Read-only;
    it changes no score."""
    from ..graph import neighborhood

    result = neighborhood(repo, transaction_id)
    if result is None:
        raise HTTPException(status_code=404, detail="No such transaction.")
    return result


@router.get("/transactions/{transaction_id}", response_model=TransactionDetail)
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

    prior = baseline.prior_count(txn, repo.get_user_transactions(txn.user_id))
    base = TransactionView.of(txn, assessment, repo.review_threshold, prior)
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
        detail.action = baseline.recommended_action(
            written.action, assessment.risk_level, detail.flagged_for_review, detail.prior_transactions
        )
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


@router.get("/audit/{transaction_id}", response_model=AuditView)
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
