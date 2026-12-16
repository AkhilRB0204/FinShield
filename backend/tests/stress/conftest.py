"""Shared fixtures for the stress suite.

Everything here runs in-process with no network and no API key. Where a test
needs a language model, ``fake_model`` installs a scripted stand-in for the
OpenAI-compatible client, so a test decides exactly what the "model" replies:
good answers, invented citations, malformed tool calls, endless tool loops or
outright failures.

Tests marked ``live`` call a deployed FinShield and a real model. They are
skipped unless ``FINSHIELD_LIVE_URL`` is set, because they spend model budget.
"""

from __future__ import annotations

import copy
import json
import os
import threading
from types import SimpleNamespace
from typing import Any, Callable, Optional

import pytest
from fastapi.testclient import TestClient

from app import limits, llm
from app import main as api
from tests.keys import AUTH_HEADERS

PHISHING = (
    "From: Security Team <alerts@paypa1-secure.com>\n"
    "Subject: Your account is suspended\n"
    "\n"
    "We detected unusual activity. Verify your identity within 24 hours at "
    "http://bit.ly/verify-now or your account will be closed."
)


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: takes more than a few seconds")
    config.addinivalue_line("markers", "live: calls a deployed API and a real model; needs FINSHIELD_LIVE_URL")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("FINSHIELD_LIVE_URL"):
        return
    skip = pytest.mark.skip(reason="set FINSHIELD_LIVE_URL to run live tests")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


# --- A clean app per test -----------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    """No model configured, no cached explanations, budgets unlimited.

    Tests that exercise a model or a budget opt back in explicitly.
    """
    for name in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "LLM_PROVIDER", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    api._EXPLANATION_CACHE.clear()
    for budget in (limits.QUESTIONS, limits.EXPLANATIONS, limits.REVIEWS):
        budget.reset()
        monkeypatch.setattr(budget, "per_minute", 0)
        monkeypatch.setattr(budget, "per_day", 0)
    api.app.dependency_overrides.clear()
    yield
    api.app.dependency_overrides.clear()
    api._EXPLANATION_CACHE.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(api.app, headers=AUTH_HEADERS)


@pytest.fixture
def first_user(client) -> str:
    return client.get("/users").json()[0]["user_id"]


@pytest.fixture
def risky_payload(first_user) -> dict[str, Any]:
    """A transaction that trips several indicators for the first customer."""
    return {
        "user_id": first_user,
        "amount": 500.0,
        "merchant": "GiftCardMall",
        "category": "gift_cards",
        "timestamp": "2025-03-01T02:00:00",
        "city": "Miami",
        "state": "FL",
        "latitude": 25.7617,
        "longitude": -80.1918,
    }


@pytest.fixture
def flagged_id(client) -> str:
    return client.get("/transactions", params={"flagged_only": True, "limit": 1}).json()[0]["transaction_id"]


# --- A scripted stand-in for the model ---------------------------------------------


def reply(content: Optional[str] = None, tool_calls: Optional[list] = None, finish: str = "stop"):
    """One chat-completions response in the shape the OpenAI SDK returns."""
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=content, tool_calls=tool_calls))]
    )


def tool_call(name: str, arguments: Any = None, call_id: str = "call_1", raw: Optional[str] = None):
    """A tool call. ``raw`` sends the arguments string verbatim, for malformed JSON."""
    text = raw if raw is not None else json.dumps(arguments if arguments is not None else {})
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=text))


# Placeholders ``FakeModel`` replaces with the request's own schema enums, so a
# scripted reply lists exactly the indicators that fired and the right action.
FIRED, RIGHT_ACTION = "__FIRED__", "__ACTION__"


def explanation(text: str = "This purchase is far above the customer's usual spending.",
                action: str = RIGHT_ACTION, indicators: Any = FIRED, caveats: tuple[str, ...] = ()) -> str:
    """A structured explanation reply, as JSON text."""
    return json.dumps({"summary": text, "indicators_mentioned": indicators,
                       "recommended_action": action, "caveats": list(caveats)})


def _fill_placeholders(response: Any, request: dict[str, Any]) -> Any:
    schema = (request.get("response_format") or {}).get("json_schema", {}).get("schema")
    message = response.choices[0].message if getattr(response, "choices", None) else None
    if schema is None or message is None or not isinstance(message.content, str):
        return response
    props = schema["properties"]
    message.content = (message.content
                       .replace(json.dumps(FIRED), json.dumps(props["indicators_mentioned"]["items"]["enum"]))
                       .replace(json.dumps(RIGHT_ACTION), json.dumps(props["recommended_action"]["enum"][0])))
    return response


class FakeModel:
    """Records every request and answers with ``script(request)``.

    ``request`` is the keyword arguments the app passed to
    ``chat.completions.create``. Explanation requests carry no ``tools``;
    question requests do.
    """

    def __init__(self, script: Callable[[dict[str, Any]], Any]) -> None:
        self.script = script
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **request):
        with self._lock:
            self.requests.append(copy.deepcopy(request))
        return _fill_placeholders(self.script(request), request)

    @property
    def explanation_requests(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if not r.get("tools")]

    @property
    def question_requests(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r.get("tools")]


@pytest.fixture
def fake_model(monkeypatch) -> Callable[[Callable[[dict[str, Any]], Any]], FakeModel]:
    """Configure Gemini with a fake key and route its client to a ``FakeModel``."""

    def install(script: Callable[[dict[str, Any]], Any]) -> FakeModel:
        model = FakeModel(script)
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setattr(llm, "openai_client", lambda: model)
        return model

    return install


def last_tool_result(request: dict[str, Any]) -> str:
    """The content of the most recent tool message in a question request."""
    for message in reversed(request["messages"]):
        if message.get("role") == "tool":
            return message["content"]
    return ""
