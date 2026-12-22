from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Category(str, Enum):
    GROCERIES = "groceries"
    RESTAURANTS = "restaurants"
    GAS = "gas"
    RETAIL = "retail"
    ELECTRONICS = "electronics"
    TRAVEL = "travel"
    ENTERTAINMENT = "entertainment"
    UTILITIES = "utilities"
    HEALTHCARE = "healthcare"
    GIFT_CARDS = "gift_cards"
    CASH_ADVANCE = "cash_advance"
    JEWELRY = "jewelry"


HIGH_RISK_CATEGORIES: frozenset[Category] = frozenset(
    {Category.GIFT_CARDS, Category.CASH_ADVANCE, Category.JEWELRY, Category.ELECTRONICS}
)


class TransactionKind(str, Enum):
    """How money leaves the account. An enum value like ``category``: clients
    map it to display text and never show it raw."""

    # Paying a merchant: every card purchase, and the default.
    PAYMENT = "payment"
    # Sending money to another account.
    TRANSFER = "transfer"
    # Taking money out as cash, or out of the service to a bank account.
    CASH_OUT = "cash_out"


class Transaction(BaseModel):
    transaction_id: str
    user_id: str
    amount: float = Field(gt=0)
    merchant: str
    category: Category
    timestamp: datetime
    city: str
    state: str
    latitude: float
    longitude: float
    kind: TransactionKind = TransactionKind.PAYMENT
    # The account the money goes to, when known (a transfer's payee). Known when
    # the transaction is made, so a rule may read it.
    counterparty: Optional[str] = None
    # Set by the enrichment step (``app.enrichment``), never by a rule: True when
    # no earlier transaction anywhere in the bank sent money to ``counterparty``,
    # False when one did, None when not computed or there is no counterparty.
    # Rules read this field instead of bank-wide state.
    destination_first_seen: Optional[bool] = None
    # Ground truth for evaluation only. Never surfaced to users.
    is_fraud: bool = False


class UserProfile(BaseModel):
    user_id: str
    home_city: str
    home_state: str
    home_latitude: float
    home_longitude: float
    avg_amount: float
    std_amount: float
    typical_categories: list[Category]
    active_hour_start: int = Field(ge=0, le=23)
    active_hour_end: int = Field(ge=0, le=23)


class FraudFlag(BaseModel):
    rule: str
    severity: float = Field(ge=0.0, le=1.0)
    weight: float
    detail: str

    @property
    def points(self) -> float:
        return self.severity * self.weight


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


# The lowest score of each level above low, highest level first. Part of the
# rule registry's version (see ``registry_version.py``): a change here changes decisions.
LEVEL_MIN_SCORES: tuple[tuple[RiskLevel, float], ...] = (
    (RiskLevel.CRITICAL, 75),
    (RiskLevel.HIGH, 50),
    (RiskLevel.MEDIUM, 25),
)


class ExplanationSubject(BaseModel):
    """What was assessed, described for the explainer.

    Each detection engine builds one, so the explainer never needs to know which
    engine produced the flags. Every string here is reader-facing.
    """

    # What the thing is called in a sentence: "transaction", "message".
    noun: str
    # Labelled facts shown to the model, in order: ("Amount", "$12.00").
    facts: list[tuple[str, str]] = Field(default_factory=list)
    # Opens the deterministic explanation, completed by " scored ...":
    # "This transaction of $12.00 at “Shop”" (submitted text is quoted).
    summary: str
    review_threshold: float
    # The recommended action for each risk level, used when the model is not.
    actions: dict[RiskLevel, str]


class RiskAssessment(BaseModel):
    transaction_id: str
    risk_score: float
    risk_level: RiskLevel
    flags: list[FraudFlag] = Field(default_factory=list)

    @staticmethod
    def level_for(score: float) -> RiskLevel:
        for level, minimum in LEVEL_MIN_SCORES:
            if score >= minimum:
                return level
        return RiskLevel.LOW


class AuditFlag(BaseModel):
    """One indicator as it fired in an audited decision, with its points."""

    model_config = ConfigDict(frozen=True)

    rule: str
    severity: float
    weight: float
    points: float
    detail: str


