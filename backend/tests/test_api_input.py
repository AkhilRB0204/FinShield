"""Bad input at the API boundary: every case is a 4xx, never a 500.

- Timestamps with an offset are converted to naive UTC and scored.
- NaN and infinity are refused with a 422.
- A body that is not JSON, or is nested deeper than ``MAX_JSON_DEPTH``, is a 400.
"""

from __future__ import annotations

import json

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.main import MAX_JSON_DEPTH, app
from tests.keys import AUTH_HEADERS

POST_PATHS = ["/analyze", "/analyze-message", "/ask"]
JSON = {"Content-Type": "application/json"}


@pytest.fixture(scope="module")
def client() -> TestClient:
    # A 500 must show up as a status code, not as an exception in the test.
    return TestClient(app, raise_server_exceptions=False, headers=AUTH_HEADERS)


@pytest.fixture(scope="module")
def payload(client) -> dict:
    return {
        "user_id": client.get("/users").json()[0]["user_id"],
        "amount": 500.0,
        "merchant": "GiftCardMall",
        "category": "gift_cards",
        "timestamp": "2025-03-01T07:00:00",
        "city": "Miami",
        "state": "FL",
        "latitude": 25.7617,
        "longitude": -80.1918,
    }


def _post_raw(client, path: str, body: str):
    return client.post(path, content=body.encode("utf-8", "surrogatepass"), headers=JSON)


def _with_raw_number(payload: dict, field: str, literal: str) -> str:
    """``payload`` as JSON text with ``field`` set to a bare literal such as NaN."""
    rest = {k: v for k, v in payload.items() if k != field}
    return json.dumps(rest)[:-1] + f', "{field}": {literal}}}'


# --- (a) Timestamps with a time zone ------------------------------------------------------


@pytest.mark.parametrize(
    "zoned, naive_utc",
    [
        ("2025-03-01T07:00:00Z", "2025-03-01T07:00:00"),
        ("2025-03-01T02:00:00-05:00", "2025-03-01T07:00:00"),
        ("2025-03-01T21:30:00+14:00", "2025-03-01T07:30:00"),
        ("2025-03-01T19:00:00-12:00", "2025-03-02T07:00:00"),
    ],
)
def test_zoned_timestamp_scores_as_naive_utc(client, payload, zoned, naive_utc):
    zoned_response = client.post("/analyze", json={**payload, "timestamp": zoned})
    naive_response = client.post("/analyze", json={**payload, "timestamp": naive_utc})
    assert zoned_response.status_code == 200, zoned_response.text
    assert zoned_response.json()["assessment"] == naive_response.json()["assessment"]


@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"])
def test_zoned_timestamp_out_of_range_in_utc_is_422(client, payload, timestamp):
    response = client.post("/analyze", json={**payload, "timestamp": timestamp})
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["body", "timestamp"]


# --- (b) NaN and infinity --------------------------------------------------------------------


@pytest.mark.parametrize("field", ["amount", "latitude", "longitude"])
@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_numbers_are_422(client, payload, field, literal):
    response = _post_raw(client, "/analyze", _with_raw_number(payload, field, literal))
    assert response.status_code == 422, response.text
    assert ["body", field] in [problem["loc"] for problem in response.json()["detail"]]


# --- (c) Malformed and overly nested bodies --------------------------------------------------


@pytest.mark.parametrize("path", POST_PATHS)
@pytest.mark.parametrize("body", ["{", '{"amount": }', "{{{", '{"text": "unterminated}', "not json", "{'single': 1}"])
def test_malformed_json_is_400(client, path, body):
    response = _post_raw(client, path, body)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "The request body is not valid JSON."


@pytest.mark.parametrize("path", POST_PATHS)
@pytest.mark.parametrize("depth", [MAX_JSON_DEPTH + 1, 1_000, 100_000])
def test_overly_nested_json_is_400(client, path, depth):
    body = '{"value": ' + "[" * depth + "]" * depth + "}"
    response = _post_raw(client, path, body)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "The request body is nested too deeply."


def test_nesting_within_the_limit_is_an_ordinary_422(client):
    depth = MAX_JSON_DEPTH - 1  # the outer object is one more level
    response = _post_raw(client, "/analyze-message", '{"text": ' + "[" * depth + "]" * depth + "}")
    assert response.status_code == 422


def test_brackets_inside_strings_do_not_count_as_nesting(client):
    text = "[" * 1_000 + ' "quoted" \\ ' + "{" * 1_000
    response = client.post("/analyze-message", json={"text": text})
    assert response.status_code == 200, response.text


def test_valid_json_of_the_wrong_shape_stays_422(client):
    for body in ("[]", "null", "42", '"text"'):
        assert _post_raw(client, "/analyze", body).status_code == 422, body


def test_rejected_bodies_still_carry_cors_headers(client):
    deep = '{"text": ' + "[" * 100 + "]" * 100 + "}"
    response = client.post(
        "/analyze-message", content=deep, headers={**JSON, "Origin": "http://localhost:5173"}
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" in response.headers


# --- No endpoint returns 500 for bad input ---------------------------------------------------

BAD_BODIES = [
    "",
    "{",
    "[" * 50_000,
    "]" * 10,
    "null",
    "[]",
    '{"text": NaN}',
    '{"question": Infinity}',
    '{"amount": -Infinity, "latitude": NaN}',
    '{"timestamp": "0001-01-01T00:00:00+05:00"}',
    '{"text": "\\ud800"}',
    '{"text": "a\\u0000b"}',
    '{"question": "' + "x" * 50_000 + '"}',
    '{"user_id": {"$ne": null}}',
    '{"text": ' + "[" * 200 + "]" * 200 + "}",
]
BAD_PATH_VALUES = ["%00", "..%2F..%2F", "x" * 5_000, "' OR 1=1 --", "%F0%9F%92%B3"]
BAD_QUERY_VALUES = ["-1", "0", "1e309", "NaN", "abc", "\x00", "x" * 5_000, "' OR 1=1 --"]


def _routes():
    return [r for r in app.routes if isinstance(r, APIRoute) and not r.path.startswith(("/docs", "/openapi", "/redoc"))]


@pytest.mark.parametrize("body", BAD_BODIES, ids=range(len(BAD_BODIES)))
def test_no_post_endpoint_returns_500(client, body):
    paths = [r.path for r in _routes() if "POST" in r.methods]
    assert set(POST_PATHS) <= set(paths)
    for path in paths:
        response = _post_raw(client, path, body)
        assert response.status_code < 500, f"POST {path} {body[:60]!r} -> {response.status_code}"


def test_no_get_endpoint_returns_500(client):
    for route in _routes():
        if "GET" not in route.methods:
            continue
        paths = [route.path]
        if "{" in route.path:
            name = route.path.split("{")[1].split("}")[0]
            paths = [route.path.replace("{" + name + "}", value) for value in BAD_PATH_VALUES]
        query_names = [p.alias for p in route.dependant.query_params]
        for path in paths:
            for value in [None] + BAD_QUERY_VALUES:
                params = {name: value for name in query_names} if value is not None else {}
                response = client.get(path, params=params)
                assert response.status_code < 500, f"GET {path} {params} -> {response.status_code}"
