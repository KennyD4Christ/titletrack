import ExecAttentionPanel from "../components/dashboard/ExecAttentionPanel.jsx";
import ExecExposureCard from "../components/dashboard/ExecExposureCard.jsx";
import ExecAgeing from "../components/dashboard/ExecAgeing.jsx";
import ExecOldestCases from "../components/dashboard/ExecOldestCases.jsx";
import EstateBreakdownTable from "../components/dashboard/EstateBreakdownTable.jsx";
import TypeBreakdownTable from "../components/dashboard/TypeBreakdownTable.jsx";
import DelayReasons from "../components/dashboard/DelayReasons.jsx";
import InventorySummary from "../components/dashboard/InventorySummary.jsx";
import InventorySnapshot from "../components/dashboard/InventorySnapshot.jsx";
import SectionNav from "../components/dashboard/SectionNav.jsx";
import { plural } from "../utils/format.js";
import "../styles/dashboard.css";

const SECTIONS = [
  { id: "dash-overview", label: "Overview" },
  { id: "dash-cases", label: "Oldest cases" },
  { id: "dash-documents", label: "Documents" },
  { id: "dash-inventory", label: "Inventory" },
  { id: "dash-estates", label: "Estates" },
];

/** The executive home, for the Managing Director and the Viewer (the Viewer only ever sees what the API sends it). */
export default function MDHome({ data }) {
  return (
    <div className="dash">
      <SectionNav items={SECTIONS} />
      <div id="dash-overview" className="dash-section" tabIndex={-1}>
        <div className="dash-overview-grid">
          <ExecExposureCard exposure={data.exposure} />
          <ExecAttentionPanel attention={data.attention} />
        </div>
        <InventorySnapshot />
      </div>
      <div id="dash-cases" className="dash-section" tabIndex={-1}>
        <ExecOldestCases rows={data.oldest} />
      </div>
      <div id="dash-documents" className="dash-section" tabIndex={-1}>
        <div className="dash-grid-2">
          <ExecAgeing ageing={data.ageing} />
          <DelayReasons rows={data.delay_reasons} />
        </div>
        <TypeBreakdownTable rows={data.by_type} />
      </div>
      <div id="dash-inventory" className="dash-section" tabIndex={-1}>
        <InventorySummary variant="exec" />
      </div>
      <div id="dash-estates" className="dash-section" tabIndex={-1}>
        <EstateBreakdownTable rows={data.by_estate} />
      </div>
      {data.cancelled_last_30_days > 0 ? (
        <p className="muted small">
          {plural(data.cancelled_last_30_days, "sale")} cancelled in the last 30 days. Cancelled sales are kept for the record
          and are not counted anywhere above.
        </p>
      ) : null}
    </div>
  );
}
