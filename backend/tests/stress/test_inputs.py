"""Malformed, empty and extreme inputs (checklist section 1).

The bar for every request here: never a 500. Bad input gets a 4xx with a
readable reason; input the API accepts gets a response whose numbers are
finite and whose text holds no "nan" or "inf" leaking out of arithmetic.
"""

from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.detection import assess_all
from app.generator import CITIES, generate_dataset
from app.main import KNOWN_CITY_RADIUS_MILES, MAX_AMOUNT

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
    """A megabyte merchant name is not a transaction: the body is refused for its
    size before it is parsed. A name over the field's limit but in a small body
    is refused by validation."""
    response = client.post("/analyze", json={**risky_payload, "merchant": "M" * 1_000_000})
    assert response.status_code == 413, "megabyte merchant name accepted"
    response = client.post("/analyze", json={**risky_payload, "merchant": "M" * 1_000})
    assert response.status_code == 422, "over-long merchant name accepted"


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


# --- Remaining validation and polish -----------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.mark.parametrize(
    "offset, status",
    [(timedelta(hours=-1), 200), (timedelta(hours=12), 200), (timedelta(hours=23), 200),
     (timedelta(days=1, hours=1), 422), (timedelta(days=365), 422)],
    ids=["past-hour", "12h-ahead", "23h-ahead", "25h-ahead", "next-year"],
)
def test_analyze_rejects_timestamps_more_than_a_day_ahead(client, risky_payload, offset, status):
    when = (_utc_now() + offset).isoformat(timespec="seconds")
    response = client.post("/analyze", json={**risky_payload, "timestamp": when})
    assert response.status_code == status, response.text


def test_future_check_applies_after_converting_to_utc(client, risky_payload):
    """23:00 at -10:00 is 09:00 UTC the next day: the offset decides whether it is in the future."""
    tomorrow = _utc_now().date() + timedelta(days=1)
    response = client.post("/analyze", json={**risky_payload, "timestamp": f"{tomorrow}T23:00:00-10:00"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"].endswith("more than a day in the future")


@pytest.mark.parametrize("field", ["merchant", "city", "state"])
@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_analyze_requires_merchant_city_and_state(client, risky_payload, field, value):
    response = client.post("/analyze", json={**risky_payload, field: value})
    assert response.status_code == 422
    assert ["body", field] in [problem["loc"] for problem in response.json()["detail"]]


def test_analyze_amount_cap(client, risky_payload):
    assert client.post("/analyze", json={**risky_payload, "amount": MAX_AMOUNT}).status_code == 200
    assert client.post("/analyze", json={**risky_payload, "amount": MAX_AMOUNT + 0.01}).status_code == 422


def _home(client) -> tuple[str, str, str]:
    customer = client.get("/users").json()[0]
    return customer["user_id"], customer["home_city"], customer["home_state"]


def _coords(city: str, state: str) -> tuple[float, float]:
    return next((lat, lon) for c, s, lat, lon in CITIES if (c, s) == (city, state))


def test_known_city_with_far_coordinates_is_rejected(client, risky_payload):
    """The bug: a home-city purchase with coordinates thousands of miles away produced
    "... in Atlanta, GA is 5,376 miles from the customer's home in Atlanta, GA"."""
    user_id, city, state = _home(client)
    far = next((lat, lon) for c, s, lat, lon in CITIES if (c, s) != (city, state))
    response = client.post("/analyze", json={
        **risky_payload, "user_id": user_id, "city": city, "state": state, "latitude": far[0], "longitude": far[1],
    })
    assert response.status_code == 422
    message = response.json()["detail"][0]["msg"]
    assert f"miles from {city}, {state}" in message and "leave them out" in message


def test_known_city_with_nearby_coordinates_is_accepted(client, risky_payload):
    user_id, city, state = _home(client)
    lat, lon = _coords(city, state)
    nearby = {"latitude": lat + 0.3, "longitude": lon - 0.3}  # about 26 miles
    response = client.post("/analyze", json={**risky_payload, "user_id": user_id, "city": city, "state": state, **nearby})
    assert response.status_code == 200, response.text
    assert KNOWN_CITY_RADIUS_MILES == 50.0


def test_known_city_coordinates_are_derived_when_left_out(client, risky_payload):
    user_id, city, state = _home(client)
    body = {k: v for k, v in risky_payload.items() if k not in ("latitude", "longitude")}
    response = client.post("/analyze", json={**body, "user_id": user_id, "city": city.upper(), "state": state.lower()})
    assert response.status_code == 200, response.text
    indicators = [i["indicator"] for i in response.json()["assessment"]["indicators"]]
    assert "Geographic anomaly" not in indicators, "a purchase in the home city is not far from home"


@pytest.mark.parametrize(
    "change, status",
    [
        ({"city": "Springfield", "state": "IL", "latitude": 39.78, "longitude": -89.65}, 200),
        ({"city": "Springfield", "state": "IL", "latitude": None, "longitude": None}, 422),
        ({"latitude": 25.76, "longitude": None}, 422),
    ],
    ids=["unknown-city-with-coordinates", "unknown-city-without", "one-coordinate"],
)
def test_coordinates_for_unknown_cities(client, risky_payload, change, status):
    body = {**risky_payload, **change}
    body = {k: v for k, v in body.items() if v is not None}
    assert client.post("/analyze", json=body).status_code == status


def test_ask_without_a_model_hides_configuration_from_visitors(client, caplog):
    with caplog.at_level("WARNING"):
        response = client.post("/ask", json={"question": "How many transactions are flagged?"})
    assert response.status_code == 503
    assert response.json()["detail"] == "Questions are temporarily unavailable."
    for secret in ("GEMINI", "API", "key", "configured", "LLM"):
        assert secret not in response.text
    assert any("GEMINI_API_KEY" in record.getMessage() for record in caplog.records), "operators need the detail in the log"


def test_dataset_ends_yesterday():
    today = datetime.now(timezone.utc).date()
    _, transactions = generate_dataset(days=90)
    assert transactions[-1].timestamp.date() <= today - timedelta(days=1)
    assert transactions[0].timestamp.date() >= today - timedelta(days=90)
    assert all(t.timestamp < datetime.combine(today, datetime.min.time()) for t in transactions)


def test_dataset_scores_do_not_depend_on_the_date():
    p1, t1 = generate_dataset(today=date(2026, 1, 1))
    p2, t2 = generate_dataset(today=date(2027, 6, 15))
    assert {b.timestamp - a.timestamp for a, b in zip(t1, t2)} == {timedelta(days=530)}
    assert [(t.transaction_id, t.amount, t.category) for t in t1] == [(t.transaction_id, t.amount, t.category) for t in t2]
    assert [a.model_dump() for a in assess_all(t1, p1)] == [a.model_dump() for a in assess_all(t2, p2)]


def test_dev_requirements_include_the_test_tools():
    lines = (Path(__file__).resolve().parents[2] / "requirements-dev.txt").read_text().splitlines()
    assert "-r requirements.txt" in lines
    assert any(line.startswith("pytest==") for line in lines)
    assert any(line.startswith("httpx==") for line in lines)
