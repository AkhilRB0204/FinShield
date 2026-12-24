import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";

import { streamChat } from "../api.js";
import Avatar from "../components/Avatar.jsx";
import Disclosure from "../components/Disclosure.jsx";
import ErrorNotice from "../components/ErrorNotice.jsx";
import PrivacyNotice, { HiddenNote } from "../components/PrivacyNotice.jsx";

/**
 * The FinShield analyst: a multi-turn chat that investigates with read-only
 * lookups and shows its work. It never decides anything.
 *
 * The answer arrives only after the server has checked it (citations, writing
 * rules, leaks), then streams in pieces. Everything it says is rendered as
 * text and links; nothing is rendered as HTML.
 */

// Ids and wording match `agent.STARTERS` on the server, which answers these
// from the rules engine when the model is unavailable.
export const STARTERS = [
  { id: "top_flagged", question: "Why was the highest-scoring transaction flagged?" },
  { id: "open_cases", question: "Which customers have open cases?" },
  {
    id: "below_review",
    question: "What would it take for the highest-scoring transaction in the newest open case to drop below review?",
  },
  { id: "dashboard", question: "How many transactions are flagged for review, and which indicators fire most?" },
];

// Turns of history sent with each question (the server keeps the last ten).
const HISTORY_TURNS = 10;
const CONTEXT = /^(?:txn_\d{1,12}|case-\d{1,12})$/;

export const RULES_ENGINE_LABEL = "From the rules engine, not the AI";

/** The avatar state for a turn, or for the page from its last turn. */
export function avatarState(turn) {
  if (!turn || turn.role !== "assistant") return "idle";
  if (turn.status === "thinking") return "thinking";
  if (turn.status === "answering") return "answering";
  if (turn.unavailable) return "unavailable";
  return "idle";
}

function refHref(segment) {
  if (segment.kind === "transaction") return `/txn/${encodeURIComponent(segment.id)}`;
  if (segment.kind === "case") return `/transactions?case=${encodeURIComponent(segment.id)}`;
  return null;
}

/** The answer as text and links. A customer reference has no page, so it stays text. */
export function AnswerText({ segments }) {
  return (
    <p className="chat-answer-text">
      {segments.map((segment, i) => {
        if (segment.type === "text") return <span key={i}>{segment.text}</span>;
        const href = refHref(segment);
        return href ? (
          <Link key={i} to={href} className="chat-ref">
            {segment.label}
          </Link>
        ) : (
          <span key={i} className="chat-ref-plain">
            {segment.label}
          </span>
        );
      })}
    </p>
  );
}

/** The steps behind an answer, collapsed by default. */
export function StepTrail({ steps }) {
  if (steps.length === 0) return null;
  return (
    <Disclosure className="chat-trail" summary={`How I found this (${steps.length} ${steps.length === 1 ? "step" : "steps"})`}>
      <ol className="chat-steps">
        {steps.map((step, i) => (
          <li key={i} className={step.ok ? undefined : "chat-step-failed"}>
            {step.summary ? (
              <Disclosure className="chat-step" summary={step.ok ? step.label : `${step.label} (no result)`}>
                <p className="chat-step-summary">{step.summary}</p>
              </Disclosure>
            ) : (
              <span className="chat-step-label">
                {step.label}
                {!step.ok && <span className="chat-step-note"> (no result)</span>}
              </span>
            )}
          </li>
        ))}
      </ol>
    </Disclosure>
  );
}

/**
 * The notice shown once, above the conversation: the latest reason the AI
 * analyst could not answer, until an answer from the model arrives after it.
 */
// Reasons shown once, above the conversation: the AI is not set up, or today's
// demo limit is spent. Anything else (a withheld answer, a failed call) is
// about one answer and is shown in that answer.
const PAGE_REASONS = new Set(["no_api_key", "budget"]);

export function noticeOf(turns) {
  let notice = null;
  for (const turn of turns) {
    if (turn.role !== "assistant") continue;
    if (turn.unavailable && PAGE_REASONS.has(turn.unavailable.reason)) notice = turn.unavailable;
    else if (turn.source === "model") notice = null;
  }
  return notice;
}

