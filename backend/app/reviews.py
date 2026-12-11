"""Analyst review statistics: pure arithmetic over reviews and the stored
assessments. Nothing here scores a transaction or changes an assessment.

- ``reviewed``: transactions with a current analyst decision.
- ``precision``: confirmed / reviewed, the share of reviewed flags the analyst
  agreed with. ``None`` when nothing has been reviewed, rather than a made-up 0.
- ``false_positives_by_rules``: transactions marked as false positives, grouped by
  the exact set of rules that fired on them. Each one is counted once, so the
  group counts add up to ``false_positives``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Optional

from .models import Review, ReviewDecision, RiskAssessment
from .rules import RuleConfig


@dataclass(frozen=True)
class ReviewStats:
    reviewed: int
    confirmed: int
    false_positives: int
    precision: Optional[float]
    # (rule names in registry order, count), largest group first.
    false_positives_by_rules: tuple[tuple[tuple[str, ...], int], ...]


def review_stats(
    reviews: Iterable[Review],
    get_assessment: Callable[[str], Optional[RiskAssessment]],
    rules: Mapping[str, RuleConfig],
) -> ReviewStats:
    reviews = list(reviews)
    confirmed = sum(r.decision is ReviewDecision.CONFIRMED for r in reviews)
    order = {name: i for i, name in enumerate(rules)}
    groups: Counter[tuple[str, ...]] = Counter()
    for review in reviews:
        if review.decision is not ReviewDecision.FALSE_POSITIVE:
            continue
        assessment = get_assessment(review.transaction_id)
        fired = {f.rule for f in assessment.flags} if assessment is not None else set()
        # Rules missing from the registry sort last, by name, so the key is stable.
        groups[tuple(sorted(fired, key=lambda r: (order.get(r, len(order)), r)))] += 1
    false_positives = len(reviews) - confirmed
    return ReviewStats(
        reviewed=len(reviews),
        confirmed=confirmed,
        false_positives=false_positives,
        precision=confirmed / len(reviews) if reviews else None,
        false_positives_by_rules=tuple(
            sorted(groups.items(), key=lambda item: (-item[1], [order.get(r, len(order)) for r in item[0]], item[0]))
        ),
    )
