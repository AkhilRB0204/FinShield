/**
 * FinShield API client. Every endpoint the backend exposes, and nothing else.
 *
 * Every failure throws an `ApiError` whose `kind` says what is known about it,
 * and nothing more:
 * - "timeout": no answer within the request's timeout. Why is not known.
 * - "network": no answer at all: the request never reached a server that
 *   replied (offline, DNS, CORS, the API not running), or no API address is
 *   configured.
 * - "http": the API answered with an error status, or with a body that is not
 *   JSON. Carries `status` and the server's `detail` string.
 *
 * A request the caller aborts rejects with the browser's AbortError, which is
 * not a failure and is not wrapped.
 */

import { noteRequestId } from "./monitoring.js";

const DEV_FALLBACK_URL = "http://localhost:8000";

function resolveBaseUrl() {
  const configured = import.meta.env.VITE_API_URL;
  if (configured) return configured.replace(/\/+$/, "");
  // A production build never guesses a host: requests fail with a "network"
  // error instead, so the shell still renders and shows the problem.
  return import.meta.env.DEV ? DEV_FALLBACK_URL : null;
}

export const API_URL = resolveBaseUrl();

// The demo's API key, set at build time. It is in the page, so it is not a
// secret: it gives this site its own, lower rate limit on the API, and can be
// rotated on its own. Sent only on requests that need it (`auth: true`), so
// plain reads stay simple requests with no CORS preflight.
const API_KEY = import.meta.env.VITE_API_KEY || null;

// Once, on load: the first thing to check when requests fail is where they went.
console.info(`[FinShield] API base URL: ${API_URL ?? "not configured (VITE_API_URL is unset)"}`);

export class ApiError extends Error {
  /**
   * `kind` is "timeout", "network" or "http"; `status` and `detail` are set for "http".
   * `code` is the server's machine-readable reason when it sends one (such as
   * "api_key_rejected"); it is for branching on, never for display.
   */
  constructor(
    kind,
    message,
    { status = null, detail = null, code = null, timeoutSeconds = null, keySent = null, cause } = {},
  ) {
    super(message, { cause });
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
    this.detail = detail;
    this.code = code;
    // For "timeout": how long the request waited.
    this.timeoutSeconds = timeoutSeconds;
    // For "http": whether the request carried this site's key. A 401 without
    // one means the site was built with no key (VITE_API_KEY unset), not that
    // the service refused it. `null` when not known.
    this.keySent = keySent;
    // The address the request went to, or null when none is configured.
    this.baseUrl = API_URL;
  }
}

// FastAPI sends `detail` as a string for HTTPException and as a list of
// {loc, msg} objects for validation errors. Callers always get one string.
function detailToString(detail, fallback) {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map((d) => (d && typeof d.msg === "string" ? d.msg : null)).filter(Boolean);
    if (messages.length) return messages.join("; ");
  }
  return fallback;
}

// --- Requests in flight ---------------------------------------------------------
//
// A free Render instance can take up to a minute to wake, so the shell watches
// how long requests have been outstanding and says so (see `WakingNotice`).

const inFlight = new Set();
const inFlightListeners = new Set();

/** Calls `listener(count)` whenever the number of requests in flight changes. */
export function subscribeInFlight(listener) {
  inFlightListeners.add(listener);
  listener(inFlight.size);
  return () => inFlightListeners.delete(listener);
}

function track(token, active) {
  if (active) inFlight.add(token);
  else inFlight.delete(token);
  for (const listener of inFlightListeners) listener(inFlight.size);
}

// A free Render instance can take most of a minute to wake.
const TIMEOUT_MS = 60_000;

// Cold start: a sleeping instance answers with a network failure (Render's 502
// carries no CORS headers), a 502/503/504, or nothing at all. Reads retry on
// those after these delays, then every 10 seconds, for up to 90 seconds in all.
// Writes never retry, so nothing is ever sent twice.
export const WAKE_RETRY_DELAYS_MS = [3_000, 6_000, 10_000];
const WAKE_RETRY_STEP_MS = 10_000;
export const WAKE_BUDGET_MS = 90_000;

function isWaking(err) {
  return err?.kind === "network" || err?.kind === "timeout" || [502, 503, 504].includes(err?.status);
}

function pause(ms, signal) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
      },
      { once: true },
    );
  });
}

async function sendWithWakeRetry(path, options) {
  const retries = (options.method ?? "GET") === "GET" && API_URL;
  const started = Date.now();
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await send(path, options);
    } catch (err) {
      const delay = WAKE_RETRY_DELAYS_MS[attempt] ?? WAKE_RETRY_STEP_MS;
      if (!retries || !isWaking(err) || options.signal?.aborted || Date.now() - started + delay > WAKE_BUDGET_MS) {
        throw err;
      }
      await pause(delay, options.signal);
    }
  }
}

/**
 * `untracked` leaves a request out of the in-flight count: one that is slow
 * because of the work it asks for, not because the server is waking.
 */
