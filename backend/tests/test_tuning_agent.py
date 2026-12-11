"""Tuning agent: held-out data decides, rules are never written, model output is
validated. The model is always mocked here."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import tuning_agent as ta
from app.evaluate import Metrics, evaluate, generated_datasets
from app.rules import RULES

RULES_PY = Path(ta.__file__).resolve().parent / "rules.py"


def metrics(caught: int, fps: int, episodes: int = 10, legitimate: int = 1000) -> Metrics:
    return Metrics(
        threshold=30, episodes=episodes, episodes_caught=caught, legitimate=legitimate,
        false_positives=fps, fraud_transactions=episodes, fraud_transactions_flagged=caught,
    )


class FakeScorer:
    """Metrics as a function of the weights; misses are fixed summaries."""

    def __init__(self, fn):
        self.fn = fn
        self.calls = 0

    def metrics(self, weights):
        self.calls += 1
        return self.fn(weights)

    def misses(self, weights):
        return [{"kind": "false positive", "score": 31.0, "indicators": ["Velocity"]}]


class FakeClient:
    def __init__(self, *contents):
        self.contents = list(contents)
        self.prompts: list[str] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"])
        content = self.contents.pop(0) if self.contents else '{"changes": []}'
        if isinstance(content, BaseException):
            raise content
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


BASE = ta.current_weights()
VELOCITY = RULES["velocity"]


def _change(name: str, weight: float, reason: str = "Fewer legitimate bursts would cross the threshold.") -> str:
    return json.dumps({"changes": [{"indicator": RULES[name].label, "new_weight": weight, "reason": reason}]})


def _velocity_lower(weights) -> bool:
    return weights["velocity"] < BASE["velocity"]


def _passing_tests(weights):
    return True, "all passed"


def _run(client, tuning, held_out, **kwargs):
    return ta.run(
        use_model=True, client=client, model="fake", rounds=3, tuning=tuning, held_out=held_out,
        paysim_path=None, test_runner=kwargs.pop("test_runner", _passing_tests), **kwargs,
    )


# --- Held-out data decides --------------------------------------------------------------


def test_change_that_helps_tuning_but_hurts_held_out_is_rejected():
    tuning = FakeScorer(lambda w: metrics(10, 0 if _velocity_lower(w) else 2))
    held_out = FakeScorer(lambda w: metrics(9 if _velocity_lower(w) else 10, 1))
    client = FakeClient(_change("velocity", BASE["velocity"] - 10))

    result = _run(client, tuning, held_out)

    assert result["candidate"]["changes"] == {"velocity": BASE["velocity"] - 10}
    assert result["tuning_after"].false_positives < result["tuning_before"].false_positives
    assert not result["accepted"]
    assert any("recall drops on the held-out seeds" in r for r in result["rejected_because"])
    assert "Nothing worth changing" in ta.markdown(result)


def test_change_that_raises_held_out_false_positives_is_rejected():
    tuning = FakeScorer(lambda w: metrics(10 if _velocity_lower(w) else 9, 0))
    held_out = FakeScorer(lambda w: metrics(10, 3 if _velocity_lower(w) else 1))
    result = _run(FakeClient(_change("velocity", BASE["velocity"] - 5)), tuning, held_out)
    assert not result["accepted"]
    assert any("false positives rise" in r for r in result["rejected_because"])


def test_change_that_is_only_neutral_on_held_out_is_rejected():
    tuning = FakeScorer(lambda w: metrics(10, 0 if _velocity_lower(w) else 2))
    held_out = FakeScorer(lambda w: metrics(10, 1))
    result = _run(FakeClient(_change("velocity", BASE["velocity"] - 5)), tuning, held_out)
    assert not result["accepted"]
    assert any("neither recall nor false positives improve" in r for r in result["rejected_because"])


def test_change_that_improves_held_out_is_proposed_not_applied():
    before = RULES_PY.read_bytes()
    tuning = FakeScorer(lambda w: metrics(10, 0 if _velocity_lower(w) else 2))
    held_out = FakeScorer(lambda w: metrics(10, 0 if _velocity_lower(w) else 1))
    result = _run(FakeClient(_change("velocity", BASE["velocity"] - 5)), tuning, held_out)

    assert result["accepted"]
    assert result["tests"] == {"passed": True, "summary": "all passed"}
    text = ta.markdown(result)
    assert "awaiting human approval" in text
    assert "Fewer legitimate bursts" in text
    assert RULES["velocity"].weight == BASE["velocity"]
    assert RULES_PY.read_bytes() == before


def test_a_failing_test_suite_rejects_the_proposal():
    tuning = FakeScorer(lambda w: metrics(10, 0 if _velocity_lower(w) else 2))
    held_out = FakeScorer(lambda w: metrics(10, 0 if _velocity_lower(w) else 1))
    seen = []

    def failing(weights):
        seen.append(weights)
        return False, "1 failed, 400 passed"

    result = _run(FakeClient(_change("velocity", BASE["velocity"] - 5)), tuning, held_out, test_runner=failing)
    assert seen and seen[0]["velocity"] == BASE["velocity"] - 5
    assert not result["accepted"]
    assert any("test suite fails" in r for r in result["rejected_because"])


def test_held_out_never_steers_the_search():
    # Nothing improves the tuning data, so held-out data is measured only for the
    # current weights and never for a candidate.
    tuning = FakeScorer(lambda w: metrics(10, 0))
    held_out = FakeScorer(lambda w: metrics(10 if w == BASE else 0, 0))
    result = ta.run(rounds=1, tuning=tuning, held_out=held_out, paysim_path=None, test_runner=_passing_tests)
    assert result["candidate"] is None and not result["accepted"]
    assert held_out.calls == 1
    assert tuning.calls > 30


def test_judge_and_improves():
    assert ta.improves(metrics(9, 1), metrics(10, 1))
    assert ta.improves(metrics(10, 1), metrics(10, 0))
    assert not ta.improves(metrics(10, 1), metrics(10, 1))
    assert not ta.improves(metrics(10, 1), metrics(9, 0))
    assert ta.judge(metrics(10, 1), metrics(10, 1), "x").accepted
    assert not ta.judge(metrics(10, 1), metrics(10, 2), "x").accepted


# --- Never writes rules -------------------------------------------------------------------


def _digest() -> str:
    return hashlib.sha256(RULES_PY.read_bytes()).hexdigest()


def test_offline_run_on_real_data_never_writes_rules(tmp_path):
    digest, weights = _digest(), ta.current_weights()
    result = ta.run(rounds=1, paysim_path=None, test_runner=_passing_tests)
    path = ta.write_proposal(ta.markdown(result), tmp_path / "proposal.md")
    assert path.exists()
    assert _digest() == digest
    assert ta.current_weights() == weights


def test_write_proposal_refuses_application_code(tmp_path):
    with pytest.raises(ValueError):
        ta.write_proposal("x", RULES_PY)
    with pytest.raises(ValueError):
        ta.write_proposal("x", RULES_PY.parent / "notes.md")
    with pytest.raises(ValueError):
        ta.write_proposal("x", tmp_path / "rules.py")


def test_registry_change_during_run_is_caught():
    def meddling(weights):
        RULES["velocity"].weight = 99.0
        return metrics(10, 0)

    try:
        with pytest.raises(RuntimeError, match="never modify rules"):
            ta.run(rounds=1, tuning=FakeScorer(meddling), held_out=FakeScorer(lambda w: metrics(10, 0)), paysim_path=None)
    finally:
        RULES["velocity"].weight = BASE["velocity"]


# --- Malformed model output ---------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    ["not json", "```json\n{\"changes\": [}\n```", "[]", '{"changes": "lower velocity"}', "", None, '{"nothing": 1}'],
)
def test_malformed_json_raises_malformed_proposal(content):
    with pytest.raises(ta.MalformedProposal):
        ta.parse_model_proposal(content, BASE)


def test_invalid_items_are_skipped_not_applied():
    v = RULES["velocity"].label
    content = json.dumps({"changes": [
        {"indicator": "Something else", "new_weight": 10, "reason": "r"},
        {"indicator": v, "new_weight": "high", "reason": "r"},
        {"indicator": v, "new_weight": -5, "reason": "r"},
        {"indicator": v, "new_weight": 1e9, "reason": "r"},
        {"indicator": v, "new_weight": True, "reason": "r"},
        {"indicator": v, "new_weight": BASE["velocity"], "reason": "r"},
        {"indicator": v, "new_weight": 20},
        "velocity 20",
        {"indicator": "geographic_anomaly", "new_weight": 20, "reason": "an identifier is not a label"},
        {"indicator": v.upper(), "new_weight": 21, "reason": "fine"},
        {"indicator": v, "new_weight": 22, "reason": "repeat"},
    ]})
    candidate, skipped = ta.parse_model_proposal(content, BASE)
    assert candidate.changes == {"velocity": 21.0}
    assert len(skipped) == 10


def test_at_most_five_changes_are_taken():
    items = [{"indicator": cfg.label, "new_weight": BASE[n] + 1, "reason": "r"} for n, cfg in RULES.items()]
    candidate, skipped = ta.parse_model_proposal(json.dumps({"changes": items}), BASE)
    assert len(candidate.changes) == ta.MAX_MODEL_CHANGES
    assert len(skipped) == len(items) - ta.MAX_MODEL_CHANGES


def test_malformed_rounds_are_logged_and_fall_back_to_offline_search():
    client = FakeClient("not json", "{oops", '{"changes": 3}', _change("velocity", 1))
    tuning = FakeScorer(lambda w: metrics(10, 0))
    result = _run(client, tuning, FakeScorer(lambda w: metrics(10, 0)))
    assert len(client.prompts) == ta.MAX_MODEL_CALLS
    assert result["mode"] == "offline search (model fallback)"
    assert sum("skipped" in e for e in result["log"]["events"]) == 3
    assert "Nothing worth changing" in ta.markdown(result)


def test_rate_limit_stops_calls_and_falls_back():
    error = type("RateLimitError", (Exception,), {})("429")
    client = FakeClient(error, _change("velocity", 1))
    result = _run(client, FakeScorer(lambda w: metrics(10, 0)), FakeScorer(lambda w: metrics(10, 0)))
    assert len(client.prompts) == 1
    assert any("rate limited" in e for e in result["log"]["events"])
    assert result["mode"] == "offline search (model fallback)"


def test_prompt_holds_no_held_out_data_no_identifiers_and_no_ground_truth():
    tuning = FakeScorer(lambda w: metrics(7, 4, episodes=24, legitimate=16830))
    held_out = FakeScorer(lambda w: metrics(13, 5, episodes=16, legitimate=11111))
    client = FakeClient('{"changes": []}', '{"changes": []}', '{"changes": []}')
    _run(client, tuning, held_out)
    assert len(client.prompts) == 3
    for prompt in client.prompts:
        assert "16830" in prompt and "11111" not in prompt
        assert "is_fraud" not in prompt
        assert "held" not in prompt.lower()
        for name in RULES:
            if "_" in name:
                assert name not in prompt


# --- The fast scorer is the harness ---------------------------------------------------------


def test_flag_cache_matches_the_evaluation_harness():
    datasets = generated_datasets((42,))
    cache = ta.FlagCache(datasets)
    for change in ({}, {"velocity": BASE["velocity"] + 10}, {"amount_anomaly": 0.0, "geographic_anomaly": BASE["geographic_anomaly"] - 10}):
        assert cache.metrics({**BASE, **change}) == evaluate(weights=change, datasets=datasets)


def test_neighbours_stay_in_range_and_move_one_or_two_weights():
    base = {"a": 5.0, "b": 50.0, "c": 98.0}
    for change in ta.neighbours(base):
        assert 1 <= len(change) <= 2
        assert all(0 <= v <= 100 and abs(v - base[k]) in (5, 10) for k, v in change.items())
