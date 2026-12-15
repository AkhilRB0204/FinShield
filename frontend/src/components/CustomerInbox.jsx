import { useEffect, useId, useState } from "react";
import { Link } from "react-router";

import { answerConfirmation, getInbox } from "../api.js";
import { useUser } from "../UserContext.jsx";
import { useApi } from "../useApi.js";
import Band from "./Band.jsx";
import ErrorNotice from "./ErrorNotice.jsx";
import Skeleton from "./Skeleton.jsx";
import { confirmationStatusLabel, customerLabel, formatUtcDateTime } from "../format.js";
import "./CustomerInbox.css";

// Enum values sent to the API; the button text is what the customer sees.
const ANSWERS = [
  ["yes", "Yes, this was me"],
  ["no", "No, this wasn't me"],
];

/**
 * The demo customer inbox: the "did you make this purchase?" messages a bank
 * sends, simulated. Nothing is sent anywhere. It opens inside the transactions
 * page (`?inbox=user_009`), not on a route of its own.
 */
export default function CustomerInbox({ userId, onChooseCustomer }) {
  const { users } = useUser();
  const [answered, setAnswered] = useState(0);
  const inbox = useApi((signal) => getInbox(userId, { signal }), [userId, answered]);
  const selectId = useId();

  return (
    <>
      <Band>
        <Link to="/transactions">Back to transactions</Link>
        <h1>Customer inbox</h1>
        <p className="inbox-simulation" role="note">
          This is a simulation. No text message, email or phone call is sent, and FinShield holds no phone numbers
          or email addresses. This page stands in for a customer's phone.
        </p>
        <label className="control-label" htmlFor={selectId}>
          Customer
        </label>
        <select
          id={selectId}
          className="control-select"
          value={userId}
          onChange={(event) => onChooseCustomer(event.target.value)}
        >
          {users.map((u) => (
            <option key={u.user_id} value={u.user_id}>
              {customerLabel(u.user_id)}
            </option>
          ))}
        </select>
      </Band>
      <Band aria-label="Messages">
        <Messages inbox={inbox} userId={userId} onAnswered={() => setAnswered((n) => n + 1)} />
      </Band>
    </>
  );
}

function Messages({ inbox, userId, onAnswered }) {
  if (inbox.status === "error") {
    return <ErrorNotice error={inbox.error} subject="The inbox" onRetry={inbox.retry} />;
  }
  if (inbox.status === "loading") {
    return <Skeleton height="6rem" />;
  }
  const { pending, past } = inbox.data;
  return (
    <>
      <h2>Waiting for an answer</h2>
      {pending.length === 0 ? (
        <p>No messages are waiting for {customerLabel(userId)}.</p>
      ) : (
        <ul className="inbox-list">
          {pending.map((m) => (
            <PendingMessage key={m.confirmation_id} message={m} userId={userId} onAnswered={onAnswered} />
          ))}
        </ul>
      )}
      {past.length > 0 && (
        <>
          <h2>Earlier messages</h2>
          <ul className="inbox-list">
            {past.map((c) => (
              <li key={c.confirmation_id} className="inbox-message">
                <p className="inbox-text">{c.message}</p>
                <p className="inbox-meta">{confirmationStatusLabel(c.status)}</p>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

function PendingMessage({ message, userId, onAnswered }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => setError(null), [message.confirmation_id]);

  async function reply(answer) {
    setSaving(true);
    setError(null);
    try {
      await answerConfirmation(message.confirmation_id, { userId, token: message.token, answer });
      onAnswered();
    } catch (err) {
      setError(err);
      setSaving(false);
    }
  }

  return (
    <li className="inbox-message" aria-busy={saving || undefined}>
      <p className="inbox-text">{message.message}</p>
      <p className="inbox-meta">
        Answer by <time dateTime={message.expires_at}>{formatUtcDateTime(message.expires_at)}</time>. After that,
        an analyst follows up instead.
      </p>
      <div className="inbox-actions" role="group" aria-label="Answer">
        {ANSWERS.map(([value, label]) => (
          <button key={value} type="button" className="button-secondary" disabled={saving} onClick={() => reply(value)}>
            {label}
          </button>
        ))}
        <span role="status">{saving ? "Sending" : ""}</span>
      </div>
      {error && <ErrorNotice error={error} subject="The answer" verb="recorded" />}
    </li>
  );
}
