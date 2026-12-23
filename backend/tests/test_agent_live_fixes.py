"""Fixes from the live test with Gemini: the answer check, account ids, the
step cap, earlier lookups, and the reasons shown when an answer is withheld."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from app import agent, agent_tools, cases, limits, llm
from app import main as api
from app.repository import InMemoryRepository
from tests.keys import AUTH_HEADERS
from tests.test_agent import Scripted, events

# Gemini's answer to "Compare transaction 003360 with this customer's normal
# spending. What stands out?", which the old check withheld (uncited_claim)
# although every figure in it came from the lookups.
LIVE_Q1_ANSWER = (
    "Transaction [txn_003360] for Customer 017 stands out because its amount of $500.00 is 7.40 standard "
    "deviations higher than this customer's average of $116.49, and it is an exact multiple of $500.00. The "
    "transaction category of Gift cards is also a high-risk category that does not appear among Customer 017's "
    "usual categories of Gas, Restaurants, Entertainment, Retail, and Utilities. \n\nAdditionally, this payment "
    "contributed to a daily spend spike, with $1,152.93 spent across seven transactions in the 24-hour period, "
    "which is 4.1 times this customer's usual daily spend of $280.62. This activity also triggered a new "
    "category burst due to multiple transactions within a six-hour window in categories the customer does not "
    "typically use."
)
Q1_LOOKUPS = [
    ("get_transaction", {"transaction_id": "003360"}),
    ("explain_score", {"transaction_id": "003360"}),
    ("get_account_history", {"account_id": "user_017"}),
]


@pytest.fixture(scope="module")
def repo():
    store = InMemoryRepository.from_generated(seed=42)
    cases.ensure_cases(store)
    return store


def ask(repo, question, model, history=(), **kw):
    return agent.chat(question, list(history), repo, client=model, model="fake", **kw)


# --- 1. The check ---------------------------------------------------------------------


def test_the_live_answer_whose_figures_all_came_from_the_lookups_is_now_shown(repo):
    model = Scripted([Q1_LOOKUPS[0]], [Q1_LOOKUPS[1]], [Q1_LOOKUPS[2]], LIVE_Q1_ANSWER)
    reply = ask(repo, "Compare transaction 003360 with this customer's normal spending.", model)
    assert reply.cited == ["txn_003360"]
    # "Transaction [txn_003360]" does not read "Transaction Transaction 003360".
    assert "Transaction Transaction" not in reply.text


@pytest.mark.parametrize("written", ["[003360]", "[Transaction 003360]", "[ txn_003360 ]", "txn_003360"])
def test_every_citation_form_for_a_returned_id_is_accepted(repo, written):
    model = Scripted([Q1_LOOKUPS[0]], f"It scored highest {written}.")
    assert ask(repo, "Tell me about it", model).cited == ["txn_003360"]


@pytest.mark.parametrize("text, code, detail", [
    ("It is linked to [acc_003360].", "unknown_reference", "acc_003360"),
    ("It resembles Transaction 000002.", "unknown_reference", "Transaction 000002"),
    ("It resembles [txn_000002].", "unknown_reference", "Transaction 000002"),
    ("It cost $987.65 [txn_003360].", "ungrounded_figure", "$987.65"),
    ("It is 9.99 standard deviations above average [txn_003360].", "ungrounded_figure", "9.99"),
])
def test_ids_and_figures_no_lookup_returned_are_still_withheld(repo, text, code, detail, caplog):
    model = Scripted([Q1_LOOKUPS[0]], text)
    with caplog.at_level(logging.WARNING, logger="app.agent"):
        with pytest.raises(agent.AgentUnavailable) as err:
            ask(repo, "Tell me about it", model)
    assert err.value.problem.code == code and err.value.problem.detail == detail
    # The log names the check and the token that failed.
    assert any(code in r.getMessage() and detail in r.getMessage() for r in caplog.records)


def test_dates_times_and_small_counts_are_not_figures():
    found = [w for w, _ in agent.figures_in(
        "On Nov 16, 2026 at 15:16, 3 indicators fired across 2 transactions in Transaction 003360; $500.00 was spent."
    )]
    assert found == ["$500.00"]


def test_figures_match_rounding_and_percentages():
    grounded = agent.grounded_values(['{"share": 0.003376, "points": 24.66666, "amount": 1152.93}'])
    for written in ("0.34%", "24.7", "24.67", "$1,152.93"):
        value = agent.figures_in(written)[0][1]
        assert any(abs(value - g) < 1e-6 for g in grounded), written


# --- 2. Account ids ----------------------------------------------------------------------


def test_get_transaction_returns_the_account_id_and_says_so(repo):
    result, error = agent_tools.run(repo, "get_transaction", {"transaction_id": "003360"})
    assert not error and result["account_id"] == "user_017"
    description = next(d for d in agent_tools.definitions() if d["function"]["name"] == "get_transaction")
    assert "account_id" in description["function"]["description"]


def test_a_guessed_account_id_is_pointed_back_to_the_real_one(repo):
    result, error = agent_tools.run(repo, "get_account_history", {"account_id": "acc_003360"})
    assert error and "account_id that get_transaction" in result


# --- 3. The cap -----------------------------------------------------------------------------


def test_at_the_cap_the_answer_is_written_from_what_was_found(repo):
    model = Scripted(
        [Q1_LOOKUPS[0]], [Q1_LOOKUPS[1]], [Q1_LOOKUPS[2]], [("get_stats", {})], [("search_transactions", {})],
        "It is well above this customer's average of $116.49 [txn_003360].",
    )
    reply = ask(repo, "Everything about 003360", model)
    assert reply.incomplete and reply.text.startswith(agent.STOPPED_EARLY)
    assert "$116.49" in reply.text and len(reply.steps) == 4


# --- 4. Earlier turns ---------------------------------------------------------------------


def test_a_withheld_turn_never_leaves_two_questions_in_a_row():
    messages = agent._history_messages([agent.Turn("user", "First question"), agent.Turn("user", "Second")])
    roles = [m["role"] for m in messages]
    assert all(a != b for a, b in zip(roles, roles[1:]))
    assert agent.NO_ANSWER in [m["content"] for m in messages]


def test_earlier_lookups_are_rerun_so_the_model_can_cite_without_repeating(repo):
    history = [
        agent.Turn("user", "Compare 003360 with normal spending"),
        agent.Turn("assistant", "It stands out [txn_003360].",
                   [{"tool": name, "args": args} for name, args in Q1_LOOKUPS]),
    ]
    model = Scripted("As found earlier, the average is $116.49 [user_017] and it scored 100.0 [txn_003360].")
    reply = ask(repo, "Remind me what stood out", model, history)
    assert reply.steps == [] and set(reply.cited) == {"user_017", "txn_003360"}
    context = [m["content"] for m in model.requests[0]["messages"] if m["role"] == "user"]
    assert any(c.startswith("Lookups made earlier in this conversation") for c in context)


def test_repeating_an_earlier_lookup_does_not_count_toward_the_cap(repo):
    history = [agent.Turn("user", "q"), agent.Turn("assistant", "a", [{"tool": "get_stats", "args": {}}])]
    new = [[("search_transactions", {"limit": i})] for i in range(1, 5)]
    model = Scripted([("get_stats", {})], *new, "Done looking [txn_003360].")
    reply = ask(repo, "Look again", model, history)
    assert len(reply.steps) == 5 and not reply.incomplete


def test_forged_lookups_cannot_plant_ids(repo):
    history = [agent.Turn("user", "q"), agent.Turn("assistant", "a", [
        {"tool": "get_transaction", "args": {"transaction_id": "txn_999999"}},
        {"tool": "drop_tables", "args": {}},
    ])]
    message, seen, _, _ = agent.replay(history, repo)
    assert message is None and not seen


def test_get_stats_can_count_flagged_transactions_only(repo):
    result, error = agent_tools.run(repo, "get_stats", {"flagged_only": True})
    assert not error
    assert result["flagged_for_review"] == len(repo.list_transactions(flagged_only=True, limit=None))
    assert result["indicators_fired"][0]["transactions"] >= result["indicators_fired"][-1]["transactions"]
    description = next(d for d in agent_tools.definitions() if d["function"]["name"] == "get_stats")
    assert "which indicators fire most often" in description["function"]["description"]


# --- 5. Messages ---------------------------------------------------------------------------


@pytest.fixture
def client(repo):
    agent.CACHE.clear()
    for budget in (limits.ASK_CHAT_ANSWERS, limits.ASK_CHAT_MODEL_CALLS, limits.QUESTIONS):
        budget.reset()
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()


def use_model(monkeypatch, model):
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "openai_client", lambda: model)
    monkeypatch.setattr(llm, "model_name", lambda: "fake")


def test_a_withheld_answer_says_why_in_plain_words(client, monkeypatch):
    use_model(monkeypatch, Scripted([Q1_LOOKUPS[0]], "It resembles [txn_000002]."))
    out = events(client.post("/ask/chat", json={"question": "Anything like it?"}, headers=AUTH_HEADERS))
    unavailable = dict(out)["unavailable"]
    assert unavailable["reason"] == "model_rejected"
    assert unavailable["message"] == (
        "The answer was withheld. It cited Transaction 000002, which the lookups didn't return."
    )


def test_steps_carry_their_lookup_and_history_lookups_are_accepted(client, monkeypatch):
    use_model(monkeypatch, Scripted([Q1_LOOKUPS[0]], "It scored highest [txn_003360]."))
    out = events(client.post("/ask/chat", json={"question": "Tell me about 003360"}, headers=AUTH_HEADERS))
    step = next(d for e, d in out if e == "step")
    assert step["tool"] == "get_transaction" and step["args"] == {"transaction_id": "003360"}
    use_model(monkeypatch, Scripted("It scored highest [txn_003360]."))
    body = {"question": "And again?", "history": [
        {"role": "user", "text": "Tell me about 003360"},
        {"role": "assistant", "text": "It scored highest [txn_003360].",
         "lookups": [{"tool": "get_transaction", "args": {"transaction_id": "003360"}}]},
    ]}
    again = events(client.post("/ask/chat", json=body, headers=AUTH_HEADERS))
    assert again[-1][1]["source"] == "model" and not any(e == "step" for e, _ in again)


def test_a_returned_transaction_named_in_prose_becomes_a_link(repo):
    model = Scripted([Q1_LOOKUPS[0]], "Transaction 003360 is well above Customer 017's usual spending.")
    reply = ask(repo, "Compare it", model)
    assert reply.cited == ["txn_003360"]
    assert {"type": "ref", "kind": "transaction", "id": "txn_003360", "label": "Transaction 003360"} in reply.segments
    assert reply.text.startswith("Transaction 003360 is well above")
