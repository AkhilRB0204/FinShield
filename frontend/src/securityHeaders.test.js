// @vitest-environment node
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const config = JSON.parse(readFileSync(new URL("../vercel.json", import.meta.url), "utf8"));
const headers = Object.fromEntries(
  config.headers.find((h) => h.source === "/(.*)").headers.map(({ key, value }) => [key, value]),
);
const csp = Object.fromEntries(
  headers["Content-Security-Policy"].split(";").map((d) => {
    const [name, ...values] = d.trim().split(/\s+/);
    return [name, values];
  }),
);

describe("the site's security headers", () => {
  it("sets a CSP with no inline or remote scripts", () => {
    expect(csp["default-src"]).toEqual(["'self'"]);
    expect(csp["script-src"]).toEqual(["'self'"]);
    expect(csp["object-src"]).toEqual(["'none'"]);
    expect(csp["frame-ancestors"]).toEqual(["'none'"]);
    expect(csp["base-uri"]).toEqual(["'none'"]);
  });

  it("lets the page talk only to its own origin and, at most, one exact error-reporting host", () => {
    // The API is reached through the site's own proxy (/api), so no API host is listed.
    // Error tracking (src/monitoring.js) needs the Sentry ingest host from the project's DSN,
    // named exactly: never a wildcard.
    const [self, ...rest] = csp["connect-src"];
    expect(self).toBe("'self'");
    expect(rest.join(" ")).not.toContain("onrender.com");
    expect(rest.length).toBeLessThanOrEqual(1);
    for (const host of rest) expect(host).toMatch(/^https:\/\/o\d+\.ingest\.(?:[a-z]{2}\.)?sentry\.io$/);
    for (const source of Object.values(csp).flat()) expect(source).not.toContain("*");
  });

  it("sets the other headers", () => {
    expect(headers["X-Content-Type-Options"]).toBe("nosniff");
    expect(headers["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
    expect(headers["X-Frame-Options"]).toBe("DENY");
    expect(headers["Strict-Transport-Security"]).toMatch(/^max-age=\d{8,}/);
  });

  it("sends /api to the proxy function and every other path to the app", () => {
    const [api, app] = config.rewrites;
    expect(api).toEqual({ source: "/api/:path*", destination: "/api/proxy?__path=:path*" });
    expect(new RegExp(`^${app.source}$`).test("/api/health")).toBe(false);
    expect(new RegExp(`^${app.source}$`).test("/transactions")).toBe(true);
  });
});