async function request(path, { untracked = false, ...options } = {}) {
  if (untracked) return send(path, options);
  const token = {};
  track(token, true);
  try {
    return await sendWithWakeRetry(path, options);
  } finally {
    track(token, false);
  }
}

/** One signal that aborts when either does, keeping the reason of the one that fired. */
function eitherSignal(a, b) {
  if (typeof AbortSignal.any === "function") return AbortSignal.any([a, b]);
  const controller = new AbortController();
  for (const s of [a, b]) {
    if (s.aborted) controller.abort(s.reason);
    else s.addEventListener("abort", () => controller.abort(s.reason), { once: true });
  }
  return controller.signal;
}

async function send(path, { method = "GET", query, body, signal, auth = false, timeoutMs = TIMEOUT_MS } = {}) {
  if (!API_URL) throw new ApiError("network", "No API address is configured: VITE_API_URL is unset.");
  const url = new URL(API_URL + path);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null) url.searchParams.set(key, String(value));
    }
  }

  // The timeout covers reading the body too, since the same signal does.
  const timeout = AbortSignal.timeout(timeoutMs);
  const combined = signal ? eitherSignal(signal, timeout) : timeout;
  try {
    return await exchange(url, method, body, combined, auth);
  } catch (err) {
    if (timeout.aborted && !signal?.aborted) {
      const timeoutSeconds = timeoutMs / 1000;
      throw new ApiError("timeout", `No response from ${url.origin} within ${timeoutSeconds} seconds.`, {
        timeoutSeconds,
        cause: err,
      });
    }
    throw err;
  }
}

function requestHeaders(body, auth) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (auth && API_KEY) headers["X-API-Key"] = API_KEY;
  return Object.keys(headers).length ? headers : undefined;
}

async function exchange(url, method, body, signal, auth) {
  let response;
  try {
    response = await fetch(url, {
      method,
      signal,
      headers: requestHeaders(body, auth),
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    if (signal.aborted) throw err; // A timeout or the caller's abort; `send` tells them apart.
    throw new ApiError("network", `Could not reach ${url.origin}.`, { cause: err });
  }

  noteRequestId(response.headers?.get?.("X-Request-ID"));

  let payload = null;
  let unreadable = null;
  try {
    payload = await response.json();
  } catch (err) {
    if (signal.aborted) throw err;
    unreadable = err;
  }

  if (!response.ok) {
    const detail = detailToString(payload?.detail, `Request failed with status ${response.status}.`);
    const code = typeof payload?.code === "string" ? payload.code : null;
    const keySent = Boolean(auth && API_KEY);
    throw new ApiError("http", `${response.status}: ${detail}`, { status: response.status, detail, code, keySent });
  }
  if (unreadable) {
    const detail = "The response was not valid JSON.";
    throw new ApiError("http", `${response.status}: ${detail}`, { status: response.status, detail, cause: unreadable });
  }
  return payload;
}

// --- Endpoints ------------------------------------------------------------------

export function getHealth({ signal } = {}) {
  return request("/health", { signal });
}

/** Score a transaction. `explanation: false` skips the plain-English explanation. */
export function analyzeTransaction(transaction, { explanation = true, signal } = {}) {
  return request("/analyze", { method: "POST", body: transaction, query: { explanation }, signal, auth: true });
}

/**
 * Screen a message's raw text with the message rules. Answers in the same shape
 * as `analyzeTransaction`. `explanation: false` skips the explanation.
 */
export function analyzeMessage(text, { explanation = true, signal } = {}) {
  return request("/analyze-message", { method: "POST", body: { text }, query: { explanation }, signal, auth: true });
}

/** Category and city choices for the analyze form. */
export function getReference({ signal } = {}) {
  return request("/reference", { signal });
}

export function listUsers({ signal } = {}) {
  return request("/users", { signal });
}

/** Transactions newest first, or highest risk score first with `order: "risk"`. */
export function listTransactions({ userId, flaggedOnly, limit, order, signal } = {}) {
  return request("/transactions", {
    query: { user_id: userId, flagged_only: flaggedOnly, limit, order },
    signal,
  });
}

/**
 * One transaction with its score breakdown. `explanation: false` skips the
 * explanation. With an explanation, the key lets the model write it; without
 * one, the API uses its template.
 */
export function getTransaction(transactionId, { explanation = true, signal } = {}) {
  return request(`/transactions/${encodeURIComponent(transactionId)}`, {
    query: { explanation },
    signal,
    auth: explanation,
  });
}

export function getStats({ signal } = {}) {
  return request("/stats", { signal });
}

/**
 * Record an analyst's decision on a transaction flagged for review, replacing
 * any earlier one. `decision` is "confirmed" or "false_positive"; `note` is optional.
 */
export function reviewTransaction(transactionId, { decision, note = "" }, { signal } = {}) {
  return request(`/transactions/${encodeURIComponent(transactionId)}/review`, {
    method: "POST",
    body: { decision, note },
    signal,
    auth: true,
  });
}

/** Number reviewed, precision on reviewed flags, and false positives by indicators. */
export function getReviewStats({ signal } = {}) {
  return request("/reviews/stats", { signal });
}

// A question can take several model turns, each with lookups.
const ASK_TIMEOUT_MS = 150_000;

/** Answer a question about the dataset from lookups only. */
/**
 * The analyst chat (`POST /ask/chat`), as server-sent events. Calls
 * `onEvent(name, data)` for each event as it arrives (`state`, `step`,
 * `answer`, `suggestions`, `done`, `unavailable`) and resolves when the stream
 * ends. A refused request (no key, bad input) rejects with an `ApiError` like
 * any other call. Streams never retry: a question may already have spent budget.
 *
 * `body` is `{ question, history, context?, starter? }`.
 */
export async function streamChat(body, { signal, onEvent }) {
  if (!API_URL) throw new ApiError("network", "No API address is configured: VITE_API_URL is unset.");
  const url = new URL(API_URL + "/ask/chat");
  const timeout = AbortSignal.timeout(ASK_TIMEOUT_MS);
  const combined = signal ? eitherSignal(signal, timeout) : timeout;
  let response;
  try {
    response = await fetch(url, {
      method: "POST",
      signal: combined,
      headers: { ...requestHeaders(body, true), Accept: "text/event-stream" },
      body: JSON.stringify(body),
    });
  } catch (err) {
    if (combined.aborted) {
      if (timeout.aborted && !signal?.aborted) {
        throw new ApiError("timeout", `No response from ${url.origin} within ${ASK_TIMEOUT_MS / 1000} seconds.`, {
          timeoutSeconds: ASK_TIMEOUT_MS / 1000,
          cause: err,
        });
      }
      throw err;
    }
    throw new ApiError("network", `Could not reach ${url.origin}.`, { cause: err });
  }
  noteRequestId(response.headers?.get?.("X-Request-ID"));

  if (!response.ok) {
    let payload = null;
    try {
      payload = await response.json();
    } catch {
      // A refusal without a JSON body is reported by its status alone.
    }
    const detail = detailToString(payload?.detail, `Request failed with status ${response.status}.`);
    const code = typeof payload?.code === "string" ? payload.code : null;
    throw new ApiError("http", `${response.status}: ${detail}`, {
      status: response.status,
      detail,
      code,
      keySent: Boolean(API_KEY),
    });
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let name = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) name = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) onEvent(name, JSON.parse(data));
    }
  }
}

