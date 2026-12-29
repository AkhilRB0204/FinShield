"""Baseline strength: how much history stands behind a score. Display only."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import agent_tools, baseline
from app import main as api
from app.detection import assess_all
from app.evaluate import DEFAULT_SEEDS, evaluate
from app.generator import generate_dataset
from app.message_detection import assess_message
from app.message_eval import load_heldout_v2, load_heldout_v3, load_messages
from app.registry_version import version_id
from app.repository import InMemoryRepository
from app.rules import RULES
from tests.keys import AUTH_HEADERS


# --- The levels -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "prior, level",
    [(0, "insufficient"), (1, "insufficient"), (4, "insufficient"),
     (5, "limited"), (9, "limited"),
     (10, "strong"), (250, "strong")],
)
def test_levels_and_their_boundaries(prior, level):
    assert baseline.strength(prior) == level


def test_cutoffs_are_the_rules_own_history_requirements():
    assert baseline.INSUFFICIENT_BELOW == RULES["account_drain"].params["min_history"] == 5
    assert baseline.LIMITED_BELOW == RULES["amount_anomaly"].params["min_history"] == 10


@pytest.mark.parametrize("prior", [0, 2, 7, 30])
def test_descriptions_are_plain_words(prior):
    text = baseline.describe(prior)
    assert str(prior) in text
    assert "_" not in text and "fraud" not in text.lower()
    if baseline.strength(prior) == "insufficient":
        assert "not enough evidence, not low risk" in text


# --- Counted exactly as scoring counts it ---------------------------------------------


@pytest.fixture(scope="module")
def repo():
    return InMemoryRepository.from_generated()


def test_prior_count_matches_the_history_assess_scores_against(repo):
    # ``assess`` scores against the same customer's transactions strictly before this one.
    for txn in repo.list_transactions(limit=200):
        history = repo.get_user_transactions(txn.user_id)
        expected = len([t for t in history if t.user_id == txn.user_id and t.timestamp < txn.timestamp])
        assert baseline.prior_count(txn, history) == expected


def test_the_batch_counter_agrees_with_the_direct_count(repo):
    counter = baseline.PriorCounter(repo.get_user_transactions)
    for txn in repo.list_transactions():
        assert counter(txn) == baseline.prior_count(txn, repo.get_user_transactions(txn.user_id))


# --- In the API and the analyst's tools ------------------------------------------------


@pytest.fixture()
def client(repo):
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def _first_and_later(repo):
    """A customer's very first transaction (0 prior) and one with plenty before it."""
    user = repo.list_profiles()[0].user_id
    history = sorted(repo.get_user_transactions(user), key=lambda t: (t.timestamp, t.transaction_id))
    return history[0], history[-1]


def test_every_listed_transaction_carries_its_baseline(client, repo):
    # One customer's whole history, which starts with transactions that have little before them.
    user = repo.list_profiles()[0].user_id
    rows = client.get("/transactions", params={"user_id": user, "limit": 1000}).json()
    assert rows
    seen = set()
    for row in rows:
        assert row["baseline_strength"] == baseline.strength(row["prior_transactions"])
        seen.add(row["baseline_strength"])
    assert seen == {"strong", "limited", "insufficient"}


def test_first_transaction_has_zero_prior_and_an_insufficient_baseline(client, repo):
    first, later = _first_and_later(repo)
    body = client.get(f"/transactions/{first.transaction_id}", params={"explanation": "false"}).json()
    assert (body["prior_transactions"], body["baseline_strength"]) == (0, "insufficient")
    body = client.get(f"/transactions/{later.transaction_id}", params={"explanation": "false"}).json()
    assert body["baseline_strength"] == "strong"


def test_analyze_reports_the_baseline_and_the_same_score(client, repo):
    first, _ = _first_and_later(repo)
    payload = {
        "user_id": first.user_id, "amount": 42.5, "merchant": "Corner Grocery", "category": "groceries",
        "city": first.city, "state": first.state,
    }
    before_all = (first.timestamp - timedelta(days=1)).isoformat()
    body = client.post("/analyze", params={"explanation": "false"}, headers=AUTH_HEADERS,
                       json={**payload, "timestamp": before_all}).json()
    assert (body["prior_transactions"], body["baseline_strength"]) == (0, "insufficient")

    after_all = (max(t.timestamp for t in repo.get_user_transactions(first.user_id)) + timedelta(hours=1)).isoformat()
    body = client.post("/analyze", params={"explanation": "false"}, headers=AUTH_HEADERS,
                       json={**payload, "timestamp": after_all}).json()
    assert body["baseline_strength"] == "strong"


def test_message_screening_has_no_baseline(client):
    body = client.post("/analyze-message", params={"explanation": "false"}, headers=AUTH_HEADERS,
                       json={"text": "Your statement is ready in the app."}).json()
    assert body["baseline_strength"] is None and body["prior_transactions"] is None


def test_the_analysts_tools_say_when_evidence_is_thin(repo):
    first, later = _first_and_later(repo)
    view = agent_tools.ReadOnlyView(repo)
    thin = agent_tools.get_transaction(view, agent_tools._TransactionInput(transaction_id=first.transaction_id))
    assert thin["baseline_strength"] == "Insufficient" and thin["prior_transactions"] == 0
    assert "not low risk" in thin["baseline_note"]
    solid = agent_tools.explain_score(view, agent_tools._TransactionInput(transaction_id=later.transaction_id))
    assert solid["baseline_strength"] == "Strong"


