import { Link } from "react-router-dom";
import AgeBadge from "../common/AgeBadge.jsx";
import StatusBadge from "../common/StatusBadge.jsx";
import { placeLine } from "../../utils/saleInventory.js";

/** The same rows and the same five columns as the OldestCasesList the other pages use; overdue cases get a red marker. */
export default function ManagerOldestCases({ rows }) {
  if (!rows.length) return null;
  return (
    <section className="mgr-card" aria-labelledby="oldest-title">
      <h2 id="oldest-title" className="mgr-card-title">Oldest cases</h2>
      <div className="table-wrap">
        <table className="mgr-table mgr-table-cases">
          <thead><tr><th>Buyer</th><th>Document</th><th>Waiting</th><th>Status</th><th>Owner</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className={r.days_overdue > 0 ? "is-overdue" : undefined}>
                <td className="mgr-name"><Link to={`/obligations/${r.id}`}>{r.buyer_name}</Link><div className="muted small">{placeLine(r)}</div></td>
                <td>{r.type_name}</td>
                <td><AgeBadge daysOutstanding={r.days_outstanding} daysOverdue={r.days_overdue} /></td>
                <td><StatusBadge status={r.status} /></td>
                <td>{r.owner_name || <span className="badge badge-unassigned">Unassigned</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
