import { days, formatNaira, formatNumber, plural } from "../../utils/format.js";
import ExportButton from "../common/ExportButton.jsx";

/** The same figures, wording and download as the ExposureCard the other pages use (and the same money formatting). */
export default function ManagerExposure({ exposure }) {
  return (
    <section className="mgr-card mgr-exposure" aria-labelledby="exposure-title">
      <h2 id="exposure-title" className="mgr-card-title">Collected, but documents still owed</h2>
      <p className="mgr-hero">{formatNaira(exposure.amount)}</p>
      <p className="mgr-sub">across {plural(exposure.buyers, "buyer")}</p>
      <dl className="mgr-kpis">
        <div><dt>Average wait</dt><dd>{exposure.average_wait_days === null ? "—" : days(Math.round(exposure.average_wait_days))}</dd></div>
        <div><dt>Fully paid buyers waiting</dt><dd>{formatNumber(exposure.fully_paid_buyers)} ({formatNaira(exposure.fully_paid_amount)})</dd></div>
      </dl>
      <p className="mgr-card-foot">
        <ExportButton path="/api/exports/exposure/" label="Download CSV" fallbackName="titletrack-exposure.csv"
          needs={["view_dashboard"]} title="Exposure for the company, by kind of sale and by estate." />
      </p>
    </section>
  );
}
