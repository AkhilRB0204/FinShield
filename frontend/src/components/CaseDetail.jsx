import { useEffect, useId, useState } from "react";
import { Link } from "react-router";

import { closeCase, getCase, saveCaseSummary } from "../api.js";
import AccountGraph from "./AccountGraph.jsx";
import Band from "./Band.jsx";
import OrbitView from "./OrbitView.jsx";
import ErrorNotice from "./ErrorNotice.jsx";
import Skeleton from "./Skeleton.jsx";
import {
  caseLabel,
  caseStatusLabel,
  caseSummarySourceNote,
  confirmationStatusLabel,
  labelSourceLabel,
  customerLabel,
  formatDateTime,
  formatMoney,
  formatPoints,
  formatUtcDateTime,
  reviewDecisionLabel,
  riskLevelLabel,
  riskMark,
  transactionNumber,
} from "../format.js";
import { useApi } from "../useApi.js";
import "./DataTable.css";
import "./CaseDetail.css";

const MAX_SUMMARY = 4000;
const MAX_NOTE = 1000;

// Enum values sent to the API; the button and label text is what is shown.
const CLOSE_DECISIONS = [
  ["closed_fraud", "Risk confirmed"],
  ["closed_legitimate", "Legitimate"],
];

/**
 * One case: the customer's transactions around it (the case's flagged ones
 * marked, with score and indicators), the customer's normal profile, analyst
 * reviews, the summary, and closing. Everything from the API is rendered as text.
 */
export default function CaseDetail({ caseId }) {
  const loaded = useApi((signal) => getCase(caseId, { signal }), [caseId]);
  // A save returns the whole updated case; it replaces what was loaded.
  const [saved, setSaved] = useState(null);
  useEffect(() => setSaved(null), [caseId]);
  const data = saved ?? (loaded.status === "ready" ? loaded.data : null);

  return (
    <>
      <Band>
        <Link to="/transactions">Back to transactions</Link>
        <div className="title-row">
          <h1>{caseLabel(caseId)}</h1>
          <Link to={`/ask?about=${encodeURIComponent(caseId)}`} className="button-secondary">
            Ask about this
          </Link>
        </div>
        {data ? <CaseFacts data={data} /> : loaded.status === "loading" && <Skeleton width="20rem" />}
      </Band>
      {loaded.status === "error" ? (
        <Band>
          <ErrorNotice error={loaded.error} subject="The case" onRetry={loaded.retry} />
        </Band>
      ) : (
        data && (
          <>
            <Band aria-label="Case summary">
              <Summary data={data} onSaved={setSaved} />
            </Band>
            <Band aria-label="Timeline">
              <Timeline data={data} />
            </Band>
            <Band aria-label="Customer orbit">
              <OrbitView
                userId={data.user_id}
                focal={data.timeline.filter((t) => t.in_case).map((t) => t.transaction_id)}
              />
            </Band>
            <Band aria-label="Accounts around a flagged transaction">
              <AccountGraph timeline={data.timeline} />
            </Band>
            <Band aria-label="Normal profile">
              <Profile profile={data.profile} />
            </Band>
            <Band aria-label="Customer confirmations">
              <Confirmations confirmations={data.confirmations} />
            </Band>
            <Band aria-label="Reviews and customer answers">
              <Reviews reviews={data.reviews} />
            </Band>
            <Band aria-label="Close the case">
              <Close data={data} onSaved={setSaved} />
            </Band>
          </>
        )
      )}
    </>
  );
}

function CaseFacts({ data }) {
  return (
    <dl className="case-facts">
      <div>
        <dt>Customer</dt>
        <dd>{customerLabel(data.user_id)}</dd>
      </div>
      <div>
        <dt>Status</dt>
        <dd>{caseStatusLabel(data.status)}</dd>
      </div>
      <div>
        <dt>Flagged transactions</dt>
        <dd>{data.transaction_count}</dd>
      </div>
      <div>
        <dt>First flagged</dt>
        <dd><time dateTime={data.first_activity_at}>{formatDateTime(data.first_activity_at)}</time></dd>
      </div>
      <div>
        <dt>Last flagged</dt>
        <dd><time dateTime={data.last_activity_at}>{formatDateTime(data.last_activity_at)}</time></dd>
      </div>
      {data.escalated_at && (
        <div>
          <dt>Escalated</dt>
          <dd>
            The customer said a transaction was not theirs,{" "}
            <time dateTime={data.escalated_at}>{formatUtcDateTime(data.escalated_at)}</time>
          </dd>
        </div>
      )}
      {data.closed_at && (
        <div>
          <dt>Closed</dt>
          <dd><time dateTime={data.closed_at}>{formatUtcDateTime(data.closed_at)}</time></dd>
        </div>
      )}
    </dl>
  );
}

