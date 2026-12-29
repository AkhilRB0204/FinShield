import { useId, useMemo } from "react";
import { Link, useParams } from "react-router";

import { getTransaction } from "../api.js";
import { EvidencePanel, EvidenceSkeleton } from "../components/Assessment.jsx";
import Band from "../components/Band.jsx";
import Disclosure from "../components/Disclosure.jsx";
import OrbitView from "../components/OrbitView.jsx";
import ErrorNotice from "../components/ErrorNotice.jsx";
import ReviewPanel from "../components/ReviewPanel.jsx";
import { scoreSegments } from "../components/ScoreBuildUp.jsx";
import Skeleton from "../components/Skeleton.jsx";
import { confirmationStatusLabel, formatDateTime, formatMoney, formatPoints, riskLevelLabel } from "../format.js";
import { useApi } from "../useApi.js";
import "./TransactionDetail.css";

export default function TransactionDetail() {
  const { id } = useParams();
  return <TransactionAssessment id={id} reviewable />;
}

/**
 * One transaction's full assessment: facts, the evidence panel, and (on its own
 * page) the customer confirmation, analyst review and audit trail.
 * Also the hero of the home page, where it sits under the page's own h1, so
 * `headingLevel` sets its title's level and the columns' headings follow.
 * `caption` is a line shown above the score. `reviewable` adds the analyst
 * review controls for a transaction flagged for review.
 */
export function TransactionAssessment({ id, headingLevel = 1, caption, reviewable = false }) {
  // Two requests: without the explanation, so the score and its bar render
  // without waiting on the model, and with it. Scoring is deterministic, so both
  // carry the same assessment.
  const scored = useApi((signal) => getTransaction(id, { explanation: false, signal }), [id]);
  const explained = useApi((signal) => getTransaction(id, { signal }), [id]);

  const txn = scored.data ?? explained.data;
  if (txn) {
    return (
      <Detail txn={txn} explained={explained} headingLevel={headingLevel} caption={caption} reviewable={reviewable} />
    );
  }
  if (scored.status === "error") return <DetailError error={scored.error} onRetry={scored.retry} headingLevel={headingLevel} />;
  return <DetailSkeleton />;
}

function Detail({ txn, explained, headingLevel, caption, reviewable }) {
  const segments = useMemo(() => scoreSegments(txn.indicators, txn.breakdown), [txn]);
  const titleId = useId();
  const Title = `h${headingLevel}`;

  return (
    <>
      <Band aria-labelledby={titleId}>
        {reviewable && (
          <p>
            <Link to="/transactions" className="txn-back">
              All transactions
            </Link>
          </p>
        )}
        <div className="title-row">
          <Title id={titleId} className={headingLevel === 1 ? undefined : "txn-title-small"}>
            Transaction at {txn.merchant}
          </Title>
          <Link to={`/ask?about=${encodeURIComponent(txn.transaction_id)}`} className="button-secondary">
            Ask about this
          </Link>
        </div>
        {caption && <p className="lede">{caption}</p>}
        <dl className="txn-fields surface">
          <Field label="Amount">{formatMoney(txn.amount)}</Field>
          <Field label="Category">{txn.category}</Field>
          <Field label="Merchant">{txn.merchant}</Field>
          <Field label="Location">
            {txn.city}, {txn.state}
          </Field>
          <Field label="Time">
            <time dateTime={txn.timestamp}>{formatDateTime(txn.timestamp)}</time>
          </Field>
        </dl>
        <EvidencePanel
          assessment={{
            score: txn.risk_score,
            level: txn.risk_level,
            flagged: txn.flagged_for_review,
            breakdown: txn.breakdown,
            notTriggered: txn.indicators_not_triggered,
            baseline: { strength: txn.baseline_strength, prior: txn.prior_transactions },
          }}
          segments={segments}
          explanation={explained}
          headingLevel={headingLevel + 1}
        />
      </Band>

      {txn.confirmation && (
        <Band>
          <ConfirmationHeading level={headingLevel + 1} />
          <div className="txn-confirmation surface">
            <p className="quiet">A simulated message to the customer. Nothing is sent anywhere.</p>
            <p className="txn-message">{txn.confirmation.message}</p>
            <p className="txn-confirmation-status">{confirmationStatusLabel(txn.confirmation.status)}</p>
          </div>
        </Band>
      )}

      {reviewable && (
        <Band aria-label="Customer orbit">
          <OrbitView userId={txn.user_id} focal={[txn.transaction_id]} />
        </Band>
      )}

      {reviewable && txn.flagged_for_review && (
        <Band>
          <ReviewPanel
            key={txn.transaction_id}
            transactionId={txn.transaction_id}
            review={txn.review ?? null}
            headingLevel={headingLevel + 1}
          />
        </Band>
      )}

      {txn.rules_version && (
        <Band aria-label="Audit trail">
          <Disclosure summary="Audit trail" headingLevel={headingLevel + 1}>
            <RulesVersion version={txn.rules_version} txn={txn} />
          </Disclosure>
        </Band>
      )}
    </>
  );
}

/**
 * Which rules made this decision and, when today's rules would decide it
 * differently, what they would decide. Every figure comes from the API.
 */
export function RulesVersion({ version, txn }) {
  return (
    <div className="txn-rules-version">
      <p>Scored with {rulesName(version.scored_with, version.scored_with_id)}.</p>
      {version.rescored_differently && <p>{differenceNote(version, txn)}</p>}
    </div>
  );
}

function rulesName(label, id) {
  return label === "unreleased" ? `unreleased rules (version ${id})` : `rules ${label}`;
}

function differenceNote(version, txn) {
  const current = `The current ${rulesName(version.current, version.current_id)}`;
  if (version.current_risk_score === txn.risk_score && version.current_risk_level === txn.risk_level) {
    return `${current} reach the same score through different indicators.`;
  }
  let flagged = "";
  if (version.current_flagged_for_review !== txn.flagged_for_review) {
    flagged = version.current_flagged_for_review
      ? ", and would flag it for review"
      : ", and would no longer flag it for review";
  }
  return (
    `${current} would score this ${formatPoints(version.current_risk_score)} ` +
    `(${riskLevelLabel(version.current_risk_level)}) instead${flagged}.`
  );
}

function Field({ label, children }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export function DetailSkeleton() {
  return (
    <Band aria-busy="true" aria-label="Loading transaction">
      <Skeleton width="18rem" height="var(--text-title)" />
      <div className="txn-fields surface" aria-hidden="true">
        {["4rem", "6rem", "7rem", "6rem", "9rem"].map((width, i) => (
          <div key={i}>
            <Skeleton width="3.5rem" height="var(--text-small)" />
            <div style={{ height: "var(--space-1)" }} />
            <Skeleton width={width} />
          </div>
        ))}
      </div>
      <EvidenceSkeleton />
    </Band>
  );
}

function DetailError({ error, onRetry, headingLevel }) {
  const Title = `h${headingLevel}`;
  if (error.status === 404) {
    return (
      <Band>
        <Title>Transaction not found</Title>
        <p>
          There is no transaction at this address. <Link to="/transactions">Go to transactions</Link>
        </p>
      </Band>
    );
  }
  return (
    <Band>
      <Title>Transaction unavailable</Title>
      <ErrorNotice error={error} subject="The transaction" onRetry={onRetry} />
    </Band>
  );
}

function ConfirmationHeading({ level }) {
  const Title = `h${level}`;
  return <Title>Customer confirmation</Title>;
}
