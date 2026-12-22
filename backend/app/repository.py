"""The storage boundary the API depends on.

The API layer knows only ``TransactionRepository``, so a Postgres-backed store
is a second implementation of this protocol rather than a rewrite of the routes.

``InMemoryRepository`` holds the generated dataset and scores it once at
construction. Assessments are deterministic, so a cached assessment and a freshly
computed one are the same assessment.
"""

from __future__ import annotations

import copy
import threading
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, runtime_checkable

from .audit import audit_record, utc_now
from .enrichment import enrich_destinations
from .detection import assess_all
from .generator import generate_dataset
from .models import (
    AuditRecord,
    Case,
    Confirmation,
    ConfirmationStatus,
    LabelSource,
    Review,
    RiskAssessment,
    Transaction,
    UserProfile,
)
from .registry_version import RegistryVersion, current_version
from .rules import REVIEW_THRESHOLD, RULES, RuleConfig


@runtime_checkable
class TransactionRepository(Protocol):
    """Read access to customers, transactions, and their risk assessments."""

    # Scores at or above this are flagged for review. Carried on the repository so
    # a store configured with a different registry reports its own threshold.
    review_threshold: float
    # The registry the assessments were scored with, so a reader can list every
    # rule that was checked, not only those that fired.
    rules: Mapping[str, RuleConfig]

    def list_profiles(self) -> list[UserProfile]: ...

    def get_profile(self, user_id: str) -> Optional[UserProfile]: ...

    def get_user_transactions(self, user_id: str) -> list[Transaction]: ...

    def list_transactions(
        self,
        user_id: Optional[str] = None,
        flagged_only: bool = False,
        limit: Optional[int] = None,
    ) -> list[Transaction]: ...

    def get_transaction(self, transaction_id: str) -> Optional[Transaction]: ...

    def get_assessment(self, transaction_id: str) -> Optional[RiskAssessment]: ...

    def is_flagged(self, transaction_id: str) -> bool: ...

    # Analyst reviews: the one thing a store holds that changes after it is built.
    # A review never alters a transaction or its assessment.

    def save_review(self, review: Review) -> Review:
        """Store ``review``, replacing any earlier one for the same transaction.
        Raises ``KeyError`` for a transaction the store does not hold."""
        ...

    def get_review(self, transaction_id: str, source: LabelSource = "analyst") -> Optional[Review]:
        """The current label from ``source`` (an analyst's review by default)."""
        ...

    def list_reviews(self, source: Optional[LabelSource] = None) -> list[Review]:
        """Every current label, or only those from ``source``, most recently given
        first; ties by transaction id, then source."""
        ...

    # Simulated customer confirmations (see ``confirmations``).

    def add_confirmation(self, confirmation: Confirmation) -> Confirmation:
        """Store ``confirmation`` unless one with its id is stored; return the stored one."""
        ...

    def get_confirmation(self, confirmation_id: str) -> Optional[Confirmation]: ...

    def list_confirmations(self, user_id: Optional[str] = None) -> list[Confirmation]:
        """Newest first; ties by id."""
        ...

    def settle_confirmation(
        self, confirmation_id: str, status: ConfirmationStatus, at: Optional[datetime]
    ) -> Optional[Confirmation]:
        """Move a pending confirmation to ``status``, atomically: returns the
        updated confirmation, or ``None`` when it was no longer pending, so two
        answers can never both be accepted."""
        ...

    # Investigation cases (see ``cases``). Like reviews, they never alter a
    # transaction or its assessment.

    def add_case(self, case: Case) -> Case:
        """Store ``case`` unless one with its id is already stored, and return the
        stored one: building cases twice never resets an analyst's work."""
        ...

    def save_case(self, case: Case) -> Case:
        """Replace the stored case with ``case``. Raises ``KeyError`` when there is none."""
        ...

    def get_case(self, case_id: str) -> Optional[Case]: ...

    def list_cases(self) -> list[Case]:
        """Every case, most recent activity first; ties by case id."""
        ...


    # The audit trail. Append-only: there is deliberately no method to change or
    # remove a record or a registry version.

    # The registry version the store's assessments were scored with.
    registry_version: RegistryVersion

    def now(self) -> datetime:
        """The store's clock, naive UTC. Injectable so tests can compare stores."""
        ...

    def append_audit(self, record: AuditRecord) -> AuditRecord:
        """Append ``record`` and return it with its ``sequence``, which counts up
        from 1 across the whole store. Raises ``KeyError`` for a transaction the
        store does not hold."""
        ...

    def list_audit(self, transaction_id: str) -> list[AuditRecord]:
        """Every record for one transaction, oldest first."""
        ...

    def save_registry_version(self, version: RegistryVersion) -> None:
        """Keep a version's snapshot, so a later replay can show what changed.
        Saving a version that is already kept changes nothing."""
        ...

    def get_registry_snapshot(self, version_id: str) -> Optional[dict[str, Any]]: ...


