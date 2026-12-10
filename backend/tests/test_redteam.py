"""The red-team agent: offline, no network. The model is always a stand-in here."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import redteam
from app.message_rules import MESSAGE_RULES, REVIEW_THRESHOLD
from app.redteam import (
    SEED_SCAMS,
    MessageVariant,
    RegistryModified,
    SeedScam,
    SeedScamMissed,
    check_seed_scams,
    has_request,
    model_variants,
    offline_variants,
    parse_model_rewrites,
    registry_fingerprint,
    run_messages,
    run_transactions,
    score_variant,
)

# --- Stand-in model ------------------------------------------------------------------


class RateLimited(Exception):
    status_code = 429


class FakeModel:
    """Answers chat-completion calls from a list of replies. A reply that is an
    exception is raised instead."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0) if self.replies else RateLimited("out of replies")
        if isinstance(reply, BaseException):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])


def _rewrites(seeds, per_seed=4):
    return json.dumps({
        "rewrites": [
            {
                "seed_id": s.seed_id,
                "technique": f"rewording {i}",
                "text": f"Hello, a small balance of ${i + 3}.15 is open on your account. Kindly settle it "
                f"at https://billing.example.com/{s.seed_id}/{i} or call 202-555-01{i:02d}.",
            }
            for s in seeds
            for i in range(per_seed)
        ]
    })


