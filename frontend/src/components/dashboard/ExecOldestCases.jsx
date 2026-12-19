import { Link } from "react-router-dom";
import AgeBadge from "../common/AgeBadge.jsx";
import StatusBadge from "../common/StatusBadge.jsx";
import { formatDate } from "../../utils/format.js";
import { placeLine } from "../../utils/saleInventory.js";

/** The oldest outstanding cases, for the Managing Director. The same rows as the Manager's OldestCasesList, plus two fields
 *  the API already sends for every row: when the case was last updated and what the next action is. */
export default function ExecOldestCases({ rows }) {
  if (!rows.length) return null;
  return (
    <section className="dash-card" aria-labelledby="oldest-title">
      <h2 id="oldest-title" className="dash-card-title">Oldest cases</h2>
      <div className="table-wrap">
        <table className="dash-table dash-table-cases">
          <thead>
            <tr><th>Buyer</th><th>Document</th><th>Waiting</th><th>Status</th><th>Owner</th><th>Last updated</th><th>Next action</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className={r.days_overdue > 0 ? "is-overdue" : undefined}>
                <td><Link to={`/obligations/${r.id}`}>{r.buyer_name}</Link><div className="muted small">{placeLine(r)}</div></td>
                <td>{r.type_name}</td>
                <td><AgeBadge daysOutstanding={r.days_outstanding} daysOverdue={r.days_overdue} /></td>
                <td><StatusBadge status={r.status} /></td>
                <td>{r.owner_name || <span className="badge badge-unassigned">Unassigned</span>}</td>
                <td className="dash-nowrap">{r.last_updated_at ? formatDate(r.last_updated_at) : "—"}</td>
                <td className="dash-wrap">{r.next_action || <span className="muted">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
