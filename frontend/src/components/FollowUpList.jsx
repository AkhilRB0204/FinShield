import { Link } from "react-router";

import { listConfirmations } from "../api.js";
import { useApi } from "../useApi.js";
import ErrorNotice from "./ErrorNotice.jsx";
import Skeleton from "./Skeleton.jsx";
import { confirmationStatusLabel, customerLabel, formatUtcDateTime, transactionNumber } from "../format.js";
import "./DataTable.css";

/** Simulated customer confirmations that need an analyst: expired, or "it wasn't me". */
export default function FollowUpList() {
  const result = useApi((signal) => listConfirmations({ followUp: true, signal }), []);
  if (result.status === "error") {
    return <ErrorNotice error={result.error} subject="The follow-ups" onRetry={result.retry} />;
  }
  if (result.status === "loading") return <Skeleton height="4rem" />;
  if (result.data.length === 0) {
    return <p className="empty-state">No customer confirmations need follow-up.</p>;
  }
  return (
    <div className="table-wrap surface">
      <table className="data-table">
        <thead>
          <tr>
            {["Transaction", "Customer", "Status", "Sent"].map((label) => <th key={label} scope="col">{label}</th>)}
          </tr>
        </thead>
        <tbody>
          {result.data.map((c) => (
            <tr key={c.confirmation_id}>
              <td>
                <Link to={`/txn/${encodeURIComponent(c.transaction_id)}`}>
                  Transaction {transactionNumber(c.transaction_id)}
                </Link>
              </td>
              <td>{customerLabel(c.user_id)}</td>
              <td>{confirmationStatusLabel(c.status)}</td>
              <td><time dateTime={c.created_at}>{formatUtcDateTime(c.created_at)}</time></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
