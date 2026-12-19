import { Link } from "react-router-dom";
import { obligationsLink } from "../../utils/links.js";

/** A count in a workload table. Zero is quiet so the rows that need attention stand out; `hot` is the colour used when a
 *  non-zero count means trouble (overdue: red, no owner: amber). The number itself is exactly what the API sent. */
function Count({ value, hot }) {
  const cls = value > 0 ? (hot ? `num mgr-count is-${hot}` : "num mgr-count") : "num mgr-count is-zero";
  return <td className={cls}>{value}</td>;
}

/** "Who holds the ball": the Manager's workload by department and by person. Same two tables, columns, values and person
 *  links as the original WorkloadTable component (which no page uses any more; it is left in place). */
export default function ManagerWorkload({ workload }) {
  return (
    <section className="mgr-card mgr-workload" aria-labelledby="workload-title">
      <h2 id="workload-title" className="mgr-card-title mgr-card-title-lg">Who holds the ball</h2>
      <h3>By department</h3>
      <div className="table-wrap">
        <table className="mgr-table mgr-table-workload">
          <thead><tr><th>Department</th><th className="num">Open</th><th className="num">Overdue</th><th className="num">Not updated</th><th className="num">Waiting on others</th><th className="num">No owner</th></tr></thead>
          <tbody>
            {workload.by_department.map((d) => (
              <tr key={d.department}>
                <td className="mgr-name">{d.department}</td>
                <Count value={d.open} /><Count value={d.overdue} hot="danger" /><Count value={d.stale} />
                <Count value={d.awaiting_external} /><Count value={d.unowned} hot="warn" />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {workload.by_owner.length ? (
        <>
          <h3>By person</h3>
          <div className="table-wrap">
            <table className="mgr-table mgr-table-workload">
              <thead><tr><th>Person</th><th>Departments</th><th className="num">Open</th><th className="num">Overdue</th><th className="num">Not updated</th></tr></thead>
              <tbody>
                {workload.by_owner.map((o) => (
                  <tr key={o.owner_id}>
                    <td className="mgr-name"><Link to={obligationsLink({ owner: o.owner_id, open: 1 })}>{o.owner}</Link></td>
                    <td>{o.departments.join(", ")}</td>
                    <Count value={o.open} /><Count value={o.overdue} hot="danger" /><Count value={o.stale} />
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
    </section>
  );
}
