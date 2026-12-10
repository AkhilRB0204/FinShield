"""Customer stories the transaction rules must get right.

Each story is built in ``scenarios.py`` on 30 days of ordinary history.
"Flagged" means at or above the review threshold.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.detection import rule_amount_anomaly, rule_round_amount
from app.models import Category
from app.rules import REVIEW_THRESHOLD, RULES, UNCORROBORATED_MAX_SCORE

from . import scenarios as s


def _flagged(result: s.Result) -> bool:
    return result.score >= REVIEW_THRESHOLD


def _points(result: s.Result, rule: str) -> float:
    return sum(f.points for f in result.assessment.flags if f.rule == rule)


# --- The six stories -------------------------------------------------------------------


def test_legit_1200_electronics_from_a_regular_buyer_is_not_flagged():
    [laptop] = s.legit_electronics_regular_buyer()
    assert not _flagged(laptop), (laptop.score, laptop.rules)


def test_1200_electronics_on_amount_alone_is_capped_at_medium():
    # Only rules describing the purchase itself fire (its size, category, roundness).
    # None of them corroborates, so the score is held at the uncorroborated cap: medium,
    # but still high enough to be reviewed.
    [laptop] = s.electronics_from_a_low_spender()
    assert _points(laptop, "amount_anomaly") >= 50, "the amount anomaly itself is still large"
    assert laptop.assessment.risk_level.value == "medium"
    assert laptop.score == UNCORROBORATED_MAX_SCORE
    assert laptop.score >= REVIEW_THRESHOLD, "capped, but still flagged for review"
    assert "daily_spend_spike" not in laptop.rules, "one big purchase is not a drain"


def test_legit_trip_is_not_flagged():
    for result in s.legit_trip():
        assert not _flagged(result), (result.transaction.merchant, result.score, result.rules)

    # Travel suppression: a travel purchase within the grace window makes being away from
    # home expected, so geographic_anomaly stays silent in Denver. This customer buys
    # travel regularly, and the trip itself includes a hotel booking. To show that
    # suppression is what silences it, the story is re-run with a test-only copy of the
    # registry that has no travel categories. The rule then fires, but the trip still
    # stays below the review threshold.
    assert "geographic_anomaly" not in s.legit_trip()[-1].rules
    geo = RULES["geographic_anomaly"]
    unsuppressed = {**RULES, "geographic_anomaly": replace(geo, params={**geo.params, "travel_categories": []})}
    last = s.legit_trip(rules=unsuppressed)[-1]
    assert "geographic_anomaly" in last.rules
    assert not _flagged(last), (last.score, last.rules)


def test_slow_gift_card_drain_is_flagged_from_the_second_purchase():
    first, *rest = s.slow_gift_card_drain()
    assert not _flagged(first)
    for result in rest:
        assert _flagged(result), (result.transaction.timestamp, result.score, result.rules)
        assert "new_category_burst" in result.rules
    assert any("daily_spend_spike" in r.rules for r in rest), "the day's total should register as a spike"


def test_account_takeover_is_flagged_from_the_second_purchase():
    first, *rest = s.account_takeover()
    assert not _flagged(first)
    for result in rest:
        assert _flagged(result), (result.transaction.category, result.score, result.rules)
        assert "new_category_burst" in result.rules
        assert "amount_anomaly" not in result.rules, "the amounts are ordinary"


def test_card_testing_is_flagged():
    results = s.card_testing()
    assert all(_flagged(r) and "micro_amount" in r.rules for r in results)
    assert all(r.assessment.risk_level.value in ("high", "critical") for r in results[2:])
    assert "velocity" in results[-1].rules


def test_impossible_travel_is_flagged():
    home, away = s.impossible_travel()
    assert not _flagged(home)
    assert _flagged(away)
    [geo] = [f for f in away.assessment.flags if f.rule == "geographic_anomaly"]
    assert geo.severity == 1.0 and "mph" in geo.detail


def test_scenarios_score_identically_every_run():
    for build in s.SCENARIOS.values():
        assert [r.assessment for r in build()] == [r.assessment for r in build()]


# --- Rule details ---------------------------------------------------------------------------


def _txn(amount: float, customer=None):
    customer = customer or s.profile()
    return customer, s.spend(customer, amount, Category.RETAIL, s.at(12))


@pytest.mark.parametrize(
    "z, expected_severity",
    [(3.0, 0.2), (6.0, 0.4), (9.0, 0.6), (14.5, 0.8), (20.0, 1.0), (40.0, 1.0)],
)
def test_amount_anomaly_severity_follows_the_registry_curve(z, expected_severity):
    customer = s.profile(avg=100.0, std=10.0)
    _, txn = _txn(100.0 + z * 10.0, customer)
    flag = rule_amount_anomaly(txn, customer, [])
    assert flag.severity == pytest.approx(expected_severity)
    assert flag.points == pytest.approx(expected_severity * RULES["amount_anomaly"].weight)


def test_amount_anomaly_ten_times_the_largest_purchase_is_full_severity():
    """A customer with a wide spread (so z stays modest) suddenly spends 10x their maximum."""
    customer = s.profile(avg=40.0, std=200.0)
    history = [s.spend(customer, 30.0 + i, Category.RETAIL, s.at(9, days=-20 + i)) for i in range(12)]
    _, txn = _txn(450.0, customer)  # z = 2.05, below the z threshold; 10.7x the largest (41.00)
    flag = rule_amount_anomaly(txn, customer, history)
    assert flag is not None and flag.severity == 1.0
    assert "times the largest amount" in flag.detail


def test_amount_anomaly_needs_history_before_comparing_with_the_largest_purchase():
    customer = s.profile(avg=40.0, std=200.0)
    history = [s.spend(customer, 30.0, Category.RETAIL, s.at(9, days=-3))]
    _, txn = _txn(450.0, customer)
    assert rule_amount_anomaly(txn, customer, history) is None


@pytest.mark.parametrize(
    "amount, severity",
    [(50.0, None), (60.0, None), (80.0, None), (100.0, 0.7), (150.0, 0.4), (200.0, 0.7), (500.0, 1.0), (1200.0, 0.7)],
)
def test_round_amount_ignores_everyday_amounts_under_100(amount, severity):
    customer, txn = _txn(amount)
    flag = rule_round_amount(txn, customer, [])
    assert (flag.severity if flag else None) == severity


def test_new_rules_live_in_the_registry():
    for name in ("daily_spend_spike", "new_category_burst"):
        cfg = RULES[name]
        assert cfg.weight > 0 and cfg.label and cfg.description and cfg.params
    assert RULES["round_amount"].params["min_amount"] == 100.0
    assert RULES["amount_anomaly"].params["severity_curve"][-1] == [20.0, 1.0]
