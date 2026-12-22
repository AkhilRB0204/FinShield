"""Rule registry: every tunable number in the detection engine lives here.

``RULES`` maps rule name to a ``RuleConfig`` holding the rule's weight and the
thresholds it reads. Detection logic in ``detection.py`` contains no numbers of
its own. The registry is plain data (dataclasses of floats, ints, strings and
lists) so a tuning agent can inspect it, serialize it with
``dataclasses.asdict``, and propose changes against it.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from typing import Any, Mapping


@dataclass
class RuleConfig:
    weight: float
    # Human-readable name for display. Rule keys are snake_case and must never be shown to users.
    label: str
    params: dict[str, Any] = field(default_factory=dict)
    # What the rule looks for, in one plain sentence. Read by the query interface.
    description: str = ""
    # Whether the rule is an independent risk signal. False for rules that only
    # describe the purchase itself (its size, category or roundness): a score
    # built from those alone is held at UNCORROBORATED_MAX_SCORE.
    corroborates: bool = True


# --- Scoring -------------------------------------------------------------------

# Scores at or above this are flagged for review.
REVIEW_THRESHOLD = 30

# Scores at or above this send the customer a (simulated) confirmation message:
# the high-risk boundary, ``models.LEVEL_MIN_SCORES`` (a test keeps them equal).
# ``CONFIRMATION_THRESHOLD`` in the environment overrides it. It never changes a
# score or a level.
CONFIRMATION_THRESHOLD = 50.0

# When COMPOUND_MIN_FLAGS or more rules fire, the summed points are multiplied by
# 1 + COMPOUND_BONUS_PER_FLAG for each flag from the COMPOUND_MIN_FLAGS-th onward,
# capped at COMPOUND_MAX_MULTIPLIER (3 flags -> 1.08, 4 -> 1.16, 5 -> 1.24, 6+ -> 1.30).
COMPOUND_BONUS_PER_FLAG = 0.08
COMPOUND_MIN_FLAGS = 3
COMPOUND_MAX_MULTIPLIER = 1.30

MAX_SCORE = 100.0

# The most a transaction can score when no corroborating rule fired: one large or
# unusual purchase, at home, at a usual hour, with nothing else going on. It stays
# reviewable (above REVIEW_THRESHOLD) but only a combination of signals reaches
# high (50) or critical (75).
UNCORROBORATED_MAX_SCORE = 45.0

# --- Rule thresholds -------------------------------------------------------------

VELOCITY_WINDOW_MINUTES = 30
VELOCITY_THRESHOLD = 2
MAX_TRAVEL_MPH = 500.0
MICRO_AMOUNT_CEILING = 12.0

# --- Registry --------------------------------------------------------------------

# The weights deliberately sum above 100 (275.0 in total). A transaction tripping
# every rule saturates and is clamped to MAX_SCORE rather than landing at some
# arbitrary point below it.
#
# A "curve" param is a list of [x, severity] points: severity is interpolated
# linearly between them and held flat beyond the first and last.
RULES: dict[str, RuleConfig] = {
    "amount_anomaly": RuleConfig(
        # Weighted so that an extreme amount alone reaches 50 points (high risk),
        # while ordinary anomalies (3 to 9 standard deviations) still score 10 to 30.
        weight=50.0,
        label="Amount anomaly",
        corroborates=False,
        description=(
            "An amount far above this customer's usual spending, measured in standard deviations from their "
            "average or against the largest amount they have spent before."
        ),
        params={
            "z_threshold": 3.0,
            "severity_curve": [[3.0, 0.2], [9.0, 0.6], [20.0, 1.0]],
            # Full severity also when the amount is at least this many times the
            # customer's largest earlier transaction, once they have enough history.
            "max_multiple": 10.0,
            "min_history": 10,
        },
    ),
    "micro_amount": RuleConfig(
        weight=22.0,
        label="Micro amount",
        description=(
            "A very small amount that is also well below this customer's average, a pattern consistent with card testing."
        ),
        params={
            # Both conditions are required; either alone produces false positives.
            "ceiling": MICRO_AMOUNT_CEILING,
            "max_z": -2.0,
            "severity": 1.0,
        },
    ),
    "velocity": RuleConfig(
        weight=25.0,
        label="Velocity",
        description=(
            "Several transactions from the same customer within a short window of time."
        ),
        params={
            "window_minutes": VELOCITY_WINDOW_MINUTES,
            "threshold": VELOCITY_THRESHOLD,
            # severity = min(1.0, base_severity + severity_step * (prior_count - threshold))
            "base_severity": 0.5,
            "severity_step": 0.25,
        },
    ),
    "unusual_hour": RuleConfig(
        weight=18.0,
        label="Unusual hour",
        description=(
            "A transaction outside the customer's usual hours of activity, with added severity late at night."
        ),
        params={
            "base_severity": 0.5,
            # Hours late_night_start..late_night_end inclusive (00:00-05:59) get the higher severity.
            "late_night_start": 0,
            "late_night_end": 5,
            "late_night_severity": 0.9,
        },
    ),
    "category_mismatch": RuleConfig(
        weight=20.0,
        label="Category mismatch",
        corroborates=False,
        description=(
            "A purchase category the customer does not usually buy in, with added severity for high-risk categories."
        ),
        params={
            "high_risk_severity": 0.85,
            "standard_severity": 0.4,
        },
    ),
    "geographic_anomaly": RuleConfig(
        weight=35.0,
        label="Geographic anomaly",
        description=(
            "A transaction far from the customer's home, or too far from their previous transaction to have travelled between them."
        ),
        params={
            "min_distance_miles": 100.0,
            # severity = min(distance_severity_cap,
            #                base_severity + (distance - min_distance_miles) / distance_ramp_miles)
            "base_severity": 0.3,
            "distance_ramp_miles": 2000.0,
            "distance_severity_cap": 0.7,
            "travel_lookback_hours": 12.0,
            "max_travel_mph": MAX_TRAVEL_MPH,
            "impossible_travel_severity": 1.0,
            # A purchase in one of these categories makes transactions elsewhere in
            # the following days expected: the distance from home is not flagged.
            # Travel faster than max_travel_mph is still flagged.
            "travel_categories": ["travel"],
            "travel_grace_days": 7,
        },
    ),
    "round_amount": RuleConfig(
        weight=10.0,
        label="Round amount",
        corroborates=False,
        description=(
            "An amount that is an exact multiple of a round figure, such as 50, 100 or 500 dollars."
        ),
        params={
            # Below this, round amounts are everyday purchases, not a signal.
            "min_amount": 100.0,
            # Bills come in round amounts as a matter of course.
            "exempt_categories": ["utilities"],
            # [multiple, severity], checked in order; the first exact multiple wins.
            "tiers": [[500, 1.0], [100, 0.7], [50, 0.4]],
        },
    ),
    "daily_spend_spike": RuleConfig(
        weight=25.0,
        label="Daily spend spike",
        description=(
            "Far more spent in the last 24 hours than this customer usually spends in a day, even when each "
            "purchase looks ordinary on its own."
        ),
        params={
            "window_hours": 24,
            # The usual day is the average daily total over this many days before the window.
            "baseline_days": 30,
            "min_baseline_days": 7,
            # Fires when the window total is at least ratio_threshold times the usual
            # day and at least min_excess dollars above it.
            "ratio_threshold": 2.5,
            "min_excess": 100.0,
            # A drain is many ordinary purchases. When one transaction is more than
            # this share of the window's total, the spike is that one purchase,
            # which amount anomaly already scores.
            "max_single_share": 0.5,
            "severity_curve": [[2.5, 0.4], [6.0, 1.0]],
        },
    ),
    "multi_day_spend": RuleConfig(
        weight=25.0,
        label="Multi-day spending",
        # Corroborating, like daily spend spike. It never fires on one purchase's size:
        # when one purchase is most of the window's total it stays quiet and leaves
        # that purchase to amount anomaly. What it measures is spending behaviour over
        # days, separate from how large any one purchase is, so it can lift a score
        # past the cap that holds size-only scores at UNCORROBORATED_MAX_SCORE.
        corroborates=True,
        description=(
            "Far more spent over the last several days than this customer usually spends in that many days, "
            "even when no single day or purchase stands out."
        ),
        params={
            # Three days: longer windows (5 and 7 were measured) dilute a theft with the
            # customer's own week of spending and add false positives on the generated
            # data. See evaluation/redteam_before_after.md.
            "window_days": 3,
            # The usual window is the average daily total over this many days before
            # the window, times window_days.
            "baseline_days": 30,
            "min_baseline_days": 14,
            # Fires when the window total is at least ratio_threshold times the usual
            # window and at least min_excess dollars above it.
            "ratio_threshold": 1.8,
            "min_excess": 150.0,
            # As in daily spend spike: one purchase above this share of the window's
            # total is a single large purchase, which amount anomaly scores.
            "max_single_share": 0.5,
            # And when the last 24 hours hold more than this share, the rise is one
            # day's spike, which daily spend spike scores. This rule is for spending
            # spread across days, so it does not count the same day twice.
            "max_last_day_share": 0.5,
            "severity_curve": [[1.8, 0.4], [4.0, 1.0]],
        },
    ),
    "new_category_burst": RuleConfig(
        weight=30.0,
        label="New category burst",
        description=(
            "Several purchases in categories this customer does not usually buy in, close together in time."
        ),
        params={
            "window_hours": 6,
            "min_count": 2,
            # severity = min(1.0, base_severity + severity_step * (count - min_count))
            "base_severity": 0.5,
            "severity_step": 0.25,
        },
    ),
    "account_drain": RuleConfig(
        weight=40.0,
        label="Account drain",
        # Corroborating. A rule that only describes the transaction's size is not
        # (amount anomaly), because one large purchase on its own is weak evidence.
        # This rule never fires on size alone: it also needs a behavioural signal,
        # a payee this customer has never paid or a cash-out right after one of
        # their own transfers, which is the account-takeover pattern itself. That
        # makes it an independent signal, so it can lift a score past the cap that
        # holds size-only scores at UNCORROBORATED_MAX_SCORE.
        corroborates=True,
        description=(
            "A transfer or cash-out moving out far more than this customer usually spends in a month, to a payee "
            "they have never paid or as a cash-out soon after a transfer."
        ),
        params={
            # The customer must have this much history to be judged; with less the
            # rule stays quiet rather than guess (the cold-start case).
            "min_history": 5,
            "min_baseline_days": 7,
            # Usual monthly spending is averaged over up to this many days before
            # the follow window, then scaled to 30 days.
            "baseline_days": 30,
            # Transfers and cash-outs this close before count toward the same drain,
            # and a cash-out this soon after a transfer is the quick cash-out signal.
            "follow_window_hours": 6,
            # Fires from half a month's usual spending moved out in one go.
            "min_share": 0.5,
            "share_curve": [[0.5, 0.4], [2.0, 0.8]],
            "new_payee_bonus": 0.1,
            # Scaled by how soon the cash-out follows: the full bonus at once, none
            # at the end of the follow window.
            "speed_bonus": 0.2,
        },
    ),
}


# --- Shadow-only rules ---------------------------------------------------------------

# Rules that are never live. ``RULES`` above makes every decision; these exist only
# for shadow mode (``app.shadow``) and the PaySim shadow evaluation, which score
# with ``RULES`` plus these and report what would change. Keeping them out of
# ``RULES`` keeps the live registry, its version id and every live decision as
# they are. A rule moves into ``RULES`` only after it meets its acceptance
# criteria (see ``evaluation/paysim.md``) and with a changelog entry.

# A customer with fewer earlier transactions than this is a "new customer": too
# little history to say what is large for them, so the peer baseline below says it
# instead. The same cutoff as Amount anomaly's ``min_history``.
NEW_CUSTOMER_MAX_HISTORY = 10

# What new customers typically transfer: the 95th percentile (nearest rank) of
# transfer amounts by customers with fewer than NEW_CUSTOMER_MAX_HISTORY earlier
# transactions, on PaySim's tuning steps 1 to 400 only, without reading fraud
# labels. Frozen in ``evaluation/paysim_peer_baseline.json`` (a test keeps the two
# equal); the 90th and 99th percentiles there are for sensitivity only.
PEER_TRANSFER_BASELINE = {
    "source": "PaySim steps 1-400, transfers by customers with fewer than 10 earlier transactions; labels not read",
    "percentile": 95,
    "amount": 2695518.75,
}

SHADOW_RULES: dict[str, RuleConfig] = {
    "new_customer_large_transfer": RuleConfig(
        # 20 points: below the review threshold alone. It needs a corroborating
        # signal, such as a payee no one has paid before, to be flagged.
        weight=20.0,
        label="Large transfer for a new customer",
        corroborates=False,
        description=(
            "A transfer at or above what customers with little history usually send, from a customer with fewer "
            "than 10 earlier transactions."
        ),
        params={
            "max_history": NEW_CUSTOMER_MAX_HISTORY,
            "peer_baseline": dict(PEER_TRANSFER_BASELINE),
        },
    ),
    "first_time_payee": RuleConfig(
        # A supporting signal: it fires only on a transfer that is large for the
        # customer, so it never fires alone, and its 15 points are below the
        # review threshold. Large means Amount anomaly's test for a customer with
        # enough history, and the peer baseline for a new customer.
        weight=15.0,
        label="Payee no one has paid before",
        description=(
            "A transfer that is large for this customer, to an account that no one has sent money to before. "
            "Whether anyone has is worked out before scoring, across every account."
        ),
        params={
            "max_history": NEW_CUSTOMER_MAX_HISTORY,
            "peer_baseline": dict(PEER_TRANSFER_BASELINE),
        },
    ),
}


def with_weights(weights: Mapping[str, float], registry: Mapping[str, RuleConfig] = RULES) -> dict[str, RuleConfig]:
    """Return a copy of ``registry`` with the given rule weights replaced.

    The original registry is not modified. Unknown rule names raise ``KeyError``.
    """
    unknown = set(weights) - set(registry)
    if unknown:
        raise KeyError(f"unknown rules: {sorted(unknown)}")
    return {
        name: replace(cfg, weight=weights.get(name, cfg.weight), params=copy.deepcopy(cfg.params))
        for name, cfg in registry.items()
    }
