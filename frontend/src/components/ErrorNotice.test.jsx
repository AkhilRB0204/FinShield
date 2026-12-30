import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ApiError } from "../api.js";
import ErrorNotice from "./ErrorNotice.jsx";

afterEach(cleanup);

const http = (status, detail, code = null) => new ApiError("http", `${status}: ${detail}`, { status, detail, code });

function show(error, props = {}) {
  render(<ErrorNotice error={error} subject="The assessment" verb="completed" onRetry={() => {}} {...props} />);
  return screen.getByRole("alert").textContent;
}

describe("ErrorNotice for access problems", () => {
  it("says in plain words that the site's key was refused, with no retry", () => {
    const text = show(http(401, "This endpoint needs a valid API key in the X-API-Key header.", "api_key_rejected"));
    expect(text).toContain("did not accept this site's access key");
    expect(text).toContain("Browsing transactions still works");
    expect(text).not.toMatch(/401|X-API-Key|_/);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("treats any 401 as a refused key, even without a code", () => {
    expect(show(http(401, "Unauthorized"))).toContain("did not accept this site's access key");
  });

  it("says when the service has no keys set up, with no retry", () => {
    const text = show(http(503, "This endpoint needs an API key, and the server has none configured.", "api_keys_unconfigured"));
    expect(text).toContain("has no access keys set up");
    expect(text).not.toMatch(/503|_/);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("keeps the server's reason and a retry for other 503s", () => {
    const text = show(http(503, "Questions are temporarily unavailable."));
    expect(text).toContain("Questions are temporarily unavailable. Try again in a little while.");
    expect(text).not.toContain("access key");
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("has short forms for the compact notice", () => {
    expect(show(http(401, "x", "api_key_rejected"), { compact: true })).toContain(
      "The service did not accept this site's access key.",
    );
    cleanup();
    expect(show(http(503, "x", "api_keys_unconfigured"), { compact: true })).toContain(
      "The service has no access keys set up.",
    );
  });
});

describe("ErrorNotice when the site's proxy is not set up", () => {
  it("says the site's connection is not set up, not that the service refused it", () => {
    const error = new ApiError("http", "503: not set up", {
      status: 503, detail: "not set up", code: "proxy_unconfigured",
    });
    const text = show(error);
    expect(text).toContain("connection to the FinShield service is not set up");
    expect(text).not.toMatch(/did not accept|VITE_|FINSHIELD_|_/);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("keeps the refused-key message for a 401", () => {
    const error = new ApiError("http", "401: x", { status: 401, detail: "x", code: "api_key_rejected" });
    expect(show(error)).toContain("did not accept this site's access key");
  });

  it("names no build setting when the service cannot be reached", () => {
    const text = show(new ApiError("network", "Could not reach the API."));
    expect(text).toContain("Couldn't reach the FinShield service");
    expect(text).not.toMatch(/VITE_|_URL/);
  });
});

describe("the API client", () => {
  it("carries the server's code on the error", async () => {
    const body = JSON.stringify({ detail: "needs a key", code: "api_key_rejected" });
    const original = globalThis.fetch;
    globalThis.fetch = () => Promise.resolve(new Response(body, { status: 401 }));
    try {
      const { analyzeMessage } = await import("../api.js");
      await expect(analyzeMessage("hello")).rejects.toMatchObject({ status: 401, code: "api_key_rejected" });
    } finally {
      globalThis.fetch = original;
    }
  });
});

describe("ErrorNotice for the per-visitor daily cap", () => {
  const message = "Daily demo limit reached for your connection. Try again tomorrow.";

  it("shows the server's sentence exactly, with no retry", () => {
    expect(show(http(429, message, "visitor_daily_limit"))).toBe(message);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("shows it exactly in the compact form too", () => {
    expect(show(http(429, message, "visitor_daily_limit"), { compact: true })).toBe(message);
  });
});
