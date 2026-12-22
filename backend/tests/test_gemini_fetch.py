"""The daily Gemini runner, with a fake client and temporary caches: no network."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import gemini_fetch
from app.gemini_fetch import DailyBudgetReached, Paths, QuotaGuard, coverage, run_day

MODEL = "gemini-test"
REPLY = json.dumps({"summary": "Flagged for review.", "indicators_mentioned": [], "caveats": [], "action": "review"})


class RateLimitError(Exception):
    pass


class FakeClient:
    def __init__(self, fail_after: int | None = None, serves: str | None = None):
        self.requests: list[dict] = []
        self.fail_after = fail_after
        self.serves = serves  # the model the fake API reports; by default the one requested
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **request):
        if self.fail_after is not None and len(self.requests) >= self.fail_after:
            raise RateLimitError("Error code: 429 - RESOURCE_EXHAUSTED")
        self.requests.append(request)
        message = SimpleNamespace(content=REPLY, tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
        served = "models/" + (self.serves or request.get("model", ""))
        return SimpleNamespace(model=served, choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage)


@pytest.fixture
def paths(tmp_path):
    return Paths(tmp_path / "faith.jsonl", tmp_path / "explain.jsonl", tmp_path / "agent.jsonl")


def _rows(path):
    return sum(1 for line in path.read_text().splitlines() if line.strip()) if path.exists() else 0


def test_guard_spaces_calls_and_stops_at_budget():
    waits = []
    clock = iter(range(0, 1000, 1))
    guard = QuotaGuard(FakeClient(), budget=3, min_interval=6.5, clock=lambda: next(clock), sleep=waits.append)
    for _ in range(3):
        guard.chat.completions.create(model="m", messages=[])
    with pytest.raises(DailyBudgetReached, match="quota"):
        guard.chat.completions.create(model="m", messages=[])
    assert guard.calls == 3 and guard.stopped == "daily budget of 3 calls used"
    assert len(waits) == 2 and all(w > 0 for w in waits)


def test_a_rate_limit_ends_the_run_and_no_further_call_is_made():
    inner = FakeClient(fail_after=1)
    guard = QuotaGuard(inner, budget=10, min_interval=0)
    guard.chat.completions.create(model="m", messages=[])
    with pytest.raises(RateLimitError):
        guard.chat.completions.create(model="m", messages=[])
    with pytest.raises(DailyBudgetReached):
        guard.chat.completions.create(model="m", messages=[])
    assert len(inner.requests) == 1 and "rate limit" in guard.stopped


def test_injection_comes_first_and_the_budget_holds(paths):
    client = FakeClient()
    day = run_day(client, MODEL, daily_limit=12, headroom=2, paths=paths, pause=0, sleep=lambda s: None)
    assert day.calls[MODEL] == 10 and len(client.requests) == 10
    assert _rows(paths.explainer_cache) == 10 and _rows(paths.faithfulness_cache) == 0


def test_a_429_keeps_what_was_cached_and_the_next_day_resumes(paths):
    run_day(FakeClient(fail_after=25), MODEL, daily_limit=100, paths=paths, pause=0, sleep=lambda s: None)
    first = coverage(MODEL, paths=paths)
    assert first.injection == first.injection_total == 20
    # Cases with identical prompts share one cached reply, so rows (calls) are what add up to 25.
    assert _rows(paths.explainer_cache) + _rows(paths.agent_cache) + _rows(paths.faithfulness_cache) == 25

    client = FakeClient()
    run_day(client, MODEL, daily_limit=12, headroom=2, paths=paths, pause=0, sleep=lambda s: None)
    second = coverage(MODEL, paths=paths)
    # Nothing already cached is asked again: all ten calls are new work.
    assert len(client.requests) == 10
    assert second.faithfulness + second.agent_rows >= first.faithfulness + first.agent_rows + 1


def test_the_comparison_sample_is_fetched_before_the_rest_of_faithfulness(paths):
    run_day(FakeClient(), MODEL, daily_limit=200, headroom=0, paths=paths, pause=0, sleep=lambda s: None)
    c = coverage(MODEL, paths=paths)
    assert c.comparison == c.comparison_total
    assert c.faithfulness < c.faithfulness_total


def test_status_makes_no_calls(monkeypatch, capsys):
    monkeypatch.setattr(gemini_fetch, "run_day", lambda *a, **k: pytest.fail("status must not fetch"))
    assert gemini_fetch.main(["--status"]) == 0
    assert "of 213 fetched" in capsys.readouterr().out


def test_every_cached_reply_records_the_served_model(paths):
    run_day(FakeClient(), MODEL, daily_limit=40, headroom=0, paths=paths, pause=0, sleep=lambda s: None)
    for path in (paths.explainer_cache, paths.faithfulness_cache):
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        assert rows and all(r["served_model"] == MODEL for r in rows)
    agent = [json.loads(line)["response"] for line in paths.agent_cache.read_text().splitlines()]
    assert agent and all(r["served_model"] == MODEL for r in agent)


def test_a_rerouted_model_stops_the_run_and_the_reports_refuse_it(paths):
    from app.faithfulness import ReplyCache, build_sample, evaluate_faithfulness
    from app.injection_eval import build_cases, evaluate_explainer
    from app.llm import ServedModelMismatch

    client = FakeClient(serves="gemini-other-lite")
    day = run_day(client, MODEL, daily_limit=40, headroom=0, paths=paths, pause=0, sleep=lambda s: None)
    assert len(client.requests) == 1 and "the API reports gemini-other-lite" in day.stopped[MODEL]
    with pytest.raises(ServedModelMismatch, match="gemini-other-lite"):
        evaluate_explainer(build_cases(), ReplyCache(paths.explainer_cache), MODEL)
    # A cache with no mismatched row for this model evaluates normally.
    evaluate_faithfulness(build_sample(), ReplyCache(paths.faithfulness_cache), MODEL)


def test_a_row_without_a_served_model_is_refused(tmp_path):
    from app.faithfulness import ReplyCache, build_sample, case_prompts, evaluate_faithfulness, fetch_order, prompt_key
    from app.llm import ServedModelMismatch

    cache = ReplyCache(tmp_path / "c.jsonl")
    case = fetch_order(build_sample())[0]
    cache.put(prompt_key(MODEL, *case_prompts(case)), {"model": MODEL, "reply": REPLY})
    with pytest.raises(ServedModelMismatch, match="not recorded"):
        evaluate_faithfulness(build_sample(), cache, MODEL)


def test_the_api_key_never_reaches_a_cache_or_the_output(paths, monkeypatch, capsys):
    secret = "AIzaTEST-not-a-real-key-0123456789"
    monkeypatch.setenv("GEMINI_API_KEY", secret)
    run_day(FakeClient(fail_after=5), MODEL, daily_limit=40, headroom=0, paths=paths, pause=0, sleep=lambda s: None)
    for path in (paths.explainer_cache, paths.faithfulness_cache, paths.agent_cache):
        if path.exists():
            assert secret not in path.read_text()
    out = capsys.readouterr()
    assert secret not in out.out + out.err


def test_a_retired_model_is_not_fetched(monkeypatch, capsys):
    monkeypatch.setattr(gemini_fetch, "run_day", lambda *a, **k: pytest.fail("a retired model must not be fetched"))
    monkeypatch.setenv("LLM_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert gemini_fetch.main(["--daily-limit", "20"]) == 1
    assert "Not fetching gemini-2.5-flash" in capsys.readouterr().out


def test_daily_limit_defaults_to_twenty_and_takes_a_number():
    assert gemini_fetch.DEFAULT_DAILY_LIMIT == 20 and gemini_fetch.DEFAULT_PAUSE >= 12


def test_a_429_says_whether_the_daily_or_the_per_minute_limit_was_hit():
    from app.gemini_fetch import quota_kind

    day = RateLimitError("429 RESOURCE_EXHAUSTED quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
    minute = RateLimitError("429 quotaId: GenerateRequestsPerMinutePerProjectPerModel-FreeTier")
    assert quota_kind(day).startswith("per day")
    assert quota_kind(minute).startswith("per minute")
    assert quota_kind(RateLimitError("429")) == "not stated in the error"
