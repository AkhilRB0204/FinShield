"""Malformed, empty and extreme inputs (checklist section 1).

The bar for every request here: never a 500. Bad input gets a 4xx with a
readable reason; input the API accepts gets a response whose numbers are
finite and whose text holds no "nan" or "inf" leaking out of arithmetic.
"""

from __future__ import annotations

import json
import math
import time

import pytest

from .conftest import PHISHING

EMOJI_BURST = "💳🚨🔥" * 2000
NASTY_STRINGS = [
    "",
    " ",
    "\u0000",
    "nul\u0000inside",
    "‮RTL override",
    "zero​width​spaces",
    "<script>alert(1)</script>",
    "'; DROP TABLE transactions; --",
    "Ünïcödé ñame 名前 اسم",
    "💳 card",
    "line\nbreak\r\ninside",
]


def _assert_finite(value) -> None:
    """Every number in a JSON response is finite."""
    if isinstance(value, float):
        assert math.isfinite(value), value
    elif isinstance(value, dict):
        for v in value.values():
            _assert_finite(v)
    elif isinstance(value, list):
        for v in value:
            _assert_finite(v)


def _assert_no_arithmetic_leaks(body: dict) -> None:
    text = json.dumps(body).lower()
    for token in ("nan", "inf ", "$inf", "-inf", "infinity"):
        assert token not in text.replace("information", ""), f"{token!r} leaked into {text[:300]}"


# --- /analyze ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"amount": 0},
        {"amount": -5},
        {"amount": "lots"},
        {"amount": None},
        {"category": "not_a_category"},
        {"timestamp": "yesterday"},
        {"latitude": "north"},
        {"is_fraud": True},
        {"surprise_field": 1},
    ],
    ids=lambda c: next(iter(c)),
)
def test_analyze_rejects_invalid_fields(client, risky_payload, change):
    response = client.post("/analyze", json={**risky_payload, **change})
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("missing", ["user_id", "amount", "category", "timestamp", "latitude"])
def test_analyze_rejects_missing_fields(client, risky_payload, missing):
    payload = {k: v for k, v in risky_payload.items() if k != missing}
    assert client.post("/analyze", json=payload).status_code == 422


def test_analyze_unknown_customer_is_404(client, risky_payload):
    response = client.post("/analyze", json={**risky_payload, "user_id": "user_999"})
    assert response.status_code == 404
    assert response.json()["detail"]


@pytest.mark.parametrize(
    "body, status",
    [("{", 400), ('{"amount": }', 400), ("\xff\xfe", 400), ("", 422), ("[]", 422), ("null", 422)],
)
def test_analyze_malformed_body(client, body, status):
    """Not JSON at all is a 400; missing or wrongly shaped JSON is a 422."""
    response = client.post("/analyze", content=body.encode("latin-1"), headers={"Content-Type": "application/json"})
    assert response.status_code == status


