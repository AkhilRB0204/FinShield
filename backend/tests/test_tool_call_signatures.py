"""Gemini 3 models return a thought signature with each tool call and reject the
next request unless it is sent back. These use the OpenAI SDK's own types, so the
signature arrives as it does from the API: an extra field on the tool call."""

from __future__ import annotations

import json

from openai.types.chat import ChatCompletion

from app import ask
from app.gemini_fetch import error_summary
from app.injection_eval import CachingClient, agent_repository

SIGNATURE = {"google": {"thought_signature": "c2lnbmF0dXJlLWJ5dGVz"}}


def _completion(model: str, content=None, tool_calls=None) -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "x", "object": "chat.completion", "created": 0, "model": model,
        "choices": [{"index": 0, "finish_reason": "tool_calls" if tool_calls else "stop",
                     "message": {"role": "assistant", "content": content, "tool_calls": tool_calls}}],
    })


class SignedModel:
    """Searches once with a signed tool call, then answers. Like Gemini, it rejects
    a follow-up whose tool call lost its signature."""

    def __init__(self):
        self.requests: list[dict] = []
        self.chat = type("C", (), {"completions": type("D", (), {"create": self._create})()})()

    def _create(self, **request):
        self.requests.append(json.loads(json.dumps(request, default=str)))
        last = request["messages"][-1]
        if last["role"] == "user":
            call = {"id": "call_1", "type": "function", "extra_content": SIGNATURE,
                    "function": {"name": "search_transactions", "arguments": json.dumps({"min_score": 30, "limit": 1})}}
            return _completion(request["model"], tool_calls=[call])
        assistant = next(m for m in request["messages"] if m.get("tool_calls"))
        if assistant["tool_calls"][0].get("extra_content") != SIGNATURE:
            raise RuntimeError("Error code: 400 - function call is missing a thought_signature")
        return _completion(request["model"], content="One transaction was looked up.")


def test_the_thought_signature_is_sent_back_with_the_tool_result():
    repo, _ = agent_repository()
    model = SignedModel()
    answer = ask.answer("Show me one flagged transaction", repo, model, "gemini-test")
    assert len(model.requests) == 2
    sent = next(m for m in model.requests[1]["messages"] if m.get("tool_calls"))
    assert sent["tool_calls"][0]["extra_content"] == SIGNATURE
    assert "looked up" in answer.text


def test_the_injection_cache_keeps_the_signature_and_replays_without_a_model(tmp_path):
    repo, _ = agent_repository()
    path = tmp_path / "agent.jsonl"
    ask.answer("Show me one flagged transaction", repo, CachingClient(path, SignedModel(), budget=5), "gemini-test")
    rows = [json.loads(line)["response"] for line in path.read_text().splitlines()]
    assert rows[0]["extras_recorded"] and rows[0]["choices"][0]["message"]["tool_calls"][0]["extra_content"] == SIGNATURE
    # Replay from the cache alone: no model, same answer.
    replay = ask.answer("Show me one flagged transaction", repo, CachingClient(path), "gemini-test")
    assert "looked up" in replay.text


def test_rows_stored_without_the_signature_are_fetched_again(tmp_path):
    repo, _ = agent_repository()
    path = tmp_path / "agent.jsonl"
    ask.answer("Show me one flagged transaction", repo, CachingClient(path, SignedModel(), budget=5), "gemini-test")
    # Rewrite the first row as the old cache stored it: tool call without extras.
    lines = path.read_text().splitlines()
    first = json.loads(lines[0])
    del first["response"]["extras_recorded"]
    first["response"]["choices"][0]["message"]["tool_calls"][0].pop("extra_content")
    path.write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n")
    model = SignedModel()
    ask.answer("Show me one flagged transaction", repo, CachingClient(path, model, budget=5), "gemini-test")
    assert len(model.requests) == 1  # the old first step is fetched again; the follow-up is cached


def test_error_messages_are_kept_without_the_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSECRET-test-value")
    err = RuntimeError("Error code: 400 - bad request for key AIzaSECRET-test-value")
    err.body = [{"error": {"code": 400, "message": "Function call is missing a thought_signature"}}]
    text = error_summary(err)
    assert "AIzaSECRET" not in text and "[redacted]" in text and "thought_signature" in text
