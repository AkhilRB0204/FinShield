"""Routes: the question interface (POST /ask) and the analyst chat (POST /ask/chat). Moved from app/main.py."""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
from typing import Any, Literal, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import agent, cases, limits, llm
from ..ask import answer as answer_question, AskUnavailable
from ..deps import get_repository, Text, TransactionView
from ..repository import TransactionRepository


# The same logger main.py uses, so log lines are unchanged.
logger = logging.getLogger("uvicorn.error")
router = APIRouter()

class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Room for a pasted message (up to 20,000 characters, as on /analyze-message) and a question.
    question: Text = Field(min_length=1, max_length=21_000)


class ToolArgumentView(BaseModel):
    name: str
    value: str


class ToolCallView(BaseModel):
    """One lookup the answer was built from, labelled for display."""

    tool: str
    arguments: list[ToolArgumentView]


class AskResponse(BaseModel):
    # Model output with citations removed; render as text only.
    answer: str
    # Ids of the transactions the answer cites, in order of first citation. Each
    # appeared in a tool result for this question.
    transaction_ids: list[str]
    # The same transactions, for linking.
    transactions: list[TransactionView]
    checked: list[ToolCallView]


_ASK_UNAVAILABLE = {
    # Visitors see only that questions are unavailable; the configuration detail
    # is logged for the operator (see ``ask``).
    "no_api_key": "Questions are temporarily unavailable.",
    "model_unavailable": "The question could not be answered because the language model could not be reached.",
    "model_rejected": (
        "The answer was withheld because its wording did not meet FinShield's rules. "
        "Try asking the question another way."
    ),
}


_ASK_LIMITED = {
    "visitor": "You've asked several questions in the last minute. Try again shortly.",
    "daily": "The demo has used today's question budget. Questions will be available again tomorrow.",
}


@router.post("/ask", response_model=AskResponse)
def ask(
    request: AskRequest,
    http_request: Request,
    repo: TransactionRepository = Depends(get_repository),
) -> AskResponse:
    """Answer a question about the dataset from lookups only.

    The model reads transactions, assessments, aggregates and the rule registry
    through read-only tools and reports what they return. It never scores
    anything. ``checked`` lists every lookup it made.
    """
    # Only a question that would reach a model spends from the budget.
    if llm.is_configured():
        denied = limits.QUESTIONS.take(limits.visitor(http_request))
        if denied is not None:
            raise HTTPException(status_code=429, detail=_ASK_LIMITED[denied], headers={"Retry-After": "60"})
    try:
        result = answer_question(request.question, repo)
    except AskUnavailable as err:
        reason = str(err)
        if reason == "no_api_key":
            logger.warning(
                "Question refused: no language model is configured (LLM_PROVIDER=%s). Set GEMINI_API_KEY.",
                llm.provider(),
            )
        raise HTTPException(status_code=503, detail=_ASK_UNAVAILABLE.get(reason, _ASK_UNAVAILABLE["model_unavailable"]))

    transactions = []
    for transaction_id in result.transaction_ids:
        txn = repo.get_transaction(transaction_id)
        assessment = repo.get_assessment(transaction_id)
        if txn is not None and assessment is not None:
            transactions.append(TransactionView.of(txn, assessment, repo.review_threshold))
    return AskResponse(
        answer=result.text,
        transaction_ids=[t.transaction_id for t in transactions],
        transactions=transactions,
        checked=[
            ToolCallView(
                tool=call.tool,
                arguments=[ToolArgumentView(name=name, value=value) for name, value in call.arguments],
            )
            for call in result.calls
        ],
    )


# --- The analyst chat -----------------------------------------------------------------


class ChatLookup(BaseModel):
    """A lookup an earlier answer made. The server re-runs it; the client never
    supplies a result."""

    model_config = ConfigDict(extra="forbid")
    tool: Literal[
        "get_transaction", "search_transactions", "explain_score", "get_account_history",
        "get_case", "list_cases", "get_stats", "what_if",
    ]
    args: dict[str, Any] = Field(default_factory=dict, max_length=10)


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    text: Text = Field(max_length=agent.MAX_TURN_CHARS)
    lookups: list[ChatLookup] = Field(default_factory=list, max_length=agent.MAX_STEPS * 2)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Text = Field(min_length=1, max_length=4_000)
    # Earlier turns, oldest first. Context for the model, never evidence: only
    # ids a tool returns for this question can be cited.
    history: list[ChatTurn] = Field(default_factory=list, max_length=2 * agent.MAX_TURNS)
    # The transaction or case the page was opened about ("Ask about this").
    context: Optional[str] = Field(None, pattern=r"^(?:txn_\d{1,12}|case-\d{1,12})$")
    # Which starter question this is, so it can be answered from the rules
    # engine when the model is unavailable.
    starter: Optional[Literal["top_flagged", "open_cases", "below_review", "dashboard"]] = None


