"""The SQL store reads each customer's history once and keeps it, without
changing any result: same transactions, same order, same scores."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import main as api
from app.detection import assess
from app.generator import generate_dataset
from app.repository import InMemoryRepository
from app.sql_repository import SqliteRepository
from tests.keys import AUTH_HEADERS

CLOCK = lambda: datetime(2026, 12, 11, 9, 30, 15, 123456)  # noqa: E731


@pytest.fixture(scope="module")
def dataset():
    return generate_dataset(seed=42)


def _uncached(repo: SqliteRepository, user_id: str):
    """The history as the store read it before it kept histories."""
    from app.sql_repository import _TRANSACTION_COLUMNS, _transaction

    rows = repo._rows(
        f"SELECT {_TRANSACTION_COLUMNS} FROM transactions t WHERE t.user_id = ? ORDER BY t.timestamp, t.transaction_id",
        (user_id,),
    )
    return [_transaction(r) for r in rows]


def test_kept_histories_match_the_database_and_the_memory_store(dataset):
    sql, memory = SqliteRepository(*dataset, clock=CLOCK), InMemoryRepository(*dataset, clock=CLOCK)
    for profile in sql.list_profiles():
        first = sql.get_user_transactions(profile.user_id)
        again = sql.get_user_transactions(profile.user_id)
        assert first == again == _uncached(sql, profile.user_id) == memory.get_user_transactions(profile.user_id)


def test_history_is_read_from_sql_once(dataset, monkeypatch):
    repo = SqliteRepository(*dataset, clock=CLOCK)
    user = repo.list_profiles()[0].user_id
    queries = []
    original = repo._rows
    monkeypatch.setattr(repo, "_rows", lambda sql, params=(): queries.append(sql) or original(sql, params))
    for _ in range(5):
        repo.get_user_transactions(user)
    assert len(queries) == 1


def test_callers_cannot_change_the_kept_history(dataset):
    repo = SqliteRepository(*dataset, clock=CLOCK)
    user = repo.list_profiles()[0].user_id
    history = repo.get_user_transactions(user)
    expected = list(history)
    history.clear()
    history.append(expected[0])
    assert repo.get_user_transactions(user) == expected


def test_unknown_customers_are_not_kept(dataset):
    repo = SqliteRepository(*dataset, clock=CLOCK)
    assert repo.get_user_transactions("user_nobody") == []
    assert "user_nobody" not in repo._histories


def test_a_reopened_store_reads_the_same_history(tmp_path, dataset):
    path = str(tmp_path / "finshield.db")
    built = SqliteRepository(*dataset, path=path, clock=CLOCK)
    user = built.list_profiles()[0].user_id
    expected = built.get_user_transactions(user)
    assert SqliteRepository.open(path, clock=CLOCK).get_user_transactions(user) == expected


def test_scores_and_responses_are_unchanged(dataset):
    """Each check scored with the kept history equals one scored with a fresh read,
    and the API answers the same from both stores."""
    sql, memory = SqliteRepository(*dataset, clock=CLOCK), InMemoryRepository(*dataset, clock=CLOCK)
    _, transactions = dataset
    checks = transactions[::97]
    for txn in checks:
        profile = sql.get_profile(txn.user_id)
        assert assess(txn, profile, sql.get_user_transactions(txn.user_id)) == assess(txn, profile, _uncached(sql, txn.user_id))

    client = TestClient(api.app, headers=AUTH_HEADERS)
    try:
        bodies = []
        for repo in (sql, memory):
            # A closure, not a default argument: FastAPI would read that as a parameter.
            api.app.dependency_overrides[api.get_repository] = (lambda r: lambda: r)(repo)
            out = []
            for txn in checks:
                payload = txn.model_dump(mode="json", exclude={"is_fraud"})
                out.append(client.post("/analyze?explanation=false", json=payload).content)
            bodies.append(out)
        assert bodies[0] == bodies[1]
    finally:
        api.app.dependency_overrides.clear()
