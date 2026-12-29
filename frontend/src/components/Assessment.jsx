import { useId, useState } from "react";

import Disclosure from "./Disclosure.jsx";
import ErrorNotice from "./ErrorNotice.jsx";
import RankedList from "./RankedList.jsx";
import ScoreBuildUp from "./ScoreBuildUp.jsx";
import Skeleton from "./Skeleton.jsx";
import { baselineNote, explanationSourceNote, formatList, formatPoints, riskFill, riskLevelLabel } from "../format.js";
import "./Assessment.css";
import { HiddenNote } from "./PrivacyNotice.jsx";

/**
 * The evidence panel: how a score was built, the indicators behind it, and why
 * and what to do. Shared by Analyze, Screen, the transaction detail page and
 * the home demonstration. The only raised surface on any page.
 *
 * One grid, three areas. On wide screens the score, its build-up and the
 * ranked indicators fill the left column and the explanation the right; on
 * narrow screens they stack as score, explanation, indicators.
 *
 * `assessment` is `{ score, level, flagged, breakdown, notTriggered }`, plus
 * `baseline: { strength, prior }` for a transaction (absent for a message), and
 * `segments` comes from `scoreSegments` (largest first). `explanation` is
 * `{ status, data, error, retry }`.
 */
export function EvidencePanel({ assessment, segments, explanation, headingLevel = 2 }) {
  const [highlighted, setHighlighted] = useState(null);
  const id = useId();
  const H = `h${headingLevel}`;
  const { score, level, flagged, breakdown, notTriggered, baseline } = assessment;
  const baselineText = baselineNote(baseline?.strength, baseline?.prior, level);

  return (
    <div className="evidence">
      <section className="evidence-score" aria-labelledby={`${id}-score`}>
        <H id={`${id}-score`} className="visually-hidden">
          Risk score
        </H>
        <ScoreHeadline score={score} level={level} flagged={flagged} />
        {baselineText && (
          <p className={`score-baseline${baseline.strength === "strong" ? "" : " is-weak"}`}>{baselineText}</p>
        )}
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
        <ScoreSummary score={score} level={level} segments={segments} />
        <ExplanationPanel state={explanation} segments={segments} headingLevel={headingLevel} />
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
            }))}
          />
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

/**
 * One summary sentence, then one short line per indicator in the bar's order.
 * Built from the engine's figures, so it never waits on the model.
 */
export function ScoreSummary({ score, level, segments }) {
  const indicators = segments.filter((s) => !s.bonus).length;
  const bonus = segments.some((s) => s.bonus);
  const lead = `Scored ${formatPoints(score)}, ${riskLevelLabel(level).toLowerCase()} risk`;
  const sentence =
    indicators === 0
      ? `${lead}: no indicators were triggered.`
      : `${lead}, from ${indicators} ${indicators === 1 ? "indicator" : "indicators"}${bonus ? " and a compound bonus" : ""}.`;
  return (
    <>
      <p className="explain-summary">{sentence}</p>
      {segments.length > 0 && (
        <ol className="explain-lines" aria-label="Points by indicator, largest first">
          {segments.map((segment, i) => (
            <li key={i}>
              {segment.label} adds {formatPoints(segment.points)} points
            </li>
          ))}
        </ol>
      )}
    </>
  );
}

/**
 * The recommended action, then "Show details": the written explanation and the
 * detector's own text for each indicator. `state` is `{ status, data, error, retry }`.
 */
function ExplanationPanel({ state, segments, headingLevel }) {
  const Sub = `h${headingLevel + 1}`;
  if (state.status === "loading") {
    return (
      <div className="evidence-skeleton" aria-busy="true" aria-label="Writing the explanation">
        <Skeleton height="3.5rem" />
        <Skeleton width="8rem" />
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <>
        <ErrorNotice error={state.error} subject="The explanation" onRetry={state.retry} />
        <p className="quiet">The score and its indicators are unaffected.</p>
        <DetectorDetails segments={segments} />
      </>
    );
  }
  const { explanation, action, explanation_source: source, explanation_parts: parts } = state.data;
  return (
    <>
      {parts?.personal_details_hidden && <HiddenNote />}
      <div className="action">
        <Sub className="action-label">Recommended action</Sub>
        <p className="action-text">{action}</p>
      </div>
      <Disclosure className="explain-details" summary="Show details">
        <div className="explain-details-body">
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
          <DetectorText segments={segments} />
          <p className="explanation-source">{explanationSourceNote(source)}</p>
        </div>
      </Disclosure>
    </>
  );
}

/** Only the detector text, when the written explanation could not be loaded. */
function DetectorDetails({ segments }) {
  if (segments.length === 0) return null;
  return (
    <Disclosure className="explain-details" summary="Show details">
      <div className="explain-details-body">
        <DetectorText segments={segments} />
      </div>
    </Disclosure>
  );
}

function DetectorText({ segments }) {
  if (segments.length === 0) return null;
  return (
    <dl className="detector-text">
      {segments.map((segment, i) => (
        <div key={i}>
          <dt>{segment.label}</dt>
          <dd>{segment.detail}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The panel's shape while the score loads. Static: skeletons never shimmer. */
export function EvidenceSkeleton() {
  return (
    <div className="evidence" aria-busy="true" aria-label="Loading the assessment">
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
      <div className="evidence-indicators evidence-skeleton">
        <Skeleton width="12rem" height="var(--text-heading)" />
        <Skeleton />
        <Skeleton width="70%" />
      </div>
    </div>
  );
}
