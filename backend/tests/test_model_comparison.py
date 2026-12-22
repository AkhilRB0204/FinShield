"""The explanation-option comparison (``app/model_comparison.py``), per-call
logging in the explainer, the price table and the model setting.

Nothing here touches the network: replies come from a hand-built cache.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import explainer as ex
from app import faithfulness as fx
from app import llm
from app import model_comparison as mc
from tests.test_faithfulness import GOOD_BODY, TXN, FakeClient, _msg_case, _structured, no_network  # noqa: F401


# --- Usage and latency --------------------------------------------------------------


def _usage(prompt, completion, total, reasoning=None):
    details = SimpleNamespace(reasoning_tokens=reasoning) if reasoning is not None else None
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total,
                           completion_tokens_details=details)


def test_billed_output_includes_thinking_left_out_of_completion_tokens():
    usage = ex.TokenUsage.from_response(SimpleNamespace(usage=_usage(400, 120, 900)))
    assert usage == ex.TokenUsage(input_tokens=400, output_tokens=500, reply_tokens=120, thinking_tokens=380)


def test_reported_reasoning_tokens_are_used_when_there_is_no_total():
    usage = ex.TokenUsage.from_response(SimpleNamespace(usage=_usage(400, 120, None, reasoning=80)))
    assert usage.output_tokens == 200 and usage.thinking_tokens == 80


def test_no_usage_is_none_not_zero():
    assert ex.TokenUsage.from_response(SimpleNamespace()) is None


class UsageClient(FakeClient):
    def __init__(self, reply, usage):
        super().__init__(reply)
        self.usage = usage

    def create(self, **kwargs):
        response = super().create(**kwargs)
        response.usage = self.usage
        return response


def test_call_model_measures_latency_and_usage():
    ticks = iter([10.0, 10.25])
    reply = ex.call_model(TXN.subject, TXN.assessment, TXN.rules, UsageClient("{}", _usage(1, 2, 3)), "m",
                          clock=lambda: next(ticks))
    assert reply.latency_ms == pytest.approx(250.0)
    assert reply.usage.input_tokens == 1 and reply.text == "{}"


def test_fetch_stores_usage_and_latency_with_the_reply(tmp_path):
    cache = fx.ReplyCache(tmp_path / "cache.jsonl")
    fx.fetch_replies([TXN], cache, UsageClient(_structured(GOOD_BODY), _usage(700, 90, 1000)), "m", 5,
                     sleep=lambda s: None)
    row = cache.row(fx.prompt_key("m", *fx.case_prompts(TXN)))
    assert row["usage"] == {"input_tokens": 700, "output_tokens": 300, "reply_tokens": 90, "thinking_tokens": 210}
    assert isinstance(row["latency_ms"], float)


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)


def _records(caplog):
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == ex.call_logger.name]


def test_every_live_call_is_logged_without_the_prompt_or_reply(gemini, monkeypatch, caplog):
    client = UsageClient(_structured(GOOD_BODY), _usage(700, 90, 1000))
    monkeypatch.setattr(llm, "openai_client", lambda: client)
    with caplog.at_level(logging.INFO, logger=ex.call_logger.name):
        shown = ex.explain(TXN.subject, TXN.assessment, TXN.rules)
    assert shown.source == "model"
    [record] = _records(caplog)
    assert record["model"] == llm.model_name()
    assert (record["input_tokens"], record["output_tokens"]) == (700, 300)
    assert record["passed_checks"] is True and record["fell_back"] is False
    assert isinstance(record["latency_ms"], float)
    assert "Prepaid" not in caplog.text and "summary" not in caplog.text


def test_rejected_and_failed_calls_are_logged_as_fallbacks(gemini, monkeypatch, caplog):
    monkeypatch.setattr(llm, "openai_client", lambda: FakeClient("not json"))
    with caplog.at_level(logging.INFO, logger=ex.call_logger.name):
        ex.explain(TXN.subject, TXN.assessment, TXN.rules)
    monkeypatch.setattr(llm, "openai_client", lambda: FakeClient(error=RuntimeError("down")))
    with caplog.at_level(logging.INFO, logger=ex.call_logger.name):
        ex.explain(TXN.subject, TXN.assessment, TXN.rules)
    schema, failed = _records(caplog)
    assert (schema["passed_checks"], schema["fell_back"], schema["fallback_reason"]) == (False, True, "schema_invalid")
    assert schema["input_tokens"] is None  # FakeClient reports no usage: never invented
    assert (failed["fell_back"], failed["fallback_reason"]) == (True, "model_unavailable")


# --- Model setting ------------------------------------------------------------------


def test_model_comes_from_config_and_env_overrides(gemini, monkeypatch):
    configured = json.loads(llm.MODELS_CONFIG_PATH.read_text())["models"]["gemini"]
    assert llm.model_name() == configured
    monkeypatch.setenv("LLM_MODEL", "gemini-other")
    assert llm.model_name() == "gemini-other"


def test_missing_model_config_leaves_no_default(tmp_path):
    assert llm.load_default_models(tmp_path / "absent.json") == {}


# --- Prices -------------------------------------------------------------------------


def test_every_price_has_a_source_and_date():
    prices = mc.load_prices()
    assert prices.models
    for m in prices.models.values():
        assert m.source_url.startswith("https://") and date.fromisoformat(m.retrieved)
        assert m.periods and all(p.input >= 0 and p.output >= 0 for p in m.periods)


def test_dated_prices_apply_on_their_days(tmp_path):
    path = tmp_path / "prices.json"
    path.write_text(json.dumps({"currency": "USD", "per_tokens": 1000000, "models": {"x": {
        "source_url": "https://example.test", "retrieved": "2026-12-17", "prices": [
            {"effective_from": None, "effective_until": "2026-12-31", "input": "0.75", "output": "3.75"},
            {"effective_from": "2027-01-01", "effective_until": None, "input": "1.50", "output": "7.50"}]}}}))
    model = mc.load_prices(path).models["x"]
    assert model.on(date(2026, 12, 31)).input == Decimal("0.75")
    assert model.on(date(2027, 1, 1)).output == Decimal("7.50")


# --- Comparison ---------------------------------------------------------------------


def test_percentile_is_nearest_rank_and_measured():
    assert mc.percentile([30, 10, 20, 40], 50) == 20
    assert mc.percentile([30, 10, 20, 40], 95) == 40
    assert mc.percentile([], 50) is None


def _prices():
    return mc.PriceTable("USD", 1_000_000, {
        "good": mc.ModelPrice("good", "https://x", "2026-12-17",
                              (mc.PricePeriod(None, None, Decimal("1.00"), Decimal("4.00")),)),
        "bad": mc.ModelPrice("bad", "https://x", "2026-12-17",
                             (mc.PricePeriod(None, None, Decimal("0.10"), Decimal("0.40")),)),
    })


def _put(cache, case, model, reply, usage, latency):
    cache.put(fx.prompt_key(model, *fx.case_prompts(case)),
              {"model": model, "served_model": model, "case_id": case.case_id, "reply": reply, "usage": usage,
               "latency_ms": latency})


def test_compare_models_on_the_same_cases(tmp_path):
    cache = fx.ReplyCache(tmp_path / "cache.jsonl")
    usage = {"input_tokens": 1000, "output_tokens": 250, "reply_tokens": 100, "thinking_tokens": 150}
    _put(cache, TXN, "good", _structured(GOOD_BODY), usage, 800.0)
    _put(cache, TXN, "bad", "not json", usage, 300.0)
    message = _msg_case()
    _put(cache, message, "good", "not json", usage, 900.0)  # "bad" has no reply here, so it is left out

    result = mc.compare_models([TXN, message], cache, ["good", "bad", "unmeasured"], _prices(), date(2026, 12, 17))
    assert result["cases"] == 1 and result["not_measured"] == ["unmeasured"]
    by = {r.option: r for r in result["results"]}
    assert [r.option for r in result["results"]] == ["template", "good", "bad"]

    good, bad = by["good"], by["bad"]
    assert (good.n, good.faithfulness_errors, good.schema_failures, good.fallbacks) == (1, 0, 0, 0)
    assert (bad.schema_failures, bad.fallbacks) == (1, 1)
    assert good.p50_ms == 800.0
    # (1000 × 1.00 + 250 × 4.00) / 1,000,000 per explanation, × 1,000.
    assert good.cost_per_1000() == Decimal("2.000")
    assert by["template"].cost_per_1000() == 0 and by["template"].n == 1


def test_report_says_what_is_not_measured_and_never_invents_numbers(tmp_path):
    cache = fx.ReplyCache(tmp_path / "cache.jsonl")
    result = mc.compare_models(mc.comparison_cases([TXN, _msg_case()]), cache, ["good"], _prices(), date(2026, 12, 17))
    report = mc.markdown(result, _prices())
    assert result["recommendation"] is None
    assert "**Not measured:** `good`" in report and "Pending: no model has been measured" in report
    assert "The free tier costs nothing" in report


def test_recommendation_prefers_the_cheaper_of_equally_good_models(tmp_path):
    cache = fx.ReplyCache(tmp_path / "cache.jsonl")
    usage = {"input_tokens": 1000, "output_tokens": 250, "reply_tokens": 250, "thinking_tokens": 0}
    _put(cache, TXN, "good", _structured(GOOD_BODY), usage, 800.0)
    _put(cache, TXN, "bad", _structured(GOOD_BODY), usage, 300.0)
    result = mc.compare_models([TXN], cache, ["good", "bad"], _prices(), date(2026, 12, 17))
    assert result["recommendation"]["model"] == "bad"  # same quality, cheaper
    report = mc.markdown(result, _prices())
    assert "**Trade-off.**" in report and "`bad`" in report
