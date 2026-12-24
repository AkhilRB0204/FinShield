"""How flags become a score. Shared by every detection engine.

An engine decides which flags fire (``detection`` for transactions,
``message_detection`` for messages); this module turns them into a
``RiskAssessment`` the same way for all of them: points summed, a compound
multiplier when several indicators fire together, clamped to ``MAX_SCORE``.
The numbers live in ``rules.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Optional

from .models import FraudFlag, RiskAssessment
from .rules import (
    COMPOUND_BONUS_PER_FLAG,
    COMPOUND_MAX_MULTIPLIER,
    COMPOUND_MIN_FLAGS,
    MAX_SCORE,
    UNCORROBORATED_MAX_SCORE,
    RuleConfig,
)


def flag(name: str, cfg: RuleConfig, severity: float, detail: str) -> FraudFlag:
    """A flag for rule ``name``, carrying its registry weight. Severity is clamped to 0..1."""
    return FraudFlag(rule=name, severity=min(1.0, max(0.0, severity)), weight=cfg.weight, detail=detail)


def compound_multiplier(flag_count: int) -> float:
    if flag_count < COMPOUND_MIN_FLAGS:
        return 1.0
    bonus = COMPOUND_BONUS_PER_FLAG * (flag_count - COMPOUND_MIN_FLAGS + 1)
    return min(COMPOUND_MAX_MULTIPLIER, 1.0 + bonus)


def score_cap(flags: Iterable[FraudFlag], rules: Optional[Mapping[str, RuleConfig]] = None) -> float:
    """The most these flags may score: ``MAX_SCORE``, or ``UNCORROBORATED_MAX_SCORE``
    when every flag comes from a rule that only describes the purchase itself
    (``RuleConfig.corroborates`` is false). Rules missing from ``rules`` count as
    corroborating, and without a registry nothing is held back."""
    flags = list(flags)
    if rules is None or not flags:
        return MAX_SCORE
    if any(rules.get(f.rule) is None or rules[f.rule].corroborates for f in flags):
        return MAX_SCORE
    return UNCORROBORATED_MAX_SCORE


@dataclass(frozen=True)
class BreakdownFigures:
    """How an assessment's points became its score, using the same compound
    and cap rules as ``assessment_from_flags``. Shared by the API's score
    breakdown and the analyst's ``explain_score`` tool, which word it
    differently but must never compute it differently."""

    indicator_points: float
    compound_multiplier: float
    compound_bonus: float
    uncapped_score: float
    cap: float
    capped: bool


def breakdown_figures(
    assessment: RiskAssessment, rules: Optional[Mapping[str, RuleConfig]] = None
) -> BreakdownFigures:
    points = sum(f.points for f in assessment.flags)
    multiplier = compound_multiplier(len(assessment.flags))
    uncapped = points * multiplier
    cap = score_cap(assessment.flags, rules)
    return BreakdownFigures(points, multiplier, uncapped - points, uncapped, cap, uncapped > cap)


def assessment_from_flags(
    subject_id: str, flags: Iterable[FraudFlag], rules: Optional[Mapping[str, RuleConfig]] = None
) -> RiskAssessment:
    """Score a set of flags. ``flags`` should be in registry order: the result
    lists them most points first, and ties keep that order. ``rules`` is the
    registry the flags came from, for the cap on uncorroborated scores."""
    ranked = sorted(flags, key=lambda f: f.points, reverse=True)
    raw = sum(f.points for f in ranked)
    score = min(score_cap(ranked, rules), raw * compound_multiplier(len(ranked)))
    return RiskAssessment(
        transaction_id=subject_id,
        risk_score=score,
        risk_level=RiskAssessment.level_for(score),
        flags=ranked,
    )
