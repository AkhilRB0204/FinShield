import "./ErrorNotice.css";

/**
 * The one way a failed request is shown. `subject` and `verb` complete
 * "… could not be loaded" ("The transactions", "loaded").
 *
 * Each message says only what the error establishes. A timeout means no
 * answer arrived in time, not that the service was asleep; a network failure
 * means no server answered at the configured address, not why. Never name a
 * cause the error does not carry.
 *
 * `compact` renders one line and a retry button, for narrow places such as the
 * 220px rail.
 */
// The per-visitor daily cap (`VISITOR_DAILY_LIMIT_CODE` in backend/app/main.py).
const VISITOR_DAILY_LIMIT = "visitor_daily_limit";

export default function ErrorNotice({ error, subject, verb = "loaded", onRetry, compact = false }) {
  // The per-visitor daily cap: the server's own sentence, exactly as written,
  // with no retry, since trying again cannot help until tomorrow.
  if (error?.code === VISITOR_DAILY_LIMIT) {
    return (
      <div className={compact ? "error-notice error-notice-compact" : "error-notice"} role="alert">
        <p>{error.detail}</p>
      </div>
    );
  }

  // Trying again cannot fix a key the service refuses, a service with no keys, or
  // a site whose proxy is not set up.
  const retry = onRetry && !accessProblem(error) && (
    <button type="button" className="button-secondary" onClick={onRetry}>
      Try again
    </button>
  );

  if (compact) {
    return (
      <div className="error-notice error-notice-compact" role="alert">
        <p>
          <span className="visually-hidden">{subject} could not be {verb}. </span>
          {shortMessage(error)}
        </p>
        {retry}
      </div>
    );
  }

  return (
    <div className="error-notice" role="alert">
      <p>
        {subject} could not be {verb}. {fullMessage(error)}
      </p>
      {retry}
    </div>
  );
}

function fullMessage(error) {
  switch (error?.kind) {
    case "timeout":
      return (
        `The API did not respond within ${error.timeoutSeconds ?? 60} seconds. If it is hosted on ` +
        "Render's free tier, it may have been asleep: an idle instance sleeps after 15 minutes " +
        "and can take up to a minute to wake. Try again shortly."
      );
    case "network":
      return "Couldn't reach the FinShield service. Check your connection and try again.";
    case "http":
      switch (accessProblem(error)) {
        case "missing":
          return (
            "This site's connection to the FinShield service is not set up, so nothing can be loaded or " +
            "scored for now. If you run this site, set the service's address and access key in the site's " +
            "server-side settings where it is hosted, then redeploy the site."
          );
        case "rejected":
          return (
            "The FinShield service did not accept this site's access key, so this action is switched off " +
            "for now. Browsing transactions still works. If you run this site, check that its demo key " +
            "matches one the service accepts, then redeploy the site."
          );
        case "unconfigured":
          return (
            "The FinShield service has no access keys set up, so it is refusing this action for everyone " +
            "for now. Browsing transactions still works. If you run this site, add the keys where the " +
            "service is hosted and redeploy it."
          );
      }
      if (error.status === 503) {
        // Other 503s (such as questions while the language model is unreachable)
        // carry a plain-language reason from the server, and may pass.
        return `${error.detail} Try again in a little while.`;
      }
      return `The API answered with status ${error.status}: ${error.detail}`;
    default:
      // Not a request failure, so there is nothing known to report beyond the message.
      return error?.message ? `Unexpected error: ${error.message}` : "Unexpected error.";
  }
}

function shortMessage(error) {
  switch (error?.kind) {
    case "timeout":
      return "The API did not respond in time.";
    case "network":
      return "Couldn't reach the service.";
    case "http":
      switch (accessProblem(error)) {
        case "missing":
          return "This site's connection to the service is not set up.";
        case "rejected":
          return "The service did not accept this site's access key.";
        case "unconfigured":
          return "The service has no access keys set up.";
      }
      if (error.status === 503) return "The service is temporarily unavailable.";
      return `The API answered with status ${error.status}.`;
    default:
      return "Unexpected error.";
  }
}

/**
 * "missing" when the site's proxy has no API address or key set up (a 503 with
 * its code); "rejected" when the service refused the proxy's key (any 401);
 * "unconfigured" when the service has no keys at all; otherwise null. The 503
 * cases are recognised only by their code: other 503s mean something else and
 * may pass on their own.
 */
function accessProblem(error) {
  if (error?.kind !== "http") return null;
  if (error.status === 401 || error.code === "api_key_rejected") {
    return "rejected";
  }
  if (error.status === 503 && error.code === "proxy_unconfigured") return "missing";
  if (error.status === 503 && error.code === "api_keys_unconfigured") return "unconfigured";
  return null;
}