# --- Regression: no score or decision moved ---------------------------------------------

# Computed on main before baseline strength existed (commit 7c31b53): every transaction's
# score, level, review decision at 30 and fired indicators on the five evaluation seeds,
# and every labelled message's. Scores do not depend on the date, so ``today`` is fixed.
EXPECTED_ROWS = 28363
EXPECTED_FINGERPRINT = "6b534658ca04bb0d0f25190c854b67a99c4998e98c0e3abbcf2da3d4e120715f"
EXPECTED_REGISTRY_VERSION = "3ac516cf0952fe35"


@pytest.mark.slow
def test_scores_and_decisions_are_unchanged():
    rows = []
    for seed in DEFAULT_SEEDS:
        profiles, txns = generate_dataset(seed=seed, today=date(2026, 1, 1))
        for a in assess_all(txns, profiles):
            rows.append([seed, a.transaction_id, repr(a.risk_score), a.risk_level.value, a.risk_score >= 30,
                         sorted(f.rule for f in a.flags)])
    for m in load_messages() + load_heldout_v2() + load_heldout_v3():
        a = assess_message(m.text)
        rows.append(["msg", m.id, repr(a.risk_score), a.risk_level.value, a.risk_score >= 30,
                     sorted(f.rule for f in a.flags)])
    assert len(rows) == EXPECTED_ROWS
    assert hashlib.sha256(json.dumps(rows).encode()).hexdigest() == EXPECTED_FINGERPRINT
    assert version_id() == EXPECTED_REGISTRY_VERSION

    baseline_json = json.loads((Path(__file__).resolve().parents[1] / "evaluation" / "baseline.json").read_text())
    metrics = evaluate()
    assert (metrics.episodes, metrics.episodes_caught, metrics.legitimate, metrics.false_positives) == (
        baseline_json["episodes"], baseline_json["episodes_caught"], baseline_json["legitimate"],
        baseline_json["false_positives"],
    )


# --- The recommended action on a weak baseline ------------------------------------------

from app.detection import TRANSACTION_ACTIONS  # noqa: E402
from app.models import RiskLevel  # noqa: E402

NO_ACTION = TRANSACTION_ACTIONS[RiskLevel.LOW]


@pytest.mark.parametrize("prior, expected", [
    (0, "No rule flagged this, but with only 0 prior transactions the baseline is weak. "
        "Review it if anything else looks unusual."),
    (1, "No rule flagged this, but with only 1 prior transaction the baseline is weak. "
        "Review it if anything else looks unusual."),
    (7, "No rule flagged this, but with only 7 prior transactions the baseline is weak. "
        "Review it if anything else looks unusual."),
])
def test_low_score_on_a_weak_baseline_asks_for_review(prior, expected):
    assert baseline.recommended_action(NO_ACTION, RiskLevel.LOW, False, prior) == expected


def test_strong_baselines_and_flagged_transactions_keep_their_action():
    assert baseline.recommended_action(NO_ACTION, RiskLevel.LOW, False, 10) == NO_ACTION
    for level in (RiskLevel.HIGH, RiskLevel.CRITICAL):
        action = TRANSACTION_ACTIONS[level]
        assert baseline.recommended_action(action, level, True, 0) == action
    # Medium starts at 25, so 25 to 29.9 is below the threshold but keeps "Keep watching".
    medium = TRANSACTION_ACTIONS[RiskLevel.MEDIUM]
    assert baseline.recommended_action(medium, RiskLevel.MEDIUM, False, 2) == medium


def test_the_detail_page_shows_the_weak_baseline_action(client, repo):
    first, later = _first_and_later(repo)
    body = client.get(f"/transactions/{first.transaction_id}").json()
    assert body["risk_level"] == "low" and body["prior_transactions"] == 0
    assert body["action"].startswith("No rule flagged this, but with only 0 prior transactions")
    # A low score on a strong baseline keeps the usual wording.
    counter = baseline.PriorCounter(repo.get_user_transactions)
    strong_low = next(
        t for t in repo.list_transactions(user_id=first.user_id)
        if counter(t) >= baseline.LIMITED_BELOW and repo.get_assessment(t.transaction_id).risk_level == RiskLevel.LOW
    )
    body = client.get(f"/transactions/{strong_low.transaction_id}").json()
    assert body["baseline_strength"] == "strong" and body["action"] == NO_ACTION


def test_analyze_shows_the_weak_baseline_action(client, repo):
    first, _ = _first_and_later(repo)
    payload = {
        "user_id": first.user_id, "amount": 23.47, "merchant": "Corner Grocery", "category": "groceries",
        "city": first.city, "state": first.state, "timestamp": (first.timestamp - timedelta(days=1)).isoformat(),
    }
    body = client.post("/analyze", headers=AUTH_HEADERS, json=payload).json()
    assert body["assessment"]["risk_level"] == "low"
    assert body["action"].startswith("No rule flagged this, but with only 0 prior transactions")
