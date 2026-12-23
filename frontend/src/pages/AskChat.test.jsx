import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", () => ({ streamChat: vi.fn() }));

import { streamChat } from "../api.js";
import AskChat, { RULES_ENGINE_LABEL, STARTERS } from "./AskChat.jsx";

// Plays a list of [event, data] pairs; `gate` pauses before the answer when given.
function plays(events, gate) {
  streamChat.mockImplementation(async (body, { onEvent }) => {
    for (const [name, data] of events) {
      if (gate && name === "state" && data.state === "answering") await gate;
      onEvent(name, data);
    }
  });
}

const ANSWER = [
  ["state", { state: "thinking" }],
  ["step", { label: "Explained the score of Transaction 005503", ok: true }],
  ["step", { label: "Checked the history of Customer 009", ok: true }],
  ["state", { state: "answering" }],
  ["answer", { type: "text", text: "It scored highest " }],
  ["answer", { type: "ref", kind: "transaction", id: "txn_005503", label: "Transaction 005503" }],
  ["answer", { type: "text", text: " in " }],
  ["answer", { type: "ref", kind: "case", id: "case-005503", label: "Case 005503" }],
  ["answer", { type: "text", text: " for " }],
  ["answer", { type: "ref", kind: "customer", id: "user_009", label: "Customer 009" }],
  ["answer", { type: "text", text: "." }],
  ["suggestions", { suggestions: ["Why was Transaction 005503 flagged?"] }],
  ["done", { source: "model", incomplete: false, review_link: null, cited: ["txn_005503"], cached: false }],
];

function renderChat(props) {
  return render(
    <MemoryRouter>
      <AskChat {...props} />
    </MemoryRouter>,
  );
}

const headerState = () => document.querySelector(".chat-header svg").getAttribute("data-state");

async function askFirstStarter() {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: STARTERS[0].question }));
  });
}

// Braces matter: a function returned from beforeEach runs as a teardown.
beforeEach(() => {
  streamChat.mockReset();
});
afterEach(cleanup);

describe("AskChat", () => {
  it("shows the name, its one line, and four starters when empty", () => {
    renderChat();
    expect(screen.getByRole("heading", { name: "FinShield analyst" })).toBeTruthy();
    expect(screen.getByText("Explains flags and investigates transactions. It can't change scores or decisions.")).toBeTruthy();
    for (const s of STARTERS) expect(screen.getByRole("button", { name: s.question })).toBeTruthy();
    expect(headerState()).toBe("idle");
  });

  it("moves the avatar through thinking and answering, then back to idle", async () => {
    let release;
    const gate = new Promise((resolve) => (release = resolve));
    plays(ANSWER, gate);
    renderChat();
    await askFirstStarter();
    await waitFor(() => expect(headerState()).toBe("thinking"));
    expect(screen.getByRole("status").textContent).toContain("Checked the history of Customer 009");
    await act(async () => release());
    await waitFor(() => expect(headerState()).toBe("idle"));
  });

  it("sends the starter id, so the server can fall back to the rules engine", async () => {
    plays(ANSWER);
    renderChat();
    await askFirstStarter();
    expect(streamChat.mock.calls[0][0]).toMatchObject({ question: STARTERS[0].question, starter: "top_flagged", history: [] });
  });

  it("links transaction and case ids, and leaves customers as text", async () => {
    plays(ANSWER);
    renderChat();
    await askFirstStarter();
    await screen.findByText("Transaction 005503", { selector: "a" });
    expect(screen.getByRole("link", { name: "Transaction 005503" }).getAttribute("href")).toBe("/txn/txn_005503");
    expect(screen.getByRole("link", { name: "Case 005503" }).getAttribute("href")).toBe("/transactions?case=case-005503");
    expect(screen.queryByRole("link", { name: "Customer 009" })).toBeNull();
    expect(screen.queryByText(/txn_005503|user_009/)).toBeNull();
  });

  it("keeps the step trail collapsed until opened", async () => {
    plays(ANSWER);
    renderChat();
    await askFirstStarter();
    const toggle = await screen.findByRole("button", { name: "How I found this (2 steps)" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Explained the score of Transaction 005503").closest("[inert]")).toBeTruthy();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("Explained the score of Transaction 005503").closest("[inert]")).toBeNull();
  });

  it("sends the conversation so far with a follow-up, citations as ids", async () => {
    plays(ANSWER);
    renderChat();
    await askFirstStarter();
    await act(async () => {
      fireEvent.click(await screen.findByRole("button", { name: "Why was Transaction 005503 flagged?" }));
    });
    const { history } = streamChat.mock.calls[1][0];
    expect(history[0]).toEqual({ role: "user", text: STARTERS[0].question });
    expect(history[1].text).toContain("[txn_005503]");
  });

  it("says why the model is unavailable and labels the rules-engine answer", async () => {
    plays([
      ["unavailable", { reason: "budget", message: "Demo limit reached for today. The AI analyst will be back tomorrow." }],
      ["step", { label: "Listed cases: Open", ok: true }],
      ["state", { state: "answering" }],
      ["answer", { type: "text", text: "8 cases are open." }],
      ["suggestions", { suggestions: [] }],
      ["done", { source: "rules_engine", incomplete: false, review_link: null, cited: [], cached: false }],
    ]);
    renderChat();
    await askFirstStarter();
    expect(await screen.findByText(/Demo limit reached for today/)).toBeTruthy();
    expect(screen.getByText(RULES_ENGINE_LABEL)).toBeTruthy();
    expect(screen.getByText("8 cases are open.")).toBeTruthy();
    expect(headerState()).toBe("unavailable");
  });

  it("shows no answer at all for a free-form question the model cannot take", async () => {
    plays([
      ["unavailable", { reason: "no_api_key", message: "The AI analyst isn't set up on this server." }],
      ["done", { source: null, incomplete: false, review_link: null, cited: [], cached: false }],
    ]);
    renderChat();
    fireEvent.change(screen.getByLabelText("Ask the FinShield analyst"), { target: { value: "Who is riskiest?" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    });
    expect(await screen.findByText("The AI analyst isn't set up on this server.")).toBeTruthy();
    expect(screen.queryByText(RULES_ENGINE_LABEL)).toBeNull();
    expect(document.querySelector(".chat-answer-text")).toBeNull();
  });

  it("links a request to act to the review screen", async () => {
    plays([
      ["state", { state: "answering" }],
      ["answer", { type: "text", text: "I can't change scores or decisions." }],
      ["suggestions", { suggestions: [] }],
      ["done", { source: "fixed", incomplete: false, review_link: "/txn/txn_005503", cited: [], cached: false }],
    ]);
    renderChat({ about: "txn_005503" });
    expect(screen.getByRole("link", { name: "Transaction 005503" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Ask the FinShield analyst"), { target: { value: "Mark this as fraud" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    });
    expect((await screen.findByRole("link", { name: "Open the review screen" })).getAttribute("href")).toBe("/txn/txn_005503");
    expect(streamChat.mock.calls[0][0].context).toBe("txn_005503");
  });

  it("clears the conversation", async () => {
    plays(ANSWER);
    renderChat();
    await askFirstStarter();
    fireEvent.click(await screen.findByRole("button", { name: "Clear conversation" }));
    expect(screen.getByRole("button", { name: STARTERS[0].question })).toBeTruthy();
  });
});