_CHAT_UNAVAILABLE = {
    "no_api_key": (
        "The AI analyst isn't set up on this server, so it can't answer free-form questions. "
        "The starter questions are answered from the rules engine instead."
    ),
    "budget": (
        "Demo limit reached for today. The AI analyst will be back tomorrow; the starter questions are "
        "answered from the rules engine until then."
    ),
    "visitor": "You've asked several questions in the last minute. Wait a moment and ask again.",
    "model_unavailable": (
        "The AI analyst couldn't be reached just now. Try again in a minute; the starter questions are "
        "answered from the rules engine meanwhile."
    ),
    "model_rejected": (
        "The answer was withheld because it didn't meet FinShield's rules, for example by citing something "
        "the lookups didn't return. Try asking another way."
    ),
}
# Reasons the model cannot answer at all, where a starter gets its template.
_CHAT_FALLBACK_REASONS = {"no_api_key", "budget", "model_unavailable"}


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _answer_events(reply: "agent.Reply", cached: bool = False):
    """The answer after it has passed every check, streamed in short pieces."""
    yield _sse("state", {"state": "answering"})
    for segment in reply.segments:
        if segment["type"] == "text":
            words = re.split(r"(?<=\s)", segment["text"])
            for i in range(0, len(words), 4):
                yield _sse("answer", {"type": "text", "text": "".join(words[i : i + 4])})
        else:
            yield _sse("answer", segment)
    yield _sse("suggestions", {"suggestions": reply.suggestions})
    yield _sse("done", {
        "source": reply.source,
        "incomplete": reply.incomplete,
        "review_link": reply.review_link,
        "cited": reply.cited,
        "cached": cached,
        # The model the provider reports for this answer; None for fixed and rules-engine replies.
        "model": reply.model,
        "personal_details_hidden": reply.personal_details_hidden,
    })


def _template_events(
    question: str, starter: Optional[str], repo: TransactionRepository, reason: str, problem: Any = None,
    asked: Sequence[str] = (),
):
    message = _CHAT_UNAVAILABLE[reason]
    if reason == "model_rejected" and problem is not None:
        message = f"The answer was withheld. {problem.reason()}"
    yield _sse("unavailable", {"reason": reason, "message": message})
    if reason in _CHAT_FALLBACK_REASONS:
        # A starter, or a simple pattern ("why was 003360 flagged", "show open cases").
        reply = agent.fallback_answer(question, starter, repo, asked)
        if reply is not None:
            for step in reply.steps:
                yield _sse("step", {"label": step.label, "ok": step.ok, "summary": step.summary, "tool": step.tool, "args": step.args})
            yield from _answer_events(reply)
            return
    yield _sse("done", {"source": None, "incomplete": False, "review_link": None, "cited": [], "cached": False})


@router.post("/ask/chat")
def ask_chat(
    request: ChatRequest,
    http_request: Request,
    repo: TransactionRepository = Depends(get_repository),
) -> StreamingResponse:
    """The analyst chat, as server-sent events: ``state``, one ``step`` per tool
    call as it runs, then the ``answer`` in pieces (only after it has passed
    every check), ``suggestions`` and ``done``; or ``unavailable`` with a
    reason, followed by a rules-engine answer for a starter question.

    The model reads through read-only tools and never decides anything.
    """
    cases.ensure_cases(repo)  # Cases are built here, never by a tool.
    history = [
        agent.Turn(t.role, t.text, [lookup.model_dump() for lookup in t.lookups]) for t in request.history
    ]

    # Earlier questions in this conversation, so suggestions never repeat one.
    asked = [t.text for t in history if t.role == "user"]

    def events():
        # With or without the model: requests to act always get the same fixed reply.
        if agent.is_request_to_act(request.question):
            yield from _answer_events(agent.act_reply(request.question, repo, request.context))
            return
        if not llm.is_configured():
            yield from _template_events(request.question, request.starter, repo, "no_api_key", asked=asked)
            return
        key = agent.AnswerCache.key(request.question, history, request.context, repo, llm.model_name())
        cached = agent.CACHE.get(key)
        if cached is not None:
            for step in cached.steps:
                yield _sse("step", {"label": step.label, "ok": step.ok, "summary": step.summary, "tool": step.tool, "args": step.args})
            yield from _answer_events(cached, cached=True)
            return
        budget = limits.ASK_CHAT_ANSWERS if getattr(http_request.state, "api_key_tier", None) == "demo" else limits.QUESTIONS
        denied = budget.take(limits.visitor(http_request))
        if denied is not None:
            yield from _template_events(request.question, request.starter, repo, "budget" if denied == "daily" else "visitor", asked=asked)
            return

        yield _sse("state", {"state": "thinking"})
        updates: "queue.Queue[tuple[str, Any]]" = queue.Queue()

        def work() -> None:
            try:
                reply = agent.chat(
                    request.question, history, repo, context=request.context,
                    on_step=lambda step: updates.put(("step", step)),
                    spend_call=lambda: limits.ASK_CHAT_MODEL_CALLS.take("all") is None,
                )
                updates.put(("reply", reply))
            except agent.AgentUnavailable as err:
                updates.put(("unavailable", (str(err), err.problem)))
            except Exception:  # Never a 500 mid-stream: the client gets a plain reason.
                logger.warning("Analyst chat failed", exc_info=True)
                updates.put(("unavailable", "model_unavailable"))

        threading.Thread(target=work, daemon=True).start()
        while True:
            kind, value = updates.get()
            if kind == "step":
                yield _sse("step", {"label": value.label, "ok": value.ok, "summary": value.summary, "tool": value.tool, "args": value.args})
            elif kind == "reply":
                if value.source == "model" and not value.incomplete:
                    agent.CACHE.put(key, value)
                yield from _answer_events(value)
                return
            else:
                reason, problem = value if isinstance(value, tuple) else (value, None)
                if reason == "no_api_key":
                    logger.warning("Analyst chat refused: no language model is configured. Set GEMINI_API_KEY.")
                yield from _template_events(request.question, request.starter, repo, reason, problem, asked=asked)
                return

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
