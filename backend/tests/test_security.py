"""API keys, security headers, CORS and error responses."""

from __future__ import annotations

import hmac
import logging
import os
import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import auth, limits, llm
from app import main as api
from app.repository import InMemoryRepository
from tests.keys import AUTH_HEADERS, TEST_API_KEY, TEST_DEMO_KEY

ROOT = Path(__file__).resolve().parents[2]
CHECK = {
    "user_id": "user_001",
    "amount": 42.5,
    "merchant": "Corner Grocery",
    "category": "groceries",
    "timestamp": "2026-01-15T12:00:00",
    "city": "Chicago",
    "state": "IL",
}


@pytest.fixture(scope="module")
def repo():
    return InMemoryRepository.from_generated()


@pytest.fixture()
def anon(repo):
    """A client that sends no key."""
    api.app.dependency_overrides.clear()
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _fresh_keys_and_budgets():
    auth.reload()
    auth.DEMO_REQUESTS.reset()
    yield
    auth.reload()
    auth.DEMO_REQUESTS.reset()


def _protected_requests(repo):
    flagged = repo.list_transactions(flagged_only=True, limit=1)[0].transaction_id
    return [
        ("/analyze?explanation=false", CHECK),
        ("/analyze-message?explanation=false", {"text": "Your parcel is waiting, pay the fee at http://bit.ly/x"}),
        ("/ask", {"question": "How many customers are there?"}),
        (f"/transactions/{flagged}/review", {"decision": "confirmed"}),
    ]


# --- Keys --------------------------------------------------------------------------------------


@pytest.mark.parametrize("headers", [None, {"X-API-Key": ""}, {"X-API-Key": "wrong-key-of-a-decent-length"},
                                     {"X-API-Key": TEST_API_KEY[:-1]}, {"X-API-Key": TEST_API_KEY + "x"},
                                     {"X-API-Key": "k" * 10_000}, {"Authorization": f"Bearer {TEST_API_KEY}"}])
def test_protected_endpoints_refuse_missing_or_wrong_keys(anon, repo, headers):
    for path, body in _protected_requests(repo):
        response = anon.post(path, json=body, headers=headers)
        assert response.status_code == 401, (path, response.status_code)
        assert response.headers["www-authenticate"] == "ApiKey"
        assert response.json() == {"detail": api._KEY_MISSING, "code": api.KEY_REJECTED_CODE}


def test_protected_endpoints_accept_full_and_demo_keys(anon, repo):
    for key in (TEST_API_KEY, TEST_DEMO_KEY):
        for path, body in _protected_requests(repo):
            response = anon.post(path, json=body, headers={"X-API-Key": key})
            # /ask has no model configured in tests: 503 is its answer, not an auth refusal.
            assert response.status_code in (200, 503), (path, response.status_code, response.text)
            assert response.status_code != 401


def test_refused_before_the_body_is_read(anon):
    """No key: refused without parsing or buffering the body, so bad JSON, deep
    nesting and an oversized body all get the same 401."""
    for body in (b"{not json", b"[" * 10_000, b"x" * (api.MAX_BODY_BYTES + 1)):
        response = anon.post("/analyze", content=body, headers={"Content-Type": "application/json"})
        assert response.status_code == 401


def test_every_route_that_is_not_a_get_needs_a_key():
    """A new write route must be added to auth.PROTECTED, or this fails."""
    for route in api.app.routes:
        if not isinstance(route, APIRoute):
            continue
        path = re.sub(r"\{[^}]+\}", "txn_000001", route.path)
        for method in route.methods - {"GET", "HEAD"}:
            assert auth.is_protected(method, path), f"{method} {route.path} has no key check"


def test_read_only_endpoints_stay_public(anon, repo):
    txn = repo.list_transactions(limit=1)[0].transaction_id
    for path in ("/", "/health", "/reference", "/users", "/transactions?limit=5", f"/transactions/{txn}?explanation=false",
                 f"/audit/{txn}", "/reviews", "/reviews/stats", "/stats"):
        assert anon.get(path).status_code == 200, path


def test_keys_are_compared_in_constant_time(monkeypatch):
    """Every configured key is checked with hmac.compare_digest on equal-length
    digests, whether the presented key matches the first, the last or none."""
    ring = auth.reload({"API_KEYS": "first-key-0123456789,second-key-0123456789", "DEMO_API_KEYS": "demo-key-0123456789"})
    calls = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((len(a), len(b)))
        return real(a, b)

    monkeypatch.setattr(auth.hmac, "compare_digest", spy)
    for presented, expected in (("first-key-0123456789", "full"), ("demo-key-0123456789", "demo"),
                                ("nope-nope-0123456789", None), ("x", None)):
        calls.clear()
        assert ring.tier(presented) == expected
        assert len(calls) == 3, presented
        assert all(a == b == 32 for a, b in calls)


