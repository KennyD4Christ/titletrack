import { useEffect, useMemo, useReducer, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listRegions } from "../../api/sitePlans.js";
import { hitTest, DEFAULT_MAX_VERTICES, roundCoordinate } from "../../utils/region.js";
import { hasStatus, statusKey } from "../../utils/sitePlanStatus.js";
import { editorReducer, initialEditor } from "./regionEditor.js";
import MappedPlotList from "./MappedPlotList.jsx";
import PlotStatusLegend from "./PlotStatusLegend.jsx";
import RegionControls from "./RegionControls.jsx";
import SitePlanViewer from "./SitePlanViewer.jsx";
import useRegionActions from "./useRegionActions.js";

/** One version of the plan with its plot outlines: the picture, and for MD and Manager the editor beside it.
 *  The editor is offered only when the API says this version's outlines can be changed (`editable`): a replaced
 *  version's outlines are read-only history, so for it the controls are replaced by an explanation.
 *
 *  Two kinds of selection, kept apart. The editor's own selection (an outline, in editor.selectedId) belongs to the
 *  outline editor. Opening a plot's details is `selectedPlotId` / `onSelectPlot`, owned by the page. When the page
 *  supplies `onSelectPlot` the map is interactive: it opens in "View plots" (a click opens that plot's details, an
 *  empty click closes them) and a manager who may edit this version can switch to "Edit outlines", where a click
 *  selects an outline exactly as before. Without `onSelectPlot` nothing changes from the outline editor alone.
 *
 *  `plotStatuses` ({plotId: {status, payment_state?}}, see utils/sitePlanStatus.js) colours the outlines. A plot
 *  that is not in it is drawn as unknown, never as available.
 *
 *  Keyed by the plan in the panel, so choosing another version starts a fresh editor. */