def newest_reviews_first(reviews: Iterable[Review]) -> list[Review]:
    return sorted(reviews, key=lambda r: (r.reviewed_at, r.transaction_id, r.source), reverse=True)


def newest_confirmations_first(items: Iterable[Confirmation]) -> list[Confirmation]:
    return sorted(items, key=lambda c: (c.created_at, c.confirmation_id), reverse=True)


def newest_cases_first(cases: Iterable[Case]) -> list[Case]:
    return sorted(cases, key=lambda c: (c.last_activity_at, c.case_id), reverse=True)


class InMemoryRepository:
    """``TransactionRepository`` over an in-memory dataset."""

    def __init__(
        self,
        profiles: Iterable[UserProfile],
        transactions: Iterable[Transaction],
        rules: Mapping[str, RuleConfig] = RULES,
        review_threshold: float = REVIEW_THRESHOLD,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._clock = clock
        self._profiles = list(profiles)
        self._profile_by_id = {p.user_id: p for p in self._profiles}
        self.review_threshold = review_threshold
        self.rules = rules

        # Enrichment runs before scoring: bank-wide facts become fields on each transaction.
        chronological = enrich_destinations(transactions)
        self._transactions = chronological
        self._transaction_by_id = {t.transaction_id: t for t in chronological}
        # Newest first: that is the order a reviewer wants a list in.
        self._newest_first = list(reversed(chronological))

        self._by_user: dict[str, list[Transaction]] = {p.user_id: [] for p in self._profiles}
        for txn in chronological:
            self._by_user.setdefault(txn.user_id, []).append(txn)

        self._assessment_by_id = {
            a.transaction_id: a for a in assess_all(chronological, self._profiles, rules)
        }
        self._reviews: dict[tuple[str, str], Review] = {}
        self._confirmations: dict[str, Confirmation] = {}
        self._reviews_lock = threading.Lock()
        self._cases: dict[str, Case] = {}
        self._cases_lock = threading.Lock()

        # The audit trail: one record per transaction as scored, in time order.
        self._audit_lock = threading.Lock()
        self._audit: list[AuditRecord] = []
        self._audit_by_id: dict[str, list[AuditRecord]] = {}
        self._snapshots: dict[str, dict[str, Any]] = {}
        self.registry_version = current_version(rules, review_threshold)
        self.save_registry_version(self.registry_version)
        scored_at = self.now()
        for txn in chronological:
            assessment = self._assessment_by_id[txn.transaction_id]
            self.append_audit(audit_record(assessment, self.registry_version, review_threshold, scored_at,
                                           destination_first_seen=txn.destination_first_seen))

    @classmethod
    def from_generated(cls, **kwargs) -> "InMemoryRepository":
        """Build a repository from the synthetic generator. ``kwargs`` go to
        ``generate_dataset``."""
        profiles, transactions = generate_dataset(**kwargs)
        return cls(profiles, transactions)

    def list_profiles(self) -> list[UserProfile]:
        return list(self._profiles)

    def get_profile(self, user_id: str) -> Optional[UserProfile]:
        return self._profile_by_id.get(user_id)

    def get_user_transactions(self, user_id: str) -> list[Transaction]:
        """This user's transactions, oldest first."""
        return list(self._by_user.get(user_id, ()))

    def list_transactions(
        self,
        user_id: Optional[str] = None,
        flagged_only: bool = False,
        limit: Optional[int] = None,
    ) -> list[Transaction]:
        """Transactions newest first. ``limit`` of ``None`` returns all matches."""
        if limit is not None and limit <= 0:
            return []
        source = self._newest_first if user_id is None else reversed(self.get_user_transactions(user_id))
        selected: list[Transaction] = []
        for txn in source:
            if flagged_only and not self.is_flagged(txn.transaction_id):
                continue
            selected.append(txn)
            if limit is not None and len(selected) == limit:
                break
        return selected

    def get_transaction(self, transaction_id: str) -> Optional[Transaction]:
        return self._transaction_by_id.get(transaction_id)

    def get_assessment(self, transaction_id: str) -> Optional[RiskAssessment]:
        return self._assessment_by_id.get(transaction_id)

    def is_flagged(self, transaction_id: str) -> bool:
        assessment = self._assessment_by_id.get(transaction_id)
        return assessment is not None and assessment.risk_score >= self.review_threshold

    def save_review(self, review: Review) -> Review:
        if review.transaction_id not in self._transaction_by_id:
            raise KeyError(review.transaction_id)
        stored = review.model_copy()
        with self._reviews_lock:
            self._reviews[(review.transaction_id, review.source)] = stored
        return stored.model_copy()

    def get_review(self, transaction_id: str, source: LabelSource = "analyst") -> Optional[Review]:
        with self._reviews_lock:
            review = self._reviews.get((transaction_id, source))
        return review.model_copy() if review is not None else None

    def list_reviews(self, source: Optional[LabelSource] = None) -> list[Review]:
        with self._reviews_lock:
            reviews = [r.model_copy() for r in self._reviews.values() if source is None or r.source == source]
        return newest_reviews_first(reviews)

    def add_confirmation(self, confirmation: Confirmation) -> Confirmation:
        if confirmation.transaction_id not in self._transaction_by_id:
            raise KeyError(confirmation.transaction_id)
        with self._reviews_lock:
            stored = self._confirmations.setdefault(confirmation.confirmation_id, confirmation.model_copy())
            return stored.model_copy()

    def get_confirmation(self, confirmation_id: str) -> Optional[Confirmation]:
        with self._reviews_lock:
            found = self._confirmations.get(confirmation_id)
        return found.model_copy() if found is not None else None

    def list_confirmations(self, user_id: Optional[str] = None) -> list[Confirmation]:
        with self._reviews_lock:
            found = [c.model_copy() for c in self._confirmations.values() if user_id is None or c.user_id == user_id]
        return newest_confirmations_first(found)

    def settle_confirmation(
        self, confirmation_id: str, status: ConfirmationStatus, at: Optional[datetime]
    ) -> Optional[Confirmation]:
        with self._reviews_lock:
            current = self._confirmations.get(confirmation_id)
            if current is None or current.status is not ConfirmationStatus.PENDING:
                return None
            updated = current.model_copy(update={"status": status, "answered_at": at})
            self._confirmations[confirmation_id] = updated
        return updated.model_copy()

    def add_case(self, case: Case) -> Case:
        if case.user_id not in self._profile_by_id:
            raise KeyError(case.user_id)
        with self._cases_lock:
            stored = self._cases.setdefault(case.case_id, case.model_copy(deep=True))
            return stored.model_copy(deep=True)

    def save_case(self, case: Case) -> Case:
        with self._cases_lock:
            if case.case_id not in self._cases:
                raise KeyError(case.case_id)
            self._cases[case.case_id] = case.model_copy(deep=True)
        return case.model_copy(deep=True)

    def get_case(self, case_id: str) -> Optional[Case]:
        with self._cases_lock:
            case = self._cases.get(case_id)
        return case.model_copy(deep=True) if case is not None else None

    def list_cases(self) -> list[Case]:
        with self._cases_lock:
            cases = [c.model_copy(deep=True) for c in self._cases.values()]
        return newest_cases_first(cases)

    # Records are frozen models with frozen flags, so handing out the stored
    # objects is safe: nobody can change one.

    def now(self) -> datetime:
        return self._clock()

    def append_audit(self, record: AuditRecord) -> AuditRecord:
        if record.transaction_id not in self._transaction_by_id:
            raise KeyError(record.transaction_id)
        with self._audit_lock:
            stored = record.model_copy(update={"sequence": len(self._audit) + 1})
            self._audit.append(stored)
            self._audit_by_id.setdefault(record.transaction_id, []).append(stored)
        return stored

    def list_audit(self, transaction_id: str) -> list[AuditRecord]:
        with self._audit_lock:
            return list(self._audit_by_id.get(transaction_id, ()))

    def save_registry_version(self, version: RegistryVersion) -> None:
        with self._audit_lock:
            self._snapshots.setdefault(version.version_id, copy.deepcopy(version.snapshot))

    def get_registry_snapshot(self, version_id: str) -> Optional[dict[str, Any]]:
        with self._audit_lock:
            snapshot = self._snapshots.get(version_id)
        return copy.deepcopy(snapshot) if snapshot is not None else None
