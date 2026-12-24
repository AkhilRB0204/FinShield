"""The scoring pipeline both stores run when they are built from a dataset:
enrich, score, record the rules version, and audit each decision.

``InMemoryRepository`` and ``SqliteRepository`` used to repeat these steps; one
helper keeps them from drifting apart, which ``tests/test_sql_repository.py``
relies on (both stores must return identical results).
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, ContextManager, Iterable, Mapping

from .audit import audit_record
from .detection import assess_all
from .enrichment import enrich_destinations
from .models import AuditRecord, RiskAssessment, Transaction, UserProfile
from .registry_version import RegistryVersion, current_version
from .rules import RuleConfig

Step = Callable[[str], ContextManager]


def _no_step(name: str) -> ContextManager:
    return nullcontext()


@dataclass(frozen=True)
class ScoredDataset:
    """A dataset after the pipeline: transactions in time order, enriched with
    bank-wide facts, and their assessments in the same order."""

    transactions: list[Transaction]
    assessments: list[RiskAssessment]
    version: RegistryVersion

    def audit_records(self, review_threshold: float, scored_at: datetime) -> list[AuditRecord]:
        """One record per decision, in time order, as stored in the audit trail.
        Each keeps the transaction's recorded ``destination_first_seen`` so a
        replay sees what the decision saw."""
        return [
            audit_record(a, self.version, review_threshold, scored_at, destination_first_seen=t.destination_first_seen)
            for a, t in zip(self.assessments, self.transactions)
        ]


def score_dataset(
    profiles: Iterable[UserProfile],
    transactions: Iterable[Transaction],
    rules: Mapping[str, RuleConfig],
    review_threshold: float,
    step: Step = _no_step,
) -> ScoredDataset:
    """Enrich then score ``transactions``. Enrichment runs first, so rules read
    bank-wide facts from the transaction and never from the store. ``step(name)``
    wraps each stage (the SQLite store passes its memory diagnostics)."""
    with step("enrichment"):
        chronological = enrich_destinations(transactions)
    with step("scoring"):
        assessments = assess_all(chronological, list(profiles), rules)
    return ScoredDataset(chronological, assessments, current_version(rules, review_threshold))
