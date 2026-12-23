import { BarLabels, useBarLabels } from "./BarLabels.jsx";
import { formatPoints, riskFill } from "../format.js";
import "./ScoreBuildUp.css";

/**
 * The score build-up: FinShield's one bold element. See "The score build-up" in
 * DESIGN.md.
 *
 * Segments are one per triggered indicator in API order (most points first),
 * then the compound bonus, each as wide as its TRUE points. The track spans
 * 0 to max(max_score, uncapped_score), so a capped score shows what was cut off
 * as a faint overflow past the cap line instead of shrinking every segment.
 * Every figure comes from the API's `breakdown`; nothing is recomputed.
 */
export function scoreSegments(indicators, breakdown) {
  const parts = indicators.map((i) => ({ label: i.indicator, points: i.points, detail: i.detail }));
  if (breakdown.compound_bonus > 0) {
    // Strips float noise (1.1600000000000001) without rounding a configured value.
    const multiplier = Number(breakdown.compound_multiplier.toPrecision(12));
    parts.push({
      label: "Compound bonus",
      points: breakdown.compound_bonus,
      detail:
        `${indicators.length} indicators were triggered together, so their combined ` +
        `${formatPoints(breakdown.indicator_points)} points are multiplied by ${multiplier}.`,
    });
  }
  const span = buildSpan(breakdown);
  let start = 0;
  return parts.map((part) => {
    const width = part.points / span;
    const segment = { ...part, start, width };
    start += width;
    return segment;
  });
}

/** The track's full scale: normally max_score, wider only when the raw total ran past it. */
export function buildSpan(breakdown) {
  return breakdown.capped ? Math.max(breakdown.max_score, breakdown.uncapped_score) : breakdown.max_score;
}

const pct = (fraction) => `${fraction * 100}%`;

// Each segment carries its points; its name is in the ranked list directly
// below, in the same order, and in the visually hidden list for screen readers.
function renderLabel(segment) {
  return <span className="bar-label-figure">{formatPoints(segment.points)}</span>;
}

/**
 * `score` is the engine's final score. The fill runs once, left to right, to
 * where the drawn segments end (the uncapped total); each label fades in as the
 * fill reaches its segment. A new `key` on the component replays it.
 */
export default function ScoreBuildUp({ segments, breakdown, level, score, onHighlight = () => {} }) {
  const labels = useBarLabels(segments);
  const span = buildSpan(breakdown);
  const end = segments.length > 0 ? segments[segments.length - 1].start + segments[segments.length - 1].width : 0;
  const threshold = breakdown.review_threshold / span;
  const cap = breakdown.capped ? breakdown.cap / span : null;

  const hover = (index) => ({
    onMouseEnter: () => onHighlight(index),
    onMouseLeave: () => onHighlight(null),
  });
  // A label appears when the fill passes the middle of its segment.
  const labelStyle = (segment) => ({
    "--label-delay": end > 0 ? `calc(var(--build-duration) * ${(segment.start + segment.width / 2) / end})` : "0ms",
  });

  const row = (className, style) => (
    <div className={className} style={style}>
      {segments.map((segment, i) => (
        <div
          key={i}
          className="build-segment"
          style={{ left: pct(segment.start), width: pct(segment.width) }}
          {...hover(i)}
        />
      ))}
    </div>
  );

  return (
    <div className="build" style={{ "--risk-fill": riskFill(level) }}>
      <div className="build-visual" aria-hidden="true">
        <div className="build-axis">
          {/* Centered on its tick unless that would run past either end of the track. */}
          <span
            className="build-axis-label"
            data-anchor={threshold < 0.35 ? "start" : threshold > 0.65 ? "end" : "center"}
            style={{ left: pct(threshold) }}
          >
            Review threshold {formatPoints(breakdown.review_threshold)}
          </span>
        </div>
        <div className="build-track" ref={labels.trackRef}>
          <div className="build-fill" style={{ "--fill-end": pct(1 - end) }}>
            {cap !== null && row("build-row build-row-overflow")}
            {/* Solid up to the cap; the faint copy beneath shows what the cap removed. */}
            {row("build-row build-row-solid", cap !== null ? { "--cap-clip": pct(1 - cap) } : undefined)}
          </div>
          {cap !== null && <div className="build-cap" style={{ left: pct(cap) }} />}
          <div className="build-threshold" style={{ left: pct(threshold) }} />
        </div>
        <BarLabels
          items={segments}
          labels={labels}
          renderLabel={renderLabel}
          hover={hover}
          labelStyle={labelStyle}
        />
      </div>
      {breakdown.capped && (
        <p className="build-note">
          Capped at {formatPoints(breakdown.cap)} from {formatPoints(breakdown.uncapped_score)}
          {breakdown.cap_reason && <>. {breakdown.cap_reason}</>}
        </p>
      )}
      <ol className="visually-hidden" aria-label="How the score was built">
        {segments.map((segment, i) => (
          <li key={i}>
            {segment.label}: {formatPoints(segment.points)} points
          </li>
        ))}
        {breakdown.capped && (
          <li>
            Capped at {formatPoints(breakdown.cap)} from {formatPoints(breakdown.uncapped_score)}
          </li>
        )}
        <li>Final score: {formatPoints(score)}</li>
        <li>Review threshold: {formatPoints(breakdown.review_threshold)}</li>
      </ol>
    </div>
  );
}