export default function PlanWorkspace({
  plan, estate, plots, canManage, onChanged, onNotice,
  plotStatuses, showPaymentStates = false, selectedPlotId = null, onSelectPlot,
  statusAsOf, statusRefreshing = false, onRefreshStatus, onMappedPlotsChange,
}) {
  const query = useQuery({
    queryKey: ["site-plan-regions", plan.id],
    queryFn: () => listRegions(plan.id),
    staleTime: 0,
  });
  const regions = useMemo(() => query.data?.regions ?? [], [query.data]);
  const canEdit = canManage && query.data?.editable === true;
  const interactive = typeof onSelectPlot === "function";
  const [mode, setMode] = useState("view");                    // "view" or "edit"; only an interactive map has two
  const editing = canEdit && (!interactive || mode === "edit");
  const [editor, dispatch] = useReducer((state, action) => editorReducer(state, action, { maxVertices: DEFAULT_MAX_VERTICES }), initialEditor);
  const [showLabels, setShowLabels] = useState(true);
  const [hint, setHint] = useState("");
  const actions = useRegionActions({ plan, onChanged });

  // The plan was replaced while someone was editing it (or the reload says it is no longer editable): drop the draft.
  useEffect(() => {
    if (!editing && editor.mode !== "idle") dispatch({ type: "reset" });
  }, [editing, editor.mode]);

  // A selected outline that is gone after a reload is no longer selected.
  useEffect(() => {
    if (editor.selectedId !== null && query.data && !regions.some((r) => r.id === editor.selectedId)) dispatch({ type: "reset" });
  }, [query.data, regions, editor.selectedId]);

  // Tell the page which plots have an outline here (it uses this to explain why a mapped plot cannot be removed).
  useEffect(() => {
    if (!onMappedPlotsChange) return undefined;
    onMappedPlotsChange(query.data ? new Set(regions.map((region) => region.plot)) : null);
    return () => onMappedPlotsChange(null);
  }, [onMappedPlotsChange, query.data, regions]);

  function viewClick([x, y]) {
    const hit = hitTest([x, y], regions);
    if (!hit) {
      setHint("");
      onSelectPlot(null);                                       // an empty click closes the plot's details
    } else if (!hasStatus(plotStatuses, hit.plot)) {
      setHint(`Plot ${hit.plot_number} is on the plan, but its details cannot be opened from here right now. Use the Plots tab.`);
    } else {
      setHint("");
      onSelectPlot(hit.plot);
    }
  }

  function planClick([x, y]) {
    if (interactive && !editing) {
      viewClick([x, y]);
      return;
    }
    if (editor.mode === "drawing" && canEdit) {
      dispatch({ type: "add-point", point: [roundCoordinate(x), roundCoordinate(y)] });
    } else if (editor.mode === "idle") {
      dispatch({ type: "select", id: hitTest([x, y], regions)?.id ?? null });
    }
  }

  function chooseMode(next) {
    setHint("");
    dispatch({ type: "reset" });
    setMode(next);
  }

  const roundedMove = (index, [x, y]) => dispatch({ type: "move-vertex", index, point: [roundCoordinate(x), roundCoordinate(y)] });

  // Colours and the plot whose details are open apply to the "View plots" map; the outline editor keeps its own look.
  const showStatus = Boolean(plotStatuses) && !editing;
  const viewing = interactive && !editing;
  const openRegion = viewing ? regions.find((region) => region.plot === selectedPlotId) : null;
  const modeLocked = editor.mode !== "idle" || actions.busy;

  return (
    <div className="siteplan-workspace">
      {interactive && canEdit ? (
        <div className="siteplan-modes-box">
          <div className="siteplan-modes" role="group" aria-label="Map mode">
            <button type="button" className="btn" aria-pressed={!editing} disabled={modeLocked && editing} onClick={() => chooseMode("view")}>View plots</button>
            <button type="button" className="btn" aria-pressed={editing} disabled={modeLocked && !editing} onClick={() => chooseMode("edit")}>Edit outlines</button>
          </div>
          <p className="muted small">
            {editing
              ? (modeLocked ? "Finish or cancel the outline you are working on to go back to viewing plots."
                : "Draw and adjust plot outlines. Choose View plots to open a plot's details.")
              : "Click a plot to see its details. Choose Edit outlines to draw or adjust outlines."}
          </p>
        </div>
      ) : null}
      <SitePlanViewer
        plan={plan} estateName={estate.name} regions={regions}
        selectedId={viewing ? openRegion?.id ?? null : editor.selectedId}
        selectedKind={viewing ? "plot" : "outline"}
        statusOf={showStatus ? (region) => statusKey(hasStatus(plotStatuses, region.plot) ? plotStatuses[region.plot] : null) : null}
        showLabels={showLabels}
        editor={editing ? editor : null}
        onPlanClick={planClick}
        onVertexMove={roundedMove}
        onVertexInsert={(index) => dispatch({ type: "insert-vertex", index })}
        onVertexRemove={(index) => dispatch({ type: "remove-vertex", index })}
        onActiveVertex={(index) => dispatch({ type: "active-vertex", index })}
      />
      {showStatus ? (
        <PlotStatusLegend showPaymentStates={showPaymentStates}
          showUnknown={regions.some((region) => !hasStatus(plotStatuses, region.plot))}
          asOf={statusAsOf} refreshing={statusRefreshing} onRefresh={onRefreshStatus} />
      ) : null}
      {hint ? <p className="muted small" role="status">{hint}</p> : null}
      <label className="siteplan-toggle">
        <input type="checkbox" checked={showLabels} onChange={(event) => setShowLabels(event.target.checked)} />
        {" Show plot numbers"}
      </label>

      {query.isError ? (
        <p className="banner banner-warn" role="alert">
          {"The plot outlines could not be loaded. "}
          <button type="button" className="linklike" onClick={() => query.refetch()}>Try again</button>
        </p>
      ) : null}

      {canManage && query.data && !canEdit ? (
        <p className="banner banner-warn" role="note">
          {`Version ${plan.version} was replaced by a newer plan, so its outlines are read-only history. `
            + "To change them, make this version the active plan again."}
        </p>
      ) : null}

      {viewing && query.data ? (
        <MappedPlotList regions={regions} plotStatuses={plotStatuses || {}} selectedPlotId={selectedPlotId} onSelectPlot={onSelectPlot} />
      ) : null}

      {editing ? (
        <RegionControls plan={plan} plots={plots} regions={regions} editor={editor} dispatch={dispatch}
          actions={actions} onNotice={onNotice} />
      ) : null}
    </div>
  );
}