/** What the model sees of earlier turns: plain text, with citations as written. */
export function historyOf(turns) {
  // Every turn is sent, so questions and answers alternate; a withheld answer is
  // a placeholder. An answer's lookups go with it, for the server to re-run.
  return turns.slice(-HISTORY_TURNS).map((t) =>
    t.role === "user"
      ? { role: "user", text: t.text }
      : {
          role: "assistant",
          text:
            t.segments.map((s) => (s.type === "text" ? s.text : `[${s.id}]`)).join("") ||
            "(No answer was shown for that question.)",
          lookups: t.steps.filter((s) => s.ok && s.tool).map((s) => ({ tool: s.tool, args: s.args ?? {} })),
        },
  );
}

export default function AskChat({ about = null }) {
  const context = about && CONTEXT.test(about) ? about : null;
  const [turns, setTurns] = useState([]);
  const [draft, setDraft] = useState("");
  const busy = turns.some((t) => t.role === "assistant" && (t.status === "thinking" || t.status === "answering"));
  const controller = useRef(null);
  const endRef = useRef(null);
  const id = useId();

  useEffect(() => () => controller.current?.abort(), []);

  const update = (index, change) =>
    setTurns((current) => current.map((t, i) => (i === index ? { ...t, ...change(t) } : t)));

  const ask = async (question, starter = null) => {
    const text = question.trim();
    if (!text || busy) return;
    setDraft("");
    const history = historyOf(turns);
    const index = turns.length + 1;
    setTurns((current) => [
      ...current,
      { role: "user", text },
      { role: "assistant", status: "thinking", steps: [], segments: [], suggestions: [], source: null },
    ]);
    controller.current?.abort();
    controller.current = new AbortController();
    try {
      await streamChat(
        { question: text, history, ...(context && { context }), ...(starter && { starter }) },
        {
          signal: controller.current.signal,
          onEvent: (name, data) => {
            if (name === "state") update(index, () => ({ status: data.state }));
            else if (name === "step") update(index, (t) => ({ steps: [...t.steps, data] }));
            else if (name === "answer") update(index, (t) => ({ status: "answering", segments: [...t.segments, data] }));
            else if (name === "suggestions") update(index, () => ({ suggestions: data.suggestions }));
            else if (name === "unavailable") update(index, () => ({ unavailable: data }));
            else if (name === "done")
              update(index, () => ({
                status: "done",
                source: data.source,
                incomplete: data.incomplete,
                reviewLink: data.review_link,
                hidden: Boolean(data.personal_details_hidden),
              }));
          },
        },
      );
      update(index, (t) => (t.status === "done" ? {} : { status: "done" }));
    } catch (error) {
      if (error?.name === "AbortError") return;
      update(index, () => ({ status: "done", error }));
    }
    endRef.current?.scrollIntoView?.({ block: "nearest" });
  };

  const clear = () => {
    controller.current?.abort();
    setTurns([]);
  };

  const last = turns[turns.length - 1];
  const notice = noticeOf(turns);
  const pageState = busy ? avatarState(last) : notice ? "unavailable" : "idle";

  return (
    <section className="chat" aria-label="Conversation with the FinShield analyst">
      <header className="chat-header">
        <Avatar state={pageState} size={48} decorative={false} />
        <div>
          <h1 className="chat-name">FinShield analyst</h1>
          <p className="chat-tagline">
            Explains flags and investigates transactions. It can't change scores or decisions.
          </p>
        </div>
        {turns.length > 0 && (
          <button type="button" className="button-text chat-clear" onClick={clear}>
            Clear conversation
          </button>
        )}
      </header>

      {notice && (
        <p className="chat-notice" role="status">
          {notice.message}
        </p>
      )}

      {context && (
        <p className="chat-context">
          Asking about{" "}
          <Link to={context.startsWith("txn_") ? `/txn/${context}` : `/transactions?case=${context}`}>
            {contextLabel(context)}
          </Link>
          .
        </p>
      )}

      {turns.length === 0 ? (
        <div className="chat-empty">
          <p className="lede">
            Ask why something was flagged, how it compares to the customer's usual behaviour, or what a change would do
            to its score. Every answer lists the lookups behind it.
          </p>
          <div className="chat-starters" role="group" aria-label="Starter questions">
            {(context ? contextStarters(context) : STARTERS).map((s) => (
              <button key={s.question} type="button" className="button-secondary" onClick={() => ask(s.question, s.id)}>
                {s.question}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <ol className="chat-thread" aria-live="polite">
          {turns.map((turn, i) =>
            turn.role === "user" ? (
              <li key={i} className="chat-turn chat-turn-user">
                <p className="visually-hidden">You asked:</p>
                <p className="chat-question">{turn.text}</p>
              </li>
            ) : (
              <AssistantTurn key={i} turn={turn} onAsk={ask} busy={busy} />
            ),
          )}
        </ol>
      )}
      <div ref={endRef} />

      <form
        className="chat-composer"
        onSubmit={(event) => {
          event.preventDefault();
          ask(draft);
        }}
      >
        <PrivacyNotice />
        <label className="visually-hidden" htmlFor={`${id}-q`}>
          Ask the FinShield analyst
        </label>
        <textarea
          id={`${id}-q`}
          className="control-textarea chat-input"
          rows={2}
          maxLength={4000}
          placeholder="Ask about a transaction, a customer or a case"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              ask(draft);
            }
          }}
        />
        <button type="submit" className="button-primary" disabled={!draft.trim() || busy}>
          Ask
        </button>
      </form>
      <p className="chat-hint">Enter asks; Shift and Enter adds a line.</p>
    </section>
  );
}