/** Runs one save at a time and reports its error. */
function useSave(onSaved) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  async function run(call) {
    setSaving(true);
    setError(null);
    try {
      onSaved(await call());
      return true;
    } catch (err) {
      setError(err);
      return false;
    } finally {
      setSaving(false);
    }
  }
  return { saving, error, run };
}

function Summary({ data, onSaved }) {
  const summary = data.summary;
  const closed = data.status.startsWith("closed");
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const { saving, error, run } = useSave(onSaved);
  const titleId = useId();
  const textId = useId();

  const save = (body) => run(() => saveCaseSummary(data.case_id, body)).then((ok) => ok && setEditing(false));

  return (
    <section aria-labelledby={titleId} aria-busy={saving || undefined}>
      <h2 id={titleId}>Summary</h2>
      {editing ? (
        <div className="case-summary-form">
          <label className="control-label" htmlFor={textId}>
            Summary text. Cite transactions and indicators as they appear below, such as [Transaction 003709].
          </label>
          <textarea
            id={textId}
            className="control-textarea case-summary-text"
            value={text}
            maxLength={MAX_SUMMARY}
            rows={8}
            disabled={saving}
            onChange={(event) => setText(event.target.value)}
          />
          <div className="case-actions">
            <button type="button" className="button-primary" disabled={saving || !text.trim()} onClick={() => save({ text })}>
              Save edit
            </button>
            <button
              type="button"
              className="button-secondary"
              disabled={saving || !text.trim()}
              onClick={() => save({ text, approve: true })}
            >
              Save and approve
            </button>
            <button type="button" className="button-secondary" disabled={saving} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : summary ? (
        <>
          <p className="case-summary">{summary.text}</p>
          <p className="case-note">
            {caseSummarySourceNote(summary.source, summary.fallback_reason)}{" "}
            {summary.approved ? "Approved by an analyst." : "Not approved yet."} It is never sent anywhere automatically.
          </p>
        </>
      ) : (
        <p className="case-note">No summary yet. A draft cites every transaction and indicator it relies on.</p>
      )}
      {!closed && !editing && (
        <div className="case-actions">
          <button type="button" className="button-secondary" disabled={saving} onClick={() => save({})}>
            {summary ? "Draft again" : "Draft summary"}
          </button>
          {summary && (
            <button
              type="button"
              className="button-secondary"
              disabled={saving}
              onClick={() => {
                setText(summary.text);
                setEditing(true);
              }}
            >
              Edit summary
            </button>
          )}
          {summary && !summary.approved && (
            <button type="button" className="button-primary" disabled={saving} onClick={() => save({ approve: true })}>
              Approve summary
            </button>
          )}
          <span role="status">{saving ? "Saving" : ""}</span>
        </div>
      )}
      {error && <ErrorNotice error={error} subject="The summary" verb="saved" />}
    </section>
  );
}

function Timeline({ data }) {
  return (
    <section>
      <h2>Timeline</h2>
      <p className="case-note">
        The customer's transactions from {data.window_hours} hours before the case to {data.window_hours} hours after
        it, oldest first. Transactions in this case are marked and list the indicators that fired.
      </p>
      <div className="table-wrap surface">
        <table className="data-table case-timeline">
          <thead>
            <tr>
              {["Time", "Reference", "In this case", "Merchant", "Category", "Location", "Amount", "Risk score", "Level"].map(
                (label) => <th key={label} scope="col">{label}</th>,
              )}
            </tr>
          </thead>
          <tbody>
            {data.timeline.map((t) => (
              <TimelineRow key={t.transaction_id} t={t} />
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function TimelineRow({ t }) {
  const mark = t.in_case ? { "--row-mark": riskMark(t.risk_level) } : undefined;
  return (
    <>
      <tr className={t.in_case ? "case-row case-row-in" : "case-row"} style={mark}>
        <td><time dateTime={t.timestamp}>{formatDateTime(t.timestamp)}</time></td>
        <td>
          <Link to={`/txn/${encodeURIComponent(t.transaction_id)}`}>Transaction {transactionNumber(t.transaction_id)}</Link>
        </td>
        <td>{t.in_case ? "Yes" : "No"}</td>
        <td>{t.merchant}</td>
        <td>{t.category}</td>
        <td>{t.city}, {t.state}</td>
        <td>{formatMoney(t.amount)}</td>
        <td>{formatPoints(t.risk_score)}</td>
        <td>{riskLevelLabel(t.risk_level)}</td>
      </tr>
      {t.indicators.length > 0 && (
        <tr className="case-row-indicators" style={mark}>
          <td colSpan={9}>
            <ul>
              {t.indicators.map((i) => (
                <li key={i.reference}>
                  <span className="case-ref">{i.reference}</span> {i.indicator}, {formatPoints(i.points)} points.{" "}
                  {i.detail}
                </li>
              ))}
            </ul>
          </td>
        </tr>
      )}
    </>
  );
}

function Profile({ profile }) {
  return (
    <section>
      <h2>Normal profile</h2>
      <p className="case-note">How this customer usually transacts, for comparison with the timeline.</p>
      <dl className="case-facts">
        <div>
          <dt>Home</dt>
          <dd>{profile.home_city}, {profile.home_state}</dd>
        </div>
        <div>
          <dt>Average amount</dt>
          <dd>{formatMoney(profile.average_amount)}</dd>
        </div>
        <div>
          <dt>Typical categories</dt>
          <dd>{profile.typical_categories.join(", ")}</dd>
        </div>
        <div>
          <dt>Active hours (UTC)</dt>
          <dd>{profile.active_hours}</dd>
        </div>
        <div>
          <dt>Transactions on record</dt>
          <dd>{profile.transaction_count}</dd>
        </div>
      </dl>
    </section>
  );
}

function Reviews({ reviews }) {
  return (
    <section>
      <h2>Reviews and customer answers</h2>
      {reviews.length === 0 ? (
        <p className="case-note">No transaction on this timeline has been reviewed or answered yet.</p>
      ) : (
        <div className="table-wrap surface">
          <table className="data-table">
            <thead>
              <tr>
                {["Transaction", "From", "Decision", "When", "Note"].map((label) => (
                  <th key={label} scope="col">{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {reviews.map((r) => (
                <tr key={`${r.transaction_id} ${r.source}`}>
                  <td>Transaction {transactionNumber(r.transaction_id)}</td>
                  <td>{labelSourceLabel(r.source)}</td>
                  <td>{reviewDecisionLabel(r.decision, r.source)}</td>
                  <td><time dateTime={r.reviewed_at}>{formatUtcDateTime(r.reviewed_at)}</time></td>
                  <td>{r.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Confirmations({ confirmations = [] }) {
  return (
    <section>
      <h2>Customer confirmations</h2>
      <p className="case-note">Simulated messages to the customer. Nothing is sent anywhere.</p>
      {confirmations.length === 0 ? (
        <p className="case-note">No transaction on this timeline was high enough risk to ask the customer about.</p>
      ) : (
        <div className="table-wrap surface">
          <table className="data-table">
            <thead>
              <tr>
                {["Transaction", "Message", "Status"].map((label) => <th key={label} scope="col">{label}</th>)}
              </tr>
            </thead>
            <tbody>
              {confirmations.map((c) => (
                <tr key={c.confirmation_id}>
                  <td>Transaction {transactionNumber(c.transaction_id)}</td>
                  <td className="case-confirmation-message">{c.message}</td>
                  <td>{confirmationStatusLabel(c.status)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Close({ data, onSaved }) {
  const [decision, setDecision] = useState(null);
  const [note, setNote] = useState("");
  const { saving, error, run } = useSave(onSaved);
  const noteId = useId();

  if (data.status.startsWith("closed")) {
    return (
      <section>
        <h2>Decision</h2>
        <p>{caseStatusLabel(data.status)}</p>
        {data.close_note && <p className="case-summary">{data.close_note}</p>}
      </section>
    );
  }
  return (
    <section aria-busy={saving || undefined}>
      <h2>Close the case</h2>
      <fieldset className="case-decision" disabled={saving}>
        <legend className="control-label">Decision</legend>
        {CLOSE_DECISIONS.map(([value, label]) => (
          <label key={value} className="control-check">
            <input type="radio" name="case-decision" checked={decision === value} onChange={() => setDecision(value)} />
            {label}
          </label>
        ))}
      </fieldset>
      <label className="control-label" htmlFor={noteId}>
        Note (optional)
      </label>
      <textarea
        id={noteId}
        className="control-textarea case-summary-text"
        value={note}
        maxLength={MAX_NOTE}
        rows={3}
        disabled={saving}
        onChange={(event) => setNote(event.target.value)}
      />
      <div className="case-actions">
        <button
          type="button"
          className="button-primary"
          disabled={saving || !decision}
          onClick={() => run(() => closeCase(data.case_id, { decision, note }))}
        >
          Close case
        </button>
        <span role="status">{saving ? "Saving" : ""}</span>
      </div>
      <p className="case-note">
        Closing records your decision as a review on each flagged transaction in this case. Scores do not change, and a
        closed case cannot be reopened.
      </p>
      {error && <ErrorNotice error={error} subject="The decision" verb="saved" />}
    </section>
  );
}
