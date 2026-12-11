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

  it("lets the page talk to the FinShield API and nothing else", () => {
    expect(csp["connect-src"]).toEqual(["'self'", "https://finshield-api-av4h.onrender.com"]);
    for (const source of Object.values(csp).flat()) expect(source).not.toContain("*");
  });

  it("sets the other headers", () => {
    expect(headers["X-Content-Type-Options"]).toBe("nosniff");
    expect(headers["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
    expect(headers["X-Frame-Options"]).toBe("DENY");
    expect(headers["Strict-Transport-Security"]).toMatch(/^max-age=\d{8,}/);
  });

  it("allows the API address the production build is configured with", () => {
    const env = readFileSync(new URL("../.env.production", import.meta.url), "utf8");
    const url = env.match(/^VITE_API_URL=(.+)$/m)[1].trim();
    expect(csp["connect-src"]).toContain(new URL(url).origin);
  });
});
