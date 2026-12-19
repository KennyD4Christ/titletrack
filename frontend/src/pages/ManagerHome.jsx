import ManagerAttention from "../components/dashboard/ManagerAttention.jsx";
import ManagerExposure from "../components/dashboard/ManagerExposure.jsx";
import ManagerWorkload from "../components/dashboard/ManagerWorkload.jsx";
import ManagerAgeing from "../components/dashboard/ManagerAgeing.jsx";
import ManagerOldestCases from "../components/dashboard/ManagerOldestCases.jsx";
import InventorySummary from "../components/dashboard/InventorySummary.jsx";
import "../styles/manager-dashboard.css";

/** The Manager's home. Everything is under `.manager-dash`; the Managing Director's page has its own, separate styling. */
export default function ManagerHome({ data }) {
  return (
    <div className="manager-dash">
      <div className="mgr-overview">
        <ManagerAttention attention={data.attention} />
        <ManagerExposure exposure={data.exposure} />
      </div>
      <ManagerWorkload workload={data.workload} />
      <ManagerAgeing ageing={data.ageing} />
      <InventorySummary variant="manager" />
      <ManagerOldestCases rows={data.oldest} />
    </div>
  );
}