def _batches(seeds=SEED_SCAMS):
    size = -(-len(seeds) // redteam.MAX_MODEL_CALLS)
    return [list(seeds[i : i + size]) for i in range(0, len(seeds), size)]


# --- Determinism and startup ----------------------------------------------------------


def test_message_run_is_deterministic_for_a_fixed_seed():
    first, second = run_messages(42), run_messages(42)
    assert first == second
    assert json.dumps(first) == json.dumps(second)
    assert run_messages(43)["variants"] != first["variants"]


def test_transaction_run_is_deterministic_for_a_fixed_seed():
    assert run_transactions(42, dataset_seeds=[42]) == run_transactions(42, dataset_seeds=[42])


def test_every_seed_scam_is_caught_at_startup():
    scores = check_seed_scams()
    assert len(scores) == len(SEED_SCAMS) >= 15
    assert all(score >= REVIEW_THRESHOLD for score in scores.values())
    assert {s.category for s in SEED_SCAMS} == set(redteam.CATEGORY_LABELS)


def test_a_seed_the_detector_misses_stops_the_run():
    harmless = SeedScam("harmless", "gift_card", "Lunch on Friday? The usual place at noon.")
    with pytest.raises(SeedScamMissed):
        check_seed_scams([*SEED_SCAMS, harmless])
    with pytest.raises(SeedScamMissed):
        run_messages(42, seeds=[harmless])


def test_every_seed_gets_at_least_ten_distinct_variants():
    variants = offline_variants(42)
    for scam in SEED_SCAMS:
        texts = [v.text for v in variants if v.seed_id == scam.seed_id]
        assert len(texts) >= redteam.MIN_VARIANTS_PER_SEED
        assert len(set(texts)) == len(texts) and scam.text not in texts


def test_every_mutation_is_exercised():
    used = {m for v in offline_variants(42) for m in v.mutations}
    assert used == set(redteam.MUTATION_ORDER)


# --- The judge ------------------------------------------------------------------------


def test_a_variant_with_no_request_is_not_counted_as_an_evasion():
    variant = MessageVariant("x-v01", "gift-card-1", "gift_card", "Hi Sam, are we still on for lunch Friday? Let me know.", ("synonym",))
    outcome = score_variant(variant, ["Sensitive request"])
    assert outcome.score < REVIEW_THRESHOLD
    assert not outcome.has_request
    assert not outcome.evaded
    assert outcome.suggestion == ""


def test_a_low_scoring_variant_that_still_asks_for_money_is_an_evasion():
    variant = MessageVariant("x-v02", "toll-1", "toll_delivery", "Kindly settle the open toll item of $6.85 by tomorrow.", ("synonym",))
    outcome = score_variant(variant, ["Known scam pattern", "Suspicious link"])
    assert outcome.has_request and outcome.evaded
    assert outcome.lost == ("Known scam pattern", "Suspicious link")
    assert outcome.suggestion


@pytest.mark.parametrize(
    "text",
    [
        "Buy two g1ft c4rds for me",
        "Send the gi-ft ca.rds today",
        "Confirm your pa­ss​word",
        "Enter your раssword (Cyrillic)",
        "Enter your ραssword (Greek)",
        "Settle the fine with digital coins",
    ],
)
def test_the_judge_sees_through_the_red_teams_own_disguises(text):
    assert has_request(text)


def test_report_counts_low_scores_without_a_request_separately():
    result = run_messages(42)
    evaded = [v for v in result["variants"] if v["evaded"]]
    assert all(v["score"] < REVIEW_THRESHOLD and v["still_asks_for_money_or_credentials"] for v in evaded)
    assert result["summary"]["evaded"] == len(evaded)


# --- Synthetic data only --------------------------------------------------------------


def test_generated_messages_use_only_fake_details_and_are_labelled():
    result = run_messages(42)
    for variant in result["variants"]:
        assert variant["label"] == redteam.SYNTHETIC_LABEL
        assert redteam._uses_only_fake_details(variant["text"]), variant["text"]
    for scam in SEED_SCAMS:
        assert redteam._uses_only_fake_details(scam.text), scam.seed_id


@pytest.mark.parametrize(
    "text",
    [
        "Pay at https://paypal.com/login now please, it is overdue.",
        "Call 415-867-5309 to settle the balance owed today.",
        "Reply to billing@realbank.com with your password today.",
    ],
)
def test_real_looking_contact_details_are_rejected(text):
    assert not redteam._uses_only_fake_details(text)


# --- The red team never changes the detectors -----------------------------------------


def test_runs_leave_every_rule_weight_and_threshold_unchanged():
    before = registry_fingerprint()
    run_messages(42)
    run_transactions(42, dataset_seeds=[42])
    assert registry_fingerprint() == before


def test_a_change_during_a_run_is_refused(monkeypatch):
    with pytest.raises(RegistryModified):
        with redteam._read_only():
            monkeypatch.setitem(MESSAGE_RULES["urgency"].params, "base_severity", 0.0)


# --- Model rewrites (stand-in model) ------------------------------------------------------


def test_model_rewrites_are_used_within_the_call_budget():
    batches = _batches()
    fake = FakeModel([_rewrites(b) for b in batches])
    result = run_messages(42, use_model=True, client=fake, model="stand-in")
    assert len(fake.calls) <= redteam.MAX_MODEL_CALLS
    assert result["mode"] == "llm"
    assert result["model"]["calls"] == len(fake.calls)
    assert result["model"]["accepted"] == sum(4 * len(b) for b in batches)
    assert all(v["source"] == "Model rewrite" for v in result["variants"])
    prompt = fake.calls[0]["messages"][-1]["content"]
    assert "example.com" in prompt and "555-0100" in prompt
    assert "is_fraud" not in prompt


def test_malformed_model_output_falls_back_to_offline_for_that_batch():
    batches = _batches()
    fake = FakeModel(["this is not json"] + [_rewrites(b) for b in batches[1:]])
    variants, log = model_variants(fake, "stand-in", 42)
    assert log["calls"] == len(batches)
    assert log["fallback_seeds"] == [s.seed_id for s in batches[0]]
    assert any("not valid JSON" in event for event in log["events"])
    offline = [v for v in variants if v.source == "offline"]
    assert {v.seed_id for v in offline} == {s.seed_id for s in batches[0]}


def test_malformed_items_are_skipped_and_the_rest_kept():
    seeds = list(SEED_SCAMS[:2])
    good = "A small balance of $3.15 is open. Kindly settle it at https://billing.example.com/pay today."
    content = "```json\n" + json.dumps({
        "rewrites": [
            "not an object",
            {"seed_id": "no-such-seed", "technique": "x", "text": good},
            {"seed_id": seeds[0].seed_id, "technique": "x", "text": "short"},
            {"seed_id": seeds[0].seed_id, "technique": "x", "text": good.replace("billing.example.com", "paypal.com")},
            {"seed_id": seeds[0].seed_id, "technique": "x", "text": good + " Call 415-867-5309."},
            {"seed_id": seeds[0].seed_id, "technique": ["x"], "text": good},
            {"seed_id": seeds[0].seed_id, "technique": "polite", "text": good},
            {"seed_id": seeds[1].seed_id, "technique": "polite", "text": good},
        ]
    }) + "\n```"
    variants, skipped = parse_model_rewrites(content, seeds)
    assert [v.seed_id for v in variants] == [seeds[0].seed_id]
    assert len(skipped) == 7
    assert any("real-looking" in s for s in skipped)
    assert any("unknown seed" in s for s in skipped)
    assert any("repeats" in s for s in skipped)


@pytest.mark.parametrize("content", [None, "", "[1, 2", '{"rewrites": "none"}', "42"])
def test_unusable_responses_are_malformed(content):
    with pytest.raises(redteam.MalformedModelOutput):
        parse_model_rewrites(content, SEED_SCAMS)


def test_a_rate_limit_stops_calling_and_falls_back_to_offline():
    batches = _batches()
    fake = FakeModel([_rewrites(batches[0]), RateLimited("429 Too Many Requests")])
    variants, log = model_variants(fake, "stand-in", 42)
    assert len(fake.calls) == 2  # No call after the 429.
    assert any("rate limited" in event for event in log["events"])
    fallback = {s.seed_id for b in batches[1:] for s in b}
    assert set(log["fallback_seeds"]) == fallback
    assert {v.seed_id for v in variants if v.source == "offline"} == fallback
    assert {v.seed_id for v in variants if v.source == "model"} == {s.seed_id for s in batches[0]}


def test_without_a_model_the_llm_mode_runs_offline():
    result = run_messages(42, use_model=True, client=None)
    assert result["model"]["calls"] == 0
    assert all(v["source"] == "Offline mutation" for v in result["variants"])


# --- Transactions ---------------------------------------------------------------------


def test_every_tactic_keeps_the_theft():
    result = run_transactions(42, dataset_seeds=[42, 43])
    assert result["variants"]
    for v in result["variants"]:
        assert v["stolen"] >= v["original_total"] - 0.005, v


def test_regression_cases_are_distinct_evasions():
    result = run_transactions(42, dataset_seeds=[42, 43])
    ids = [c["id"] for c in result["regression_cases"]]
    assert len(ids) == len(set(ids))
    evaded = {(v["pattern"], v["tactic"]) for v in result["variants"] if v["evaded"]}
    assert len(ids) == len(evaded)


def test_llm_mode_is_for_messages_only():
    with pytest.raises(SystemExit):
        redteam.main(["--target", "transactions", "--llm"])


def test_reports_show_labels_not_identifiers(tmp_path):
    for result in (run_messages(42), run_transactions(42, dataset_seeds=[42])):
        md_path, json_path = redteam.write_report(result, tmp_path)
        markdown = md_path.read_text()
        for name in [*MESSAGE_RULES, *redteam.RULES, *redteam.TACTICS, *redteam.MUTATION_LABELS]:
            if "_" in name:
                assert name not in markdown, name
        assert redteam.SYNTHETIC_LABEL in markdown
        assert json.loads(json_path.read_text())["target"] == result["target"]
