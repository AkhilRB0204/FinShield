import { useId, useState } from "react";

import { getNeighborhood } from "../api.js";
import { formatList, formatMoney, transactionNumber } from "../format.js";
import { useApi } from "../useApi.js";
import Skeleton from "./Skeleton.jsx";
import "./AccountGraph.css";

// Layout, in SVG user units. The payee sits in the middle; everyone who paid it in the
// window is on the left, the case's customer first.
const ROW = 44;
const NODE_W = 150;
const NODE_H = 28;
const LEFT_X = 0;
const PAYEE_X = 300;
const WIDTH = PAYEE_X + NODE_W;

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
          const y1 = y(i) + NODE_H / 2;
          const y2 = payeeY + NODE_H / 2;
          return (
            <g key={`edge-${n.id}`}>
              <line
                x1={LEFT_X + NODE_W}
                y1={y1}
                x2={PAYEE_X}
                y2={y2}
                className={["graph-edge", edge.focal && "graph-edge-focal", edge.flagged > 0 && "graph-edge-flagged"]
                  .filter(Boolean)
                  .join(" ")}
              />
              <text x={LEFT_X + NODE_W + 8} y={y1 - 4} className="graph-edge-label">
                {edge.payments === 1 ? formatMoney(edge.total) : `${edge.payments} payments, ${formatMoney(edge.total)}`}
                {edge.flagged > 0 ? `, ${edge.flagged} flagged` : ""}
              </text>
            </g>
          );
        })}
        {senders.map((n, i) => (
          <Node key={n.id} node={n} x={LEFT_X} y={y(i)} focal={n.role === "customer"} />
        ))}
        <Node node={payee} x={PAYEE_X} y={payeeY} focal />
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

function Node({ node, x, y, focal }) {
  return (
    <g className={focal ? "graph-node graph-node-focal" : "graph-node"}>
      <rect x={x} y={y} width={NODE_W} height={NODE_H} />
      <text x={x + 8} y={y + NODE_H / 2} dominantBaseline="central">
        {node.label.length > 20 ? `${node.label.slice(0, 19)}…` : node.label}
      </text>
    </g>
  );
}
