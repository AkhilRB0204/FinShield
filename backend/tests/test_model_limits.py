"""Outbound model calls: a retry limit on every client, and an overall deadline
for each answer that can take several calls."""

from __future__ import annotations

import pytest

from app import agent, ask, cases, llm
from app.repository import InMemoryRepository
from tests.test_agent import Scripted


class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


class WithOptions(Scripted):
    """A scripted model that also records the per-call limits it was given."""

    def __init__(self, *turns, clock: FakeClock | None = None, step: float = 0.0):
        super().__init__(*turns)
        self.options: list[dict] = []
        self.clock, self.step = clock, step

    def with_options(self, **options):
        self.options.append(options)
        if self.clock is not None:
            self.clock.now += self.step  # Each call takes `step` seconds.
        return self


@pytest.fixture(scope="module")
def repo():
    store = InMemoryRepository.from_generated(seed=42)
    cases.ensure_cases(store)
    return store


def test_every_model_client_has_a_retry_limit_and_a_timeout(monkeypatch):
    made = []
    monkeypatch.setattr(llm.openai, "OpenAI", lambda **kwargs: made.append(kwargs) or object())
    monkeypatch.setattr(llm, "_OPENAI_CLIENTS", {})
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-a-real-secret")
    llm.openai_client()
    assert made[0]["max_retries"] == llm.MAX_RETRIES == 1
    assert made[0]["timeout"] == llm.CALL_TIMEOUT


@pytest.mark.parametrize("remaining, expected", [(200.0, llm.CALL_TIMEOUT), (30.0, 15.0), (0.5, 1.0)])
def test_each_call_gets_only_what_the_answer_has_left(remaining, expected):
    client = WithOptions()
    llm.bounded(client, llm.Deadline(remaining, clock=FakeClock()))
    assert client.options == [{"timeout": expected, "max_retries": llm.MAX_RETRIES}]


def test_clients_without_options_are_left_alone():
    plain = object()
    assert llm.bounded(plain, llm.Deadline(10, clock=FakeClock())) is plain


def test_the_deadline_counts_down():
    clock = FakeClock()
    deadline = llm.Deadline(90, clock=clock)
    clock.now = 89.5
    assert deadline.remaining() == pytest.approx(0.5) and not deadline.expired()
    clock.now = 90
    assert deadline.expired()


def test_a_chat_answer_out_of_time_returns_what_it_found(repo):
    clock = FakeClock()
    one = [("get_stats", {})]
    # Each call takes 50 seconds: after two, the 90-second answer has run out.
    model = WithOptions(one, one, one, "never reached", clock=clock, step=50)
    reply = agent.chat("Tell me everything", [], repo, client=model, model="fake",
                       deadline=llm.Deadline(90, clock=clock))
    assert reply.incomplete and len(reply.steps) == 2
    assert len(model.requests) == 2
    # The second call was given only what was left, split across its attempts.
    assert model.options[1]["timeout"] == pytest.approx(20.0)


def test_a_chat_answer_with_no_time_at_all_makes_no_call(repo):
    model = WithOptions("never reached")
    with pytest.raises(agent.AgentUnavailable, match="model_unavailable"):
        agent.chat("Hello", [], repo, client=model, model="fake", deadline=llm.Deadline(0, clock=FakeClock()))
    assert model.requests == []


def test_the_question_loop_has_the_same_deadline(repo):
    clock = FakeClock()
    model = WithOptions([("get_stats", {})], [("get_stats", {})], "never reached", clock=clock, step=100)
    with pytest.raises(ask.AskUnavailable, match="model_unavailable"):
        ask._answer_compatible("How many?", repo, model, "fake", deadline=llm.Deadline(90, clock=clock))
    assert len(model.requests) == 1
