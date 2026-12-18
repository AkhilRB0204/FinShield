"""Case investigation: grouping by customer and window, storage parity between the
stores, status transitions, the summary's citation check and template fallback,
closing (which writes review labels), and the endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import cases, limits
from app import main as api
from app.cases import (
    InvalidTransition,
    can_transition,
    case_entries,
    case_names,
    citation_problem,
    draft_summary,
    ensure_cases,
    group_flagged,
    references,
    template_summary,
    transition,
    window_from_env,
)
from app.generator import generate_dataset
from app.models import Case, CaseStatus, CaseSummary, Category, ReviewDecision, Transaction
from app.repository import InMemoryRepository
from app.reviews import review_stats
from app.sql_repository import SqliteRepository
from tests.keys import AUTH_HEADERS

T0 = datetime(2026, 11, 1, 9, 0)
NOW = datetime(2026, 12, 1, 12, 0, 0, 123456)


def _txn(tid: int, user: str, hours: float) -> Transaction:
    return Transaction(
        transaction_id=f"txn_{tid:06d}", user_id=user, amount=50.0, merchant="Shop", category=Category.GROCERIES,
        timestamp=T0 + timedelta(hours=hours), city="Boston", state="MA", latitude=42.36, longitude=-71.06,
    )


@pytest.fixture(scope="module")
def dataset():
    return generate_dataset(seed=42)


def _stores(dataset):
    profiles, transactions = dataset
    clock = lambda: NOW  # noqa: E731
    return InMemoryRepository(profiles, transactions, clock=clock), SqliteRepository(profiles, transactions, clock=clock)


# One store only: building the one a test does not use is wasted setup.
def _store(dataset, kind):
    cls = InMemoryRepository if kind == "memory" else SqliteRepository
    return cls(*dataset, clock=lambda: NOW)


# --- Grouping ----------------------------------------------------------------------------


def test_same_customer_within_window_is_one_case():
    flagged = [_txn(1, "user_001", 0), _txn(2, "user_001", 30), _txn(3, "user_001", 70)]
    (case,) = group_flagged(flagged, 48)
    assert case.transaction_ids == ("txn_000001", "txn_000002", "txn_000003")
    assert case.case_id == "case-000001"
    assert (case.first_activity_at, case.last_activity_at) == (T0, T0 + timedelta(hours=70))
    assert case.status is CaseStatus.OPEN


def test_gap_longer_than_window_starts_a_new_case():
    flagged = [_txn(1, "user_001", 0), _txn(2, "user_001", 48), _txn(3, "user_001", 96.01)]
    found = group_flagged(flagged, 48)
    # Exactly one window apart still joins; a moment longer does not.
    assert [c.transaction_ids for c in found] == [("txn_000001", "txn_000002"), ("txn_000003",)]


def test_customers_never_share_a_case():
    flagged = [_txn(1, "user_001", 0), _txn(2, "user_002", 1), _txn(3, "user_001", 2)]
    found = {c.user_id: c.transaction_ids for c in group_flagged(flagged, 48)}
    assert found == {"user_001": ("txn_000001", "txn_000003"), "user_002": ("txn_000002",)}


def test_window_is_configurable():
    flagged = [_txn(1, "user_001", 0), _txn(2, "user_001", 30)]
    assert len(group_flagged(flagged, 48)) == 1
    assert len(group_flagged(flagged, 24)) == 2
    assert window_from_env({}) == 48.0
    assert window_from_env({"CASE_WINDOW_HOURS": "12"}) == 12.0
    for bad in ("0", "-3", "soon", "inf", "nan"):
        with pytest.raises(ValueError):
            window_from_env({"CASE_WINDOW_HOURS": bad})


def test_grouping_is_deterministic_and_order_independent():
    flagged = [_txn(i, f"user_00{i % 3}", i * 7.5) for i in range(1, 20)]
    assert group_flagged(flagged) == group_flagged(list(reversed(flagged)))


def test_every_flagged_transaction_is_in_exactly_one_case(dataset):
    repo = _store(dataset, "memory")
    ensure_cases(repo, 48)
    in_cases = [tid for c in repo.list_cases() for tid in c.transaction_ids]
    flagged = [t.transaction_id for t in repo.list_transactions(flagged_only=True)]
    assert sorted(in_cases) == sorted(flagged) and len(set(in_cases)) == len(in_cases)


# --- Storage parity -------------------------------------------------------------------------


def test_stores_agree_on_every_case_operation(dataset):
    mem, sql = _stores(dataset)
    for repo in (mem, sql):
        ensure_cases(repo, 48)
    assert mem.list_cases() == sql.list_cases() and mem.list_cases()

    first = mem.list_cases()[-1]
    summary = CaseSummary(text="Edited [Transaction 1].", source="analyst", approved=True, updated_at=NOW)
    changed = first.model_copy(update={"status": CaseStatus.UNDER_REVIEW, "summary": summary})
    for repo in (mem, sql):
        assert repo.save_case(changed) == changed
        assert repo.get_case(first.case_id) == changed
        # Building again never resets an analyst's work.
        ensure_cases(repo, 48)
        assert repo.get_case(first.case_id) == changed
        assert repo.add_case(first) == changed
        assert repo.get_case("case-999999") is None
        with pytest.raises(KeyError):
            repo.save_case(first.model_copy(update={"case_id": "case-999999"}))
        with pytest.raises(KeyError):
            repo.add_case(first.model_copy(update={"case_id": "case-999998", "user_id": "user_999"}))
    assert mem.list_cases() == sql.list_cases()


def test_stored_case_is_a_copy(dataset):
    mem = _store(dataset, "memory")
    ensure_cases(mem, 48)
    case = mem.list_cases()[0]
    case.close_note = "changed outside"
    assert mem.get_case(case.case_id).close_note == ""


def test_sqlite_keeps_cases_across_restarts_and_older_stores_gain_the_table(dataset, tmp_path):
    path = str(tmp_path / "store.db")
    profiles, transactions = dataset
    repo = SqliteRepository(profiles, transactions, path=path)
    ensure_cases(repo, 48)
    case = transition(repo.list_cases()[0], CaseStatus.UNDER_REVIEW)
    repo.save_case(case)
    repo._db.execute("DROP TABLE cases")  # as a store made before cases existed
    repo._db.commit()
    repo._db.close()

    reopened = SqliteRepository.open(path)
    assert reopened.list_cases() == []
    ensure_cases(reopened, 48)
    reopened.save_case(case)
    reopened._db.close()
    assert SqliteRepository.open(path).get_case(case.case_id) == case


# --- Status transitions -------------------------------------------------------------------


def test_status_transitions():
    case = group_flagged([_txn(1, "user_001", 0)])[0]
    review = transition(case, CaseStatus.UNDER_REVIEW)
    assert review.status is CaseStatus.UNDER_REVIEW and case.status is CaseStatus.OPEN
    assert transition(review, CaseStatus.OPEN).status is CaseStatus.OPEN
    for closed in (CaseStatus.CLOSED_FRAUD, CaseStatus.CLOSED_LEGITIMATE):
        assert can_transition(CaseStatus.OPEN, closed) and can_transition(CaseStatus.UNDER_REVIEW, closed)
        done = transition(review, closed)
        for anything in CaseStatus:
            with pytest.raises(InvalidTransition):
                transition(done, anything)
    with pytest.raises(InvalidTransition):
        transition(case, CaseStatus.OPEN)


# --- The summary --------------------------------------------------------------------------


ALLOWED = {"Transaction 000001", "Transaction 000002", "Indicator 1", "Indicator 2"}


@pytest.mark.parametrize("text, problem", [
    ("A $50.00 payment scored 72.0 [Transaction 000001]. It had two indicators [Indicator 1, Indicator 2].", None),
    ("Two payments were flagged [Transaction 000001, Transaction 000002]. The customer was travelling.", "uncited_claim"),
    ("The customer was travelling. Two payments were flagged [Transaction 000001].", "uncited_claim"),
    ("A payment was flagged [Transaction 000009].", "unknown_reference"),
    ("A payment was flagged [Indicator 7].", "unknown_reference"),
    ("This transaction is fraud [Transaction 000001].", "writing_rule"),
    ("It shows card_testing [Indicator 1].", "writing_rule"),
    ("   ", "empty"),
])
def test_citation_check(text, problem):
    assert citation_problem(text, ALLOWED) == problem


def test_citation_check_does_not_split_names_with_full_stops():
    text = "A payment at Tiffany & Co. in St. Louis scored 45.0 [Transaction 000001]."
    assert citation_problem(text, ALLOWED, {"Tiffany & Co.", "St. Louis"}) is None


def test_every_template_passes_the_citation_check(dataset):
    repo = _store(dataset, "memory")
    ensure_cases(repo, 48)
    for case in repo.list_cases():
        entries = case_entries(case, repo)
        text = template_summary(case, entries)
        assert citation_problem(text, references(entries), case_names(entries)) is None, text
        assert template_summary(case, entries) == text  # deterministic


def _fake_model(monkeypatch, reply=None, error=None):
    def create(**kwargs):
        prompt = kwargs["messages"][1]["content"]
        assert "is_fraud" not in prompt and "txn_" not in prompt and "user_" not in prompt
        if error:
            raise error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(cases.llm, "is_configured", lambda: True)
    monkeypatch.setattr(cases.llm, "openai_client", lambda: client)
    monkeypatch.setattr(cases.llm, "model_name", lambda: "fake")


@pytest.fixture
def one_case(dataset):
    repo = _store(dataset, "memory")
    ensure_cases(repo, 48)
    case = max(repo.list_cases(), key=lambda c: len(c.transaction_ids))
    return case, case_entries(case, repo)


def test_template_when_the_model_is_not_configured(one_case, monkeypatch):
    case, entries = one_case
    monkeypatch.setattr(cases.llm, "is_configured", lambda: False)
    summary = draft_summary(case, entries, NOW)
    assert (summary.source, summary.fallback_reason) == ("template", "no_api_key")
    assert summary.text == template_summary(case, entries) and not summary.approved


def test_model_draft_with_citations_is_used(one_case, monkeypatch):
    case, entries = one_case
    first, second = entries[0], entries[1]
    reply = (
        f"A gift card purchase was flagged first [Transaction {first.transaction.transaction_id[4:]}, "
        f"{first.indicators[0].reference}]. A second followed minutes later "
        f"[Transaction {second.transaction.transaction_id[4:]}]."
    )
    _fake_model(monkeypatch, reply)
    summary = draft_summary(case, entries, NOW)
    assert (summary.source, summary.text) == ("model", reply)


@pytest.mark.parametrize("reply, error", [
    ("A purchase was flagged [Transaction 003709]. The customer was clearly targeted.", None),  # uncited claim
    ("A purchase was flagged [Transaction 000001].", None),  # not in this case
    ("This was fraudulent [Transaction 003709].", None),
    (None, RuntimeError("model down")),
])
def test_template_when_the_model_draft_fails(one_case, monkeypatch, reply, error):
    case, entries = one_case
    _fake_model(monkeypatch, reply, error)
    summary = draft_summary(case, entries, NOW)
    assert summary.source == "template"
    assert summary.fallback_reason == ("model_unavailable" if error else "model_rejected")
    assert summary.text == template_summary(case, entries)


def test_template_when_the_budget_is_spent(one_case, monkeypatch):
    case, entries = one_case
    _fake_model(monkeypatch, error=AssertionError("the model must not be called"))
    summary = draft_summary(case, entries, NOW, allow_model=False)
    assert (summary.source, summary.fallback_reason) == ("template", "rate_limited")


# --- Closing ------------------------------------------------------------------------------


@pytest.mark.parametrize("decision, label", [
    (CaseStatus.CLOSED_FRAUD, ReviewDecision.CONFIRMED),
    (CaseStatus.CLOSED_LEGITIMATE, ReviewDecision.FALSE_POSITIVE),
])
def test_closing_a_case_writes_a_label_on_every_flagged_transaction(dataset, decision, label):
    for repo in _stores(dataset):
        ensure_cases(repo, 48)
        case = max(repo.list_cases(), key=lambda c: len(c.transaction_ids))
        scores = {tid: repo.get_assessment(tid) for tid in case.transaction_ids}
        closed = cases.close_case(repo, case, decision, "Customer called in.", NOW)
        assert (closed.status, closed.closed_at, closed.close_note) == (decision, NOW, "Customer called in.")
        assert repo.get_case(case.case_id) == closed
        reviews = {r.transaction_id: r for r in repo.list_reviews()}
        assert set(reviews) == set(case.transaction_ids)
        for review in reviews.values():
            assert review.decision is label and review.reviewed_at == NOW
            assert review.note.startswith(cases.case_label(case.case_id))
        # The labels feed the analyst feedback stats; scores never change.
        stats = review_stats(repo.list_reviews(), repo.get_assessment, repo.rules)
        assert stats.reviewed == len(case.transaction_ids)
        assert {tid: repo.get_assessment(tid) for tid in case.transaction_ids} == scores
        with pytest.raises(InvalidTransition):
            cases.close_case(repo, closed, CaseStatus.CLOSED_LEGITIMATE, "", NOW)


def test_a_case_cannot_be_closed_as_open(dataset):
    repo = _store(dataset, "memory")
    ensure_cases(repo, 48)
    with pytest.raises(InvalidTransition):
        cases.close_case(repo, repo.list_cases()[0], CaseStatus.UNDER_REVIEW, "", NOW)
    assert repo.list_reviews() == []


# --- The endpoints ------------------------------------------------------------------------


@pytest.fixture(params=["memory", "sqlite"])
def repo(request, dataset):
    return _store(dataset, request.param)


@pytest.fixture
def client(repo, monkeypatch):
    limits.REVIEWS.reset()
    monkeypatch.setattr(limits.REVIEWS, "per_minute", 0)
    monkeypatch.setattr(limits.REVIEWS, "per_day", 0)
    monkeypatch.setattr(cases.llm, "is_configured", lambda: False)
    monkeypatch.delenv("CASE_WINDOW_HOURS", raising=False)
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    yield TestClient(api.app, raise_server_exceptions=False, headers=AUTH_HEADERS)
    api.app.dependency_overrides.clear()
    limits.REVIEWS.reset()


def _biggest(client):
    listed = client.get("/cases").json()
    return max(listed, key=lambda c: c["transaction_count"])


def test_list_and_detail(client, repo):
    listed = client.get("/cases").json()
    assert len(listed) == len(repo.list_cases()) > 0
    assert all(c["status"] == "open" and c["status_label"] == "Open" for c in listed)
    assert [c["last_activity_at"] for c in listed] == sorted((c["last_activity_at"] for c in listed), reverse=True)
    one = _biggest(client)
    assert one["label"] == "Case " + one["case_id"].removeprefix("case-")

    detail = client.get(f"/cases/{one['case_id']}").json()
    in_case = [e for e in detail["timeline"] if e["in_case"]]
    assert len(in_case) == one["transaction_count"]
    assert all(e["flagged_for_review"] and e["indicators"] for e in in_case)
    assert all(not e["indicators"] for e in detail["timeline"] if not e["in_case"])
    assert len(detail["timeline"]) > len(in_case)  # context around the case
    refs = [i["reference"] for e in in_case for i in e["indicators"]]
    assert refs == [f"Indicator {n}" for n in range(1, len(refs) + 1)]
    assert all("_" not in i["indicator"] for e in in_case for i in e["indicators"])
    assert detail["profile"]["user_id"] == one["user_id"] and detail["summary"] is None

    assert [c["case_id"] for c in client.get("/cases", params={"status": "closed_fraud"}).json()] == []
    assert {c["user_id"] for c in client.get("/cases", params={"user_id": one["user_id"]}).json()} == {one["user_id"]}


@pytest.mark.parametrize("path, params, code", [
    ("/cases/case-999999", None, 404),
    ("/cases/txn_000001", None, 422),
    ("/cases", {"status": "pending"}, 422),
    ("/cases", {"user_id": "'; DROP TABLE cases"}, 422),
    ("/cases", {"limit": 0}, 422),
])
def test_bad_reads_are_refused(client, path, params, code):
    assert client.get(path, params=params).status_code == code


def test_draft_edit_approve_and_close(client, repo):
    case_id = _biggest(client)["case_id"]
    drafted = client.post(f"/cases/{case_id}/summary", json={}).json()
    assert drafted["status"] == "under_review"
    assert drafted["summary"]["source"] == "template" and drafted["summary"]["fallback_reason"] == "no_api_key"
    assert not drafted["summary"]["approved"]

    approved = client.post(f"/cases/{case_id}/summary", json={"approve": True}).json()
    assert approved["summary"]["approved"] and approved["summary"]["text"] == drafted["summary"]["text"]
    assert approved["summary_approved"]

    edited = client.post(f"/cases/{case_id}/summary", json={"text": "  My own   words.  "}).json()
    assert edited["summary"] == {**edited["summary"], "text": "My own words.", "source": "analyst", "approved": False}

    closed = client.post(f"/cases/{case_id}/close", json={"decision": "closed_legitimate", "note": "Known trip"})
    assert closed.status_code == 200
    body = closed.json()
    assert body["status"] == "closed_legitimate" and body["status_label"] == "Closed: legitimate"
    assert {r["transaction_id"] for r in body["reviews"]} >= set(repo.get_case(case_id).transaction_ids)
    assert all(r["decision"] == "false_positive" for r in body["reviews"])

    assert client.post(f"/cases/{case_id}/close", json={"decision": "closed_fraud"}).status_code == 409
    assert client.post(f"/cases/{case_id}/summary", json={}).status_code == 409


@pytest.mark.parametrize("path, body", [
    ("summary", {"text": "   "}),
    ("summary", {"text": "x" * 4001}),
    ("summary", {"approve": "yes please"}),
    ("summary", {"verdict": "fraud"}),
    ("close", {"decision": "open"}),
    ("close", {"decision": "under_review"}),
    ("close", {}),
    ("close", {"decision": "closed_fraud", "note": "x" * 1001}),
])
def test_bad_writes_are_refused(client, repo, path, body):
    case_id = _biggest(client)["case_id"]
    assert client.post(f"/cases/{case_id}/{path}", json=body).status_code == 422
    assert repo.list_reviews() == []


def test_approving_with_no_summary_is_refused(client):
    case_id = _biggest(client)["case_id"]
    assert client.post(f"/cases/{case_id}/summary", json={"approve": True}).status_code == 409


def test_writes_need_a_key(client):
    case_id = _biggest(client)["case_id"]
    bare = TestClient(api.app, raise_server_exceptions=False)
    for path, body in (("summary", {}), ("close", {"decision": "closed_fraud"})):
        assert bare.post(f"/cases/{case_id}/{path}", json=body).status_code == 401
    assert bare.get("/cases").status_code == 200


def test_writes_are_rate_limited(client, monkeypatch):
    case_id = _biggest(client)["case_id"]
    monkeypatch.setattr(limits.REVIEWS, "per_minute", 1)
    assert client.post(f"/cases/{case_id}/summary", json={}).status_code == 200
    limited = client.post(f"/cases/{case_id}/close", json={"decision": "closed_fraud"})
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
    assert client.get(f"/cases/{case_id}").json()["status"] == "under_review"
