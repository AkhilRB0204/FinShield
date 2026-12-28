// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { ALLOWED, VISITOR_HEADER, handle, isAllowed } from "../api/proxy.js";

const ENV = { FINSHIELD_API_URL: "https://api.example.test/", FINSHIELD_API_KEY: "server-side-key-for-tests" };

function call(path, { method = "GET", query = "", headers = {}, body, env = ENV, upstream } = {}) {
  const fetchImpl = vi.fn(async () => upstream ?? new Response('{"ok":true}', {
    status: 200, headers: { "Content-Type": "application/json", "X-Request-ID": "req-1" },
  }));
  const url = `https://site.example.test/api/proxy?__path=${encodeURIComponent(path)}${query}`;
  const request = new Request(url, { method, headers, body });
  return handle(request, { env, fetchImpl }).then((response) => ({ response, fetchImpl }));
}

describe("the API proxy", () => {
  it("forwards a GET to the API with its query and passes the status and JSON back", async () => {
    const { response, fetchImpl } = await call("transactions", { query: "&limit=5&flagged_only=true" });
    expect(fetchImpl.mock.calls[0][0]).toBe("https://api.example.test/transactions?limit=5&flagged_only=true");
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true });
    expect(response.headers.get("X-Request-ID")).toBe("req-1");
  });

  it("forwards a POST body unchanged and passes an error status through", async () => {
    const upstream = new Response('{"detail":"bad","code":"x"}', { status: 422, headers: { "Content-Type": "application/json" } });
    const body = JSON.stringify({ text: "hello" });
    const { response, fetchImpl } = await call("analyze-message", {
      method: "POST", query: "&explanation=false", headers: { "Content-Type": "application/json" }, body, upstream,
    });
    const [target, init] = fetchImpl.mock.calls[0];
    expect(target).toBe("https://api.example.test/analyze-message?explanation=false");
    expect(new TextDecoder().decode(init.body)).toBe(body);
    expect(init.headers.get("Content-Type")).toBe("application/json");
    expect(response.status).toBe(422);
    expect(await response.json()).toEqual({ detail: "bad", code: "x" });
  });

  it("adds the server-side key and the visitor's address, replacing whatever the browser sent", async () => {
    const { fetchImpl } = await call("health", {
      headers: {
        "X-API-Key": "browser-key", [VISITOR_HEADER]: "198.51.100.1",
        "x-real-ip": "203.0.113.9", "x-forwarded-for": "203.0.113.9, 10.0.0.1", Cookie: "a=b", Authorization: "x",
      },
    });
    const sent = fetchImpl.mock.calls[0][1].headers;
    expect(sent.get("X-API-Key")).toBe("server-side-key-for-tests");
    expect(sent.get(VISITOR_HEADER)).toBe("203.0.113.9");
    expect(sent.has("Cookie")).toBe(false);
    expect(sent.has("Authorization")).toBe(false);
    expect(sent.has("x-forwarded-for")).toBe(false);
  });

  it("falls back to the first forwarded address", async () => {
    const { fetchImpl } = await call("health", { headers: { "x-forwarded-for": "203.0.113.9, 10.0.0.1" } });
    expect(fetchImpl.mock.calls[0][1].headers.get(VISITOR_HEADER)).toBe("203.0.113.9");
  });

  it("streams server-sent events as they arrive", async () => {
    const encoder = new TextEncoder();
    let push;
    const stream = new ReadableStream({ start(controller) { push = controller; } });
    const upstream = new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    const { response } = await call("ask/chat", { method: "POST", body: "{}", upstream });
    expect(response.headers.get("Content-Type")).toBe("text/event-stream");
    expect(response.headers.get("Cache-Control")).toBe("no-cache, no-transform");
    const reader = response.body.getReader();
    push.enqueue(encoder.encode("event: step\ndata: {}\n\n"));
    // The first event is readable before the stream has ended.
    expect(new TextDecoder().decode((await reader.read()).value)).toBe("event: step\ndata: {}\n\n");
    push.enqueue(encoder.encode("event: done\ndata: {}\n\n"));
    push.close();
    expect(new TextDecoder().decode((await reader.read()).value)).toBe("event: done\ndata: {}\n\n");
    expect((await reader.read()).done).toBe(true);
  });

  it.each([
    ["GET", ""], ["GET", "docs"], ["GET", "openapi.json"], ["GET", "audit/txn_000001"], ["GET", "shadow/summary"],
    ["GET", "transactions/../health"], ["GET", "transactions/a/b/c"], ["GET", "analyze"],
    ["POST", "ask"], ["POST", "health"], ["PUT", "transactions/txn_1/review"], ["DELETE", "cases/case-1"],
    ["GET", "https://evil.example/x"],
  ])("refuses %s %s with 404 and calls nothing", async (method, path) => {
    const { response, fetchImpl } = await call(path, { method, body: method === "GET" ? undefined : "{}" });
    expect(response.status).toBe(404);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("allows every endpoint the frontend uses", () => {
    for (const [method, path] of [
      ["GET", "health"], ["GET", "transactions/txn_000001"], ["GET", "transactions/txn_000001/neighborhood"],
      ["GET", "cases/case-000001"], ["GET", "customers/user_001/inbox"], ["POST", "ask/chat"],
      ["POST", "transactions/txn_000001/review"], ["POST", "confirmations/conf_1/answer"],
    ]) expect(isAllowed(method, path)).toBe(true);
    expect(Object.keys(ALLOWED)).toEqual(["GET", "POST"]);
  });

  it("refuses with 503 and names nothing when it has no key or address", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    for (const env of [{ FINSHIELD_API_URL: ENV.FINSHIELD_API_URL }, { FINSHIELD_API_KEY: ENV.FINSHIELD_API_KEY }]) {
      const { response, fetchImpl } = await call("health", { env });
      expect(response.status).toBe(503);
      const body = await response.json();
      expect(body.code).toBe("proxy_unconfigured");
      expect(JSON.stringify(body)).not.toMatch(/FINSHIELD_|server-side-key/);
      expect(fetchImpl).not.toHaveBeenCalled();
    }
    error.mockRestore();
  });

  it("answers 502 when the API cannot be reached, without the error's text", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const request = new Request("https://site.example.test/api/proxy?__path=health");
    const response = await handle(request, { env: ENV, fetchImpl: () => Promise.reject(new Error("secret detail")) });
    expect(response.status).toBe(502);
    expect(await response.text()).not.toContain("secret detail");
  });
});
