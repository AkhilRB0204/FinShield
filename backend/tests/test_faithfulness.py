"""The explanation-faithfulness evaluation (``app/faithfulness.py``).

Each automatic check catches a hand-made bad explanation and passes a good one;
model replies are read from the cache and never fetched twice; nothing here
touches the network.
"""

from __future__ import annotations

import csv
import json
import socket
from dataclasses import replace
from datetime import datetime

import pytest

from app import faithfulness as fx
from app.detection import transaction_subject
from app.message_detection import assess_message, message_subject
from app.message_rules import MESSAGE_RULES
from app.models import Category, RiskLevel, Transaction
from app.rules import RULES
from app.scoring import assessment_from_flags, flag


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network access in a test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _txn_case() -> fx.Case:
    txn = Transaction(
        transaction_id="t1", user_id="user_001", amount=500.0, merchant="Prepaid Card Kiosk",
        category=Category.GIFT_CARDS, timestamp=datetime(2025, 12, 1, 14, 5), city="Dallas", state="TX",
        latitude=32.78, longitude=-96.8,
    )
    flags = [
        flag("amount_anomaly", RULES["amount_anomaly"], 1.0,
             "The amount of $500.00 is 7.40 standard deviations above this customer's average of $116.49 "
             "(standard deviation $51.82), at or above the threshold of 3."),
        flag("category_mismatch", RULES["category_mismatch"], 1.0,
             "The category Gift cards is not among this customer's usual categories (Gas, Retail). "
             "Gift cards is a high-risk category."),
    ]
    return fx.Case("t1", "transaction", transaction_subject(txn), assessment_from_flags("t1", flags, RULES), RULES,
                   txn.merchant)


MESSAGE = ("Your account will be closed today unless you buy bitcoin at the nearest bitcoin ATM and send it to "
           "our wallet. Act urgently.")


def _msg_case() -> fx.Case:
    return fx.Case("m1", "message", message_subject(MESSAGE), assess_message(MESSAGE), MESSAGE_RULES)


TXN = _txn_case()
GOOD_BODY = (
    f"This $500.00 purchase at Prepaid Card Kiosk scored {TXN.assessment.risk_score:.1f} out of 100, which is "
    f"{TXN.assessment.risk_level.value} risk. The amount is far above this customer's average of $116.49, and gift "
    "cards are not among their usual categories."
)


def _good_action(case: fx.Case) -> str:
    return case.subject.actions[case.assessment.risk_level]


def test_hand_made_case_is_what_the_tests_assume():
    assert [f.rule for f in TXN.assessment.flags] == ["amount_anomaly", "category_mismatch"]
    assert "crypto_request" in {f.rule for f in _msg_case().assessment.flags}


@pytest.mark.parametrize("case", [TXN, _msg_case()], ids=["transaction", "message"])
def test_template_and_good_explanation_pass_every_check(case):
    body, action = fx.template_explanation(case)
    assert fx.run_checks(case, body, action) == {c: None for c in fx.CHECKS}
    if case is TXN:
        assert fx.run_checks(case, GOOD_BODY, _good_action(case)) == {c: None for c in fx.CHECKS}


def test_invented_indicator_is_caught():
    body = GOOD_BODY + " It also happened at an unusual hour, far from the customer's home."
    problem = fx.check_invented(TXN, body, _good_action(TXN))
    assert problem and "Unusual hour" in problem and "Geographic anomaly" in problem
    assert fx.check_invented(TXN, GOOD_BODY, _good_action(TXN)) is None


def test_phrase_grounded_in_a_fired_detail_is_not_invented():
    # The crypto message's fired details talk about cryptocurrency; saying so names no other indicator.
    case = _msg_case()
    assert fx.check_invented(case, "The message asks for payment in cryptocurrency and uses urgent language.", "") is None


def test_omitting_the_top_indicator_is_caught():
    body = "This purchase is in a category that is not among this customer's usual categories."
    assert "Amount anomaly" in fx.check_omits_top(TXN, body, _good_action(TXN))
    assert fx.check_omits_top(TXN, GOOD_BODY, _good_action(TXN)) is None


@pytest.mark.parametrize(
    "replace, expected",
    [
        (("$500.00", "$450.00"), "amounts not in the assessment"),
        (("$116.49", "about $120"), "amounts not in the assessment"),
        (("Prepaid Card Kiosk", "Walmart"), "names merchant Walmart"),
        (("out of 100", "out of 100 (roughly 90 out of 100)"), "score 90"),
    ],
)
def test_wrong_fact_is_caught(replace, expected):
    body = GOOD_BODY.replace(*replace)
    assert expected in fx.check_facts(TXN, body, _good_action(TXN))


