"""Shared by the routers: the store and shadow dependencies, models used by more than one router, and the explanation cache. Moved from app/main.py."""

from __future__ import annotations

import os
import threading
from datetime import datetime
from functools import lru_cache
from typing import Annotated, Any, Literal, Mapping, Optional

from fastapi import Request
from pydantic import AfterValidator, BaseModel, Field

from . import baseline, confirmations, limits, llm
from .baseline import BaselineStrength
from .detection import category_label
from .explainer import Explanation, indicator_label
from .lru import LockTable, LRUCache
from .models import (
    Confirmation,
    ConfirmationStatus,
    FraudFlag,
    LabelSource,
    Review,
    ReviewDecision,
    RiskAssessment,
    RiskLevel,
    Transaction,
    UserProfile,
)
from .repository import InMemoryRepository, TransactionRepository
from .rules import MAX_SCORE, RuleConfig, UNCORROBORATED_MAX_SCORE
from .scoring import breakdown_figures
from .shadow import shadow_from_env, ShadowSetting
from .sql_repository import SqliteRepository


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
        figures = breakdown_figures(assessment, rules)
        return cls(
            indicator_points=figures.indicator_points,
            compound_multiplier=figures.compound_multiplier,
            compound_bonus=figures.compound_bonus,
            uncapped_score=figures.uncapped_score,
            cap=figures.cap,
            capped=figures.capped,
            cap_reason=(
                f"Held at {UNCORROBORATED_MAX_SCORE:g} because only the purchase itself stands out: "
                "a higher score needs another signal, such as an unusual place, hour or pace."
                if figures.cap < MAX_SCORE and figures.capped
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
    # How much history stands behind the score (see ``baseline.py``): the customer's
    # transactions before this one, and "strong", "limited" or "insufficient".
    # Display only; no score depends on it. None where a view does not compute it.
    prior_transactions: Optional[int] = Field(None, description="The customer's transactions before this one, the history its score was judged against. Display only: no score depends on it.")
    baseline_strength: Optional[BaselineStrength] = Field(None, description="How much history stands behind the score: \"strong\" (10 or more prior transactions), \"limited\" (5 to 9) or \"insufficient\" (0 to 4), from the live rules' own history requirements. A low score on an insufficient baseline means not enough evidence, not low risk. Display only.")

    @classmethod
    def of(
        cls,
        txn: Transaction,
        assessment: RiskAssessment,
        review_threshold: float,
        prior_transactions: Optional[int] = None,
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
            prior_transactions=prior_transactions,
            baseline_strength=None if prior_transactions is None else baseline.strength(prior_transactions),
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
    # Personal details were taken out of what was sent to the model.
    personal_details_hidden: bool = False

    @classmethod
    def of(cls, written: Explanation) -> "ExplanationParts":
        return cls(summary=written.summary, indicators_mentioned=written.indicators_mentioned, caveats=written.caveats,
                   personal_details_hidden=written.personal_details_hidden)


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
    from . import main  # looked up on app.main at call time, where tests patch ``explain``

    explain = main.explain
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


MAX_REVIEW_NOTE = 1000


class AnalyzeResponse(BaseModel):
    assessment: AssessmentView
    # For a transaction: the customer's earlier transactions and the baseline strength
    # they give (see ``baseline.py``). Display only; None for a message.
    prior_transactions: Optional[int] = Field(None, description="For a transaction: the customer's transactions before it. None for a message. Display only.")
    baseline_strength: Optional[BaselineStrength] = Field(None, description="For a transaction: \"strong\", \"limited\" or \"insufficient\" (see the transaction views). None for a message. Display only.")
    explanation: Optional[str] = None
    action: Optional[str] = None
    explanation_source: Optional[ExplanationSource] = None
    explanation_parts: Optional[ExplanationParts] = None
