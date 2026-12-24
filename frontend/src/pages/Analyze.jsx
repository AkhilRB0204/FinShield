import { useEffect, useId, useRef, useState } from "react";

import { analyzeTransaction, getReference, listTransactions } from "../api.js";
import AnalysisResult from "../components/AnalysisResult.jsx";
import Band from "../components/Band.jsx";
import Disclosure from "../components/Disclosure.jsx";
import ErrorNotice from "../components/ErrorNotice.jsx";
import Skeleton from "../components/Skeleton.jsx";
import { customerLabel } from "../format.js";
import { useApi } from "../useApi.js";
import { useUser } from "../UserContext.jsx";
import "./Analyze.css";
import { TRANSACTION_EXAMPLES } from "./transactionExamples.js";
import PrivacyNotice from "../components/PrivacyNotice.jsx";

const EMPTY_FORM = {
  amount: "",
  merchant: "",
  category: "",
  city: "",
  latitude: "",
  longitude: "",
  timestamp: "",
};

/** "YYYY-MM-DDTHH:MM" in local time, the format a datetime-local input takes. */
function localDateTime(date, hour = null) {
  const pad = (n) => String(n).padStart(2, "0");
  const h = hour ?? date.getHours();
  const m = hour === null ? date.getMinutes() : 0;
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(h)}:${pad(m)}`;
}

const cityKey = (c) => `${c.city}, ${c.state}`;

export default function Analyze() {
  const reference = useApi((signal) => getReference({ signal }), []);
  const { selectedUser, status: userStatus } = useUser();
  const [form, setForm] = useState(() => ({ ...EMPTY_FORM, timestamp: localDateTime(new Date()) }));
  const [submission, setSubmission] = useState(null);
  // The loaded example: { id, description }, or { id, problem } when it could not be built.
  const [example, setExample] = useState(null);
  const resultRef = useRef(null);

  // An example describes one customer; a different customer makes its description wrong.
  const userId = selectedUser?.user_id;
  useEffect(() => setExample(null), [userId]);

  const set = (field) => (event) => setForm((f) => ({ ...f, [field]: event.target.value }));

  const cities = reference.data?.cities ?? [];
  const chooseCity = (event) => {
    const city = cities.find((c) => cityKey(c) === event.target.value);
    setForm((f) => ({
      ...f,
      city: event.target.value,
      latitude: city ? String(city.latitude) : "",
      longitude: city ? String(city.longitude) : "",
    }));
  };

  const loadExample = async (definition) => {
    if (!selectedUser || !reference.data) return;
    let recent = [];
    if (definition.needsHistory) {
      try {
        recent = await listTransactions({ userId: selectedUser.user_id, limit: 1000 });
      } catch {
        setExample({ id: definition.id, problem: "Their recent purchases could not be loaded, so this example is unavailable." });
        return;
      }
    }
    const built = definition.build({ user: selectedUser, cities, categories: reference.data.categories, recent }, new Date());
    if (!built) {
      setExample({ id: definition.id, problem: `${customerLabel(selectedUser.user_id)} does not have what this example needs.` });
      return;
    }
    setForm(built.form);
    setExample({ id: definition.id, description: built.description });
  };

  const submit = (event) => {
    event.preventDefault();
    const city = cities.find((c) => cityKey(c) === form.city);
    setSubmission({
      key: Date.now(),
      body: {
        user_id: selectedUser.user_id,
        amount: Number(form.amount),
        merchant: form.merchant.trim(),
        category: form.category,
        timestamp: form.timestamp,
        city: city.city,
        state: city.state,
        latitude: Number(form.latitude),
        longitude: Number(form.longitude),
      },
    });
    // On narrow screens the result is below the form. Jump, never scroll smoothly.
    const pane = resultRef.current;
    if (pane && pane.getBoundingClientRect().top > window.innerHeight) pane.scrollIntoView({ block: "start" });
  };

  const canSubmit = userStatus === "ready" && selectedUser !== null && reference.status === "ready";

  return (
    <>
      <Band>
        <h1>Analyze a transaction</h1>
        <p className="lede">
          Score a purchase against{" "}
          {selectedUser ? <strong>{customerLabel(selectedUser.user_id)}</strong> : "the selected customer"}
          {selectedUser && `, who lives in ${selectedUser.home_city}, ${selectedUser.home_state}`}: their usual
          amounts, places, categories and hours. Change the customer at the top of the page.
        </p>
      </Band>

      <Band aria-label="Transaction to score">
        {reference.status === "error" && (
          <ErrorNotice error={reference.error} subject="The form's categories and cities" onRetry={reference.retry} />
        )}
        {reference.status === "loading" && <FormSkeleton />}
        {reference.status === "ready" && (
          <AnalyzeForm
            form={form}
            set={set}
            chooseCity={chooseCity}
            loadExample={loadExample}
            example={example}
            submit={submit}
            reference={reference.data}
            canSubmit={canSubmit}
            customerMissing={userStatus === "error"}
          />
        )}
      </Band>

      <Band aria-labelledby="result-heading">
        <h2 id="result-heading">Result</h2>
        <div ref={resultRef} className="analyze-result" aria-live="polite">
          {submission === null ? (
            <p className="quiet analyze-empty">
              Fill in the form or load an example, then choose Analyze transaction. The score is built here from
              the indicators it triggers.
            </p>
          ) : (
            <AnalysisResult key={submission.key} analyze={analyzeTransaction} input={submission.body} />
          )}
        </div>
      </Band>
    </>
  );
}

function AnalyzeForm({ form, set, chooseCity, loadExample, example, submit, reference, canSubmit, customerMissing }) {
  const id = useId();
  const field = (name) => `${id}-${name}`;
  return (
    <form className="analyze-form" onSubmit={submit}>
      <PrivacyNotice />
      <div className="analyze-example" role="group" aria-labelledby={field("examples")}>
        <div className="example-row">
          <p id={field("examples")} className="example-row-label">
            Try an example
          </p>
          {TRANSACTION_EXAMPLES.map((definition) => (
            <button
              key={definition.id}
              type="button"
              className="button-secondary"
              aria-pressed={example?.id === definition.id}
              disabled={!canSubmit}
              onClick={() => loadExample(definition)}
            >
              {definition.name}
            </button>
          ))}
        </div>
        <p className="analyze-example-note" aria-live="polite">
          {example?.description ??
            example?.problem ??
            "Each example is built from this customer's own profile: their home, average amount, usual categories, hours and recent purchases."}
        </p>
      </div>

      <div className="analyze-surface surface">
      <div className="analyze-fields">
        <div>
          <label className="control-label" htmlFor={field("amount")}>Amount (USD)</label>
          <input
            id={field("amount")}
            className="control-input"
            type="number"
            inputMode="decimal"
            min="0.01"
            step="0.01"
            required
            value={form.amount}
            onChange={set("amount")}
          />
        </div>
        <div>
          <label className="control-label" htmlFor={field("merchant")}>Merchant</label>
          <input
            id={field("merchant")}
            className="control-input"
            type="text"
            autoComplete="off"
            required
            value={form.merchant}
            onChange={set("merchant")}
          />
        </div>
        <div>
          <label className="control-label" htmlFor={field("category")}>Category</label>
          <select
            id={field("category")}
            className="control-select"
            required
            value={form.category}
            onChange={set("category")}
          >
            <option value="" disabled>
              Choose a category
            </option>
            {/* The value is submitted, never shown; the label is the display text. */}
            {reference.categories.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="control-label" htmlFor={field("timestamp")}>Date and time</label>
          <input
            id={field("timestamp")}
            className="control-input"
            type="datetime-local"
            required
            value={form.timestamp}
            onChange={set("timestamp")}
          />
        </div>
        <div className="analyze-field-wide">
          <label className="control-label" htmlFor={field("city")}>City</label>
          <select id={field("city")} className="control-select" required value={form.city} onChange={chooseCity}>
            <option value="" disabled>
              Choose a city
            </option>
            {reference.cities.map((c) => (
              <option key={cityKey(c)} value={cityKey(c)}>
                {cityKey(c)}
              </option>
            ))}
          </select>
        </div>
      </div>
      <Disclosure summary="Edit coordinates" className="analyze-coords">
        <div className="analyze-fields">
        <div>
          <label className="control-label" htmlFor={field("latitude")}>Latitude</label>
          <input
            id={field("latitude")}
            className="control-input"
            type="number"
            step="any"
            min="-90"
            max="90"
            required
            value={form.latitude}
            onChange={set("latitude")}
            aria-describedby={field("coords-hint")}
          />
        </div>
        <div>
          <label className="control-label" htmlFor={field("longitude")}>Longitude</label>
          <input
            id={field("longitude")}
            className="control-input"
            type="number"
            step="any"
            min="-180"
            max="180"
            required
            value={form.longitude}
            onChange={set("longitude")}
            aria-describedby={field("coords-hint")}
          />
        </div>
        <p id={field("coords-hint")} className="control-help analyze-field-full">
          Choosing a city fills in its coordinates. Edit them to place the transaction elsewhere.
        </p>
        </div>
      </Disclosure>

      <div className="analyze-actions">
        <button type="submit" className="button-primary" disabled={!canSubmit}>
          Analyze transaction
        </button>
        {customerMissing && (
          <p className="quiet">
            Customers could not be loaded, so there is no one to score against. Reload the page to try again.
          </p>
        )}
      </div>
      </div>
    </form>
  );
}

/**
 * Two requests, like the detail page: without the explanation so the score
 * renders at once, then with it. Remounted (by key) for every submission.
 */
function FormSkeleton() {
  return (
    <div className="analyze-form" aria-busy="true" aria-label="Loading form">
      <Skeleton width="11rem" height="var(--tap)" />
      <div className="analyze-fields analyze-surface surface" aria-hidden="true">
        {Array.from({ length: 7 }, (_, i) => (
          <div key={i} className={i === 4 ? "analyze-field-wide" : undefined}>
            <Skeleton width="6rem" height="var(--text-small)" />
            <div style={{ height: "var(--space-1)" }} />
            <Skeleton height="var(--tap)" />
          </div>
        ))}
      </div>
      <Skeleton width="10rem" height="var(--tap)" />
    </div>
  );
}
