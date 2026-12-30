"""The per-visitor daily cap on protected requests made with a demo key."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import auth, limits
from app import main as api
from app.repository import InMemoryRepository

PROXY_KEY = "test-proxy-key-not-a-real-secret"
MESSAGE = {"text": "Your parcel is waiting. Confirm your address at parcel-help.example.com"}
CAPPED = "Daily demo limit reached for your connection. Try again tomorrow."

DAY_ONE = datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc).timestamp()
DAY_TWO = datetime(2026, 12, 30, 0, 0, 1, tzinfo=timezone.utc).timestamp()


def _budget(cap=3):
    # Per-minute and global limits off, so only the per-visitor daily cap can refuse.
    return limits.Budget(per_minute=0, per_day=0, per_visitor_day=cap)


# --- The budget ---------------------------------------------------------------------


def test_the_cap_triggers_per_visitor():
    budget = _budget()
    assert [budget.take("203.0.113.7", now=DAY_ONE + i) for i in range(3)] == [None, None, None]
    assert budget.take("203.0.113.7", now=DAY_ONE + 3) == "visitor_daily"


def test_other_visitors_are_unaffected():
    budget = _budget()
    for i in range(4):
        budget.take("203.0.113.7", now=DAY_ONE + i)
    assert budget.take("198.51.100.2", now=DAY_ONE + 5) is None
    assert budget.take("203.0.113.7", now=DAY_ONE + 6) == "visitor_daily"


def test_the_cap_resets_the_next_utc_day():
    budget = _budget()
    for i in range(3):
        budget.take("203.0.113.7", now=DAY_ONE + i)
    assert budget.take("203.0.113.7", now=DAY_ONE + 3) == "visitor_daily"
    assert budget.take("203.0.113.7", now=DAY_TWO) is None


def test_a_refused_call_spends_nothing_and_zero_disables_the_cap():
    budget = limits.Budget(per_minute=1, per_day=0, per_visitor_day=2)
    assert budget.take("a", now=DAY_ONE) is None
    assert budget.take("a", now=DAY_ONE + 1) == "visitor"  # per-minute refusal, not counted
    assert budget.take("a", now=DAY_ONE + 61) is None
    assert budget.take("a", now=DAY_ONE + 122) == "visitor_daily"
    off = limits.Budget(per_minute=0, per_day=0, per_visitor_day=0)
    assert all(off.take("a", now=DAY_ONE + i) is None for i in range(500))


def test_the_global_daily_total_still_applies():
    budget = limits.Budget(per_minute=0, per_day=2, per_visitor_day=150)
    budget.take("a", now=DAY_ONE)
    budget.take("b", now=DAY_ONE)
    assert budget.take("c", now=DAY_ONE) == "daily"


@pytest.mark.skipif("DEMO_PER_VISITOR_DAY" in os.environ, reason="set in the environment")
def test_the_demo_key_defaults_to_150_a_day():
    assert auth.DEMO_REQUESTS.per_visitor_day == 150


# --- Through the API ----------------------------------------------------------------


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("PROXY_API_KEYS", PROXY_KEY)
    auth.reload()
    auth.DEMO_REQUESTS.reset()
    monkeypatch.setattr(auth.DEMO_REQUESTS, "per_minute", 0)
    monkeypatch.setattr(auth.DEMO_REQUESTS, "per_visitor_day", 2)
    api.app.dependency_overrides[api.get_repository] = lambda: InMemoryRepository.from_generated()
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()
    monkeypatch.delenv("PROXY_API_KEYS")
    auth.reload()
    auth.DEMO_REQUESTS.reset()


def _screen(client, ip):
    headers = {"X-API-Key": PROXY_KEY, auth.VISITOR_HEADER: ip}
    return client.post("/analyze-message?explanation=false", json=MESSAGE, headers=headers)


def test_a_capped_visitor_gets_a_plain_429_and_others_carry_on(client):
    assert [_screen(client, "203.0.113.7").status_code for _ in range(2)] == [200, 200]
    refused = _screen(client, "203.0.113.7")
    assert refused.status_code == 429
    assert refused.json() == {"detail": CAPPED, "code": api.VISITOR_DAILY_LIMIT_CODE}
    assert 0 < int(refused.headers["Retry-After"]) <= 86_400
    assert _screen(client, "198.51.100.2").status_code == 200
