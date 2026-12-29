/** Display formatting. API values are never shown raw when they are identifiers. */

const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

export function formatMoney(amount) {
  return money.format(amount);
}

/** "user_009" → "Customer 009". User ids are identifiers and never shown as-is. */
export function customerLabel(userId) {
  const match = /^user_(\w+)$/.exec(userId);
  return match ? `Customer ${match[1]}` : "Customer";
}

/** "txn_003722" → "003722". Transaction ids are identifiers and never shown as-is. */
export function transactionNumber(transactionId) {
  const match = /^txn_(\w+)$/.exec(transactionId);
  return match ? match[1] : "";
}

const RISK_LEVEL_LABELS ={ low: "Low", medium: "Medium", high: "High", critical: "Critical" };

/** Fixed lookup: `risk_level` arrives lowercase and is mapped, never echoed. */
export function riskLevelLabel(level) {
  return RISK_LEVEL_LABELS[level] ?? "Unknown";
}

/**
 * One sentence on how much history stands behind a score (the API's
 * `baseline_strength` and `prior_transactions`), or null when not known.
 * A low score with a weak baseline means "not enough evidence", not "low risk".
 */
export function baselineNote(strength, prior, level) {
  if (strength == null || prior == null) return null;
  const count = `${prior} prior transaction${prior === 1 ? "" : "s"}`;
  if (strength === "strong") return `Strong baseline: ${count} to compare against.`;
  const weak = strength === "insufficient" ? "the baseline is weak" : "the baseline is limited";
  return level === "low" ? `Low score, but only ${count}, so ${weak}.` : `Only ${count}, so ${weak}.`;
}

/** Scores and points: one decimal place, never rounded further. */
export function formatPoints(points) {
  return points.toFixed(1);
}

const dateTime = new Intl.DateTimeFormat("en-US", {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function formatDateTime(iso) {
  return dateTime.format(new Date(iso));
}

// Fixed lookups, so no CSS value is ever built from API text. Fills sit on
// white; text colors pass 4.5:1 on white and fog (see DESIGN.md).
const RISK_FILLS = {
  critical: "var(--risk-critical)",
  high: "var(--risk-high)",
  medium: "var(--risk-medium)",
  low: "var(--risk-low)",
};

const RISK_TEXT = {
  critical: "var(--risk-critical-text)",
  high: "var(--risk-high-text)",
  medium: "var(--risk-medium-text)",
  low: "var(--risk-low-text)",
};

export function riskFill(level) {
  return RISK_FILLS[level] ?? "var(--graphite)";
}

/** The swatch beside a level name. Every level has one; the name is always written out. */
export function riskMark(level) {
  return riskFill(level);
}

/** The color for a level name set in color text. */
export function riskText(level) {
  return RISK_TEXT[level] ?? "var(--ink)";
}

export function formatCount(count) {
  return count.toLocaleString("en-US");
}

/** A 0–1 rate as a percentage to two decimals: 0.003376 → "0.34%". */
export function formatRate(rate) {
  return `${(rate * 100).toFixed(2)}%`;
}

const REVIEW_DECISIONS = {
  confirmed: "Flag confirmed by an analyst",
  false_positive: "Marked as a false positive by an analyst",
};

const CUSTOMER_DECISIONS = {
  confirmed: "Customer said it wasn't them",
  false_positive: "Customer confirmed it was them",
};

/**
 * Fixed lookup: a review `decision` arrives as an enum value and is never shown
 * raw. `source` is who gave the label: an analyst (the default) or the customer.
 */
export function reviewDecisionLabel(decision, source = "analyst") {
  const labels = source === "customer" ? CUSTOMER_DECISIONS : REVIEW_DECISIONS;
  return labels[decision] ?? "Reviewed";
}

/**
 * A time the API stores as naive UTC (no offset), such as a review's
 * `reviewed_at`, formatted in the reader's time zone.
 */
export function formatUtcDateTime(iso) {
  const hasOffset = /(Z|[+-]\d\d:\d\d)$/.test(iso);
  return formatDateTime(hasOffset ? iso : `${iso}Z`);
}

const list = new Intl.ListFormat("en-US", { style: "long", type: "conjunction" });

/** ["Velocity", "Geographic anomaly"] → "Velocity and Geographic anomaly". */
export function formatList(items) {
  return list.format(items);
}

const EXPLANATION_SOURCES = {
  model:
    "Written by a language model from the indicators listed. The model explains the score; it did not set it.",
  no_api_key: "Assembled from the detector output, because no language model API key is configured.",
  no_indicators:
    "Assembled from the detector output. No indicators were triggered, so there was nothing for the model to explain.",
  model_unavailable: "Assembled from the detector output, because the language model could not be reached.",
  model_rejected:
    "Assembled from the detector output, because the language model's wording did not meet FinShield's rules.",
  schema_invalid:
    "Assembled from the detector output, because the language model's reply was not in the expected format.",
  unfired_indicator:
    "Assembled from the detector output, because the language model described an indicator that did not fire.",
  action_mismatch:
    "Assembled from the detector output, because the language model's recommended action did not match the risk level.",
  contradicts_assessment:
    "Assembled from the detector output, because the language model's reply contradicted the score or risk level.",
  rate_limited:
    "Assembled from the detector output, because the demo's language model budget is used up for now. The score is unaffected.",
  key_required:
    "Assembled from the detector output. Model-written explanations need an API key, and this request had none. The score is unaffected.",
};

/** Fixed lookup: `explanation_source` arrives as an enum value and is never shown raw. */
export function explanationSourceNote(source) {
  return EXPLANATION_SOURCES[source] ?? EXPLANATION_SOURCES.model_unavailable;
}

// The analyst's decision, worded as such: FinShield itself renders no verdicts.
const CASE_STATUSES = {
  open: "Open",
  under_review: "Under review",
  closed_fraud: "Closed: risk confirmed by analyst",
  closed_legitimate: "Closed: legitimate",
};

/** Fixed lookup: a case `status` arrives as an enum value and is never shown raw. */
export function caseStatusLabel(status) {
  return CASE_STATUSES[status] ?? "Unknown";
}

/** "case-003709" → "Case 003709". Case ids are identifiers and never shown as-is. */
export function caseLabel(caseId) {
  const match = /^case-(\w+)$/.exec(caseId);
  return match ? `Case ${match[1]}` : "Case";
}

const SUMMARY_SOURCES = {
  model:
    "Drafted by a language model from this case's transactions and indicators. Every sentence cites what it relies on.",
  analyst: "Written by an analyst.",
};

/** Where a case summary came from. Template reasons reuse the explanation notes. */
export function caseSummarySourceNote(source, fallbackReason) {
  if (SUMMARY_SOURCES[source]) return SUMMARY_SOURCES[source];
  return explanationSourceNote(fallbackReason);
}

const CONFIRMATION_STATUSES = {
  pending: "Waiting for the customer",
  customer_confirmed: "Customer confirmed it was them",
  customer_denied: "Customer said it wasn't them",
  expired: "No answer in time: analyst follow-up needed",
};

/** Fixed lookup: a confirmation `status` arrives as an enum value and is never shown raw. */
export function confirmationStatusLabel(status) {
  return CONFIRMATION_STATUSES[status] ?? "Unknown";
}

const LABEL_SOURCES = { analyst: "Analyst", customer: "Customer" };

/** Fixed lookup: who gave a label (`source`), never shown raw. */
export function labelSourceLabel(source) {
  return LABEL_SOURCES[source] ?? "Unknown";
}
