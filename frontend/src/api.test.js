import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api.js";

function headersOf(call) {
  return new Headers(call[1].headers ?? {});
}

describe("the API client", () => {
  let fetchMock;

  beforeEach(() => {
    fetchMock = vi.fn(() => Promise.resolve(new Response("{}", { status: 200 })));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  async function everyCall() {
    await api.getHealth();
    await api.getStats();
    await api.listUsers();
    await api.listTransactions({ limit: 5 });
    await api.getReviewStats();
    await api.getReference();
    await api.getTransaction("txn_000001", { explanation: false });
    await api.analyzeTransaction({ user_id: "user_001" });
    await api.analyzeMessage("hello");
    await api.reviewTransaction("txn_000001", { decision: "confirmed" });
    await api.getInbox("user_001");
    await api.saveCaseSummary("case-000001", { text: "x" });
    return fetchMock.mock.calls;
  }

  it("calls the site's own origin under /api", async () => {
    for (const [url] of await everyCall()) {
      const parsed = new URL(url);
      expect(parsed.origin).toBe(window.location.origin);
      expect(parsed.pathname.startsWith("/api/")).toBe(true);
    }
  });

  it("never sends an API key, so none can be in the page", async () => {
    for (const call of await everyCall()) {
      expect(headersOf(call).has("X-API-Key")).toBe(false);
      expect(headersOf(call).has("X-FinShield-Visitor-IP")).toBe(false);
    }
  });

  it("streams the analyst chat from the proxy", async () => {
    const events = 'event: answer\ndata: {"text":"hi"}\n\nevent: done\ndata: {}\n\n';
    fetchMock.mockResolvedValueOnce(new Response(events, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    const seen = [];
    await api.streamChat({ question: "hi", history: [] }, { onEvent: (name, data) => seen.push([name, data]) });
    expect(new URL(fetchMock.mock.calls[0][0]).pathname).toBe("/api/ask/chat");
    expect(headersOf(fetchMock.mock.calls[0]).has("X-API-Key")).toBe(false);
    expect(seen).toEqual([["answer", { text: "hi" }], ["done", {}]]);
  });
});
