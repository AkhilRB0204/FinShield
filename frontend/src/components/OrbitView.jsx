import { useId, useState } from "react";
import { Link, useNavigate } from "react-router";

import { listTransactions } from "../api.js";
import { customerLabel, formatMoney, formatPoints, riskLevelLabel, transactionNumber } from "../format.js";
import { useApi } from "../useApi.js";
import { useOptionalUser } from "../UserContext.jsx";
import ErrorNotice from "./ErrorNotice.jsx";
import Skeleton from "./Skeleton.jsx";
import { ORBIT, activeArc, arcPath, mostUnusual, orbitPoints, polar, radiusFor } from "./orbit.js";
import "./OrbitView.css";

const RECENT = 100;
const HOURS = [0, 3, 6, 9, 12, 15, 18, 21];

// Fixed lookups, so no CSS value is built from API text. Risk marks on navy.
const POINT_FILL = {
  low: "var(--risk-low-on-navy)",
  medium: "var(--risk-medium-on-navy)",
  high: "var(--risk-high-on-navy)",
  critical: "var(--risk-critical-on-navy)",
};

const txnLabel = (id) => `Transaction ${transactionNumber(id)}`;

/**
 * The orbit view: a customer's recent transactions around their usual
 * behaviour. See "Orbit view" in DESIGN.md and the mapping in `orbit.js`.
 * `focal` holds the ids of the transaction or case being viewed.
 */
export default function OrbitView({ userId, focal = [], headingLevel = 2 }) {
  const users = useOptionalUser()?.users ?? [];
  const profile = users.find((u) => u.user_id === userId) ?? null;
  const recent = useApi(
    (signal) => listTransactions({ userId, limit: RECENT, signal }),
    [userId],
  );
  const H = `h${headingLevel}`;
  const id = useId();

  return (
    <section className="orbit on-navy" aria-labelledby={`${id}-title`}>
      <H id={`${id}-title`} className="orbit-title">
        {customerLabel(userId)}&rsquo;s orbit
      </H>
      <p className="orbit-lede">
        Their {RECENT} most recent transactions. Angle is the time of day; distance from the dashed ring is the
        risk score, so anything far from it stands out.
      </p>
      {recent.status === "error" && (
        <ErrorNotice error={recent.error} subject="The customer's transactions" onRetry={recent.retry} />
      )}
      {recent.status === "loading" && <Skeleton height="18rem" />}
      {recent.status === "ready" && (
        <OrbitChart transactions={recent.data} profile={profile} focal={new Set(focal)} titleId={`${id}-title`} />
      )}
    </section>
  );
}

