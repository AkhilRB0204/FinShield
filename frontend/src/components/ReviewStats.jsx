import { useId } from "react";

import { getReviewStats } from "../api.js";
import { formatCount, formatList, formatRate } from "../format.js";
import { useApi } from "../useApi.js";
import ErrorNotice from "./ErrorNotice.jsx";
import Skeleton from "./Skeleton.jsx";
import "./DataTable.css";
import "./ReviewStats.css";

/**
 * Review stats: how many flagged transactions analysts have reviewed, the
 * share they confirmed, and the false positives grouped by which indicators
 * fired. Every figure comes from the API; nothing is computed here.
 */
export default function ReviewStats({ headingLevel = 2 }) {
  const result = useApi((signal) => getReviewStats({ signal }), []);
  const titleId = useId();
  const Title = `h${headingLevel}`;

  return (
    <section className="review-stats" aria-labelledby={titleId} aria-busy={result.status === "loading" || undefined}>
      <Title id={titleId}>Review stats</Title>
      <Body result={result} />
    </section>
  );
}

function Body({ result }) {
  if (result.status === "error") {
    return <ErrorNotice error={result.error} subject="Review stats" onRetry={result.retry} />;
  }
  if (result.status === "loading") {
    return (
      <div className="review-stats-fields" aria-hidden="true">
        <Skeleton width="6rem" height="2.5rem" />
        <Skeleton width="12rem" height="2.5rem" />
      </div>
    );
  }

  const stats = result.data;
  if (stats.reviewed === 0) {
    return <p>No flagged transactions have been reviewed yet.</p>;
  }
  return (
    <>
      <dl className="review-stats-fields">
        <div>
          <dt>Reviewed</dt>
          <dd>{formatCount(stats.reviewed)}</dd>
        </div>
        <div>
          <dt>Precision on reviewed flags</dt>
          <dd>
            {formatRate(stats.precision)}{" "}
            <span className="review-stats-detail">
              ({formatCount(stats.confirmed)} confirmed of {formatCount(stats.reviewed)} reviewed)
            </span>
          </dd>
        </div>
        <div>
          <dt>False positives</dt>
          <dd>{formatCount(stats.false_positives)}</dd>
        </div>
      </dl>
      {stats.false_positives === 0 ? (
        <p>No reviewed flags have been marked as false positives.</p>
      ) : (
        <table className="data-table review-stats-table">
          <caption>False positives by the indicators that fired</caption>
          <thead>
            <tr>
              <th scope="col">Indicators that fired</th>
              <th scope="col">False positives</th>
            </tr>
          </thead>
          <tbody>
            {stats.false_positives_by_indicators.map((group) => (
              <tr key={group.indicators.join("\n")}>
                <td>{group.indicators.length ? formatList(group.indicators) : "None"}</td>
                <td>{formatCount(group.count)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
