import { useId, useState } from "react";

import { reviewTransaction } from "../api.js";
import { formatUtcDateTime, reviewDecisionLabel } from "../format.js";
import ErrorNotice from "./ErrorNotice.jsx";
import "./ReviewPanel.css";

const MAX_NOTE = 1000;

// Button text says what the button does. The decision is an enum value sent to
// the API and never shown; its display text comes from `reviewDecisionLabel`.
const DECISIONS = [
  ["confirmed", "Confirm flag"],
  ["false_positive", "Mark as false positive"],
];

/**
 * An analyst's decision on a transaction flagged for review: the current
 * decision, if any, an optional note, and one button per decision. Choosing a
 * decision saves it, replacing the earlier one. The score never changes.
 */
export default function ReviewPanel({ transactionId, review: initial = null, headingLevel = 2 }) {
  const [review, setReview] = useState(initial);
  const [note, setNote] = useState(initial?.note ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const titleId = useId();
  const noteId = useId();
  const Title = `h${headingLevel}`;

  async function save(decision) {
    setSaving(true);
    setError(null);
    try {
      const saved = await reviewTransaction(transactionId, { decision, note });
      setReview(saved);
      setNote(saved.note);
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="review-panel" aria-labelledby={titleId} aria-busy={saving || undefined}>
      <Title id={titleId}>Analyst review</Title>
      <div className="review-body surface">
      <div aria-live="polite">
        {review ? (
          <dl className="review-current">
            <div>
              <dt>Decision</dt>
              <dd>{reviewDecisionLabel(review.decision)}</dd>
            </div>
            <div>
              <dt>Reviewed</dt>
              <dd>
                <time dateTime={review.reviewed_at}>{formatUtcDateTime(review.reviewed_at)}</time>
              </dd>
            </div>
            {review.note && (
              <div className="review-current-note">
                <dt>Note</dt>
                <dd>{review.note}</dd>
              </div>
            )}
          </dl>
        ) : (
          <p className="review-current">Not reviewed yet.</p>
        )}
      </div>

      <div className="review-form">
        <label className="control-label" htmlFor={noteId}>
          Note (optional)
        </label>
        <textarea
          id={noteId}
          className="control-textarea review-note"
          value={note}
          maxLength={MAX_NOTE}
          rows={3}
          onChange={(event) => setNote(event.target.value)}
          disabled={saving}
        />
        <div className="review-actions" role="group" aria-label="Decision">
          {DECISIONS.map(([decision, label]) => (
            <button
              key={decision}
              type="button"
              className="button-secondary"
              aria-pressed={review?.decision === decision}
              disabled={saving}
              onClick={() => save(decision)}
            >
              {label}
            </button>
          ))}
          <span className="review-status" role="status">
            {saving ? "Saving" : ""}
          </span>
        </div>
        <p className="review-hint">
          {review
            ? "Choose a decision again to change it or to save an edited note."
            : "Your decision is recorded alongside the score; it does not change the score."}
        </p>
      </div>
      </div>
      {error && <ErrorNotice error={error} subject="The review" verb="saved" />}
    </section>
  );
}
