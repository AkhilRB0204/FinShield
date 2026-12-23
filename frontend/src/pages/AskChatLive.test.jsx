import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", () => ({ streamChat: vi.fn() }));

import { streamChat } from "../api.js";
import AskChat, { historyOf } from "./AskChat.jsx";

const WITHHELD = "The answer was withheld. It cited Transaction 000002, which the lookups didn't return.";
const SETUP = "The AI analyst isn't set up on this server, so it can't answer free-form questions.";
const NOT_ANSWERED = "Not answered: this question needs the AI analyst.";

let scripts = [];
beforeEach(() => {
  scripts = [];
  streamChat.mockReset();
  streamChat.mockImplementation(async (body, { onEvent }) => {
    for (const [name, data] of scripts.shift()) onEvent(name, data);
  });
});
afterEach(cleanup);

const done = (source) => ["done", { source, incomplete: false, review_link: null, cited: [], cached: false, model: null }];
const step = { label: "Looked up Transaction 003360", ok: true, summary: "Scored 100.0.", tool: "get_transaction", args: { transaction_id: "003360" } };

async function ask(question) {
  fireEvent.change(screen.getByLabelText("Ask the FinShield analyst"), { target: { value: question } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  });
}

function renderChat() {
  return render(
    <MemoryRouter>
      <AskChat />
    </MemoryRouter>,
  );
}

describe("a withheld answer", () => {
  it("shows one plain reason in that answer, not the setup notice", async () => {
    scripts.push([
      ["state", { state: "thinking" }],
      ["step", step],
      ["unavailable", { reason: "model_rejected", message: WITHHELD }],
      done(null),
    ]);
    renderChat();
    await ask("Anything like 003360?");
    expect(screen.getAllByText(WITHHELD)).toHaveLength(1);
    expect(screen.getByText(WITHHELD).closest(".chat-thread")).toBeTruthy();
    expect(screen.queryByText(NOT_ANSWERED)).toBeNull();
    expect(screen.queryByRole("status", { name: SETUP })).toBeNull();
    expect(document.querySelector(".chat-notice")).toBeNull();
  });

  it("says 'Not answered' only when no model is configured", async () => {
    scripts.push([["unavailable", { reason: "no_api_key", message: SETUP }], done(null)]);
    scripts.push([["unavailable", { reason: "model_unavailable", message: "The AI analyst couldn't be reached just now." }], done(null)]);
    renderChat();
    await ask("Who is riskiest?");
    await ask("And now?");
    expect(screen.getAllByText(NOT_ANSWERED)).toHaveLength(1);
    expect(screen.getByText("The AI analyst couldn't be reached just now.")).toBeTruthy();
  });
});

describe("history sent with a follow-up", () => {
  it("keeps questions and answers alternating, with each answer's lookups", async () => {
    scripts.push(
      [["step", step], ["unavailable", { reason: "model_rejected", message: WITHHELD }], done(null)],
      [["state", { state: "answering" }], ["answer", { type: "text", text: "Fine." }], done("model")],
    );
    renderChat();
    await ask("Compare 003360 with normal spending");
    await ask("Which indicators fire most often?");
    const { history } = streamChat.mock.calls[1][0];
    expect(history.map((t) => t.role)).toEqual(["user", "assistant"]);
    expect(history[1].text).toBe("(No answer was shown for that question.)");
    expect(history[1].lookups).toEqual([{ tool: "get_transaction", args: { transaction_id: "003360" } }]);
  });

  it("sends only lookups that succeeded", () => {
    const turns = [
      { role: "user", text: "q" },
      { role: "assistant", segments: [], steps: [step, { ...step, ok: false, tool: "get_case", args: {} }] },
    ];
    expect(historyOf(turns)[1].lookups).toEqual([{ tool: "get_transaction", args: { transaction_id: "003360" } }]);
  });
});