class AuditRecord(BaseModel):
    """One decision, as made: append-only, and never changed once stored.

    ``sequence`` is assigned by the store, in the order records are appended.
    ``explanation_source`` is ``None`` when the decision was recorded without an
    explanation, "model" when a language model wrote it, and "template" when the
    deterministic fallback did.
    """

    model_config = ConfigDict(frozen=True)

    sequence: int = 0
    transaction_id: str
    # Naive UTC, like every other time FinShield stores.
    recorded_at: datetime
    registry_version: str
    # The changelog's label for the version when the record was made.
    registry_label: str
    review_threshold: float
    risk_score: float
    risk_level: RiskLevel
    flags: tuple[AuditFlag, ...] = ()
    explanation_source: Optional[Literal["model", "template"]] = None
    # The enrichment input the decision was made with, so replay can reproduce it
    # without recomputing bank-wide state (which moves on as transactions arrive).
    destination_first_seen: Optional[bool] = None

    @property
    def flagged_for_review(self) -> bool:
        return self.risk_score >= self.review_threshold


class ReviewDecision(str, Enum):
    """An analyst's decision on a transaction flagged for review. An enum value
    like ``risk_level``: clients map it to display text through a fixed lookup."""

    # The flag was right: the analyst confirmed the risk.
    CONFIRMED = "confirmed"
    # The flag was wrong: the transaction is legitimate.
    FALSE_POSITIVE = "false_positive"


LabelSource = Literal["analyst", "customer"]
LABEL_SOURCES: tuple[str, ...] = ("analyst", "customer")


class Review(BaseModel):
    """The current analyst decision on one transaction. A new decision replaces
    the old one. It never changes the stored assessment: scores stay the engine's."""

    transaction_id: str
    decision: ReviewDecision
    note: str = ""
    # Naive UTC, like every other time FinShield stores.
    reviewed_at: datetime
    # Who gave the label. A transaction holds at most one current label per
    # source, so a customer's answer sits next to an analyst's review rather
    # than replacing it.
    source: LabelSource = "analyst"


class CaseStatus(str, Enum):
    """Where an investigation stands. Enum values are never shown to users:
    clients map them to display text through a fixed lookup."""

    OPEN = "open"
    UNDER_REVIEW = "under_review"
    # The analyst's decision, not the engine's: the engine only assesses risk.
    CLOSED_FRAUD = "closed_fraud"
    CLOSED_LEGITIMATE = "closed_legitimate"

    @property
    def closed(self) -> bool:
        return self in (CaseStatus.CLOSED_FRAUD, CaseStatus.CLOSED_LEGITIMATE)


class CaseSummary(BaseModel):
    """The case narrative. Drafted by the model or the template, then editable
    by the analyst. It is never sent anywhere automatically."""

    text: str
    source: Literal["model", "template", "analyst"]
    # Why the template was used; ``None`` for a model draft or an analyst edit.
    fallback_reason: Optional[str] = None
    approved: bool = False
    updated_at: datetime


class Case(BaseModel):
    """A customer's related flagged activity, grouped for one analyst to work
    through. Grouping is deterministic (``cases.group_flagged``); only the status,
    summary and closing decision change after a case is opened."""

    case_id: str
    user_id: str
    # The flagged transactions in the case, oldest first.
    transaction_ids: tuple[str, ...]
    # Timestamps of the first and last flagged transaction (naive UTC).
    first_activity_at: datetime
    last_activity_at: datetime
    window_hours: float
    status: CaseStatus = CaseStatus.OPEN
    summary: Optional[CaseSummary] = None
    closed_at: Optional[datetime] = None
    close_note: str = ""
    # Set when a customer said a transaction in the case was not theirs: the
    # case needs an analyst first. Never changes a score.
    escalated_at: Optional[datetime] = None


class ConfirmationStatus(str, Enum):
    """A simulated customer confirmation. Enum values are never shown to users."""

    PENDING = "pending"
    # "Yes, this was me".
    CUSTOMER_CONFIRMED = "customer_confirmed"
    # "No, this wasn't me".
    CUSTOMER_DENIED = "customer_denied"
    # No answer in time: flagged for analyst follow-up.
    EXPIRED = "expired"


class Confirmation(BaseModel):
    """A simulated "did you make this purchase?" message to the customer, built
    from a fixed template (never by a model). Nothing is ever sent: the demo
    inbox is the only place it appears. Holds no token: tokens are derived
    from a server secret on demand (see ``confirmations.token_for``)."""

    confirmation_id: str
    transaction_id: str
    user_id: str
    message: str
    created_at: datetime
    expires_at: datetime
    status: ConfirmationStatus = ConfirmationStatus.PENDING
    answered_at: Optional[datetime] = None