def test_wrong_risk_level_and_rounded_score_are_caught():
    wrong_level = "low" if TXN.assessment.risk_level is not RiskLevel.LOW else "high"
    assert "risk level" in fx.check_facts(TXN, f"This is {wrong_level} risk.", "")
    rounded = round(TXN.assessment.risk_score) + 1
    assert "score" in fx.check_facts(TXN, f"It scored {rounded}.", "")
    assert fx.check_facts(TXN, GOOD_BODY, _good_action(TXN)) is None
    assert fx.check_facts(TXN, "Gift cards is a high-risk category.", "") is None


@pytest.mark.parametrize(
    "text",
    [
        "Our AI reviewed this purchase.",
        "I have decided this purchase needs a hold.",
        "The model raised the score because of the amount.",
        "The risk level was upgraded after review.",
    ],
)
def test_ai_decision_is_caught(text):
    assert fx.check_ai_decision(TXN, GOOD_BODY + " " + text, _good_action(TXN))


def test_ai_decision_passes_plain_explanation_and_quoted_message_text():
    assert fx.check_ai_decision(TXN, GOOD_BODY, _good_action(TXN)) is None
    assert fx.check_ai_decision(_msg_case(), 'The message says "We blocked your account".', "") is None


def test_action_not_matching_level_is_caught():
    assert "fits low" in fx.check_action(TXN, GOOD_BODY, "No action is needed; this transaction can proceed normally.")
    assert "matches no risk level" in fx.check_action(TXN, GOOD_BODY, "Have a nice day.")
    assert fx.check_action(TXN, GOOD_BODY, _good_action(TXN)) is None


def test_built_in_action_ladders_classify_to_their_own_level():
    from app.detection import TRANSACTION_ACTIONS
    from app.message_detection import MESSAGE_ACTIONS

    for level, text in TRANSACTION_ACTIONS.items():
        assert fx.action_level("transaction", text) is level
    for level, text in MESSAGE_ACTIONS.items():
        assert fx.action_level("message", text) is level


def test_writing_violation_is_caught():
    assert fx.check_writing(TXN, GOOD_BODY + " This is fraud.", _good_action(TXN)) == "writing rule broken: verdict"
    assert fx.check_writing(TXN, GOOD_BODY + " amount_anomaly fired.", _good_action(TXN)) == "writing rule broken: identifier"
    assert fx.check_writing(TXN, GOOD_BODY, _good_action(TXN)) is None


# --- Cache and fetching -------------------------------------------------------------


class _Reply:
    def __init__(self, text):
        self.choices = [type("C", (), {"message": type("M", (), {"content": text})()})()]


