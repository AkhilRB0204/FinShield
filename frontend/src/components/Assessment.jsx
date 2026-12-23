import { useId, useState } from "react";

import Disclosure from "./Disclosure.jsx";
import ErrorNotice from "./ErrorNotice.jsx";
import RankedList from "./RankedList.jsx";
import ScoreBuildUp from "./ScoreBuildUp.jsx";
import Skeleton from "./Skeleton.jsx";
import { explanationSourceNote, formatList, formatPoints, riskFill, riskLevelLabel } from "../format.js";
import "./Assessment.css";

/**
 * The evidence panel: how a score was built (left), why and what to do
 * (right), and the triggered indicators ranked by points (below). Shared by
 * Analyze, Screen, the transaction detail page and the home demonstration.
 * The only raised surface on any page.
 *
 * `assessment` is `{ score, level, flagged, breakdown, notTriggered }` and
 * `segments` comes from `scoreSegments`. `explanation` is
 * `{ status, data, error, retry }`.
 */
export function EvidencePanel({ assessment, segments, explanation, headingLevel = 2 }) {
  const [highlighted, setHighlighted] = useState(null);
  const id = useId();
  const H = `h${headingLevel}`;
  const { score, level, flagged, breakdown, notTriggered } = assessment;

  return (
    <div className="evidence">
      <div className="evidence-top">
        <section className="evidence-score" aria-labelledby={`${id}-score`}>
          <H id={`${id}-score`} className="visually-hidden">
            Risk score
          </H>
          <ScoreHeadline score={score} level={level} flagged={flagged} />
          <ScoreBuildUp
            segments={segments}
            breakdown={breakdown}
            level={level}
            score={score}
            onHighlight={setHighlighted}
          />
        </section>
        <section className="evidence-explain" aria-labelledby={`${id}-why`}>
          <H id={`${id}-why`} className="evidence-heading">
            Why this score
          </H>
          <ExplanationPanel state={explanation} headingLevel={headingLevel} />
        </section>
      </div>

      <section className="evidence-indicators" aria-labelledby={`${id}-indicators`}>
        <H id={`${id}-indicators`} className="evidence-heading">
          Triggered indicators
        </H>
        {segments.length === 0 ? (
          <p className="quiet">No indicators were triggered.</p>
        ) : (
          <RankedList
            label="Triggered indicators by points"
            fill={riskFill(level)}
            valueLabel="points"
            highlighted={highlighted}
            items={segments.map((segment) => ({
              label: segment.label,
              value: segment.points,
              display: formatPoints(segment.points),
              detail: segment.detail,
              numbered: segment.label !== "Compound bonus",
            }))}
          />
        )}
        {notTriggered.length > 0 && (
          <Disclosure className="evidence-not-triggered" summary={`Checked and not triggered (${notTriggered.length})`}>
            <ul className="not-triggered">
              {notTriggered.map((label) => (
                <li key={label}>{label}</li>
              ))}
            </ul>
          </Disclosure>
        )}
      </section>
    </div>
  );
}

/** The numeral, the level written out beside its swatch, and the review status. */
export function ScoreHeadline({ score, level, flagged }) {
  return (
    <div className="score-headline">
      <p className="score-numeral">
        <span className="visually-hidden">Risk score </span>
        {formatPoints(score)}
      </p>
      <div className="score-meta">
        <p className="score-level">
          <span className="score-swatch" style={{ background: riskFill(level) }} aria-hidden="true" />
          {riskLevelLabel(level)} risk
        </p>
        <p className="score-review">{flagged ? "Flagged for review" : "Below the review threshold"}</p>
      </div>
    </div>
  );
}

function ExplanationPanel({ state, headingLevel }) {
  const Sub = `h${headingLevel + 1}`;
  if (state.status === "loading") {
    return (
      <div className="evidence-skeleton" aria-busy="true" aria-label="Writing the explanation">
        <Skeleton height="1.1em" />
        <Skeleton height="1.1em" />
        <Skeleton height="1.1em" width="60%" />
        <Skeleton height="3.5rem" />
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <>
        <ErrorNotice error={state.error} subject="The explanation" onRetry={state.retry} />
        <p className="quiet">The score and its indicators are unaffected.</p>
      </>
    );
  }
  const { explanation, action, explanation_source: source, explanation_parts: parts } = state.data;
  return (
    <>
      {/* Model output: rendered as text only, never as HTML or Markdown. */}
      {parts ? (
        <>
          <p className="explanation-prose">{parts.summary}</p>
          {parts.indicators_mentioned.length > 0 && (
            <p className="explanation-covers">
              <span className="explanation-covers-label">Indicators described</span>{" "}
              {formatList(parts.indicators_mentioned)}
            </p>
          )}
          {parts.caveats.length > 0 && (
            <ul className="explanation-caveats" aria-label="Caveats">
              {parts.caveats.map((caveat, i) => (
                <li key={i}>{caveat}</li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <p className="explanation-prose">{explanation}</p>
      )}
      <div className="action">
        <Sub className="action-label">Recommended action</Sub>
        <p className="action-text">{action}</p>
      </div>
      <p className="explanation-source">{explanationSourceNote(source)}</p>
    </>
  );
}

/** The panel's shape while the score loads. Static: skeletons never shimmer. */
export function EvidenceSkeleton() {
  return (
    <div className="evidence" aria-busy="true" aria-label="Loading the assessment">
      <div className="evidence-top">
        <div className="evidence-score evidence-skeleton">
          <Skeleton width="8rem" height="var(--text-score)" />
          <Skeleton width="10rem" />
          <Skeleton height="calc(var(--build-height) + 3.5rem)" />
        </div>
        <div className="evidence-explain evidence-skeleton">
          <Skeleton width="9rem" height="var(--text-heading)" />
          <Skeleton height="1.1em" />
          <Skeleton height="1.1em" />
          <Skeleton height="1.1em" width="60%" />
        </div>
      </div>
      <div className="evidence-indicators evidence-skeleton">
        <Skeleton width="12rem" height="var(--text-heading)" />
        <Skeleton />
        <Skeleton width="70%" />
      </div>
    </div>
  );
}