def test_the_keyring_keeps_digests_not_keys():
    ring = auth.reload({"API_KEYS": "plain-text-key-0123456789"})
    assert "plain-text-key-0123456789" not in repr(ring)
    assert all(len(digest) == 32 for digest, _ in ring.entries)


def test_short_keys_are_refused_and_never_logged(caplog):
    with caplog.at_level(logging.ERROR, logger="uvicorn.error"):
        ring = auth.reload({"API_KEYS": "short-key,long-enough-key-0123456789"})
    assert ring.counts() == {"full": 1, "demo": 0}
    assert ring.tier("short-key") is None
    assert "short-key" not in caplog.text and "long-enough" not in caplog.text
    assert "1 key(s) in API_KEYS" in caplog.text


def test_no_keys_configured_fails_closed(anon, repo):
    auth.reload({})
    for path, body in _protected_requests(repo):
        response = anon.post(path, json=body, headers=AUTH_HEADERS)
        assert response.status_code == 503
        assert response.json() == {"detail": api._KEYS_UNCONFIGURED, "code": api.KEYS_UNCONFIGURED_CODE}
    assert anon.get("/stats").status_code == 200


def test_demo_key_has_its_own_lower_limit(anon, monkeypatch):
    monkeypatch.setattr(auth, "DEMO_REQUESTS", limits.Budget(per_minute=2, per_day=0))
    demo = {"X-API-Key": TEST_DEMO_KEY}
    codes = [anon.post("/analyze?explanation=false", json=CHECK, headers=demo).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    refused = anon.post("/analyze?explanation=false", json=CHECK, headers=demo)
    assert refused.headers["retry-after"] == "60"
    assert TEST_DEMO_KEY not in refused.text
    # Full keys are not held to the demo limit.
    assert all(anon.post("/analyze?explanation=false", json=CHECK, headers=AUTH_HEADERS).status_code == 200 for _ in range(5))


def test_public_reads_never_reach_the_model_without_a_key(anon, repo, monkeypatch):
    """A transaction's detail page is public; its explanation is the template
    unless the request carries a key."""
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    asked = []
    real_explain = api.explain

    def explain(subject, assessment, rules, allow_model=True, denied_reason="rate_limited"):
        asked.append(allow_model)
        return real_explain(subject, assessment, rules, allow_model=False, denied_reason=denied_reason)

    monkeypatch.setattr(api, "explain", explain)
    limits.EXPLANATIONS.reset()
    api._EXPLANATION_CACHE.clear()
    flagged = repo.list_transactions(flagged_only=True, limit=1)[0].transaction_id

    public = anon.get(f"/transactions/{flagged}")
    assert public.status_code == 200
    assert public.json()["explanation_source"] == "key_required"
    assert asked == [False]
    keyed = anon.get(f"/transactions/{flagged}", headers=AUTH_HEADERS)
    assert keyed.status_code == 200
    assert asked == [False, True]


# --- Headers -----------------------------------------------------------------------------------


def test_security_headers_on_every_response(anon, repo):
    responses = [
        anon.get("/health"),
        anon.get("/no-such-route"),
        anon.post("/analyze", json=CHECK),
        anon.post("/analyze", json=CHECK, headers={**AUTH_HEADERS, "Content-Length": str(api.MAX_BODY_BYTES + 1)}),
        anon.post("/analyze", content=b"{bad", headers={**AUTH_HEADERS, "Content-Type": "application/json"}),
    ]
    assert [r.status_code for r in responses] == [200, 404, 401, 413, 400]
    for r in responses:
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["content-security-policy"].startswith("default-src 'none'")
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_docs_get_a_policy_that_lets_them_load(anon):
    docs = anon.get("/docs")
    assert docs.status_code == 200
    assert "https://cdn.jsdelivr.net" in docs.headers["content-security-policy"]
    assert anon.get("/health").headers["content-security-policy"] == api.SECURITY_HEADERS["Content-Security-Policy"]


# --- CORS --------------------------------------------------------------------------------------


def test_cors_allows_only_listed_origins(anon):
    """Tests run with ALLOWED_ORIGINS unset: the local dev server only."""
    allowed = anon.get("/health", headers={"Origin": "http://localhost:5173"})
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    for origin in ("https://evil.example", "https://finshield-mu.vercel.app.evil.example", "null", "http://localhost:5174"):
        response = anon.get("/health", headers={"Origin": origin})
        assert "access-control-allow-origin" not in response.headers, origin
        preflight = anon.options("/analyze", headers={
            "Origin": origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,x-api-key",
        })
        assert preflight.status_code == 400, origin
        assert "access-control-allow-origin" not in preflight.headers


def test_cors_preflight_allows_the_key_header_for_listed_origins(anon):
    preflight = anon.options("/analyze", headers={
        "Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-api-key",
    })
    assert preflight.status_code == 200
    assert "x-api-key" in preflight.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in preflight.headers


def test_a_refusal_still_carries_cors_headers(anon):
    """So the frontend can read why it was refused."""
    response = anon.post("/analyze", json=CHECK, headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_origin_list_is_exact():
    assert api.parse_origins(None) == api.DEV_ORIGINS
    assert api.parse_origins(" , ") == api.DEV_ORIGINS
    assert api.parse_origins("*") == api.DEV_ORIGINS
    assert api.parse_origins("https://a.example/, *, https://b.example") == ["https://a.example", "https://b.example"]


def test_the_deployed_preview_pattern_matches_only_this_projects_previews():
    blueprint = (ROOT / "render.yaml").read_text()
    pattern = re.search(r"key: ALLOWED_ORIGIN_REGEX\s+value: (\S+)", blueprint).group(1)
    regex = re.compile(pattern)
    assert regex.fullmatch("https://finshield-git-main-spendsense-s-projects.vercel.app")
    for origin in ("https://finshield-git-main-spendsense-s-projects.vercel.app.evil.example",
                   "https://evil-spendsense-s-projects.vercel.app", "http://finshield-x-spendsense-s-projects.vercel.app",
                   "https://finshield-x-otherteam.vercel.app"):
        assert not regex.fullmatch(origin), origin
    assert "value: https://finshield-mu.vercel.app\n" in blueprint


# --- Errors ------------------------------------------------------------------------------------


INTERNALS = re.compile(r"Traceback|File \"|\.py\b|/Users/|/home/|/opt/|site-packages|RuntimeError|Exception")


def _clean(text: str) -> None:
    assert not INTERNALS.search(text), text[:300]
    assert TEST_API_KEY not in text and TEST_DEMO_KEY not in text
    assert os.getcwd() not in text


class _Broken(InMemoryRepository):
    def list_profiles(self):
        raise RuntimeError(f"database at {os.getcwd()}/secret.db failed; key={TEST_API_KEY}")


def test_unexpected_errors_reveal_nothing(repo, caplog):
    broken = _Broken.from_generated()
    api.app.dependency_overrides[api.get_repository] = lambda: broken
    try:
        client = TestClient(api.app, raise_server_exceptions=False)
        with caplog.at_level(logging.ERROR, logger="uvicorn.error"):
            response = client.get("/users")
    finally:
        api.app.dependency_overrides.clear()
    assert response.status_code == 500
    assert response.json() == {"detail": "Something went wrong on the server. The error has been logged."}
    _clean(response.text)
    # The details are in the server log, for the operator.
    assert "secret.db" in caplog.text


def test_error_responses_contain_no_internals(anon, repo):
    responses = [
        anon.get("/transactions/txn_nope"),
        anon.get("/no-such-route"),
        anon.put("/analyze", json=CHECK, headers=AUTH_HEADERS),
        anon.post("/analyze", json=CHECK, headers={"X-API-Key": "wrong-key-of-a-decent-length"}),
        anon.post("/analyze", json={**CHECK, "amount": "lots"}, headers=AUTH_HEADERS),
        anon.post("/analyze", json={**CHECK, "user_id": "user_nobody"}, headers=AUTH_HEADERS),
        anon.post("/analyze", content=b"{bad", headers={**AUTH_HEADERS, "Content-Type": "application/json"}),
        anon.post("/analyze", content=b"[" * 100, headers={**AUTH_HEADERS, "Content-Type": "application/json"}),
        anon.post("/analyze", content=b"x" * (api.MAX_BODY_BYTES + 10), headers={**AUTH_HEADERS, "Content-Type": "application/json"}),
        anon.get("/shadow/summary"),
    ]
    assert {r.status_code for r in responses} >= {400, 401, 404, 405, 413, 422}
    for r in responses:
        assert r.status_code >= 400
        _clean(r.text)


def test_a_broken_shadow_proposal_does_not_reveal_its_path(anon, tmp_path):
    from app.shadow import shadow_from_env

    setting = shadow_from_env({"SHADOW_REGISTRY": str(tmp_path / "secret-dir" / "missing.json")})
    api.app.dependency_overrides[api.get_shadow] = lambda: setting
    response = anon.get("/shadow/summary")
    assert response.status_code == 503
    assert "secret-dir" not in response.text and str(tmp_path) not in response.text


def test_the_server_header_is_off_in_the_deployed_command():
    assert "--no-server-header" in (ROOT / "render.yaml").read_text()