function OrbitChart({ transactions, profile, focal, titleId }) {
  const navigate = useNavigate();
  const [active, setActive] = useState(null);
  const points = orbitPoints(transactions, focal);
  const ranked = mostUnusual(points);
  const arc = activeArc(profile?.active_hours);
  const threshold = radiusFor(30);
  const open = (point) => navigate(`/txn/${encodeURIComponent(point.id)}`);
  const half = ORBIT.half;

  return (
    <div className="orbit-body">
      <div className="orbit-figure">
        <svg
          className="orbit-svg"
          viewBox={`${-half} ${-half} ${half * 2} ${half * 2}`}
          role="group"
          aria-labelledby={titleId}
          aria-describedby={`${titleId}-list`}
        >
          {/* Hour spokes and labels: the clock face. */}
          <g aria-hidden="true">
            {HOURS.map((h) => {
              const angle = (h / 24) * 360;
              const inner = polar(angle, ORBIT.ring - 30);
              const outer = polar(angle, ORBIT.edge + 4);
              const label = polar(angle, ORBIT.edge + 22);
              return (
                <g key={h}>
                  <line className="orbit-spoke" x1={inner.x} y1={inner.y} x2={outer.x} y2={outer.y} />
                  <text className="orbit-hour" x={label.x} y={label.y} textAnchor="middle" dominantBaseline="middle">
                    {String(h).padStart(2, "0")}:00
                  </text>
                </g>
              );
            })}
            <circle className="orbit-edge" r={ORBIT.edge} />
            {/* Review threshold: past this ring, a transaction is flagged. */}
            <circle className="orbit-threshold" r={threshold} />
            {/* Usual behaviour: the dashed ring, and the usual hours on it. */}
            <circle className="orbit-ring" r={ORBIT.ring} />
            {arc && <path className="orbit-active" d={arcPath(arc[0], arc[1], ORBIT.ring)} />}
          </g>

          {points.map((point) => {
            const interactive = point.unusual || point.focal;
            const label =
              `${txnLabel(point.id)}, ${formatMoney(point.txn.amount)}, ` +
              `score ${formatPoints(point.txn.risk_score)}, ${riskLevelLabel(point.txn.risk_level)} risk`;
            const show = () => setActive(point);
            const hide = () => setActive((current) => (current?.id === point.id ? null : current));
            return (
              <g
                key={point.id}
                className="orbit-point"
                data-unusual={point.unusual || undefined}
                data-focal={point.focal || undefined}
                style={{ "--a": `${point.angle}deg`, "--r": point.radius, "--r0": ORBIT.ring }}
                {...(interactive
                  ? {
                      role: "link",
                      tabIndex: 0,
                      "aria-label": label,
                      onKeyDown: (event) => {
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          open(point);
                        }
                      },
                      onFocus: show,
                      onBlur: hide,
                    }
                  : { "aria-hidden": true })}
                onMouseEnter={show}
                onMouseLeave={hide}
                onClick={() => open(point)}
              >
                {/* A larger transparent target, so small points are easy to hit. */}
                <circle className="orbit-hit" r={10} />
                {point.focal && <circle className="orbit-focal" r={9} />}
                <circle
                  className="orbit-dot"
                  r={point.focal ? 6 : point.unusual ? 4.5 : 2.5}
                  style={{ fill: point.unusual ? POINT_FILL[point.txn.risk_level] : undefined }}
                />
              </g>
            );
          })}
        </svg>
        {active && <Readout point={active} />}
      </div>

      <div className="orbit-side">
      <dl className="orbit-legend">
        <div>
          <dt>
            <span className="orbit-key orbit-key-ring" aria-hidden="true" />
            Usual
          </dt>
          <dd>
            {profile
              ? `Average ${formatMoney(profile.average_amount)}, active ${profile.active_hours}`
              : "Their usual behaviour"}
          </dd>
        </div>
        <div>
          <dt>
            <span className="orbit-key orbit-key-threshold" aria-hidden="true" />
            Review threshold
          </dt>
          <dd>Points beyond this ring score 30.0 or more and are flagged</dd>
        </div>
        <div>
          <dt>
            <span className="orbit-key orbit-key-normal" aria-hidden="true" />
            Nothing unusual
          </dt>
          <dd>
            {points.filter((p) => !p.unusual).length} of {points.length} on the ring
          </dd>
        </div>
      </dl>

      <div id={`${titleId}-list`} className="orbit-ranked">
        <h3 className="orbit-ranked-title">Furthest from usual</h3>
        {ranked.length === 0 ? (
          <p className="orbit-ranked-none">None of these transactions has anything unusual about it.</p>
        ) : (
          <ol>
            {ranked.slice(0, 5).map((p) => (
              <li key={p.id}>
                <Link to={`/txn/${encodeURIComponent(p.id)}`}>{txnLabel(p.id)}</Link>
                <span>{formatMoney(p.txn.amount)}</span>
                <span>
                  {formatPoints(p.txn.risk_score)} {riskLevelLabel(p.txn.risk_level)}
                </span>
              </li>
            ))}
          </ol>
        )}
      </div>
      </div>
    </div>
  );
}

/** What a hovered or focused point is: its id, amount and score. */
function Readout({ point }) {
  const half = ORBIT.half;
  const left = ((point.x + half) / (half * 2)) * 100;
  const top = ((point.y + half) / (half * 2)) * 100;
  return (
    <div
      className="orbit-readout"
      style={{ left: `${left}%`, top: `${top}%` }}
      data-side={left > 60 ? "left" : "right"}
      aria-hidden="true"
    >
      <span className="orbit-readout-id">{txnLabel(point.id)}</span>
      <span>{formatMoney(point.txn.amount)}</span>
      <span>
        Score {formatPoints(point.txn.risk_score)}, {riskLevelLabel(point.txn.risk_level)}
      </span>
    </div>
  );
}
