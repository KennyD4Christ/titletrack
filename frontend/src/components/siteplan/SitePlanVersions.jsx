import { formatBytes, formatWhen, versionStatusLabel } from "../../utils/sitePlan.js";

/** Every version of the plan, newest first (MD and Manager). The words say the status; the colour only echoes it. */
export default function SitePlanVersions({ plans, shownId, onView, onActivate }) {
  return (
    <div className="table-wrap">
      <table className="siteplan-versions">
        <caption className="sr-only">Site plan versions</caption>
        <thead>
          <tr><th>Version</th><th>Status</th><th>Uploaded</th><th>About this version</th><th>Image</th><th><span className="sr-only">Actions</span></th></tr>
        </thead>
        <tbody>
          {plans.map((plan) => (
            <tr key={plan.id} className={plan.id === shownId ? "row-selected" : ""}>
              <td>{`v${plan.version}`}</td>
              <td><span className={`badge siteplan-status siteplan-status-${plan.status}`}>{versionStatusLabel(plan.status)}</span></td>
              <td>
                {formatWhen(plan.uploaded_at)}
                {plan.uploaded_by_name ? <span className="muted small">{` by ${plan.uploaded_by_name}`}</span> : null}
              </td>
              <td>{plan.note || <span className="muted">—</span>}</td>
              <td className="muted small">{`${plan.width} × ${plan.height} px, ${formatBytes(plan.byte_size)}`}</td>
              <td className="siteplan-actions">
                <button type="button" className="btn" aria-pressed={plan.id === shownId} aria-label={`View version ${plan.version}`}
                  onClick={() => onView(plan)}>{plan.id === shownId ? "Viewing" : "View"}</button>
                {plan.is_active ? null : (
                  <button type="button" className="btn" aria-label={`Make version ${plan.version} the active plan`}
                    onClick={() => onActivate(plan)}>Make active</button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
