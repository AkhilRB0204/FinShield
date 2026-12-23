import { useId, useState } from "react";

import { getNeighborhood } from "../api.js";
import { formatList, formatMoney, transactionNumber } from "../format.js";
import { useApi } from "../useApi.js";
import Skeleton from "./Skeleton.jsx";
import "./AccountGraph.css";

// A star chart, in SVG user units. Accounts are points; payments are thin lines from
// each sender to the payee. Senders sit in a column with their names and figures to
// the left of their point, so no line crosses a label; the payee's name is to its right.
const ROW = 44;
const NODE_H = 28;
const SENDER_X = 196; // sender points
const PAYEE_X = 330; // the payee's point
const WIDTH = PAYEE_X + 150;

const KIND_WORDS = { account: "account", merchant: "merchant", customer: "customer" };

/**
 * The accounts around one of the case's flagged transactions. Only transactions before it
 * are drawn, so the picture is what was known when it was scored.
 */
export default function AccountGraph({ timeline }) {
  const flagged = timeline
    .filter((t) => t.in_case && t.flagged_for_review)
    .sort((a, b) => b.risk_score - a.risk_score);
  const [chosen, setChosen] = useState(flagged[0]?.transaction_id ?? null);
  const id = useId();
  if (!chosen) return null;
  return (
    <section aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>Accounts around this transaction</h2>
      {flagged.length > 1 && (
        <div className="graph-choose" role="group" aria-label="Flagged transaction to show">
          {flagged.map((t) => (
            <button
              key={t.transaction_id}
              type="button"
              className="button-secondary"
              aria-pressed={t.transaction_id === chosen}
              onClick={() => setChosen(t.transaction_id)}
            >
              Transaction {transactionNumber(t.transaction_id)}
            </button>
          ))}
        </div>
      )}
      <Neighborhood key={chosen} transactionId={chosen} />
    </section>
  );
}

function Neighborhood({ transactionId }) {
  const loaded = useApi((signal) => getNeighborhood(transactionId, { signal }), [transactionId]);
  if (loaded.status === "loading") return <Skeleton height="12rem" />;
  if (loaded.status === "error") {
    return <p className="case-note">The accounts around this transaction could not be loaded.</p>;
  }
  return <Drawing data={loaded.data} />;
}

function Drawing({ data }) {
  const byId = Object.fromEntries(data.nodes.map((n) => [n.id, n]));
  const payee = data.nodes.find((n) => n.role === "payee");
  const customer = data.nodes.find((n) => n.role === "customer");
  const intoPayee = data.edges.filter((e) => e.target === payee.id);
  const senders = [customer, ...data.nodes.filter((n) => n.role === "other sender")];
  const otherPayees = data.nodes.filter((n) => n.role === "other payee");
  const height = Math.max(senders.length, 1) * ROW;
  const y = (i) => i * ROW + (ROW - NODE_H) / 2;
  const payeeY = (height - NODE_H) / 2;
  const kind = KIND_WORDS[payee.kind] ?? "payee";

  const sentence = [
    `In the ${data.window_days} days before Transaction ${transactionNumber(data.transaction_id)}, `,
    data.other_senders_to_payee === 0
      ? `no other customer paid ${payee.label}.`
      : `${data.other_senders_to_payee} other customer${data.other_senders_to_payee === 1 ? "" : "s"} paid ${payee.label}.`,
    data.payee_never_paid_before ? ` No one had paid this ${kind} before.` : "",
  ].join("");

  return (
    <figure className="graph">
      <p className="case-note">{sentence}</p>
      <svg
        className="graph-svg"
        viewBox={`-4 -4 ${WIDTH + 8} ${height + 8}`}
        role="img"
        aria-label={`${sentence} Payments into ${payee.label}, one line per customer.`}
      >
        {senders.map((n, i) => {
          const edge = intoPayee.find((e) => e.source === n.id);
          if (!edge) return null;
          return (
            <line
              key={`edge-${n.id}`}
              x1={SENDER_X}
              y1={y(i) + NODE_H / 2}
              x2={PAYEE_X}
              y2={payeeY + NODE_H / 2}
              className={["graph-edge", edge.focal && "graph-edge-focal", edge.flagged > 0 && "graph-edge-flagged"]
                .filter(Boolean)
                .join(" ")}
            />
          );
        })}
        {senders.map((n, i) => {
          const edge = intoPayee.find((e) => e.source === n.id);
          const figures = edge
            ? (edge.payments === 1 ? formatMoney(edge.total) : `${edge.payments} payments, ${formatMoney(edge.total)}`) +
              (edge.flagged > 0 ? `, ${edge.flagged} flagged` : "")
            : "";
          return (
            <Star key={n.id} node={n} x={SENDER_X} y={y(i) + NODE_H / 2} focal={n.role === "customer"} figures={figures} />
          );
        })}
        <Star node={payee} x={PAYEE_X} y={payeeY + NODE_H / 2} payee />
      </svg>
      <figcaption className="case-note">
        Only transactions before this one are used. Lines in the accent color are this case's payments; dashed lines
        include a flagged payment.
        {otherPayees.length > 0 && (
          <>
            {" "}
            {customer.label} also paid {formatList(otherPayees.map((n) => n.label))}
            {data.other_payees_of_customer > otherPayees.length
              ? `, and ${data.other_payees_of_customer - otherPayees.length} more`
              : ""}
            .
          </>
        )}
        {data.nodes.filter((n) => n.role === "other sender").length < data.other_senders_to_payee &&
          ` The ${data.shown_limit} most recent senders are drawn.`}
      </figcaption>
    </figure>
  );
}

/** One account: a point, its name, and (for a sender) what it paid the payee. */
function Star({ node, x, y, focal = false, payee = false, figures = "" }) {
  const name = node.label.length > 22 ? `${node.label.slice(0, 21)}…` : node.label;
  const className = ["graph-star", focal && "graph-star-focal", payee && "graph-star-payee"].filter(Boolean).join(" ");
  return (
    <g className={className}>
      {(focal || payee) && <circle cx={x} cy={y} r={9} className="graph-star-ring" />}
      <circle cx={x} cy={y} r={focal ? 5.5 : payee ? 5 : 3.5} className="graph-star-point" />
      {payee ? (
        <text x={x + 16} y={y} dominantBaseline="central" className="graph-star-name">
          {name}
        </text>
      ) : (
        <>
          <text x={x - 14} y={y - 6} textAnchor="end" className="graph-star-name">
            {name}
          </text>
          <text x={x - 14} y={y + 9} textAnchor="end" className="graph-star-figures">
            {figures}
          </text>
        </>
      )}
    </g>
  );
}
