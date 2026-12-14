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
