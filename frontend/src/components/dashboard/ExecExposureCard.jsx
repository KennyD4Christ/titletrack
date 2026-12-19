import { days, formatNumber, plural } from "../../utils/format.js";
import ExportButton from "../common/ExportButton.jsx";
import { dashMoney } from "./dashFormat.js";

/** The headline of the Managing Director's dashboard. Same figures and the same download as the ExposureCard that the
 *  Manager's home still uses; only the presentation differs. */
export default function ExecExposureCard({ exposure }) {
  return (
    <section className="dash-card dash-exposure" aria-labelledby="exposure-title">
      <h2 id="exposure-title" className="dash-card-title">Collected, but documents still owed</h2>
      <p className="dash-hero">{dashMoney(exposure.amount)}</p>
      <p className="dash-sub">across {plural(exposure.buyers, "buyer")}</p>
      <dl className="dash-kpis">
        <div><dt>Average wait</dt><dd>{exposure.average_wait_days === null ? "—" : days(Math.round(exposure.average_wait_days))}</dd></div>
        <div><dt>Fully paid buyers waiting</dt><dd>{formatNumber(exposure.fully_paid_buyers)} ({dashMoney(exposure.fully_paid_amount)})</dd></div>
      </dl>
      <p className="dash-card-foot">
        <ExportButton path="/api/exports/exposure/" label="Download CSV" fallbackName="titletrack-exposure.csv"
          needs={["view_dashboard"]} title="Exposure for the company, by kind of sale and by estate." />
      </p>
    </section>
  );
}
