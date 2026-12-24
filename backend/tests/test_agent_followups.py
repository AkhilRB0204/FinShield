"""Two fixes to the analyst chat, from live tests: follow-up chips never repeat a
question already asked, and a what-if answer says what it would take (what still
fires, and one more re-score aimed at the largest remaining indicator)."""

from __future__ import annotations

import json

import pytest

from app import agent, agent_tools, cases
from app.repository import InMemoryRepository
from tests.test_agent import Scripted

LIVE_WHAT_IF = "What would it take for transaction 003360 to drop below review? Try it at $40."
LIVE_COMPARE = "Compare Transaction 003360 to the customer's usual spending"


@pytest.fixture(scope="module")
def repo():
    store = InMemoryRepository.from_generated(seed=42)
    cases.ensure_cases(store)
    return store


def ask(repo, question, model, history=()):
    return agent.chat(question, list(history), repo, client=model, model="fake")


def _keys(chips):
    return [agent.question_key(c) for c in chips]


# --- Chips --------------------------------------------------------------------------


def test_the_same_question_in_other_words_has_the_same_key_and_intent():
    variants = [
        "What would it take for Transaction 003360 to drop below review?",
        "what would it take for txn_3360 to drop below review",
        "What would it take for transaction #003360 to drop below review?!",
    ]
    assert len({agent.question_key(v) for v in variants}) == 1
    assert {agent.question_intent(v) for v in variants} == {("below_review", "3360")}
    assert agent.question_intent(LIVE_WHAT_IF) == ("below_review", "3360")
    assert agent.question_intent("Why was Transaction 003360 flagged?") != agent.question_intent(LIVE_WHAT_IF)


def test_live_example_the_what_if_question_is_not_suggested_back():
    chips = agent.suggestions_for(["txn_003360"], False, [LIVE_WHAT_IF])
    assert "What would it take for Transaction 003360 to drop below review?" not in chips
    assert all(agent.question_intent(c) != ("below_review", "3360") for c in chips)
    assert len(chips) >= 2 and len(set(_keys(chips))) == len(chips)


def test_the_comparison_question_is_not_suggested_back():
    chips = agent.suggestions_for(["txn_003360"], False, [LIVE_COMPARE])
    assert all(agent.question_intent(c) != ("compare_spending", "3360") for c in chips)
    assert len(chips) >= 2 and len(set(_keys(chips))) == len(chips)


def test_a_question_asked_two_turns_ago_is_not_suggested_and_others_fill_in(repo):
    history = [
        agent.Turn("user", "Why was txn 3360 flagged?"),
        agent.Turn("assistant", "It scored 100.0 from several indicators."),
        agent.Turn("user", "Which customers have open cases?"),
        agent.Turn("assistant", "Several cases are open."),
    ]
    model = Scripted([("what_if", {"transaction_id": "txn_003360", "amount": 40})],
                     "The copy was re-scored [txn_003360].")
    reply = ask(repo, LIVE_WHAT_IF, model, history)
    intents = [agent.question_intent(c) for c in reply.suggestions]
    assert ("why_flagged", "3360") not in intents  # asked two turns ago
    assert ("below_review", "3360") not in intents  # the question just answered
    assert agent.STARTERS["open_cases"] not in reply.suggestions  # asked one turn ago
    # Only one of the three transaction chips survives, so another relevant one fills in.
    assert len(reply.suggestions) >= 2 and len(set(_keys(reply.suggestions))) == len(reply.suggestions)


# --- What would it take ---------------------------------------------------------------


def _tool_contents(model):
    return [json.loads(m["content"]) for m in model.requests[-1]["messages"] if m.get("role") == "tool"]


def test_live_example_003360_at_40_reports_what_still_fires_and_scores_one_more_change(repo):
    before = (repo.get_transaction("txn_003360"), repo.get_assessment("txn_003360"))
    answer = (
        "With the amount at $40.00 the copy of Transaction 003360 [txn_003360] scores 46.3, still flagged: "
        "Category mismatch 17.0, New category burst 15.0 and Multi-day spending 10.8 still fire. "
        "Changing the category to Gas as well scores 10.8, below the review threshold."
    )
    model = Scripted([("what_if", {"transaction_id": "txn_003360", "amount": 40})], answer)
    reply = ask(repo, LIVE_WHAT_IF, model)

    # Two re-scores, each its own step: the requested change, then one aimed at Category mismatch.
    assert [s.tool for s in reply.steps] == ["what_if", "what_if"]
    assert reply.steps[1].args == {"transaction_id": "txn_003360", "amount": 40.0, "category": "Gas"}
    assert reply.steps[1].label == "Re-scored a copy of Transaction 003360 with amount $40.00, category Gas"

    (result,) = _tool_contents(model)
    first = result["rescored"]
    assert first["flagged_for_review"] and round(first["final_score"], 1) == 46.3
    assert [(i["indicator"], round(i["points"], 1)) for i in first["indicators"]] == [
        ("Category mismatch", 17.0), ("New category burst", 15.0), ("Multi-day spending", 10.8),
    ]
    nxt = result["next_try"]
    assert nxt["targets_indicator"] == "Category mismatch"
    assert nxt["changes"] == ["amount $40.00", "category Gas"]
    assert not nxt["rescored"]["flagged_for_review"] and round(nxt["rescored"]["final_score"], 1) == 10.8
    assert nxt["stored"] is False

    assert reply.text.endswith("below the review threshold.") and "still firing:" not in reply.text
    assert reply.cited == ["txn_003360"]
    # Nothing was stored: the recorded transaction and score are unchanged.
    assert (repo.get_transaction("txn_003360"), repo.get_assessment("txn_003360")) == before


