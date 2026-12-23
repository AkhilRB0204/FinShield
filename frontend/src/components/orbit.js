/**
 * The orbit view's mapping, kept pure so it can be tested on its own. See
 * "Orbit view" in DESIGN.md.
 *
 * - The dashed ring is the customer's usual behaviour: a transaction with
 *   nothing unusual about it (risk score 0) sits on it.
 * - Distance outward from the ring is the engine's risk score, linearly, from
 *   the ring (0) to the outer edge (100). The score is the documented anomaly
 *   measure: deterministic, exact and already computed. Nothing is recomputed
 *   here; the score only places the point.
 * - Angle is the transaction's own clock time, clockwise from 00:00 at the top.
 *   It is read from the timestamp's text, so no time-zone conversion can move it.
 * - The customer's usual active hours are an arc on the ring.
 */

export const ORBIT = {
  // viewBox is centred on 0,0: -HALF..HALF in both directions.
  half: 218,
  ring: 78, // score 0
  edge: 172, // score 100
};

const clamp = (value, lo, hi) => Math.min(hi, Math.max(lo, value));

/** Hours since midnight (fractional), from "2026-11-16T15:16:28" as written. */
export function clockHours(iso) {
  const match = /T(\d{2}):(\d{2})/.exec(iso);
  if (!match) return 0;
  return Number(match[1]) + Number(match[2]) / 60;
}

/** Degrees clockwise from 00:00 at the top. */
export function angleFor(iso) {
  return (clockHours(iso) / 24) * 360;
}

/** Distance from the centre: the ring at score 0, the edge at score 100. */
export function radiusFor(score) {
  return ORBIT.ring + ((ORBIT.edge - ORBIT.ring) * clamp(score, 0, 100)) / 100;
}

/** SVG coordinates for an angle and radius (y grows downward). */
export function polar(angle, radius) {
  const rad = (angle * Math.PI) / 180;
  return { x: radius * Math.sin(rad), y: -radius * Math.cos(rad) };
}

/** "08:00-23:59" (the API's active_hours) -> [startAngle, endAngle], or null. */
export function activeArc(activeHours) {
  const match = /(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})/.exec(activeHours ?? "");
  if (!match) return null;
  const start = Number(match[1]) + Number(match[2]) / 60;
  // "23:59" is the end of the 23:00 hour: the arc runs to the next hour.
  const end = Number(match[3]) + (Number(match[4]) + 1) / 60;
  return [(start / 24) * 360, (end / 24) * 360];
}

/** An SVG arc path along a circle of `radius`, clockwise from `from` to `to` degrees. */
export function arcPath(from, to, radius) {
  const sweep = ((to - from) % 360 + 360) % 360 || 360;
  const a = polar(from, radius);
  const b = polar(from + Math.min(sweep, 359.99), radius);
  return `M ${a.x.toFixed(2)} ${a.y.toFixed(2)} A ${radius} ${radius} 0 ${sweep > 180 ? 1 : 0} 1 ${b.x.toFixed(2)} ${b.y.toFixed(2)}`;
}

// Interactive points closer than this (viewBox units: two hit radii) would hide
// one another or share a target, so they are pushed apart.
export const MIN_GAP = 20;

/**
 * Spread interactive points that would overlap. Each point keeps its radius,
 * which is its score, exactly; only its angle moves, by the smallest step
 * that clears every point already placed, alternating sides. Points are placed
 * most unusual first (ties by id), so the result is deterministic. `angle` is
 * where the point is drawn; `trueAngle` is its time of day.
 */
export function separate(points, minGap = MIN_GAP) {
  const placed = [];
  const order = [...points].sort((a, b) => b.txn.risk_score - a.txn.risk_score || a.id.localeCompare(b.id));
  for (const point of order) {
    // Degrees whose chord at this radius is exactly one gap (plus a hair, for rounding).
    const step = 2 * Math.asin(Math.min(1, (minGap + 1e-6) / (2 * point.radius))) * (180 / Math.PI);
    let angle = point.angle;
    for (let k = 1; k <= 24 && placed.some((q) => distance(polar(angle, point.radius), q) < minGap); k++) {
      angle = point.angle + Math.ceil(k / 2) * step * (k % 2 ? 1 : -1);
    }
    Object.assign(point, { trueAngle: point.angle, angle, nudged: angle !== point.angle, ...polar(angle, point.radius) });
    placed.push(point);
  }
  return points;
}

function distance(a, b) {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

/**
 * One point per transaction. `focal` is a set of ids to outline (the
 * transaction or case being viewed). Points scoring above 0 come last, so
 * they draw over the ring, and the focal ones last of all. Interactive points
 * that would overlap are spread apart (`separate`).
 */
export function orbitPoints(transactions, focal = new Set()) {
  const points = transactions.map((txn) => {
    const angle = angleFor(txn.timestamp);
    const radius = radiusFor(txn.risk_score);
    return {
      id: txn.transaction_id,
      txn,
      angle,
      trueAngle: angle,
      radius,
      ...polar(angle, radius),
      unusual: txn.risk_score > 0,
      focal: focal.has(txn.transaction_id),
      nudged: false,
    };
  });
  separate(points.filter((p) => p.unusual || p.focal));
  const rank = (p) => (p.focal ? 2 : p.unusual ? 1 : 0);
  return points.sort((a, b) => rank(a) - rank(b) || a.txn.risk_score - b.txn.risk_score);
}

/** The most unusual points, for screen readers and the keyboard: highest score first, ties by id. */
export function mostUnusual(points, count = 10) {
  return points
    .filter((p) => p.unusual)
    .sort((a, b) => b.txn.risk_score - a.txn.risk_score || a.id.localeCompare(b.id))
    .slice(0, count);
}
