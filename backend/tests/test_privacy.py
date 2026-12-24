"""Personal details never reach the model, scores never change because of it, and
request bodies and prompts never reach the logs."""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient
from openai.types.chat import ChatCompletion

from app import agent, limits, llm, privacy
from app import main as api
from app.message_detection import assess_message
from app.repository import InMemoryRepository
from tests.keys import AUTH_HEADERS

CARD = "4111 1111 1111 1111"  # a standard test number, Luhn-valid
SSN = "123-45-6789"
EMAIL = "jane.doe@example.com"
PHONE = "(202) 555-0101"
ROUTING = "021000021"
ACCOUNT = "12345678901"
ADDRESS = "42 Main Street Apt 4B"


# --- Each kind ------------------------------------------------------------------------


@pytest.mark.parametrize("text, placeholder, kind", [
    (f"Card {CARD} on file", privacy.CARD, "card"),
    ("Card 4111-1111-1111-1111 on file", privacy.CARD, "card"),
    ("Amex 378282246310005", privacy.CARD, "card"),
    (f"My SSN is {SSN}", privacy.SSN, "ssn"),
    ("SSN 123 45 6789", privacy.SSN, "ssn"),
    (f"Write to {EMAIL} today", privacy.EMAIL, "email"),
    (f"Call {PHONE}", privacy.PHONE, "phone"),
    ("Call 202-555-0101 or +1 202 555 0101", privacy.PHONE, "phone"),
    (f"Routing number {ROUTING}", privacy.ROUTING, "routing"),
    ("ABA: 021000021", privacy.ROUTING, "routing"),
    (f"Account # {ACCOUNT}", privacy.ACCOUNT, "account"),
    ("acct 0042-7731-55", privacy.ACCOUNT, "account"),
    (f"Ship it to {ADDRESS}", privacy.ADDRESS, "address"),
    ("Mail 1600 Pennsylvania Avenue NW", privacy.ADDRESS, "address"),
])
def test_each_kind_is_replaced_by_its_placeholder(text, placeholder, kind):
    out, found = privacy.redact(text)
    assert placeholder in out and found == {kind}


def test_a_message_mixing_every_kind_hides_them_all():
    text = (f"Hi, it's Jane ({EMAIL}, {PHONE}). Send the refund to routing number {ROUTING}, "
            f"account # {ACCOUNT}, or charge card {CARD}. My SSN is {SSN}; I live at {ADDRESS}.")
    out, found = privacy.redact(text)
    assert found == {"email", "phone", "routing", "account", "card", "ssn", "address"}
    for value in (EMAIL, PHONE, ROUTING, ACCOUNT, CARD, SSN, "42 Main Street"):
        assert value not in out
    assert out.startswith("Hi, it's Jane (") and "Send the refund to routing number" in out


@pytest.mark.parametrize("text", [
    "Card 4111 1111 1111 1112",  # fails the Luhn check
    "Transaction 003360 at 2026-11-17T15:16:28 for $1,505.04 across 13 transactions in 3 days",
    "txn_003360, case-005503, user_017, Customer 017",
    "points 10.841302327072807, uncapped 46.26860651323864",
    "Order 12345 ships in 3 days; 25 Gift cards",
    "Your verification code is 482913",
])
def test_ordinary_text_is_left_alone(text):
    assert privacy.redact(text) == (text, set())


def test_the_demo_data_sent_to_the_analyst_is_never_changed():
    from app import agent_tools

    repo = InMemoryRepository.from_generated(seed=42)
    for txn in repo.list_transactions(limit=None)[:300]:
        result, failed = agent_tools.run(repo, "explain_score", {"transaction_id": txn.transaction_id})
        assert not failed and privacy.redact(agent_tools.to_json(result))[1] == set()


# --- Through the API: what the model receives, scores and logs ---------------------------


def _completion(content: str) -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
    })


class Recorder:
    """Records every request; the explainer gets an unusable reply (so the template is
    shown), the analyst a plain refusal."""

    def __init__(self):
        self.requests: list[dict] = []
        self.chat = type("C", (), {"completions": type("D", (), {"create": self._create})()})()

    def _create(self, **request):
        self.requests.append(request)
        if "response_format" in request:
            return _completion("{}")
        return _completion("I can only help with FinShield's transactions, cases and rules.")

    def sent(self) -> str:
        return json.dumps([r["messages"] for r in self.requests])


