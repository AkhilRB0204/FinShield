// Error tracking for the browser (Sentry). Off unless VITE_SENTRY_DSN is set at build time.
//
// What is sent: the error's type, its stack frames (file, function, line), which of the
// three routes the page was on, and the request id of the last API call, so an error can be
// matched with the server's logs. Nothing else: no error message (it can repeat what was
// typed), no breadcrumbs (they record clicked text and console output), no URL query, no
// transaction, message, merchant, amount or name. scrubEvent rebuilds every event from
// scratch, whatever the SDK put in it.

const ROUTES = ["/transactions", "/check"];

let lastRequestId = null;

export function noteRequestId(id) {
  if (typeof id === "string" && /^[A-Za-z0-9._-]{8,64}$/.test(id)) lastRequestId = id;
}

export function currentRequestId() {
  return lastRequestId;
}

// The route template for a path: one of "/", "/transactions", "/check". Never the path
// itself, which can carry a transaction or case id.
export function routeFor(pathname) {
  const path = typeof pathname === "string" ? pathname : "/";
  return ROUTES.find((r) => path === r || path.startsWith(`${r}/`)) ?? "/";
}

function cleanFilename(name) {
  // Drop any query or hash on a script URL.
  return typeof name === "string" ? name.split(/[?#]/)[0] : undefined;
}

export function scrubEvent(event, pathname = globalThis.location?.pathname, requestId = lastRequestId) {
  const values = event?.exception?.values;
  if (!Array.isArray(values) || values.length === 0) return null; // errors only
  const clean = {
    level: "error",
    exception: {
      values: values.map((v) => ({
        type: String(v?.type ?? "Error"),
        stacktrace: {
          frames: (v?.stacktrace?.frames ?? []).map((f) => ({
            filename: cleanFilename(f.filename),
            function: f.function,
            lineno: f.lineno,
            colno: f.colno,
            in_app: f.in_app,
          })),
        },
      })),
    },
    tags: { endpoint: routeFor(pathname), request_id: requestId ?? "none" },
    transaction: routeFor(pathname),
  };
  for (const key of ["event_id", "timestamp", "platform", "release", "environment", "sdk"]) {
    if (event[key] !== undefined) clean[key] = event[key];
  }
  return clean;
}

export async function initMonitoring(dsn = import.meta.env.VITE_SENTRY_DSN) {
  if (!dsn) return false;
  const Sentry = await import("@sentry/react");
  Sentry.init({
    dsn,
    environment: import.meta.env.MODE,
    // Only uncaught errors are captured. No breadcrumbs, sessions, replay or tracing.
    defaultIntegrations: false,
    integrations: [Sentry.globalHandlersIntegration(), Sentry.dedupeIntegration()],
    sendDefaultPii: false,
    maxBreadcrumbs: 0,
    beforeBreadcrumb: () => null,
    tracesSampleRate: 0,
    beforeSend: (event) => scrubEvent(event),
  });
  return true;
}