function contextLabel(context) {
  const number = context.split(/[_-]/)[1];
  return context.startsWith("txn_") ? `Transaction ${number}` : `Case ${number}`;
}

function contextStarters(context) {
  const label = contextLabel(context);
  if (context.startsWith("txn_")) {
    return [
      { id: null, question: `Why was ${label} flagged?` },
      { id: null, question: `Compare ${label} to the customer's usual spending` },
      { id: null, question: `What would it take for ${label} to drop below review?` },
    ];
  }
  return [
    { id: null, question: `What is in ${label}?` },
    { id: null, question: `Which transaction in ${label} scored highest?` },
  ];
}

function AssistantTurn({ turn, onAsk, busy }) {
  const thinking = turn.status === "thinking";
  const latest = turn.steps[turn.steps.length - 1];
  return (
    <li className="chat-turn chat-turn-assistant">
      <Avatar state={avatarState(turn)} size={32} />
      <div className="chat-body">
        <p className="visually-hidden">The analyst answered:</p>
        {turn.unavailable && !PAGE_REASONS.has(turn.unavailable.reason) && (
          <p className="chat-withheld">{turn.unavailable.message}</p>
        )}
        {turn.unavailable?.reason === "no_api_key" &&
          turn.status === "done" &&
          turn.segments.length === 0 &&
          !turn.error && <p className="chat-unavailable">Not answered: this question needs the AI analyst.</p>}
        {turn.error && <ErrorNotice error={turn.error} subject="The answer" verb="written" />}
        {thinking && (
          <p className="chat-working" role="status">
            {latest ? `${latest.label}…` : "Looking into it…"}
          </p>
        )}
        {turn.segments.length > 0 && (
          <>
            {turn.source === "rules_engine" && <p className="chat-source">{RULES_ENGINE_LABEL}</p>}
            <AnswerText segments={turn.segments} />
            {turn.hidden && <HiddenNote />}
          </>
        )}
        {turn.reviewLink && (
          <p>
            <Link to={turn.reviewLink} className="button-secondary">
              Open the review screen
            </Link>
          </p>
        )}
        {!thinking && <StepTrail steps={turn.steps} />}
        {turn.status === "done" && turn.suggestions.length > 0 && (
          <div className="chat-suggestions" role="group" aria-label="Suggested follow-ups">
            {turn.suggestions.map((s) => (
              <button
                key={s}
                type="button"
                className="chip"
                disabled={busy}
                onClick={() => onAsk(s, STARTERS.find((starter) => starter.question === s)?.id ?? null)}
              >
                {s}
              </button>
            ))}
          </div>
        )}
      </div>
    </li>
  );
}