@pytest.fixture
def setup(monkeypatch):
    model = Recorder()
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "openai_client", lambda: model)
    monkeypatch.setattr(llm, "model_name", lambda: "fake")
    agent.CACHE.clear()
    for budget in (limits.ASK_CHAT_ANSWERS, limits.ASK_CHAT_MODEL_CALLS, limits.QUESTIONS, limits.EXPLANATIONS):
        budget.reset()
    repo = InMemoryRepository.from_generated(seed=42)
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    yield TestClient(api.app), model
    api.app.dependency_overrides.clear()


PII = [CARD, SSN, EMAIL, PHONE, ROUTING, ACCOUNT, "42 Main Street"]
MESSAGE = (f"From: Support <{EMAIL}>\nSubject: Call {PHONE} now\n\nYour account is suspended. "
           f"Verify card {CARD} and SSN {SSN} today or it will be closed. Reply to routing number {ROUTING}, "
           f"account # {ACCOUNT}, {ADDRESS}.")


def test_screen_hides_personal_details_from_the_model_and_scores_the_original(setup):
    client, model = setup
    response = client.post("/analyze-message", json={"text": MESSAGE}, headers=AUTH_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["assessment"]["risk_score"] == assess_message(MESSAGE).risk_score  # scored on the original
    assert model.requests, "the model was asked for an explanation"
    assert not any(value in model.sent() for value in PII)
    assert body["explanation_parts"]["personal_details_hidden"] is True


def test_analyze_hides_a_card_number_in_the_merchant(setup):
    client, model = setup
    check = {"user_id": "user_017", "amount": 900.0, "merchant": f"Gift card shop {CARD}", "category": "gift_cards",
             "timestamp": "2026-01-15T03:00:00", "city": "Miami", "state": "FL"}
    response = client.post("/analyze", json=check, headers=AUTH_HEADERS)
    assert response.status_code == 200, response.text
    assert model.requests and CARD not in model.sent()
    assert response.json()["explanation_parts"]["personal_details_hidden"] is True


def test_ask_hides_personal_details_from_the_model(setup):
    client, model = setup
    question = f"My card {CARD} and SSN {SSN} were used. Email {EMAIL} or call {PHONE}."
    response = client.post("/ask/chat", json={"question": question}, headers=AUTH_HEADERS)
    assert response.status_code == 200
    done = [json.loads(b.split("data: ", 1)[1]) for b in response.text.split("\n\n") if b.startswith("event: done")]
    assert done and done[0]["personal_details_hidden"] is True
    assert model.requests and not any(value in model.sent() for value in (CARD, SSN, EMAIL, PHONE))


def test_no_request_body_or_prompt_reaches_the_logs(setup, caplog):
    """/analyze, /analyze-message and /ask/chat log ids, timings and status only."""
    client, model = setup
    caplog.set_level(logging.DEBUG)
    check = {"user_id": "user_017", "amount": 900.0, "merchant": f"Shop {CARD} {EMAIL}", "category": "gift_cards",
             "timestamp": "2026-01-15T03:00:00", "city": "Miami", "state": "FL"}
    client.post("/analyze", json=check, headers=AUTH_HEADERS)
    client.post("/analyze-message", json={"text": MESSAGE}, headers=AUTH_HEADERS)
    client.post("/ask/chat", json={"question": f"Was {SSN} at {ADDRESS} flagged? Call {PHONE}."}, headers=AUTH_HEADERS)
    assert model.requests

    logged = "\n".join(
        f"{r.getMessage()} {r.args!r} {r.exc_text or ''} {getattr(r, 'stack_info', '') or ''}" for r in caplog.records
    )
    for value in PII + ["Your account is suspended", "Gift card shop", "Shop 4111"]:
        assert value not in logged, f"{value!r} reached the logs"
    # No prompt either: neither the explainer's nor the analyst's instructions, nor any text sent to the model.
    assert agent.SYSTEM_PROMPT[:80] not in logged
    for request in model.requests:
        for message in request["messages"]:
            content = message.get("content") or ""
            if len(content) > 60:
                assert content[:60] not in logged
