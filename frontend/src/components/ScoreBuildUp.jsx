import { useLayoutEffect, useRef, useState } from "react";

import { formatPoints, riskFill } from "../format.js";
import "./ScoreBuildUp.css";

/**
 * The score build-up: FinShield's one bold element. See "The score build-up" in
 * DESIGN.md.
 *
 * Segments are the triggered indicators and the compound bonus, ordered by
 * points, largest first (ties keep the API's order), so the bar reads in the
 * same order as the ranked list beneath it. Each is as wide as its TRUE points.
 * The track spans 0 to max(max_score, uncapped_score), so a capped score shows
 * what was cut off as a faint overflow past the cap line. Every figure comes
 * from the API's `breakdown`; nothing is recomputed.
 */
export function scoreSegments(indicators, breakdown) {
  const parts = indicators.map((i) => ({ label: i.indicator, points: i.points, detail: i.detail }));
  if (breakdown.compound_bonus > 0) {
    // Strips float noise (1.1600000000000001) without rounding a configured value.
    const multiplier = Number(breakdown.compound_multiplier.toPrecision(12));
    parts.push({
      label: "Compound bonus",
      points: breakdown.compound_bonus,
      bonus: true,
      detail:
        `${indicators.length} indicators were triggered together, so their combined ` +
        `${formatPoints(breakdown.indicator_points)} points are multiplied by ${multiplier}.`,
    });
  }
  // Array.prototype.sort is stable, so equal points keep the API's order.
  parts.sort((a, b) => b.points - a.points);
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

/** Tick positions in points: every 5 from 0 to the maximum score. */
export function ticks(maxScore) {
  const out = [];
  for (let t = 0; t <= maxScore; t += 5) out.push(t);
  return out;
}
// px of air a label needs inside its segment.
const LABEL_PADDING = 6;

/**
 * Which labels fit inside their own segment, measured against the track and
 * again on resize. A label that does not fit is shown only on hover or focus,
 * so labels never collide and all sit on one baseline.
 */
function useFits(segments) {
  const trackRef = useRef(null);
  const measureRefs = useRef([]);
  const [fits, setFits] = useState(() => segments.map(() => false));

  useLayoutEffect(() => {
    const track = trackRef.current;
    if (!track) return undefined;
    const compute = () => {
      const width = track.clientWidth;
      setFits(
        segments.map((segment, i) => {
          const label = measureRefs.current[i]?.offsetWidth ?? 0;
          return label > 0 && label + LABEL_PADDING <= segment.width * width;
        }),
      );
    };
    compute();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(compute);
    observer?.observe(track);
    let live = true;
    document.fonts?.ready.then(() => live && compute());
    return () => {
      live = false;
      observer?.disconnect();
    };
  }, [segments]);

  return { trackRef, measureRefs, fits };
}

/**
 * `score` is the engine's final score. The fill runs once, left to right, to
 * where the drawn segments end; each label fades in as the fill reaches it.
 * `onHighlight(index | null)` hears hover and focus on a segment.
 */
export default function ScoreBuildUp({ segments, breakdown, level, score, onHighlight = () => {} }) {
  const { trackRef, measureRefs, fits } = useFits(segments);
  const [active, setActive] = useState(null);
  const span = buildSpan(breakdown);
  const last = segments[segments.length - 1];
  const end = last ? last.start + last.width : 0;
  const threshold = breakdown.review_threshold / span;
  const cap = breakdown.capped ? breakdown.cap / span : null;

  const activate = (index) => {
    setActive(index);
    onHighlight(index);
  };
  // A label appears when the fill passes the middle of its segment.
  const delay = (segment) =>
    end > 0 ? `calc(var(--build-duration) * ${(segment.start + segment.width / 2) / end})` : "0ms";

  const row = (className, style) => (
    <div className={className} style={style} aria-hidden="true">
      {segments.map((segment, i) => (
        <div
          key={i}
          className="build-segment"
          data-active={active === i || undefined}
          style={{
            left: pct(segment.start),
            width: pct(segment.width),
            // Lock-on: each segment fills in turn, over its share of the 600ms.
            "--seg-delay": end > 0 ? `calc(var(--build-duration) * ${segment.start / end})` : "0ms",
            "--seg-duration": end > 0 ? `calc(var(--build-duration) * ${segment.width / end})` : "0ms",
          }}
        />
      ))}
    </div>
  );

  return (
    <div className="build" style={{ "--risk-fill": riskFill(level) }}>
      <div className="build-visual">
        <div className="build-axis" aria-hidden="true">
          {/* Centered on its tick unless that would run past either end of the track. */}
          <span
            className="build-axis-label"
            data-anchor={threshold < 0.35 ? "start" : threshold > 0.65 ? "end" : "center"}
            style={{ left: pct(threshold) }}
          >
            Review threshold {formatPoints(breakdown.review_threshold)}
          </span>
        </div>
        <div className="build-track" ref={trackRef}>
          <div className="build-fill" style={{ "--fill-end": pct(1 - end) }}>
            {cap !== null && row("build-row build-row-overflow")}
            {/* Solid up to the cap; the faint copy beneath shows what the cap removed. */}
            {row("build-row build-row-solid", cap !== null ? { "--cap-clip": pct(1 - cap) } : undefined)}
          </div>
          {cap !== null && <div className="build-cap" style={{ left: pct(cap) }} aria-hidden="true" />}
          <div className="build-threshold" style={{ left: pct(threshold) }} aria-hidden="true" />
          {/* One focusable target per segment, named for screen readers and keyboards. */}
          <div className="build-targets">
            {segments.map((segment, i) => (
              <button
                key={i}
                type="button"
                className="build-target"
                style={{ left: pct(segment.start), width: pct(segment.width) }}
                aria-label={`${segment.label}: ${formatPoints(segment.points)} points`}
                onMouseEnter={() => activate(i)}
                onMouseLeave={() => activate(null)}
                onFocus={() => activate(i)}
                onBlur={() => activate(null)}
              />
            ))}
          </div>
        </div>
        {/* Instrument scale: minor ticks every 5 points, major every 10, 0 and the maximum labelled. */}
        <div className="build-scale" aria-hidden="true">
          {ticks(breakdown.max_score).map((t) => (
            <span
              key={t}
              className={t % 10 === 0 ? "build-tick build-tick-major" : "build-tick"}
              style={{ left: pct(t / span) }}
            />
          ))}
          <span className="build-scale-label" style={{ left: 0 }}>
            0
          </span>
          <span className="build-scale-label build-scale-end" style={{ left: pct(breakdown.max_score / span) }}>
            {breakdown.max_score}
          </span>
        </div>
        <div className="build-labels" aria-hidden="true">
          {segments.map((segment, i) => {
            if (fits[i]) {
              return (
                <span
                  key={i}
                  className="build-label"
                  data-active={active === i || undefined}
                  style={{ left: pct(segment.start + segment.width / 2), "--label-delay": delay(segment) }}
                >
                  {formatPoints(segment.points)}
                </span>
              );
            }
            if (active !== i) return null;
            // A narrow segment's label, on hover or focus: on the same baseline,
            // above the others, kept inside the track.
            const middle = segment.start + segment.width / 2;
            return (
              <span
                key={i}
                className="build-label build-label-pop"
                data-anchor={middle < 0.15 ? "start" : middle > 0.85 ? "end" : "center"}
                style={{ left: pct(middle) }}
              >
                {segment.label} {formatPoints(segment.points)}
              </span>
            );
          })}
        </div>
        <div className="build-measure" aria-hidden="true">
          {segments.map((segment, i) => (
            <span key={i} ref={(el) => (measureRefs.current[i] = el)} className="build-label">
              {formatPoints(segment.points)}
            </span>
          ))}
        </div>
      </div>
      {breakdown.capped && (
        <p className="build-note">
          Capped at {formatPoints(breakdown.cap)} from {formatPoints(breakdown.uncapped_score)}
          {breakdown.cap_reason && <>. {breakdown.cap_reason}</>}
        </p>
      )}
      <ul className="visually-hidden">
        {breakdown.capped && (
          <li>
            Capped at {formatPoints(breakdown.cap)} from {formatPoints(breakdown.uncapped_score)}
          </li>
        )}
        <li>Final score: {formatPoints(score)}</li>
        <li>Review threshold: {formatPoints(breakdown.review_threshold)}</li>
      </ul>
    </div>
  );
}