def test_an_answer_that_leaves_out_what_still_fires_gets_it_from_the_tool_results(repo):
    model = Scripted([("what_if", {"transaction_id": "txn_003360", "amount": 40})],
                     "At $40.00 the copy of Transaction 003360 [txn_003360] would still be flagged.")
    reply = ask(repo, LIVE_WHAT_IF, model)
    assert ("still firing: Category mismatch 17.0, New category burst 15.0, Multi-day spending 10.8." in reply.text)
    assert "scores 46.3, still at or above the review threshold of 30.0" in reply.text
    assert ("Re-scored again with category Gas, one of the customer's usual categories, aimed at Category "
            "mismatch, it scores 10.8, below the review threshold.") in reply.text
    # The note passed the same checks as the answer: every figure from a tool, every id cited.
    assert agent.check(reply.text.replace("Transaction 003360", "Transaction 003360 [txn_003360]"),
                       {"txn_003360"}) is None


def test_a_first_change_that_already_drops_below_review_gets_no_second_try(repo):
    assert repo.get_assessment("txn_003359").risk_score >= repo.review_threshold
    answer = "At $40.00 the copy of Transaction 003359 [txn_003359] scores 17.0, below the review threshold."
    model = Scripted([("what_if", {"transaction_id": "txn_003359", "amount": 40})], answer)
    reply = ask(repo, "What would it take for transaction 003359 to drop below review? Try it at $40.", model)
    assert [s.tool for s in reply.steps] == ["what_if"]
    (result,) = _tool_contents(model)
    assert "next_try" not in result and not result["rescored"]["flagged_for_review"]
    assert "still firing" not in reply.text and "Re-scored again" not in reply.text  # nothing added
    assert reply.text.endswith("scores 17.0, below the review threshold.")
    assert agent_tools.next_change(repo, {"transaction_id": "txn_003359", "amount": 40}) is None


def test_the_second_re_score_stays_within_the_four_lookup_cap(repo):
    """Three lookups, then the what-if as the fourth: no room for a follow-up."""
    lookups = [("get_stats", {}), ("explain_score", {"transaction_id": "txn_003360"}),
               ("get_transaction", {"transaction_id": "txn_003360"})]
    model = Scripted(lookups, [("what_if", {"transaction_id": "txn_003360", "amount": 40})],
                     "At $40.00 the copy of Transaction 003360 [txn_003360] would still be flagged.")
    reply = ask(repo, LIVE_WHAT_IF, model)
    assert len(reply.steps) == agent.MAX_STEPS and [s.tool for s in reply.steps].count("what_if") == 1
    assert "Re-scored again" not in reply.text and "still firing:" in reply.text


# --- From the live run ------------------------------------------------------------------


def test_a_label_written_before_its_citation_is_shown_once():
    """Live answer (q19): "Transaction 003360 [txn_003360] by Customer 017 [user_017] ..."
    rendered as "Transaction 003360Transaction 003360 by Customer 017 Customer 017"."""
    segments = agent.segments_of(
        "Transaction 003360 [txn_003360] by Customer 017 [user_017] differs from their usual spending."
    )
    assert segments == [
        agent.ref_segment("txn_003360"),
        {"type": "text", "text": " by "},
        agent.ref_segment("user_017"),
        {"type": "text", "text": " differs from their usual spending."},
    ]
    # Shorter forms written before the citation are dropped the same way.
    for written in ("Transaction [txn_003360]", "transaction 3360 [txn_003360]", "Transaction #003360 [txn_003360]"):
        assert agent.segments_of(f"See {written}.") == [
            {"type": "text", "text": "See "}, agent.ref_segment("txn_003360"), {"type": "text", "text": "."},
        ]
    # A different number before the citation is kept.
    assert agent.segments_of("Transaction 003359 [txn_003360].")[0] == {"type": "text", "text": "Transaction 003359 "}


def test_what_if_gives_scores_to_one_decimal_beside_the_exact_values(repo):
    """Live answer (q18) wrote 46.2 for 46.2686..., and was withheld: the one-decimal
    copy is in the result, and the exact value is unchanged."""
    result, failed = agent_tools.run(repo, "what_if", {"transaction_id": "txn_003360", "amount": 40})
    assert not failed
    rescored = result["rescored"]
    assert rescored["final_score_rounded"] == 46.3 and rescored["final_score"] == pytest.approx(46.2686, abs=1e-4)
    assert [i["points_rounded"] for i in rescored["indicators"]] == [17.0, 15.0, 10.8]
    assert result["original"]["risk_score_rounded"] == 100.0


def test_a_mention_followed_by_its_citation_is_one_link_through_the_whole_chat(repo):
    """Live answer (q01): "Transaction 003710 [txn_003710] was flagged ..." rendered as
    "Transaction 003710Transaction 003710": the mention was linked as well as cited."""
    model = Scripted([("explain_score", {"transaction_id": "txn_003710"})],
                     "Transaction 003710 [txn_003710] was flagged for review with a score of 71.4.")
    reply = ask(repo, "Why was transaction 003710 flagged?", model)
    refs = [s for s in reply.segments if s["type"] == "ref"]
    assert refs == [agent.ref_segment("txn_003710")]
    assert reply.text == "Transaction 003710 was flagged for review with a score of 71.4."
