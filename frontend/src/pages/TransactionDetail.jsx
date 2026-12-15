import { useId, useMemo, useState } from "react";
import { Link, useParams } from "react-router";

import { getTransaction } from "../api.js";
import { AssessmentColumns, ColumnsSkeleton, ScoreHeadline, ScoreSkeleton } from "../components/Assessment.jsx";
import Band from "../components/Band.jsx";
import ErrorNotice from "../components/ErrorNotice.jsx";
import ReviewPanel from "../components/ReviewPanel.jsx";
import ScoreBar, { scoreSegments } from "../components/ScoreBar.jsx";
import Skeleton from "../components/Skeleton.jsx";
import { confirmationStatusLabel, formatDateTime, formatMoney, formatPoints, riskLevelLabel } from "../format.js";
import { useApi } from "../useApi.js";
import "./TransactionDetail.css";

export default function TransactionDetail() {
  const { id } = useParams();
  return <TransactionAssessment id={id} reviewable />;
}

/**
 * One transaction's full assessment: score, bar, indicators and explanation.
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
  const [highlighted, setHighlighted] = useState(null);
  const segments = useMemo(() => scoreSegments(txn.indicators, txn.breakdown), [txn]);
  const titleId = useId();
  const Title = `h${headingLevel}`;

  return (
    <>
      <Band aria-labelledby={titleId}>
        <Title id={titleId} className="visually-hidden">
          Transaction at {txn.merchant}
        </Title>
        {caption && <p className="txn-caption">{caption}</p>}
        <div className="txn-summary">
          <ScoreHeadline score={txn.risk_score} level={txn.risk_level} flagged={txn.flagged_for_review} />
          <dl className="txn-fields">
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
        </div>
        <ScoreBar segments={segments} breakdown={txn.breakdown} level={txn.risk_level} onHighlight={setHighlighted} />
        {txn.rules_version && <RulesVersion version={txn.rules_version} txn={txn} />}
      </Band>

      <Band>
        <AssessmentColumns
          segments={segments}
          notTriggered={txn.indicators_not_triggered}
          highlighted={highlighted}
          explanation={explained}
          headingLevel={headingLevel + 1}
        />
      </Band>

      {txn.confirmation && (
        <Band>
          <section>
            <ConfirmationHeading level={headingLevel + 1} />
            <p className="txn-quiet">A simulated message to the customer. Nothing is sent anywhere.</p>
            <p>{txn.confirmation.message}</p>
            <p>{confirmationStatusLabel(txn.confirmation.status)}</p>
          </section>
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
    <>
      <Band aria-busy="true" aria-label="Loading transaction">
        <div className="txn-summary">
          <ScoreSkeleton />
          <div className="txn-fields" aria-hidden="true">
            {["4rem", "6rem", "7rem", "6rem", "9rem"].map((width, i) => (
              <div key={i} className="explanation-skeleton">
                <Skeleton width="3.5rem" height="var(--text-sm)" />
                <Skeleton width={width} />
              </div>
            ))}
          </div>
        </div>
        <Skeleton height="calc(var(--score-bar-height) + 3.5rem)" />
      </Band>
      <Band aria-hidden="true">
        <ColumnsSkeleton />
      </Band>
    </>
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
