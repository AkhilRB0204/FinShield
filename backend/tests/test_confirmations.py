"""Simulated customer confirmations: the threshold creates requests, the message
comes from a template with no model call, answers update status, labels and
cases, double and wrong-customer answers are refused, expiry works, and both
stores agree."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import confirmations as conf
from app import limits, llm
from app import main as api
from app.cases import ensure_cases
from app.confirmations import Answer, AnswerRefused
from app.generator import generate_dataset
from app.models import (
    LEVEL_MIN_SCORES,
    Category,
    ConfirmationStatus,
    Review,
    ReviewDecision,
    RiskLevel,
    Transaction,
)
from app.repository import InMemoryRepository
from app.reviews import review_stats
from app.rules import CONFIRMATION_THRESHOLD
from app.sql_repository import SqliteRepository
from app.tuning_agent import parse_reviews
from tests.keys import AUTH_HEADERS

START = datetime(2026, 12, 1, 9, 0)
SECRET = b"s" * 32


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(scope="module")
def dataset():
    return generate_dataset(seed=42)


def _stores(dataset, clock):
    profiles, transactions = dataset
    return InMemoryRepository(profiles, transactions, clock=clock), SqliteRepository(profiles, transactions, clock=clock)


# One store only: building the one a test does not use is wasted setup.
def _store(dataset, kind, clock):
    cls = InMemoryRepository if kind == "memory" else SqliteRepository
    return cls(*dataset, clock=clock)


@pytest.fixture(params=["memory", "sqlite"])
def store(request, dataset):
    clock = Clock()
    repo = _store(dataset, request.param, clock)
    conf.ensure_confirmations(repo, expiry_hours=24)
    return repo, clock


def _pending(repo):
    return [c for c in repo.list_confirmations() if c.status is ConfirmationStatus.PENDING]


def _answer(repo, c, reply, user_id=None, token=None):
    token = conf.token_for(c, SECRET) if token is None else token
    return conf.answer(repo, c.confirmation_id, user_id or c.user_id, token, reply, secret=SECRET)


# --- The threshold creates requests ------------------------------------------------------


def test_default_threshold_is_the_high_risk_boundary():
    assert CONFIRMATION_THRESHOLD == dict(LEVEL_MIN_SCORES)[RiskLevel.HIGH]
    assert conf.threshold_from_env({}) == CONFIRMATION_THRESHOLD
    assert conf.threshold_from_env({"CONFIRMATION_THRESHOLD": "75"}) == 75.0
    assert conf.expiry_from_env({}) == 24.0
    for bad in ("0", "-1", "soon", "inf"):
        with pytest.raises(ValueError):
            conf.expiry_from_env({"CONFIRMATION_EXPIRY_HOURS": bad})


def test_threshold_creates_one_request_per_transaction_at_or_above_it(store):
    repo, _ = store
    expected = {
        t.transaction_id for t in repo.list_transactions()
        if repo.get_assessment(t.transaction_id).risk_score >= CONFIRMATION_THRESHOLD
    }
    found = repo.list_confirmations()
    assert expected and {c.transaction_id for c in found} == expected
    assert all(c.created_at == START and c.expires_at == START + timedelta(hours=24) for c in found)
    assert all(c.user_id == repo.get_transaction(c.transaction_id).user_id for c in found)
    conf.ensure_confirmations(repo, expiry_hours=24)  # idempotent
    assert repo.list_confirmations() == found


def test_threshold_is_configurable(dataset):
    repo = _store(dataset, "memory", Clock())
    conf.ensure_confirmations(repo, threshold=75)
    assert all(repo.get_assessment(c.transaction_id).risk_score >= 75 for c in repo.list_confirmations())
    high = InMemoryRepository(*dataset)
    conf.ensure_confirmations(high)
    assert 0 < len(repo.list_confirmations()) < len(high.list_confirmations())


# --- The message ---------------------------------------------------------------------------


def test_message_comes_from_the_template():
    txn = Transaction(
        transaction_id="txn_000001", user_id="user_001", amount=412.80, merchant="Best Buy", category=Category.ELECTRONICS,
        timestamp=datetime(2026, 11, 13, 2, 14), city="Phoenix", state="AZ", latitude=33.45, longitude=-112.07,
    )
    message = conf.message_for(txn)
    assert "Did you spend $412.80 at Best Buy in Phoenix on Nov 13 at 2:14 AM UTC?" in message
    assert message.startswith("FinShield (simulated message):")
    assert message == conf.message_for(txn)
    assert "_" not in message and "fraud" not in message.lower()
    assert conf.message_for(txn.model_copy(update={"timestamp": datetime(2026, 1, 2, 12, 5)})).count("12:05 PM") == 1


def test_no_model_is_called(dataset, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("confirmations must never call a model")

    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "openai_client", forbidden)
    repo = InMemoryRepository(*dataset)
    conf.ensure_confirmations(repo)
    assert repo.list_confirmations()
    assert not hasattr(conf, "llm")  # the module does not even import it


# --- Answers ---------------------------------------------------------------------------------


def test_yes_labels_legitimate_next_to_the_analyst_review(store):
    repo, _ = store
    c = _pending(repo)[0]
    analyst = Review(transaction_id=c.transaction_id, decision=ReviewDecision.CONFIRMED, reviewed_at=START)
    repo.save_review(analyst)
    score = repo.get_assessment(c.transaction_id)

    answered = _answer(repo, c, Answer.YES)
    assert (answered.status, answered.answered_at) == (ConfirmationStatus.CUSTOMER_CONFIRMED, START)
    label = repo.get_review(c.transaction_id, "customer")
    assert (label.decision, label.source) == (ReviewDecision.FALSE_POSITIVE, "customer")
    assert repo.get_review(c.transaction_id) == analyst  # not replaced
    assert repo.get_assessment(c.transaction_id) == score
    assert {r.source for r in repo.list_reviews() if r.transaction_id == c.transaction_id} == {"analyst", "customer"}


def test_no_labels_risk_confirmed_and_escalates_the_case(store):
    repo, clock = store
    c = _pending(repo)[0]
    ensure_cases(repo, 48)
    clock.now = START + timedelta(hours=1)
    answered = _answer(repo, c, Answer.NO)
    assert answered.status is ConfirmationStatus.CUSTOMER_DENIED and conf.needs_follow_up(answered)
    assert repo.get_review(c.transaction_id, "customer").decision is ReviewDecision.CONFIRMED
    case = next(k for k in repo.list_cases() if c.transaction_id in k.transaction_ids)
    assert case.escalated_at == START + timedelta(hours=1)


def test_a_confirmation_is_answered_only_once(store):
    repo, _ = store
    c = _pending(repo)[0]
    _answer(repo, c, Answer.YES)
    for reply in Answer:
        with pytest.raises(AnswerRefused) as refused:
            _answer(repo, c, reply)
        assert refused.value.reason == "already_answered"
    assert repo.get_review(c.transaction_id, "customer").decision is ReviewDecision.FALSE_POSITIVE


def test_settling_is_compare_and_set(store):
    repo, _ = store
    c = _pending(repo)[0]
    assert repo.settle_confirmation(c.confirmation_id, ConfirmationStatus.CUSTOMER_DENIED, START) is not None
    assert repo.settle_confirmation(c.confirmation_id, ConfirmationStatus.CUSTOMER_CONFIRMED, START) is None
    assert repo.get_confirmation(c.confirmation_id).status is ConfirmationStatus.CUSTOMER_DENIED


def test_wrong_customer_and_wrong_tokens_are_refused(store):
    repo, _ = store
    first, second = _pending(repo)[:2]
    other_user = next(p.user_id for p in repo.list_profiles() if p.user_id != first.user_id)
    attempts = [
        dict(user_id=other_user),  # the right token, someone else
        dict(token="x" * 43),  # a guess
        dict(token=conf.token_for(second, SECRET)),  # another confirmation's token
        dict(token=conf.token_for(first, b"t" * 32)),  # signed with another secret
        dict(token=""),
    ]
    for attempt in attempts:
        with pytest.raises(AnswerRefused) as refused:
            _answer(repo, first, Answer.NO, **attempt)
        assert refused.value.reason == "wrong_customer"
    assert repo.get_confirmation(first.confirmation_id).status is ConfirmationStatus.PENDING
    assert repo.list_reviews() == []
    with pytest.raises(AnswerRefused) as refused:
        conf.answer(repo, "conf-999999", first.user_id, "x", Answer.YES, secret=SECRET)
    assert refused.value.reason == "not_found"


def test_tokens_are_long_and_distinct(store):
    repo, _ = store
    tokens = {conf.token_for(c, SECRET) for c in repo.list_confirmations()}
    assert len(tokens) == len(repo.list_confirmations())
    assert all(len(t) == 43 for t in tokens)  # 256 bits


# --- Expiry ------------------------------------------------------------------------------------


def test_expired_confirmations_need_follow_up_and_refuse_answers(store):
    repo, clock = store
    c = _pending(repo)[0]
    clock.now = START + timedelta(hours=23, minutes=59)
    conf.ensure_confirmations(repo)
    assert repo.get_confirmation(c.confirmation_id).status is ConfirmationStatus.PENDING

    clock.now = START + timedelta(hours=24)
    with pytest.raises(AnswerRefused) as refused:
        _answer(repo, c, Answer.YES)
    assert refused.value.reason == "expired"
    expired = repo.get_confirmation(c.confirmation_id)
    assert expired.status is ConfirmationStatus.EXPIRED and conf.needs_follow_up(expired)
    assert repo.get_review(c.transaction_id, "customer") is None

    conf.ensure_confirmations(repo)
    assert all(x.status is ConfirmationStatus.EXPIRED for x in repo.list_confirmations())


def test_expiry_is_configurable(dataset):
    clock = Clock()
    repo = InMemoryRepository(*dataset, clock=clock)
    conf.ensure_confirmations(repo, expiry_hours=1)
    clock.now = START + timedelta(hours=1)
    expired = conf.expire_due(repo, clock.now)
    assert expired and len(expired) == len(repo.list_confirmations())


# --- Stores, labels and stats ---------------------------------------------------------------


def test_stores_agree(dataset):
    clock = Clock()
    mem, sql = _stores(dataset, clock)
    for repo in (mem, sql):
        conf.ensure_confirmations(repo)
        ensure_cases(repo, 48)
        pending = _pending(repo)
        _answer(repo, pending[0], Answer.YES)
        _answer(repo, pending[1], Answer.NO)
    assert mem.list_confirmations() == sql.list_confirmations()
    assert mem.list_reviews() == sql.list_reviews()
    assert mem.list_reviews("customer") == sql.list_reviews("customer") and len(mem.list_reviews("customer")) == 2
    assert mem.list_cases() == sql.list_cases()


def test_stats_show_precision_by_label_source(dataset):
    repo = InMemoryRepository(*dataset)
    a, b, c = [t.transaction_id for t in repo.list_transactions(flagged_only=True)][:3]
    for tid, decision, source in [
        (a, ReviewDecision.CONFIRMED, "analyst"),
        (b, ReviewDecision.FALSE_POSITIVE, "analyst"),
        (a, ReviewDecision.CONFIRMED, "customer"),
        (b, ReviewDecision.CONFIRMED, "customer"),
        (c, ReviewDecision.CONFIRMED, "customer"),
    ]:
        repo.save_review(Review(transaction_id=tid, decision=decision, reviewed_at=START, source=source))
    stats = review_stats(repo.list_reviews(), repo.get_assessment, repo.rules)
    assert (stats.reviewed, stats.precision) == (2, 0.5)  # analyst reviews, as before
    by = {s.source: s for s in stats.by_source}
    assert (by["analyst"].labelled, by["analyst"].precision) == (2, 0.5)
    assert (by["customer"].labelled, by["customer"].confirmed, by["customer"].precision) == (3, 3, 1.0)


def test_tuning_agent_reads_both_sources_and_prefers_the_analyst():
    items = [
        {"transaction_id": "txn_000001", "decision": "confirmed", "source": "customer"},
        {"transaction_id": "txn_000001", "decision": "false_positive", "source": "analyst"},
        {"transaction_id": "txn_000002", "decision": "confirmed", "source": "customer"},
        {"transaction_id": "txn_000003", "decision": "false_positive"},  # older export: analyst
        {"transaction_id": "txn_000004", "decision": "confirmed", "source": "robot"},
    ]
    labels, unusable = parse_reviews(items)
    assert labels == {
        "txn_000001": ReviewDecision.FALSE_POSITIVE,
        "txn_000002": ReviewDecision.CONFIRMED,
        "txn_000003": ReviewDecision.FALSE_POSITIVE,
    }
    assert unusable == 1


def test_an_older_store_keeps_its_reviews_as_analyst_labels(dataset, tmp_path):
    path = str(tmp_path / "old.db")
    repo = SqliteRepository(*dataset, path=path)
    tid = repo.list_transactions(flagged_only=True)[0].transaction_id
    repo._db.close()
    db = sqlite3.connect(path)
    db.executescript(
        "DROP TABLE reviews; DROP TABLE confirmations;"
        "CREATE TABLE reviews (transaction_id TEXT PRIMARY KEY REFERENCES transactions (transaction_id),"
        " decision TEXT NOT NULL, note TEXT NOT NULL, reviewed_at TEXT NOT NULL);"
        "CREATE INDEX reviews_by_time ON reviews (reviewed_at, transaction_id);"
        f"INSERT INTO reviews VALUES ('{tid}', 'confirmed', 'kept', '2026-01-02T03:04:05.000000');"
        "ALTER TABLE cases DROP COLUMN escalated_at;"
    )
    db.close()

    reopened = SqliteRepository.open(path)
    assert reopened.list_reviews() == [
        Review(transaction_id=tid, decision=ReviewDecision.CONFIRMED, note="kept",
               reviewed_at=datetime(2026, 1, 2, 3, 4, 5), source="analyst")
    ]
    reopened.save_review(Review(transaction_id=tid, decision=ReviewDecision.FALSE_POSITIVE, reviewed_at=START, source="customer"))
    conf.ensure_confirmations(reopened)
    ensure_cases(reopened, 48)
    assert len(reopened.list_reviews()) == 2 and reopened.list_confirmations()


# --- The endpoints ---------------------------------------------------------------------------


@pytest.fixture
def client(store, monkeypatch):
    repo, clock = store
    limits.CONFIRMATIONS.reset()
    monkeypatch.setattr(limits.CONFIRMATIONS, "per_minute", 0)
    monkeypatch.setattr(limits.CONFIRMATIONS, "per_day", 0)
    monkeypatch.delenv("CONFIRMATION_THRESHOLD", raising=False)
    monkeypatch.delenv("CONFIRMATION_EXPIRY_HOURS", raising=False)
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    yield TestClient(api.app, raise_server_exceptions=False, headers=AUTH_HEADERS)
    api.app.dependency_overrides.clear()
    limits.CONFIRMATIONS.reset()


def _inbox_message(client, repo):
    user = _pending(repo)[0].user_id
    inbox = client.get(f"/customers/{user}/inbox").json()
    assert inbox["simulated"] is True and inbox["pending"]
    return user, inbox["pending"][0]


def test_inbox_and_answer(client, store):
    repo, _ = store
    user, message = _inbox_message(client, repo)
    assert len(message["token"]) == 43 and "Did you spend" in message["message"]
    url = f"/confirmations/{message['confirmation_id']}/answer"

    answered = client.post(url, json={"user_id": user, "token": message["token"], "answer": "no"})
    assert answered.status_code == 200
    body = answered.json()
    assert body["status"] == "customer_denied" and body["needs_follow_up"] and "token" not in body
    assert body["status_label"] == "Customer said it wasn't them"

    again = client.post(url, json={"user_id": user, "token": message["token"], "answer": "yes"})
    assert again.status_code == 409

    detail = client.get(f"/transactions/{message['transaction_id']}", params={"explanation": False}).json()
    assert detail["customer_label"]["source"] == "customer" and detail["customer_label"]["decision"] == "confirmed"
    assert detail["confirmation"]["status"] == "customer_denied"

    after = client.get(f"/customers/{user}/inbox").json()
    assert message["confirmation_id"] not in {m["confirmation_id"] for m in after["pending"]}
    assert all("token" not in p for p in after["past"])

    case = next(c for c in client.get("/cases").json() if c["escalated"])
    detail = client.get(f"/cases/{case['case_id']}").json()
    assert detail["escalated_at"] and any(c["status"] == "customer_denied" for c in detail["confirmations"])
    assert any(r["source"] == "customer" for r in detail["reviews"])

    stats = client.get("/reviews/stats").json()
    assert {s["source"]: s["labelled"] for s in stats["by_source"]} == {"analyst": 0, "customer": 1}


def test_wrong_customer_and_bad_requests_are_refused(client, store):
    repo, _ = store
    user, message = _inbox_message(client, repo)
    other = next(p.user_id for p in repo.list_profiles() if p.user_id != user)
    url = f"/confirmations/{message['confirmation_id']}/answer"
    good = {"user_id": user, "token": message["token"], "answer": "yes"}

    assert client.post(url, json={**good, "user_id": other}).status_code == 403
    assert client.post(url, json={**good, "token": "guess"}).status_code == 403
    assert client.post("/confirmations/conf-999999/answer", json=good).status_code == 404
    for bad in ({**good, "answer": "maybe"}, {**good, "user_id": "robert'); --"}, {**good, "token": "x" * 129},
                {**good, "extra": 1}, {"answer": "yes"}):
        assert client.post(url, json=bad).status_code == 422
    assert client.post("/confirmations/txn_000001/answer", json=good).status_code == 422
    assert repo.list_reviews() == []


def test_expired_answers_are_refused_and_listed_for_follow_up(client, store):
    repo, clock = store
    user, message = _inbox_message(client, repo)
    clock.now = START + timedelta(hours=25)
    refused = client.post(
        f"/confirmations/{message['confirmation_id']}/answer",
        json={"user_id": user, "token": message["token"], "answer": "yes"},
    )
    assert refused.status_code == 410
    follow_up = client.get("/confirmations", params={"follow_up": True}).json()
    assert follow_up and all(c["status"] == "expired" and c["needs_follow_up"] for c in follow_up)
    assert client.get(f"/customers/{user}/inbox").json()["pending"] == []


def test_inbox_and_answers_need_a_key_and_answers_are_rate_limited(client, store, monkeypatch):
    repo, _ = store
    user, message = _inbox_message(client, repo)
    bare = TestClient(api.app, raise_server_exceptions=False)
    url = f"/confirmations/{message['confirmation_id']}/answer"
    body = {"user_id": user, "token": message["token"], "answer": "yes"}
    assert bare.get(f"/customers/{user}/inbox").status_code == 401
    assert bare.post(url, json=body).status_code == 401
    assert bare.get("/confirmations").status_code == 200  # no tokens in it

    monkeypatch.setattr(limits.CONFIRMATIONS, "per_minute", 2)
    assert client.post(url, json={**body, "token": "guess"}).status_code == 403
    assert client.post(url, json={**body, "token": "guess2"}).status_code == 403
    limited = client.post(url, json=body)  # even the right token, once the budget is spent
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
    assert repo.get_confirmation(message["confirmation_id"]).status is ConfirmationStatus.PENDING