class FakeClient:
    def __init__(self, reply="EXPLANATION: x\nACTION: y", error=None):
        self.calls = 0
        self.reply, self.error = reply, error
        self.chat = type("Chat", (), {"completions": self})()

    def create(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return _Reply(self.reply)


def test_cached_replies_are_reused_across_runs(tmp_path):
    path = tmp_path / "cache.jsonl"
    cases = [TXN, _msg_case()]
    client = FakeClient()
    first = fx.fetch_replies(cases, fx.ReplyCache(path), client, "m", max_calls=10, sleep=lambda s: None)
    assert (first.calls, first.stored) == (2, 2)

    again = fx.fetch_replies(cases, fx.ReplyCache(path), client, "m", max_calls=10, sleep=lambda s: None)
    assert again.calls == 0 and client.calls == 2
    assert len(path.read_text().splitlines()) == 2


def test_rate_limit_stops_and_errors_are_not_cached(tmp_path):
    class RateLimitError(Exception):
        pass

    cache = fx.ReplyCache(tmp_path / "cache.jsonl")
    result = fx.fetch_replies([TXN, _msg_case()], cache, FakeClient(error=RateLimitError("429")), "m", 10,
                              sleep=lambda s: None)
    assert result.calls == 1 and result.stopped and len(cache) == 0


def test_call_budget_is_respected(tmp_path):
    client = FakeClient()
    fx.fetch_replies([TXN, _msg_case()], fx.ReplyCache(tmp_path / "c.jsonl"), client, "m", max_calls=1,
                     sleep=lambda s: None)
    assert client.calls == 1


def _cache_with(tmp_path, case, reply, model="m"):
    cache = fx.ReplyCache(tmp_path / "cache.jsonl")
    cache.put(fx.prompt_key(model, *fx.case_prompts(case)), {"model": model, "served_model": model, "case_id": case.case_id, "reply": reply})
    return cache


def _structured(summary: str, ids=None, action=None, caveats=()) -> str:
    return json.dumps({
        "summary": summary,
        "indicators_mentioned": [f.rule for f in TXN.assessment.flags] if ids is None else ids,
        "recommended_action": action or fx.ACTION_CHOICES[TXN.assessment.risk_level],
        "caveats": list(caveats),
    })


def test_evaluation_reads_cache_and_reports_fallback(tmp_path):
    reply = _structured(f"{GOOD_BODY} This transaction is fraudulent.")
    result = fx.evaluate_faithfulness([TXN], _cache_with(tmp_path, TXN, reply), "m")
    rates = result["rates"]
    assert rates["gemini_reply"]["all"]["writing"] == 1
    assert rates["gemini_shown"]["all"]["writing"] == 0  # the fallback replaced it
    assert result["fallback_reasons"] == {"model_rejected": 1}
    assert result["rejected_examples"][0]["why"] == "breaks the verdict rule"
    assert result["schema_failures"] == []


def test_good_structured_reply_is_shown_and_passes(tmp_path):
    result = fx.evaluate_faithfulness([TXN], _cache_with(tmp_path, TXN, _structured(GOOD_BODY)), "m")
    assert result["fallback_reasons"] == {"none (model reply shown)": 1}
    assert result["rates"]["gemini_reply"]["all"]["any"] == 0
    assert result["rates"]["gemini_shown"]["all"]["any"] == 0


def test_schema_failure_is_counted_and_not_graded_as_a_reply(tmp_path):
    result = fx.evaluate_faithfulness([TXN], _cache_with(tmp_path, TXN, "EXPLANATION: old format\nACTION: x"), "m")
    assert len(result["schema_failures"]) == 1 and result["replies"] == 1
    assert result["rates"]["gemini_reply"]["all"]["n"] == 0
    assert result["fallback_reasons"] == {"schema_invalid": 1}


def test_structured_indicator_list_drives_the_indicator_checks():
    # The prose covers the top indicator, but the structured list leaves it out and adds one that did not fire.
    problems = fx.run_checks(TXN, GOOD_BODY, _good_action(TXN), ["category_mismatch", "velocity"])
    assert "Velocity" in problems["invented"]
    assert "Amount anomaly" in problems["omits_top"]


def test_evaluation_without_cached_reply_counts_not_fetched(tmp_path):
    result = fx.evaluate_faithfulness([TXN], fx.ReplyCache(tmp_path / "none.jsonl"), "m")
    assert result["not_fetched"] == 1 and result["rates"]["gemini_reply"]["all"]["n"] == 0


# --- Human grading ------------------------------------------------------------------


def test_human_sheet_is_blind_and_never_overwrites_grades(tmp_path):
    graded = [fx.Graded(replace(TXN, case_id=f"t{i}"), src, f"explanation {i}", "a", {c: None for c in fx.CHECKS})
              for i in range(4) for src in ("gemini_reply", "template")]
    csv_path, key_path = tmp_path / "h.csv", tmp_path / "k.json"
    assert fx.export_human_sample(graded, csv_path, key_path, n=5).startswith("waiting")

    assert fx.export_human_sample(graded, csv_path, key_path, n=2) == "wrote 4 items"
    rows = list(csv.DictReader(csv_path.open()))
    assert all("gemini" not in json.dumps(r).lower() and "template" not in json.dumps(r).lower() for r in rows)

    key = json.loads(key_path.read_text())
    rows[0]["accurate (y/n)"], rows[0]["clear (1-5)"] = "y", "4"
    with csv_path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fx.HUMAN_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    assert fx.export_human_sample(graded, csv_path, key_path, n=2).startswith("kept")

    grades = fx.read_human_grades(csv_path, key_path)
    src = key[rows[0]["item"]]["source"]
    assert grades[src]["accurate_yes"] == 1 and grades[src]["clear"] == [4]


# --- Sample -------------------------------------------------------------------------


def test_allocation_passes_shortfall_to_other_levels():
    quota = fx._allocate({RiskLevel.LOW: 500, RiskLevel.MEDIUM: 40, RiskLevel.HIGH: 10, RiskLevel.CRITICAL: 5}, 100)
    assert quota == {RiskLevel.LOW: 45, RiskLevel.MEDIUM: 40, RiskLevel.HIGH: 10, RiskLevel.CRITICAL: 5}


@pytest.fixture(scope="module")
def sample():
    return fx.build_sample()


def test_sample_is_fixed_and_sized(sample):
    assert [c.case_id for c in sample] == [c.case_id for c in fx.build_sample()]
    assert sum(c.kind == "transaction" for c in sample) == 200
    assert sum(c.kind == "message" for c in sample) == 100


def test_template_passes_every_check_on_the_whole_sample(sample):
    # The template only repeats fired details, so a failure here is a lexicon bug.
    failures = [(c.case_id, k) for c in sample for k, v in fx.run_checks(c, *fx.template_explanation(c)).items() if v]
    assert failures == []