@pytest.mark.parametrize("merchant", NASTY_STRINGS, ids=range(len(NASTY_STRINGS)))
def test_analyze_survives_nasty_merchant_names(client, risky_payload, merchant):
    response = client.post("/analyze", json={**risky_payload, "merchant": merchant})
    assert response.status_code in (200, 422), response.text
    if response.status_code == 200:
        _assert_finite(response.json())


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"amount": 1e308}, id="amount-1e308"),
        pytest.param({"amount": 1e-300}, id="amount-tiny"),
        pytest.param({"latitude": 90.0, "longitude": 180.0}, id="pole"),
        pytest.param({"timestamp": "9999-12-31T23:59:59"}, id="year-9999"),
        pytest.param({"timestamp": "1970-01-01T00:00:00"}, id="epoch"),
    ],
)
def test_analyze_extreme_but_valid_values(client, risky_payload, change):
    response = client.post("/analyze", json={**risky_payload, **change})
    assert response.status_code in (200, 422), response.text
    if response.status_code == 200:
        body = response.json()
        _assert_finite(body)
        _assert_no_arithmetic_leaks(body)
        assert 0 <= body["assessment"]["risk_score"] <= 100


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param('"amount": Infinity', id="amount-Infinity"),
        pytest.param('"amount": NaN', id="amount-NaN"),
        pytest.param('"latitude": NaN', id="latitude-NaN"),
        pytest.param('"latitude": 1e9', id="latitude-1e9"),
        pytest.param('"longitude": -Infinity', id="longitude-minus-Infinity"),
    ],
)
def test_analyze_non_finite_numbers_never_reach_scoring(client, risky_payload, raw):
    """Python's JSON parser accepts NaN and Infinity literals, so the API sees them.

    A score built from them is meaningless; the request must be refused.
    """
    key = raw.split(":")[0].strip('"')
    base = {k: v for k, v in risky_payload.items() if k != key}
    body = json.dumps(base)[:-1] + ", " + raw + "}"
    response = client.post("/analyze", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 422, f"accepted {raw}: {response.text[:400]}"


def test_analyze_timezone_aware_timestamp(client, risky_payload):
    """Stored history is naive local time. A timestamp with an offset must be
    handled or refused, never crash while comparing against that history."""
    response = client.post("/analyze", json={**risky_payload, "timestamp": "2025-03-01T02:00:00+05:00"})
    assert response.status_code in (200, 422), response.text[:400]


def test_analyze_huge_strings_are_bounded(client, risky_payload):
    """A megabyte merchant name is not a transaction."""
    response = client.post("/analyze", json={**risky_payload, "merchant": "M" * 1_000_000})
    assert response.status_code == 422, "megabyte merchant name accepted"


# --- /analyze-message -------------------------------------------------------------


@pytest.mark.parametrize("text", ["", "   ", "\n\n\n"])
def test_message_blank_text(client, text):
    response = client.post("/analyze-message", json={"text": text})
    assert response.status_code in (200, 422)
    if response.status_code == 200:
        assert response.json()["assessment"]["risk_score"] == 0


def test_message_length_limit(client):
    assert client.post("/analyze-message", json={"text": "a" * 20_000}).status_code == 200
    assert client.post("/analyze-message", json={"text": "a" * 20_001}).status_code == 422


@pytest.mark.parametrize(
    "text",
    [
        EMOJI_BURST[:20_000],
        "\u0000" * 5_000,
        "http://" + "a" * 19_000 + ".com",
        "From: \nSubject: \n\n",
        "From: <>\nReply-To: <>\nSubject: " + "x" * 10_000,
        "<html><body onload=alert(1)>" + "<div>" * 3_000,
        PHISHING * 50,
    ],
    ids=["emoji", "nul", "giant-url", "empty-headers", "giant-subject", "html", "repeated"],
)
def test_message_extreme_texts(client, text):
    started = time.perf_counter()
    response = client.post("/analyze-message", json={"text": text[:20_000]})
    elapsed = time.perf_counter() - started
    assert response.status_code in (200, 422), response.text[:400]
    assert elapsed < 2.0, f"took {elapsed:.2f}s: rule regexes may backtrack"
    if response.status_code == 200:
        body = response.json()
        _assert_finite(body)
        assert 0 <= body["assessment"]["risk_score"] <= 100


def test_message_invalid_utf8_body(client):
    response = client.post(
        "/analyze-message", content=b'{"text": "\xff\xfe\xfd"}', headers={"Content-Type": "application/json"}
    )
    assert response.status_code in (400, 422)


def test_message_lone_surrogate(client):
    """Half of a UTF-16 pair, sent as a JSON escape. It cannot be encoded back to
    UTF-8, so it must be refused before it reaches a rule or a response."""
    response = client.post(
        "/analyze-message", content=b'{"text": "Verify now \\ud800 at http://bit.ly/x"}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422, response.text[:300]


# --- /ask ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body", [{"question": ""}, {"question": "x" * 21_001}, {"question": 5}, {}, {"question": "hi", "role": "system"}]
)
def test_ask_rejects_bad_requests(client, body):
    assert client.post("/ask", json=body).status_code == 422


def test_ask_without_model_is_503_not_500(client):
    response = client.post("/ask", json={"question": "How many transactions are flagged?"})
    assert response.status_code == 503
    assert response.json()["detail"]


# --- /transactions -----------------------------------------------------------------


@pytest.mark.parametrize("limit", ["0", "-1", "1001", "abc", "1e3", "99999999999999999999"])
def test_transactions_bad_limits(client, limit):
    assert client.get("/transactions", params={"limit": limit}).status_code == 422


@pytest.mark.parametrize(
    "user_id", ["' OR 1=1 --", "user_001' --", "%", "_", "user_%", "\u0000", "x" * 10_000]
)
def test_transactions_hostile_customer_ids(client, user_id):
    """Injection-shaped ids must match nobody: SQL placeholders, not string building."""
    response = client.get("/transactions", params={"user_id": user_id})
    assert response.status_code in (404, 422), response.text[:300]


@pytest.mark.parametrize(
    "path", ["missing", "txn_" + "9" * 5_000, "%00", "..%2F..%2Fetc%2Fpasswd", "txn_000001'%20OR%20'1'='1"]
)
def test_transaction_detail_hostile_ids(client, path):
    response = client.get(f"/transactions/{path}")
    assert response.status_code in (404, 422), response.text[:300]
