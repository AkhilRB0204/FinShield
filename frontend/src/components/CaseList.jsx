import { Link } from "react-router";

import { listCases } from "../api.js";
import ErrorNotice from "./ErrorNotice.jsx";
import Skeleton from "./Skeleton.jsx";
import { caseLabel, caseStatusLabel, customerLabel, formatCount, formatDateTime, formatPoints } from "../format.js";
import { useApi } from "../useApi.js";
import "./DataTable.css";

/**
 * Cases: each customer's related flagged activity, grouped for one analyst to
 * work through. A case opens inside the transactions page (`?case=`), not on a
 * route of its own. The query is built from the case id, encoded.
 */
export default function CaseList() {
  const result = useApi((signal) => listCases({ signal }), []);

  if (result.status === "error") {
    return <ErrorNotice error={result.error} subject="The cases" onRetry={result.retry} />;
  }
  if (result.status === "ready" && result.data.length === 0) {
    return <p className="empty-state">No cases are open. A case opens when a transaction is flagged for review.</p>;
  }
  const loading = result.status === "loading";
  return (
    <div className="table-wrap surface">
      <table className="data-table case-table" aria-busy={loading || undefined}>
        <caption className="visually-hidden">Cases, most recent activity first. Open one to investigate it.</caption>
        <thead>
          <tr>
            {["Case", "Customer", "Flagged transactions", "Highest risk score", "Status", "Last activity"].map((label) => (
              <th key={label} scope="col">{label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {loading
            ? Array.from({ length: 4 }, (_, i) => (
                <tr key={i} aria-hidden="true">
                  {Array.from({ length: 6 }, (_, j) => (
                    <td key={j}><Skeleton width="5rem" /></td>
                  ))}
                </tr>
              ))
            : result.data.map((c) => (
                <tr key={c.case_id}>
                  <td>
                    <Link to={`/transactions?case=${encodeURIComponent(c.case_id)}`}>{caseLabel(c.case_id)}</Link>
                  </td>
                  <td>{customerLabel(c.user_id)}</td>
                  <td>{formatCount(c.transaction_count)}</td>
                  <td>{formatPoints(c.highest_risk_score)}</td>
                  <td>{caseStatusLabel(c.status)}</td>
                  <td>
                    <time dateTime={c.last_activity_at}>{formatDateTime(c.last_activity_at)}</time>
                  </td>
                </tr>
              ))}
        </tbody>
      </table>
    </div>
  );
}