export function askQuestion(question, { signal } = {}) {
  return request("/ask", {
    method: "POST",
    body: { question },
    signal,
    timeoutMs: ASK_TIMEOUT_MS,
    untracked: true,
    auth: true,
  });
}

// --- Cases ----------------------------------------------------------------------

/** Cases, most recent activity first. `status` is an enum value, such as "open". */
export function listCases({ status, signal } = {}) {
  return request("/cases", { query: { status }, signal });
}

/** One case: its timeline, the customer's normal profile, reviews and summary. */
/** The accounts around a transaction in the 7 days before it (read-only, changes no score). */
export function getNeighborhood(transactionId, { signal } = {}) {
  return request(`/transactions/${encodeURIComponent(transactionId)}/neighborhood`, { signal });
}

export function getCase(caseId, { signal } = {}) {
  return request(`/cases/${encodeURIComponent(caseId)}`, { signal });
}

/**
 * Draft, edit or approve the case summary. `{}` drafts one; `{ text }` saves an
 * analyst's edit; `approve: true` approves the result. Never sent anywhere.
 */
export function saveCaseSummary(caseId, { text, approve = false } = {}, { signal } = {}) {
  const body = text === undefined ? { approve } : { text, approve };
  return request(`/cases/${encodeURIComponent(caseId)}/summary`, { method: "POST", body, signal, auth: true });
}

/** Close a case. `decision` is "closed_fraud" or "closed_legitimate". */
export function closeCase(caseId, { decision, note = "" }, { signal } = {}) {
  return request(`/cases/${encodeURIComponent(caseId)}/close`, {
    method: "POST",
    body: { decision, note },
    signal,
    auth: true,
  });
}

// --- Simulated customer confirmations ---------------------------------------------

/**
 * A customer's simulated inbox: pending confirmations with their answer tokens,
 * and past ones. Needs the site's key, because it hands out tokens.
 */
export function getInbox(userId, { signal } = {}) {
  return request(`/customers/${encodeURIComponent(userId)}/inbox`, { signal, auth: true });
}

/** Confirmations for analysts, newest first. `followUp: true` keeps those needing one. */
export function listConfirmations({ followUp, signal } = {}) {
  return request("/confirmations", { query: { follow_up: followUp || undefined }, signal });
}

/** Answer a confirmation once. `answer` is "yes" or "no". */
export function answerConfirmation(confirmationId, { userId, token, answer }, { signal } = {}) {
  return request(`/confirmations/${encodeURIComponent(confirmationId)}/answer`, {
    method: "POST",
    body: { user_id: userId, token, answer },
    signal,
    auth: true,
  });
}
