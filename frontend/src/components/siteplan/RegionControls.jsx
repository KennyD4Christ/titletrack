import { useState } from "react";
import { filterPlots, naturalCompare, sortPlots } from "../../utils/plotBoard.js";
import { cleanOutline, sameOutline, validateOutline } from "../../utils/region.js";
import Modal from "../common/Modal.jsx";

const LIST_LIMIT = 50;

/** The controls of the outline editor (MD and Manager, on a draft or active plan): which plots still need an
 *  outline, drawing one, editing one's corners, taking a plot off the plan, moving its outline to another plot.
 *  The picture itself is the viewer's; this is everything beside it, and it works without the picture too: the
 *  lists are the plain way to find a plot. Drawing and dragging need a pointer. */
export default function RegionControls({ plan, plots, regions, editor, dispatch, actions, onNotice }) {
  const [query, setQuery] = useState("");
  const [dialog, setDialog] = useState(null);                 // {type: "remove" | "reassign", region}
  const [target, setTarget] = useState("");
  const [problem, setProblem] = useState("");                 // a check that failed before anything was sent

  const mapped = new Set(regions.map((region) => region.plot));
  const unmapped = sortPlots(plots.filter((plot) => !mapped.has(plot.id)));
  const byId = new Map(plots.map((plot) => [plot.id, plot]));
  const idle = editor.mode === "idle";
  const selected = regions.find((region) => region.id === editor.selectedId) || null;
  const plotNumber = (id) => byId.get(id)?.plot_number ?? `#${id}`;

  const unmappedShown = filterPlots(unmapped, { q: query });
  const mappedRows = regions
    .filter((region) => filterPlots([{ plot_number: region.plot_number }], { q: query }).length)
    .sort((a, b) => naturalCompare(a.plot_number, b.plot_number) || a.id - b.id);

  const liveProblem = editor.points.length >= 3 ? validateOutline(editor.points) : "";

  // After a failed request: keep what the person was drawing if they can fix it, otherwise drop it (it is out of date).
  const afterFailure = (outcome) => { if (!outcome.keepEditing) dispatch({ type: "cancel" }); };

  async function finishDrawing() {
    const cleaned = cleanOutline(editor.points);
    if (!cleaned.ok) { setProblem(cleaned.message); return; }
    setProblem("");
    const outcome = await actions.create(editor.plotId, cleaned.points);
    if (!outcome.ok) { afterFailure(outcome); return; }
    onNotice(`Plot ${plotNumber(editor.plotId)} is now mapped on version ${plan.version}.`);
    dispatch({ type: "reset" });
    dispatch({ type: "select", id: outcome.result.id });
  }

  async function saveEdit() {
    const cleaned = cleanOutline(editor.points);
    if (!cleaned.ok) { setProblem(cleaned.message); return; }
    setProblem("");
    const outcome = await actions.edit(selected, cleaned.points, editor.revision);
    if (!outcome.ok) { afterFailure(outcome); return; }
    onNotice(`The outline of plot ${selected.plot_number} was saved.`);
    dispatch({ type: "cancel" });
  }

  async function confirmRemove() {
    const region = dialog.region;
    const outcome = await actions.remove(region);
    setDialog(null);
    if (!outcome.ok) { afterFailure(outcome); return; }
    onNotice(`Plot ${region.plot_number} was taken off version ${plan.version} of the site plan.`);
    dispatch({ type: "reset" });
  }

  async function confirmReassign() {
    const region = dialog.region;
    const outcome = await actions.reassign(region, Number(target));
    setDialog(null);
    if (!outcome.ok) { afterFailure(outcome); return; }
    onNotice(`The outline moved from plot ${region.plot_number} to plot ${plotNumber(Number(target))}.`);
    dispatch({ type: "reset" });
    dispatch({ type: "select", id: outcome.result.id });
  }

  const startDraw = (plot) => { setProblem(""); actions.clearError(); dispatch({ type: "start-draw", plotId: plot.id }); };
  const stop = () => { setProblem(""); actions.clearError(); dispatch({ type: "cancel" }); };

  const unchanged = editor.mode === "editing" && selected ? sameOutline(editor.points, selected.points) : true;

  return (
    <section className="siteplan-editor" aria-label="Plot outlines">
      <h3>Plot outlines</h3>
      <p className="muted small" role="status">{`${regions.length} of ${plots.length} plots have an outline on version ${plan.version}.`}</p>
      {actions.error ? <p className="form-error" role="alert">{actions.error}</p> : null}
      {problem ? <p className="form-error" role="alert">{problem}</p> : null}

      {editor.mode === "drawing" ? (
        <div className="card">
          <p><strong>{`Drawing the outline of plot ${plotNumber(editor.plotId)}.`}</strong>{` Click the plan to place each corner, in order round the plot (${editor.points.length} placed).`}</p>
          {liveProblem ? <p className="form-error">{liveProblem}</p> : null}
          <div className="siteplan-editor-actions">
            <button type="button" className="btn btn-primary" onClick={finishDrawing}
              disabled={actions.busy || editor.points.length < 3 || Boolean(liveProblem)}>{actions.busy ? "Saving…" : "Finish outline"}</button>
            <button type="button" className="btn" onClick={() => dispatch({ type: "undo-point" })}
              disabled={actions.busy || editor.points.length === 0}>Undo last corner</button>
            <button type="button" className="btn" onClick={stop} disabled={actions.busy}>Cancel</button>
          </div>
        </div>
      ) : null}

      {editor.mode === "editing" && selected ? (
        <div className="card">
          <p><strong>{`Editing the outline of plot ${selected.plot_number}.`}</strong>
            {" Drag a corner, or focus it and use the arrow keys. Press + on a side to add a corner. Delete removes the focused corner."}</p>
          {liveProblem ? <p className="form-error">{liveProblem}</p> : null}
          <div className="siteplan-editor-actions">
            <button type="button" className="btn btn-primary" onClick={saveEdit}
              disabled={actions.busy || Boolean(liveProblem) || unchanged}>{actions.busy ? "Saving…" : "Save changes"}</button>
            <button type="button" className="btn" onClick={() => dispatch({ type: "remove-vertex", index: editor.activeVertex })}
              disabled={actions.busy || editor.activeVertex === null || editor.points.length <= 3}>Remove corner</button>
            <button type="button" className="btn" onClick={stop} disabled={actions.busy}>Cancel</button>
          </div>
        </div>
      ) : null}

      {idle && selected ? (
        <div className="card">
          <p><strong>{`Plot ${selected.plot_number}`}</strong><span className="muted small">{` · outline revision ${selected.revision}`}</span></p>
          <div className="siteplan-editor-actions">
            <button type="button" className="btn" onClick={() => { setProblem(""); dispatch({ type: "start-edit", region: selected }); }}>Edit corners</button>
            <button type="button" className="btn" onClick={() => { setTarget(""); setDialog({ type: "reassign", region: selected }); }}
              disabled={unmapped.length === 0}>Move to another plot</button>
            <button type="button" className="btn" onClick={() => setDialog({ type: "remove", region: selected })}>Remove from plan</button>
            <button type="button" className="btn" onClick={() => dispatch({ type: "select", id: null })}>Deselect</button>
          </div>
        </div>
      ) : null}

      <label>
        Find a plot
        <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Plot number" />
      </label>

      <div className="siteplan-columns">
        <div>
          <h4>{`Not yet mapped (${unmapped.length})`}</h4>
          {unmappedShown.length === 0 ? <p className="muted small">{unmapped.length === 0 ? "Every plot has an outline." : "No unmapped plot matches."}</p> : (
            <ul className="siteplan-plotlist" aria-label="Plots without an outline">
              {unmappedShown.slice(0, LIST_LIMIT).map((plot) => (
                <li key={plot.id}>
                  <span>{plot.plot_number}</span>
                  <button type="button" className="btn" disabled={!idle || actions.busy}
                    aria-label={`Draw the outline of plot ${plot.plot_number}`} onClick={() => startDraw(plot)}>Draw</button>
                </li>
              ))}
            </ul>
          )}
          {unmappedShown.length > LIST_LIMIT ? <p className="muted small">{`Showing ${LIST_LIMIT} of ${unmappedShown.length}. Type a plot number to narrow the list.`}</p> : null}
        </div>
        <div>
          <h4>{`Mapped (${regions.length})`}</h4>
          {mappedRows.length === 0 ? <p className="muted small">{regions.length === 0 ? "No plot is mapped on this version yet." : "No mapped plot matches."}</p> : (
            <ul className="siteplan-plotlist" aria-label="Plots with an outline">
              {mappedRows.slice(0, LIST_LIMIT).map((region) => (
                <li key={region.id} className={region.id === editor.selectedId ? "is-selected" : ""}>
                  <span>{region.plot_number}</span>
                  <button type="button" className="btn" disabled={!idle || actions.busy} aria-pressed={region.id === editor.selectedId}
                    aria-label={`Select the outline of plot ${region.plot_number}`}
                    onClick={() => dispatch({ type: "select", id: region.id })}>Select</button>
                </li>
              ))}
            </ul>
          )}
          {mappedRows.length > LIST_LIMIT ? <p className="muted small">{`Showing ${LIST_LIMIT} of ${mappedRows.length}. Type a plot number to narrow the list.`}</p> : null}
        </div>
      </div>

      {dialog?.type === "remove" ? (
        <Modal title={`Remove plot ${dialog.region.plot_number} from the plan`} onClose={() => (actions.busy ? null : setDialog(null))}>
          <div className="edit-form">
            <p>
              {`Take plot ${dialog.region.plot_number} off version ${plan.version} of the site plan? The plot stays in the estate's inventory, and its outline can be drawn again.`}
              {plan.is_active ? " Everyone who can see the plan will see the change straight away." : ""}
            </p>
            <div className="form-actions">
              <button type="button" className="btn btn-primary" disabled={actions.busy} onClick={confirmRemove}>{actions.busy ? "Working…" : "Remove the outline"}</button>
              <button type="button" className="btn" disabled={actions.busy} onClick={() => setDialog(null)}>Cancel</button>
            </div>
          </div>
        </Modal>
      ) : null}

      {dialog?.type === "reassign" ? (
        <Modal title={`Move the outline of plot ${dialog.region.plot_number}`} onClose={() => (actions.busy ? null : setDialog(null))}>
          <div className="edit-form">
            <p>{`The outline stays exactly where it is on the plan. Choose the plot it belongs to instead; plot ${dialog.region.plot_number} will have no outline on this version.`}</p>
            <label>
              Move it to plot
              <select value={target} onChange={(event) => setTarget(event.target.value)}>
                <option value="">Choose a plot</option>
                {unmapped.map((plot) => (
                  <option key={plot.id} value={plot.id}>{plot.plot_number}</option>
                ))}
              </select>
            </label>
            <div className="form-actions">
              <button type="button" className="btn btn-primary" disabled={actions.busy || !target} onClick={confirmReassign}>{actions.busy ? "Working…" : "Move the outline"}</button>
              <button type="button" className="btn" disabled={actions.busy} onClick={() => setDialog(null)}>Cancel</button>
            </div>
          </div>
        </Modal>
      ) : null}
    </section>
  );
}
