"""Drift report math on fixtures: no store, no PaySim, no model."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import pytest

from app.drift import DRIFT_SETTINGS, Observation, bin_shares, drift_report, psi, text_report

END = datetime(2026, 12, 22)


def test_psi_of_identical_distributions_is_zero():
    assert psi([0.2, 0.3, 0.5], [0.2, 0.3, 0.5]) == 0.0


def test_psi_matches_a_hand_computed_value():
    # (0.25 - 0.5) ln(0.25 / 0.5) + (0.75 - 0.5) ln(0.75 / 0.5)
    expected = -0.25 * math.log(0.5) + 0.25 * math.log(1.5)
    assert psi([0.5, 0.5], [0.25, 0.75]) == pytest.approx(expected, abs=1e-15)
    assert round(expected, 6) == 0.274653


def test_psi_is_symmetric_and_floors_empty_bins():
    assert psi([0.5, 0.5], [0.25, 0.75]) == pytest.approx(psi([0.25, 0.75], [0.5, 0.5]))
    floor = DRIFT_SETTINGS["psi_floor"]
    expected = (floor - 1.0) * math.log(floor / 1.0) + (1.0 - floor) * math.log(1.0 / floor)
    assert psi([1.0, 0.0], [0.0, 1.0]) == pytest.approx(expected)
    assert math.isfinite(psi([1.0, 0.0], [0.0, 1.0]))


def test_bins_are_half_open_and_the_last_includes_100():
    edges = [0, 50, 100]
    assert bin_shares([0, 49.99, 50, 100], edges) == [0.5, 0.5]
    with pytest.raises(ValueError):
        bin_shares([100.01], edges)
    with pytest.raises(ValueError):
        psi([1.0], [0.5, 0.5])


def _week(start, n, score, rules=()):
    return [Observation(start + timedelta(hours=i), score, tuple(rules)) for i in range(n)]


def test_a_shift_is_flagged_and_steady_indicators_are_not():
    baseline_start, current_start = END - timedelta(days=14), END - timedelta(days=7)
    base = _week(baseline_start, 100, 5.0, ["micro_amount"])
    cur = _week(current_start, 80, 5.0, ["micro_amount"]) + _week(current_start + timedelta(hours=80), 20, 40.0,
                                                                   ["micro_amount", "velocity"])
    r = drift_report(base + cur, end=END)
    assert r["baseline"]["transactions"] == 100 and r["current"]["transactions"] == 100
    rates = {i["rule"]: i for i in r["indicators"]}
    assert rates["velocity"]["change"] == pytest.approx(0.20) and rates["velocity"]["flagged"]
    assert rates["micro_amount"]["change"] == 0 and not rates["micro_amount"]["flagged"]
    assert r["flagged_indicators"] == ["Velocity"]
    # Score shares: baseline all in [0,10); current 0.8 in [0,10) and 0.2 in [40,50).
    floor = DRIFT_SETTINGS["psi_floor"]
    expected = (0.8 - 1.0) * math.log(0.8 / 1.0) + (0.2 - floor) * math.log(0.2 / floor)
    assert r["score_psi"] == pytest.approx(expected) and r["score_status"] == "shifted" and r["drift"]


def test_a_change_at_the_limit_is_not_flagged():
    base = _week(END - timedelta(days=14), 100, 5.0)
    cur = _week(END - timedelta(days=7), 95, 5.0) + _week(END - timedelta(days=7) + timedelta(hours=95), 5, 5.0, ["velocity"])
    rates = {i["rule"]: i for i in drift_report(base + cur, end=END)["indicators"]}
    assert rates["velocity"]["change"] == pytest.approx(0.05) and not rates["velocity"]["flagged"]


def test_too_little_data_is_not_judged():
    obs = _week(END - timedelta(days=14), 10, 5.0) + _week(END - timedelta(days=7), 10, 90.0, ["velocity"])
    r = drift_report(obs, end=END)
    assert not r["enough_data"] and r["score_psi"] is None and not r["drift"]
    assert "Not enough data" in text_report(r)


def test_an_explicit_baseline_week_and_overlap_refused():
    obs = _week(END - timedelta(days=30), 100, 5.0) + _week(END - timedelta(days=7), 100, 5.0)
    r = drift_report(obs, end=END, baseline_start=END - timedelta(days=30))
    assert r["baseline"]["transactions"] == 100 and r["score_psi"] == 0.0
    with pytest.raises(ValueError):
        drift_report(obs, end=END, baseline_start=END - timedelta(days=10))


def test_the_text_report_shows_labels_not_rule_keys():
    obs = _week(END - timedelta(days=14), 60, 5.0) + _week(END - timedelta(days=7), 60, 5.0, ["daily_spend_spike"])
    text = text_report(drift_report(obs, end=END))
    assert "Daily spend spike" in text and "daily_spend_spike" not in text
