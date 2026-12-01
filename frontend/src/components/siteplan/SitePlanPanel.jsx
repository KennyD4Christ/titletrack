import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { activateSitePlan, listSitePlans } from "../../api/sitePlans.js";
import { useAuth } from "../../context/AuthContext.jsx";
import { can } from "../../utils/permissions.js";
import { MAPPING_NOTICE, describeActivateError, mappingIncomplete } from "../../utils/sitePlan.js";
import EmptyState from "../common/EmptyState.jsx";
import ErrorState from "../common/ErrorState.jsx";
import LoadingState from "../common/LoadingState.jsx";
import Modal from "../common/Modal.jsx";
import SitePlanUploadForm from "./SitePlanUploadForm.jsx";
import SitePlanVersions from "./SitePlanVersions.jsx";
import PlanWorkspace from "./PlanWorkspace.jsx";
import "./SitePlan.css";

/** The "Site plan" view of an estate. Everyone sees the active plan; MD and Manager (manage_site_plan) also see
 *  every version, can look at a draft, upload a new version and make one active. Hiding the controls is a
 *  convenience: the API enforces the permission and the company on every request.
 *
 *  `plots` is only {id, plot_number}: all the outline editor is given about a plot. The map's colours and the plot
 *  whose details are open come in separately and are all optional (the page supplies them from the plot board):
 *  plotStatuses, showPaymentStates, selectedPlotId, onSelectPlot, statusAsOf, statusRefreshing, onRefreshStatus,
 *  onMappedPlotsChange. See PlanWorkspace. */
export default function SitePlanPanel({
  estate, plots = [], plotCount = plots.length, onShowPlots,
  plotStatuses, showPaymentStates, selectedPlotId, onSelectPlot, statusAsOf, statusRefreshing, onRefreshStatus,
  onMappedPlotsChange,
}) {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const canManage = can(user, "manage_site_plan");
  const [selectedId, setSelectedId] = useState(null);
  const [notice, setNotice] = useState("");
  const [warning, setWarning] = useState("");
  const [confirm, setConfirm] = useState(null);               // {plan, expectedActiveId}: what the person was looking at
  const [busy, setBusy] = useState(false);
  const [confirmError, setConfirmError] = useState("");

  // Live data, never served from a cache: an activation made a moment ago by someone else has to show.
  const query = useQuery({ queryKey: ["site-plans", String(estate.id)], queryFn: () => listSitePlans(estate.id), staleTime: 0 });
  const refresh = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ["site-plans"] }),
    queryClient.invalidateQueries({ queryKey: ["site-plan-regions"] }),
  ]);

  if (query.isPending) return <LoadingState label="Loading the site plan…" />;
  if (query.isError) {
    return <ErrorState error={query.error?.status === 404 ? { message: "This estate was not found." } : query.error}
      onRetry={query.error?.status === 404 ? undefined : () => query.refetch()} />;
  }

  const plans = query.data.plans;
  const limits = query.data.limits || null;
  const active = plans.find((plan) => plan.is_active) || null;
  const shown = plans.find((plan) => plan.id === selectedId) || active || (canManage ? plans[0] : null) || null;
  const showMappingNotice = shown && mappingIncomplete({ mapped: shown.mapped_count ?? 0, total: plotCount });

  async function uploaded(result) {
    const { plan, activated } = result;
    setWarning("");
    setSelectedId(plan.id);
    setNotice(activated
      ? `Version ${plan.version} uploaded. It is the first plan for this estate, so it is the active plan now.`
      : `Version ${plan.version} uploaded as a draft. Only managers can see it until you make it the active plan.`);
    await refresh();
  }

  async function needRefresh() {
    setNotice("");
    await refresh();
  }

  function askToActivate(plan) {
    setConfirmError("");
    setConfirm({ plan, expectedActiveId: active ? active.id : null });
  }

  async function activate() {
    setBusy(true);
    setConfirmError("");
    try {
      const result = await activateSitePlan(confirm.plan.id, confirm.expectedActiveId);
      setConfirm(null);
      setWarning("");
      setSelectedId(result.plan.id);
      setNotice(result.changed ? `Version ${result.plan.version} is now the active plan.`
        : `Version ${result.plan.version} was already the active plan.`);
      await refresh();
    } catch (error) {
      const described = describeActivateError(error);
      if (described.refresh) {
        setConfirm(null);
        setNotice("");
        setWarning(described.message);
        await refresh();
      } else {
        setConfirmError(described.message);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card siteplan" aria-labelledby="siteplan-title">
      <h2 id="siteplan-title">Site plan</h2>
      {notice ? <p className="banner banner-ok" role="status">{notice}</p> : null}
      {warning ? <p className="banner banner-warn" role="alert">{warning}</p> : null}

      {shown ? (
        <>
          {canManage && shown.status === "draft" ? (
            <p className="banner banner-warn" role="note">{`Version ${shown.version} is a draft. Only managers can see it until it is made the active plan.`}</p>
          ) : null}
          {canManage && shown.status === "retired" ? (
            <p className="banner banner-warn" role="note">{`Version ${shown.version} was replaced by a newer plan. It is kept for reference, and can be made active again.`}</p>
          ) : null}
          {showMappingNotice ? (
            <p className="banner banner-warn" role="note">
              {MAPPING_NOTICE}{" "}
              {onShowPlots ? <button type="button" className="linklike" onClick={onShowPlots}>Show the plot list</button> : null}
            </p>
          ) : null}
          <PlanWorkspace key={shown.id} plan={shown} estate={estate} plots={plots} canManage={canManage}
            onChanged={refresh} onNotice={(message) => { setWarning(""); setNotice(message); }}
            plotStatuses={plotStatuses} showPaymentStates={showPaymentStates} selectedPlotId={selectedPlotId}
            onSelectPlot={onSelectPlot} statusAsOf={statusAsOf} statusRefreshing={statusRefreshing}
            onRefreshStatus={onRefreshStatus} onMappedPlotsChange={onMappedPlotsChange} />
        </>
      ) : (
        <EmptyState title="No site plan has been uploaded for this estate yet.">
          {canManage ? "Upload an image of the estate layout below." : "Use the plot list to see the plots of this estate."}
        </EmptyState>
      )}

      {canManage ? (
        <>
          {plans.length ? (
            <>
              <h3>Versions</h3>
              <SitePlanVersions plans={plans} shownId={shown?.id} onView={(plan) => setSelectedId(plan.id)} onActivate={askToActivate} />
            </>
          ) : null}
          <SitePlanUploadForm estate={estate} limits={limits} hasPlans={plans.length > 0}
            onUploaded={uploaded} onNeedRefresh={needRefresh} />
        </>
      ) : null}

      {confirm ? (
        <Modal title={`Make version ${confirm.plan.version} the active plan`} onClose={() => (busy ? null : setConfirm(null))}>
          <div className="edit-form">
            <p>
              {`Everyone who can see this estate will see version ${confirm.plan.version} straight away. `}
              {active ? `Version ${active.version} stays in the history and can be made active again.` : ""}
            </p>
            {confirmError ? <p className="form-error" role="alert">{confirmError}</p> : null}
            <div className="form-actions">
              <button type="button" className="btn btn-primary" disabled={busy} onClick={activate}>
                {busy ? "Working…" : `Make version ${confirm.plan.version} active`}
              </button>
              <button type="button" className="btn" disabled={busy} onClick={() => setConfirm(null)}>Cancel</button>
            </div>
          </div>
        </Modal>
      ) : null}
    </section>
  );
}
