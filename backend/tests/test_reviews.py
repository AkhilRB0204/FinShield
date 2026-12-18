"""Analyst reviews: storage in both stores (with parity), the stats arithmetic,
and the review endpoint's validation, rate limit and responses."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import limits
from app import main as api
from app.generator import generate_dataset
from app.models import FraudFlag, Review, ReviewDecision, RiskAssessment, RiskLevel
from app.repository import InMemoryRepository, TransactionRepository
from app.reviews import review_stats
from app.rules import RULES
from app.sql_repository import SqliteRepository
from tests.keys import AUTH_HEADERS

CONFIRMED, FALSE_POSITIVE = ReviewDecision.CONFIRMED, ReviewDecision.FALSE_POSITIVE


@pytest.fixture(scope="module")
def dataset():
    return generate_dataset(seed=42)


def _stores(dataset):
    profiles, transactions = dataset
    return InMemoryRepository(profiles, transactions), SqliteRepository(profiles, transactions)


# One store only: building the one a test does not use is wasted setup.
def _store(dataset, kind):
    return (InMemoryRepository if kind == "memory" else SqliteRepository)(*dataset)


def _flagged(repo, n=None):
    ids = [t.transaction_id for t in repo.list_transactions(flagged_only=True)]
    return ids if n is None else ids[:n]


def _unflagged(repo):
    return next(t.transaction_id for t in repo.list_transactions() if not repo.is_flagged(t.transaction_id))


def _review(tid, decision=CONFIRMED, note="", at=datetime(2026, 1, 2, 3, 4, 5, 678901)):
    return Review(transaction_id=tid, decision=decision, note=note, reviewed_at=at)


# --- Storage, and parity between the stores -------------------------------------------------


def test_both_stores_satisfy_the_protocol(dataset):
    for store in _stores(dataset):
        assert isinstance(store, TransactionRepository)


def test_stores_agree_on_every_review_operation(dataset):
    mem, sql = _stores(dataset)
    a, b, c = _flagged(mem, 3)
    ops = [
        _review(a, CONFIRMED, "Customer confirmed the card was stolen."),
        _review(b, FALSE_POSITIVE, "Travelling; matches the itinerary. 日本 ✈️", datetime(2026, 1, 2, 3, 4, 6)),
        _review(c, CONFIRMED, "", datetime(2026, 1, 2, 3, 4, 6)),  # same time as b: tie broken by id
        _review(a, FALSE_POSITIVE, "Changed my mind after the call.", datetime(2026, 1, 3)),  # replaces a
    ]
    for review in ops:
        assert mem.save_review(review) == sql.save_review(review) == review
        assert mem.list_reviews() == sql.list_reviews()
        for tid in (a, b, c, "missing"):
            assert mem.get_review(tid) == sql.get_review(tid)

    listed = sql.list_reviews()
    assert [r.transaction_id for r in listed] == [a, *sorted([b, c], reverse=True)]
    assert sql.get_review(a).decision is FALSE_POSITIVE
    assert sql.get_review(a).note == "Changed my mind after the call."
    # Timestamps survive storage to the microsecond.
    assert sql.get_review(c).reviewed_at == datetime(2026, 1, 2, 3, 4, 6)
    assert mem.get_review("missing") is None


def test_unknown_transactions_are_refused_by_both_stores(dataset):
    for store in _stores(dataset):
        with pytest.raises(KeyError):
            store.save_review(_review("txn_999999"))
        assert store.list_reviews() == []


def test_reviews_never_change_assessments(dataset):
    mem, sql = _stores(dataset)
    tid = _flagged(mem, 1)[0]
    before = (mem.get_assessment(tid), sql.get_assessment(tid))
    for store in (mem, sql):
        store.save_review(_review(tid, FALSE_POSITIVE))
    assert (mem.get_assessment(tid), sql.get_assessment(tid)) == before
    assert mem.is_flagged(tid) and sql.is_flagged(tid)


def test_stored_review_is_a_copy(dataset):
    mem = _store(dataset, "memory")
    tid = _flagged(mem, 1)[0]
    review = _review(tid, note="original")
    mem.save_review(review)
    review.note = "changed afterwards"
    mem.get_review(tid).note = "changed through a read"
    assert mem.get_review(tid).note == "original"


# --- Stats arithmetic ----------------------------------------------------------------------------


def _assessment(tid, *rules):
    flags = [FraudFlag(rule=r, severity=1.0, weight=RULES[r].weight, detail="") for r in rules]
    return RiskAssessment(transaction_id=tid, risk_score=50.0, risk_level=RiskLevel.HIGH, flags=flags)


def test_stats_with_no_reviews_have_no_precision():
    stats = review_stats([], lambda tid: None, RULES)
    assert (stats.reviewed, stats.confirmed, stats.false_positives) == (0, 0, 0)
    assert stats.precision is None
    assert stats.false_positives_by_rules == ()


def test_stats_math_and_grouping():
    assessments = {
        "t1": _assessment("t1", "velocity", "geographic_anomaly"),
        # Same rules in a different order: the same group.
        "t2": _assessment("t2", "geographic_anomaly", "velocity"),
        "t3": _assessment("t3", "amount_anomaly"),
        "t4": _assessment("t4", "velocity"),
        "t5": _assessment("t5", "velocity", "geographic_anomaly"),
        "t6": _assessment("t6", "micro_amount"),
        "t7": _assessment("t7", "micro_amount"),
    }
    reviews = [
        _review("t1", FALSE_POSITIVE), _review("t2", FALSE_POSITIVE), _review("t3", FALSE_POSITIVE),
        _review("t4", CONFIRMED), _review("t5", CONFIRMED), _review("t6", CONFIRMED), _review("t7", CONFIRMED),
    ]
    stats = review_stats(reviews, assessments.get, RULES)
    assert (stats.reviewed, stats.confirmed, stats.false_positives) == (7, 4, 3)
    assert stats.precision == 4 / 7
    order = list(RULES)
    pair = tuple(sorted(["velocity", "geographic_anomaly"], key=order.index))
    assert stats.false_positives_by_rules == ((pair, 2), (("amount_anomaly",), 1))
    assert sum(count for _, count in stats.false_positives_by_rules) == stats.false_positives


def test_stats_precision_extremes():
    a = {"t1": _assessment("t1", "velocity")}
    assert review_stats([_review("t1", CONFIRMED)], a.get, RULES).precision == 1.0
    assert review_stats([_review("t1", FALSE_POSITIVE)], a.get, RULES).precision == 0.0


# --- The endpoint ------------------------------------------------------------------------------


@pytest.fixture(params=["memory", "sqlite"])
def repo(request, dataset):
    return _store(dataset, request.param)


@pytest.fixture
def client(repo, monkeypatch):
    limits.REVIEWS.reset()
    monkeypatch.setattr(limits.REVIEWS, "per_minute", 0)
    monkeypatch.setattr(limits.REVIEWS, "per_day", 0)
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    yield TestClient(api.app, raise_server_exceptions=False, headers=AUTH_HEADERS)
    api.app.dependency_overrides.clear()
    limits.REVIEWS.reset()


def _post(client, tid, **body):
    return client.post(f"/transactions/{tid}/review", json=body)


def test_review_is_saved_shown_and_changeable(client, repo):
    tid = _flagged(repo, 1)[0]
    assert client.get(f"/transactions/{tid}", params={"explanation": False}).json()["review"] is None

    first = _post(client, tid, decision="confirmed", note="  Card reported stolen.  ")
    assert first.status_code == 200
    assert first.json()["decision"] == "confirmed"
    assert first.json()["note"] == "Card reported stolen."
    shown = client.get(f"/transactions/{tid}", params={"explanation": False}).json()
    assert shown["review"] == first.json()

    second = _post(client, tid, decision="false_positive")
    assert second.status_code == 200
    assert repo.get_review(tid).decision is FALSE_POSITIVE
    assert repo.get_review(tid).note == ""
    assert client.get("/reviews").json() == [second.json()]
    # The score is untouched.
    assert shown["risk_score"] == repo.get_assessment(tid).risk_score


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"decision": "fraud"},
        {"decision": "Confirmed"},
        {"decision": None},
        {"decision": "confirmed", "note": "x" * (api.MAX_REVIEW_NOTE + 1)},
        {"decision": "confirmed", "note": 5},
        {"decision": "confirmed", "is_fraud": True},
        {"decision": "confirmed", "risk_score": 0},
    ],
)
def test_bad_input_is_a_422(client, repo, body):
    tid = _flagged(repo, 1)[0]
    response = _post(client, tid, **body)
    assert response.status_code == 422
    assert repo.get_review(tid) is None


def test_half_a_surrogate_pair_in_the_note_is_a_422(client, repo):
    tid = _flagged(repo, 1)[0]
    body = '{"decision": "confirmed", "note": "\\ud800"}'
    response = client.post(f"/transactions/{tid}/review", content=body.encode(), headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert repo.get_review(tid) is None


def test_body_that_is_not_json_is_a_400(client, repo):
    tid = _flagged(repo, 1)[0]
    response = client.post(f"/transactions/{tid}/review", content=b"{decision", headers={"Content-Type": "application/json"})
    assert response.status_code == 400


def test_longest_note_is_accepted(client, repo):
    tid = _flagged(repo, 1)[0]
    assert _post(client, tid, decision="confirmed", note="x" * api.MAX_REVIEW_NOTE).status_code == 200


def test_unknown_transaction_is_a_404(client):
    assert _post(client, "txn_999999", decision="confirmed").status_code == 404


def test_unflagged_transaction_is_a_409(client, repo):
    tid = _unflagged(repo)
    response = _post(client, tid, decision="false_positive")
    assert response.status_code == 409
    assert repo.get_review(tid) is None


def test_reviews_are_rate_limited(client, repo, monkeypatch):
    monkeypatch.setattr(limits.REVIEWS, "per_minute", 2)
    a, b, c = _flagged(repo, 3)
    assert _post(client, a, decision="confirmed").status_code == 200
    assert _post(client, b, decision="confirmed").status_code == 200
    refused = _post(client, c, decision="confirmed")
    assert refused.status_code == 429
    assert refused.headers["retry-after"] == "60"
    assert repo.get_review(c) is None


def test_requests_refused_before_the_store_spend_no_budget(client, repo, monkeypatch):
    monkeypatch.setattr(limits.REVIEWS, "per_minute", 1)
    assert _post(client, _unflagged(repo), decision="confirmed").status_code == 409
    assert _post(client, "txn_999999", decision="confirmed").status_code == 404
    assert _post(client, _flagged(repo, 1)[0], decision="nope").status_code == 422
    assert _post(client, _flagged(repo, 1)[0], decision="confirmed").status_code == 200


def test_stats_endpoint(client, repo):
    empty = client.get("/reviews/stats").json()
    no_labels = {"labelled": 0, "confirmed": 0, "false_positives": 0, "precision": None}
    assert empty == {
        "reviewed": 0, "confirmed": 0, "false_positives": 0, "precision": None, "false_positives_by_indicators": [],
        "by_source": [{"source": "analyst", **no_labels}, {"source": "customer", **no_labels}],
    }

    a, b, c = _flagged(repo, 3)
    _post(client, a, decision="confirmed")
    _post(client, b, decision="false_positive")
    _post(client, c, decision="false_positive")
    stats = client.get("/reviews/stats").json()
    assert (stats["reviewed"], stats["confirmed"], stats["false_positives"]) == (3, 1, 2)
    assert stats["precision"] == 1 / 3
    groups = stats["false_positives_by_indicators"]
    assert sum(g["count"] for g in groups) == 2
    labels = {RULES[f.rule].label for tid in (b, c) for f in repo.get_assessment(tid).flags}
    assert {label for g in groups for label in g["indicators"]} == labels
    # Labels only: no rule identifiers.
    assert all("_" not in label for g in groups for label in g["indicators"])
