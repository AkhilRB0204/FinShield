import { describe, expect, it } from "vitest";

import { currentRequestId, noteRequestId, routeFor, scrubEvent } from "./monitoring.js";

const RAW = {
  event_id: "abc123",
  timestamp: 1767000000,
  platform: "javascript",
  message: "Your account is suspended, call 555-0142",
  user: { id: "user_009", email: "someone@example.com", ip_address: "203.0.113.9" },
  request: { url: "https://app.example.com/transactions/txn_000123?q=Starbucks", headers: { "X-API-Key": "secret-key-value" } },
  breadcrumbs: [{ category: "ui.click", message: "button 'Analyze $213.77 at Starbucks'" }],
  extra: { text: "Dear customer, verify your identity" },
  contexts: { state: { amount: 213.77, merchant: "Starbucks" } },
  exception: {
    values: [{
      type: "TypeError",
      value: "Cannot read 'Starbucks' of undefined for $213.77",
      stacktrace: { frames: [{ filename: "https://app.example.com/assets/index.js?v=3#x", function: "render", lineno: 10, colno: 4, in_app: true, vars: { amount: 213.77 } }] },
    }],
  },
};

describe("scrubEvent", () => {
  it("keeps only the error type, frames, route and request id", () => {
    const clean = scrubEvent(RAW, "/transactions/txn_000123", "req-12345678");
    expect(clean.exception.values).toEqual([{
      type: "TypeError",
      stacktrace: { frames: [{ filename: "https://app.example.com/assets/index.js", function: "render", lineno: 10, colno: 4, in_app: true }] },
    }]);
    expect(clean.tags).toEqual({ endpoint: "/transactions", request_id: "req-12345678" });
    for (const key of ["message", "user", "request", "breadcrumbs", "extra", "contexts"]) expect(clean).not.toHaveProperty(key);
    const text = JSON.stringify(clean);
    for (const secret of ["Starbucks", "213.77", "suspended", "someone@example.com", "user_009", "secret-key-value", "txn_000123", "verify"]) {
      expect(text).not.toContain(secret);
    }
  });

  it("drops events that are not errors", () => {
    expect(scrubEvent({ message: "hello" }, "/")).toBeNull();
  });
});

describe("routeFor", () => {
  it("maps any path to one of the three routes", () => {
    expect(routeFor("/")).toBe("/");
    expect(routeFor("/check")).toBe("/check");
    expect(routeFor("/transactions/txn_000123")).toBe("/transactions");
    expect(routeFor("/anything-else")).toBe("/");
  });
});

describe("request ids", () => {
  it("remembers only plain tokens", () => {
    noteRequestId("abcdef123456");
    noteRequestId("<script>");
    expect(currentRequestId()).toBe("abcdef123456");
  });
});
