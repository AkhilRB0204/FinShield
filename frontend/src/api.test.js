import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The key is read when the module loads, so each test loads it afresh.
async function loadApi(key) {
  vi.resetModules();
  vi.stubEnv("VITE_API_KEY", key ?? "");
  return import("./api.js");
}

function headersOf(call) {
  return new Headers(call[1].headers ?? {});
}

describe("the demo API key", () => {
  let fetchMock;

  beforeEach(() => {
    vi.spyOn(console, "info").mockImplementation(() => {});
    fetchMock = vi.fn(() => Promise.resolve(new Response("{}", { status: 200 })));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("is sent on every call that needs one", async () => {
    const api = await loadApi("demo-key-for-tests");
    await api.analyzeTransaction({ user_id: "user_001" });
    await api.analyzeMessage("hello");
    await api.askQuestion("How many customers?");
    await api.reviewTransaction("txn_000001", { decision: "confirmed" });
    await api.getTransaction("txn_000001");
    for (const call of fetchMock.mock.calls) {
      expect(headersOf(call).get("X-API-Key")).toBe("demo-key-for-tests");
    }
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it("is not sent on public reads, which then need no preflight", async () => {
    const api = await loadApi("demo-key-for-tests");
    await api.getHealth();
    await api.getStats();
    await api.listUsers();
    await api.listTransactions({ limit: 5 });
    await api.getReviewStats();
    await api.getReference();
    await api.getTransaction("txn_000001", { explanation: false });
    for (const call of fetchMock.mock.calls) {
      expect(headersOf(call).has("X-API-Key")).toBe(false);
    }
  });

  it("is left out when none is configured", async () => {
    const api = await loadApi("");
    await api.analyzeTransaction({ user_id: "user_001" });
    expect(headersOf(fetchMock.mock.calls[0]).has("X-API-Key")).toBe(false);
  });

  it("is never written to the console", async () => {
    const info = vi.spyOn(console, "info");
    await loadApi("demo-key-for-tests");
    for (const args of info.mock.calls) expect(args.join(" ")).not.toContain("demo-key-for-tests");
  });
});
