/**
 * The site's server-side proxy to the FinShield API (a Vercel function).
 *
 * The browser calls `/api/<path>` on the site's own origin; `vercel.json`
 * rewrites that to this function with the path in `__path`. The function
 * forwards only the paths the frontend uses (anything else is a 404), adds the
 * API key, and passes the API's status, JSON body and event streams back
 * unchanged. The key never reaches the browser: it is read here, on the server,
 * from `FINSHIELD_API_KEY`, and the API's address from `FINSHIELD_API_URL`.
 *
 * Per-visitor rate limits on the API still work: the visitor's address goes in
 * `X-FinShield-Visitor-IP`, which the API believes only on a request that also
 * carries a key listed in its `PROXY_API_KEYS` (see `backend/app/limits.py`).
 * Whatever the browser sends in that header, or in `X-API-Key`, is dropped.
 */

const ID = "[A-Za-z0-9_-]{1,100}";

// The frontend's endpoints (src/api.js), by method. Nothing else is forwarded.
export const ALLOWED = {
  GET: [
    "health",
    "reference",
    "users",
    "stats",
    "reviews/stats",
    "transactions",
    `transactions/${ID}`,
    `transactions/${ID}/neighborhood`,
    "cases",
    `cases/${ID}`,
    `customers/${ID}/inbox`,
    "confirmations",
  ],
  POST: [
    "analyze",
    "analyze-message",
    "ask/chat",
    `transactions/${ID}/review`,
    `cases/${ID}/summary`,
    `cases/${ID}/close`,
    `confirmations/${ID}/answer`,
  ],
};

const PATTERNS = Object.fromEntries(
  Object.entries(ALLOWED).map(([method, paths]) => [method, paths.map((p) => new RegExp(`^${p}$`))]),
);

export const PATH_PARAM = "__path";
export const KEY_HEADER = "X-API-Key";
export const VISITOR_HEADER = "X-FinShield-Visitor-IP";

// Request headers passed on from the browser; everything else is dropped.
const REQUEST_HEADERS = ["content-type", "accept"];
// Response headers passed back from the API.
const RESPONSE_HEADERS = ["content-type", "cache-control", "retry-after", "www-authenticate", "x-request-id"];

// Longer than the slowest stream the frontend waits for (150 seconds for a question).
const UPSTREAM_TIMEOUT_MS = 155_000;

function json(status, body) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export function isAllowed(method, path) {
  return (PATTERNS[method] ?? []).some((re) => re.test(path));
}

/**
 * The visitor's address as Vercel's edge saw it. Vercel sets both headers
 * itself and overwrites what the client sent, so they cannot be spoofed.
 */
export function visitorIp(request) {
  const real = request.headers.get("x-real-ip")?.trim();
  if (real) return real;
  const forwarded = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  return forwarded || null;
}

/**
 * Forward one request. `env` and `fetchImpl` are parameters so tests can supply
 * them; `requireKey: false` is for the local dev server, where a backend with no
 * keys still serves reads.
 */
export async function handle(request, { env = process.env, fetchImpl = fetch, requireKey = true } = {}) {
  const url = new URL(request.url);
  const path = (url.searchParams.get(PATH_PARAM) ?? "").replace(/^\/+|\/+$/g, "");
  url.searchParams.delete(PATH_PARAM);
  if (!isAllowed(request.method, path)) return json(404, { detail: "Not found." });

  const base = (env.FINSHIELD_API_URL ?? "").replace(/\/+$/, "");
  const key = env.FINSHIELD_API_KEY ?? "";
  if (!base || (requireKey && !key)) {
    // The names of what is missing go to the function's log, never to the browser.
    console.error(`[proxy] not configured: ${[!base && "FINSHIELD_API_URL", !key && "FINSHIELD_API_KEY"].filter(Boolean).join(", ")}`);
    return json(503, { detail: "This site's connection to the FinShield service is not set up.", code: "proxy_unconfigured" });
  }

  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  if (key) headers.set(KEY_HEADER, key);
  const ip = visitorIp(request);
  if (ip) headers.set(VISITOR_HEADER, ip);

  const query = url.searchParams.toString();
  const target = `${base}/${path}${query ? `?${query}` : ""}`;
  const timeout = AbortSignal.timeout(UPSTREAM_TIMEOUT_MS);
  const signal = request.signal ? AbortSignal.any([request.signal, timeout]) : timeout;

  let upstream;
  try {
    upstream = await fetchImpl(target, {
      method: request.method,
      headers,
      body: request.method === "POST" ? await request.arrayBuffer() : undefined,
      signal,
      redirect: "manual",
    });
  } catch (err) {
    if (timeout.aborted) return json(504, { detail: "The FinShield service did not respond in time." });
    if (request.signal?.aborted) return json(499, { detail: "The request was cancelled." });
    console.error(`[proxy] upstream request failed: ${err?.name ?? "Error"}`);
    return json(502, { detail: "Couldn't reach the FinShield service." });
  }

  const out = new Headers();
  for (const name of RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) out.set(name, value);
  }
  if ((out.get("content-type") ?? "").startsWith("text/event-stream")) {
    out.set("Cache-Control", "no-cache, no-transform");
    out.set("X-Accel-Buffering", "no");
  }
  // The body is passed through as a stream, so server-sent events arrive as they are sent.
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export const GET = (request) => handle(request);
export const POST = (request) => handle(request);
export const PUT = (request) => handle(request);
export const PATCH = (request) => handle(request);
export const DELETE = (request) => handle(request);
export const OPTIONS = (request) => handle(request);
