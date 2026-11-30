import { useEffect, useReducer, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listRegions } from "../../api/sitePlans.js";
import { hitTest, DEFAULT_MAX_VERTICES, roundCoordinate } from "../../utils/region.js";
import { editorReducer, initialEditor } from "./regionEditor.js";
import RegionControls from "./RegionControls.jsx";
import SitePlanViewer from "./SitePlanViewer.jsx";
import useRegionActions from "./useRegionActions.js";

/** One version of the plan with its plot outlines: the picture, and for MD and Manager the editor beside it.
 *  The editor is offered only when the API says this version's outlines can be changed (`editable`): a replaced
 *  version's outlines are read-only history, so for it the controls are replaced by an explanation.
 *
 *  Keyed by the plan in the panel, so choosing another version starts a fresh editor. */
export default function PlanWorkspace({ plan, estate, plots, canManage, onChanged, onNotice }) {
  const query = useQuery({
    queryKey: ["site-plan-regions", plan.id],
    queryFn: () => listRegions(plan.id),
    staleTime: 0,
  });
  const regions = query.data?.regions ?? [];
  const canEdit = canManage && query.data?.editable === true;
  const [editor, dispatch] = useReducer((state, action) => editorReducer(state, action, { maxVertices: DEFAULT_MAX_VERTICES }), initialEditor);
  const [showLabels, setShowLabels] = useState(true);
  const actions = useRegionActions({ plan, onChanged });

  // The plan was replaced while someone was editing it (or the reload says it is no longer editable): drop the draft.
  useEffect(() => {
    if (!canEdit && editor.mode !== "idle") dispatch({ type: "reset" });
  }, [canEdit, editor.mode]);

  // A selected outline that is gone after a reload is no longer selected.
  useEffect(() => {
    if (editor.selectedId !== null && query.data && !regions.some((r) => r.id === editor.selectedId)) dispatch({ type: "reset" });
  }, [query.data, regions, editor.selectedId]);

  function planClick([x, y]) {
    if (editor.mode === "drawing" && canEdit) {
      dispatch({ type: "add-point", point: [roundCoordinate(x), roundCoordinate(y)] });
    } else if (editor.mode === "idle") {
      dispatch({ type: "select", id: hitTest([x, y], regions)?.id ?? null });
    }
  }

  const roundedMove = (index, [x, y]) => dispatch({ type: "move-vertex", index, point: [roundCoordinate(x), roundCoordinate(y)] });

  return (
    <div className="siteplan-workspace">
      <SitePlanViewer
        plan={plan} estateName={estate.name} regions={regions} selectedId={editor.selectedId} showLabels={showLabels}
        editor={canEdit ? editor : null}
        onPlanClick={planClick}
        onVertexMove={roundedMove}
        onVertexInsert={(index) => dispatch({ type: "insert-vertex", index })}
        onVertexRemove={(index) => dispatch({ type: "remove-vertex", index })}
        onActiveVertex={(index) => dispatch({ type: "active-vertex", index })}
      />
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

      {canEdit ? (
        <RegionControls plan={plan} plots={plots} regions={regions} editor={editor} dispatch={dispatch}
          actions={actions} onNotice={onNotice} />
      ) : null}
    </div>
  );
}
