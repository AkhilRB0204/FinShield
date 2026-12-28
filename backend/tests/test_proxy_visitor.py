"""The visitor's address from the site's proxy is believed only with a proxy key."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import auth
from app import main as api
from app.repository import InMemoryRepository
from tests.keys import TEST_API_KEY, TEST_DEMO_KEY

PROXY_KEY = "test-proxy-key-not-a-real-secret"
MESSAGE = {"text": "Your parcel is waiting. Confirm your address at parcel-help.example.com"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("PROXY_API_KEYS", PROXY_KEY)
    auth.reload()
    auth.DEMO_REQUESTS.reset()
    api.app.dependency_overrides[api.get_repository] = lambda: InMemoryRepository.from_generated()
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()
    monkeypatch.delenv("PROXY_API_KEYS")
    auth.reload()
    auth.DEMO_REQUESTS.reset()


def _visitors_after(client, key, ip=None):
    headers = {"X-API-Key": key}
    if ip is not None:
        headers[auth.VISITOR_HEADER] = ip
    response = client.post("/analyze-message?explanation=false", json=MESSAGE, headers=headers)
    assert response.status_code == 200
    return set(auth.DEMO_REQUESTS._recent)


def test_proxy_key_is_a_demo_key():
    ring = auth.Keyring.from_env({"PROXY_API_KEYS": PROXY_KEY})
    assert ring.tier(PROXY_KEY) == "demo" and ring.is_proxy(PROXY_KEY)
    assert not ring.is_proxy(TEST_DEMO_KEY) and not ring.is_proxy(None)


def test_proxy_key_vouches_for_the_visitor(client):
    assert _visitors_after(client, PROXY_KEY, "203.0.113.7") == {"203.0.113.7"}


def test_each_visitor_gets_its_own_budget(client):
    _visitors_after(client, PROXY_KEY, "203.0.113.7")
    assert _visitors_after(client, PROXY_KEY, "2001:db8::1") == {"203.0.113.7", "2001:db8::1"}


def test_header_is_ignored_without_a_proxy_key(client):
    # A demo key, the header a browser could send itself: the address seen is the connection's.
    assert _visitors_after(client, TEST_DEMO_KEY, "203.0.113.7") == {"testclient"}


def test_full_key_cannot_vouch_either(client):
    client.post("/analyze-message?explanation=false", json=MESSAGE,
                headers={"X-API-Key": TEST_API_KEY, auth.VISITOR_HEADER: "203.0.113.7"})
    assert "203.0.113.7" not in auth.DEMO_REQUESTS._recent


@pytest.mark.parametrize("bad", ["not-an-ip", "203.0.113.7, 10.0.0.1", "", "x" * 60])
def test_invalid_address_falls_back(client, bad):
    assert _visitors_after(client, PROXY_KEY, bad) == {"testclient"}
