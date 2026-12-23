import "./RankedList.css";

/**
 * A ranked list with a small bar per row: triggered indicators by points,
 * indicators by how often they fired, false positives by indicator. Replaces
 * a grid of identical cards and the Recharts bar chart.
 *
 * `items` are `{ label, value, display, detail? }`, already in rank order.
 * `display` is the formatted figure (the API's number, formatted, never
 * recomputed); `value` only sizes the bar. `fill` is a CSS value from a fixed
 * lookup, never from API text. Rows whose `numbered` is false (the compound
 * bonus) keep their place without a rank.
 */
export default function RankedList({ items, fill = "var(--ledger)", valueLabel, highlighted = null, label }) {
  const max = Math.max(...items.map((item) => item.value), 0);
  let rank = 0;
  return (
    <ol className="ranked" aria-label={label} style={{ "--ranked-fill": fill }}>
      {items.map((item, i) => {
        const numbered = item.numbered !== false;
        if (numbered) rank += 1;
        return (
          <li key={i} className="ranked-row" data-highlighted={highlighted === i || undefined}>
            <span className="ranked-rank" aria-hidden="true">
              {numbered ? rank : ""}
            </span>
            <span className="ranked-label">{item.label}</span>
            <span className="ranked-bar" aria-hidden="true">
              <span style={{ width: max > 0 ? `${(item.value / max) * 100}%` : 0 }} />
            </span>
            <span className="ranked-value">
              {item.display}
              {valueLabel && <span className="visually-hidden"> {valueLabel}</span>}
            </span>
            {item.detail && <p className="ranked-detail">{item.detail}</p>}
          </li>
        );
      })}
    </ol>
  );
}
