"""How much history stands behind a transaction's score: its baseline strength.

A low score means different things for a customer with a long, ordinary history
and for one with almost none. For the second, several rules could not judge the
transaction at all, so the low score is "not enough evidence", not "low risk".
This module says which of those a score is, by counting the customer's
transactions before this one, the same set ``detection.assess`` scores against
(same customer, strictly earlier timestamp).

It is a label for the people and the analyst reading a score. It is computed when
a response is built, never in the scoring path: no score, flag, weight, level or
threshold depends on it, and the registry's version id does not include it.
"""

from __future__ import annotations

from bisect import bisect_left
from typing import Iterable, Literal

from .models import RiskLevel, Transaction
from .rules import RULES

BaselineStrength = Literal["strong", "limited", "insufficient"]

# The cutoffs are the live rules' own history requirements, read from the
# registry so the label cannot drift from what the rules actually do:
# - Below Account drain's ``min_history`` (5), that rule does not judge the
#   customer at all: the baseline is "insufficient".
# - Below Amount anomaly's ``min_history`` (10), it still does not: "limited".
# - At 10 or more, every rule that needs history can judge them: "strong".
INSUFFICIENT_BELOW: int = RULES["account_drain"].params["min_history"]
LIMITED_BELOW: int = RULES["amount_anomaly"].params["min_history"]

# Plain words for each level, for display and for the analyst's tools.
LABELS: dict[str, str] = {"strong": "Strong", "limited": "Limited", "insufficient": "Insufficient"}


def strength(prior_transactions: int) -> BaselineStrength:
    """The baseline strength for a customer with this many earlier transactions."""
    if prior_transactions < INSUFFICIENT_BELOW:
        return "insufficient"
    if prior_transactions < LIMITED_BELOW:
        return "limited"
    return "strong"


def prior_count(txn: Transaction, history: Iterable[Transaction]) -> int:
    """The customer's transactions strictly before ``txn``, as ``assess`` counts them."""
    return sum(1 for t in history if t.user_id == txn.user_id and t.timestamp < txn.timestamp)


class PriorCounter:
    """Prior counts for many transactions, reading each customer's history once.

    ``history_for(user_id)`` returns that customer's transactions; the counter
    sorts their timestamps once and answers each lookup by bisection.
    """

    def __init__(self, history_for):
        self._history_for = history_for
        self._times: dict[str, list] = {}

    def __call__(self, txn: Transaction) -> int:
        times = self._times.get(txn.user_id)
        if times is None:
            times = sorted(t.timestamp for t in self._history_for(txn.user_id) if t.user_id == txn.user_id)
            self._times[txn.user_id] = times
        return bisect_left(times, txn.timestamp)


def describe(prior_transactions: int) -> str:
    """One plain sentence on what the baseline means for reading the score."""
    level = strength(prior_transactions)
    count = f"{prior_transactions} prior transaction{'' if prior_transactions == 1 else 's'}"
    if level == "strong":
        return f"Strong baseline: {count}, enough for every history-based indicator to judge this customer."
    if level == "limited":
        return (
            f"Limited baseline: only {count}, so some history-based indicators cannot judge this customer yet; "
            "a low score is weaker evidence than usual."
        )
    return (
        f"Insufficient baseline: only {count}, so several history-based indicators cannot judge this customer "
        "yet; a low score here means not enough evidence, not low risk."
    )


def recommended_action(action: str, level: RiskLevel, flagged: bool, prior_transactions: int) -> str:
    """The recommended action to show, given the baseline behind the score.

    Only the low-risk "no action needed" wording changes, and only for a weak
    (limited or insufficient) baseline: with little history, "proceed normally"
    would overstate what a low score shows. A flagged transaction, any other
    level, and a strong baseline keep the subject's own wording. Explanation text
    only; the score and the decision are already settled.
    """
    if flagged or level != RiskLevel.LOW or strength(prior_transactions) == "strong":
        return action
    plural = "" if prior_transactions == 1 else "s"
    return (
        f"No rule flagged this, but with only {prior_transactions} prior transaction{plural} the baseline is weak. "
        "Review it if anything else looks unusual."
    )
