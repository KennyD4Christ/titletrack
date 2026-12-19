import { Link } from "react-router-dom";
import { days } from "../../utils/format.js";
import { obligationsLink } from "../../utils/links.js";
import { dashMoney } from "./dashFormat.js";
import OverdueMeter from "./OverdueMeter.jsx";

// Used only by the Managing Director's (and Viewer's) home.
export default function TypeBreakdownTable({ rows }) {
  if (!rows.length) return null;
  return (
    <section className="dash-card" aria-labelledby="types-title">
      <h2 id="types-title" className="dash-card-title">By document</h2>
      <div className="table-wrap">
        <table className="dash-table dash-table-money">
          <thead><tr><th>Document</th><th className="num">Open</th><th className="num">Overdue</th><th className="num">Buyers waiting</th><th className="num">Money attached</th><th className="num">Oldest</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.type_id}>
                <td><Link to={obligationsLink({ type: r.type_id, open: 1 })}>{r.type}</Link></td>
                <td className="num">{r.open}</td>
                <td className="num">
                  <span className="dash-overdue-cell">
                    <OverdueMeter overdue={r.overdue} open={r.open} />
                    {r.overdue > 0 ? <Link to={obligationsLink({ type: r.type_id, overdue: 1 })}>{r.overdue}</Link> : 0}
                  </span>
                </td>
                <td className="num">{r.buyers}</td>
                <td className="num">{dashMoney(r.amount)}</td>
                <td className="num">{days(r.oldest_days)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted small">The same buyer can be waiting on several documents, so these amounts overlap and must not be added together.</p>
    </section>
  );
}
