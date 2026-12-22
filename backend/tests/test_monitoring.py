"""Monitoring: personal data scrubbing, request ids, JSON logs and /health.
Nothing is sent anywhere: Sentry runs with an in-memory transport."""

from __future__ import annotations

import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app import main as api
from app import monitoring

SECRETS = ["Starbucks", "213.77", "suspended", "someone@example.com", "Jane Doe", "user_009", "txn_000123"]

RAW_EVENT = {
    "event_id": "e1", "timestamp": "2026-12-23T00:00:00Z", "platform": "python", "level": "error",
    "message": "Your account is suspended",
    "logentry": {"message": "Explanation for %s", "params": ["txn_000123"]},
    "user": {"id": "user_009", "email": "someone@example.com", "username": "Jane Doe"},
    "request": {"url": "https://api/transactions/txn_000123", "data": {"text": "Your account is suspended"},
                "headers": {"X-API-Key": "k" * 40}},
    "extra": {"merchant": "Starbucks", "amount": 213.77},
    "contexts": {"state": {"merchant": "Starbucks"}},
    "breadcrumbs": {"values": [{"message": "POST /analyze-message Jane Doe"}]},
    "tags": {"endpoint": "/analyze", "request_id": "req-12345678", "customer": "user_009"},
    "exception": {"values": [{
        "type": "ValueError", "value": "bad amount 213.77 at Starbucks",
        "stacktrace": {"frames": [{"filename": "app/main.py", "function": "analyze", "lineno": 10, "module": "app.main",
                                   "in_app": True, "vars": {"merchant": "Starbucks"}, "context_line": "x = 213.77"}]},
    }]},
}


# --- Scrubbing ----------------------------------------------------------------------


def test_scrub_keeps_only_error_type_frames_endpoint_and_request_id():
    clean = monitoring.scrub_event(RAW_EVENT)
    assert set(clean) <= {"level", "exception", "tags", "transaction", "event_id", "timestamp", "platform", "release",
                          "environment", "sdk"}
    assert clean["tags"] == {"endpoint": "/analyze", "request_id": "req-12345678"}
    assert clean["exception"]["values"] == [{"type": "ValueError", "stacktrace": {"frames": [
        {"filename": "app/main.py", "function": "analyze", "lineno": 10, "module": "app.main", "in_app": True}]}}]
    text = json.dumps(clean)
    for secret in SECRETS:
        assert secret not in text


def test_events_without_an_exception_are_dropped():
    assert monitoring.scrub_event({"message": "Jane Doe", "level": "error"}) is None


class _Memory:
    """An in-memory Sentry transport: records what would have been sent."""

    def __new__(cls, *a, **k):
        from sentry_sdk.transport import Transport

        class Recorder(Transport):
            sent: list = []

            def capture_envelope(self, envelope):
                Recorder.sent.append(envelope.get_event())

            def flush(self, timeout, callback=None):
                return None

            def kill(self):
                return None

        return Recorder


def test_an_unhandled_error_reaches_sentry_scrubbed_with_endpoint_and_request_id():
    import sentry_sdk

    transport = _Memory()
    transport.sent.clear()
    assert monitoring.init_sentry({"SENTRY_DSN": "https://public@o1.ingest.sentry.io/1"}, transport=transport)
    try:
        class Broken:
            def list_profiles(self):
                raise ValueError("customer Jane Doe spent 213.77 at Starbucks")

        api.app.dependency_overrides[api.get_repository] = lambda: Broken()
        client = TestClient(api.app, raise_server_exceptions=False)
        response = client.get("/users", headers={"X-Request-ID": "req-abcdef12"})
        sentry_sdk.flush()
    finally:
        api.app.dependency_overrides.pop(api.get_repository, None)
        sentry_sdk.get_client().close()
    assert response.status_code == 500 and response.headers["X-Request-ID"] == "req-abcdef12"
    assert len(transport.sent) == 1
    event = transport.sent[0]
    assert event["tags"] == {"endpoint": "/users", "request_id": "req-abcdef12"}
    assert event["exception"]["values"][0]["type"] == "ValueError"
    text = json.dumps(event)
    for secret in ("Jane Doe", "213.77", "Starbucks"):
        assert secret not in text


def test_without_a_dsn_nothing_starts():
    assert monitoring.init_sentry({}) is False


# --- Request ids -----------------------------------------------------------------------


@pytest.fixture
def client():
    return TestClient(api.app)


def test_every_response_has_a_request_id(client):
    a, b = client.get("/health"), client.get("/health")
    assert len(a.headers["X-Request-ID"]) == 32 and a.headers["X-Request-ID"] != b.headers["X-Request-ID"]


def test_a_safe_caller_id_is_kept_and_an_unsafe_one_replaced(client):
    assert client.get("/health", headers={"X-Request-ID": "trace-1234abcd"}).headers["X-Request-ID"] == "trace-1234abcd"
    replaced = client.get("/health", headers={"X-Request-ID": "<script>alert(1)</script>"}).headers["X-Request-ID"]
    assert "<" not in replaced and len(replaced) == 32


def test_refusals_carry_a_request_id_too(client):
    assert "X-Request-ID" in client.post("/analyze", json={}).headers


def test_the_frontend_may_read_the_request_id(client):
    r = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert "x-request-id" in r.headers.get("access-control-expose-headers", "").lower()


# --- Logs ---------------------------------------------------------------------------------


@pytest.fixture
def json_logs():
    stream = io.StringIO()
    handler = monitoring.configure_logging(stream=stream)
    yield stream
    logging.getLogger().removeHandler(handler)


def _lines(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_log_lines_are_json_with_the_request_id(json_logs, client):
    class Down:
        def list_transactions(self, **kw):
            raise RuntimeError("store down for customer Jane Doe")

    api.app.dependency_overrides[api.get_repository] = lambda: Down()
    try:
        r = client.get("/health")
    finally:
        api.app.dependency_overrides.pop(api.get_repository, None)
    assert r.status_code == 503
    lines = [line for line in _lines(json_logs) if line["message"].startswith("Health check")]
    assert lines and lines[0]["request_id"] == r.headers["X-Request-ID"]
    assert lines[0]["exception"]["type"] == "RuntimeError" and lines[0]["exception"]["frames"]
    assert "Jane Doe" not in json_logs.getvalue()  # an exception's message is never logged


def test_secrets_are_redacted_from_log_lines(json_logs, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTESTONLY0123456789abcdef")
    monkeypatch.setenv("API_KEYS", "first-key-1234567890,second-key-0987654321")
    logging.getLogger("app.test").warning("keys: %s %s", "AIzaSyTESTONLY0123456789abcdef", "second-key-0987654321")
    text = json_logs.getvalue()
    assert "AIzaSyTESTONLY" not in text and "second-key" not in text and text.count("[redacted]") == 2


def test_outside_a_request_the_request_id_is_null(json_logs):
    logging.getLogger("app.test").info("started")
    assert _lines(json_logs)[-1]["request_id"] is None


def test_explanation_rejections_do_not_log_the_reply():
    import inspect

    from app import explainer

    source = inspect.getsource(explainer.explanation_from_reply)
    assert "reason, detail)" not in source.split("rejected")[1].split("\n")[0]


# --- Health --------------------------------------------------------------------------------


def test_health_reports_the_store_and_versions_without_a_key(client):
    r = client.get("/health")
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ok" and body["checks"] == {"store": "ok"}
    v = body["version"]
    assert v["transaction_rules"] and v["message_rules"] and v["app"]
    assert body["error_tracking"] in ("on", "off")
