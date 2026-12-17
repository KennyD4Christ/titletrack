import { useState } from "react";
import { linkUnit } from "../../api/units.js";
import Modal from "../common/Modal.jsx";
import { naturalCompare } from "../../utils/plotBoard.js";

/** Link a house to the plot it stands on. The choices are this estate's plots as the plot board knows them, with what
 *  is known about each added in words; none is hidden, because the server alone decides whether a plot qualifies
 *  (it must be registered, free of another house, and never have had a sale) and says why if it does not. */
export default function LinkUnitModal({ unit, plots, units, onClose, onDone }) {
  const [plotId, setPlotId] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const holder = new Map(units.filter((u) => u.underlying_plot !== null && u.underlying_plot !== undefined).map((u) => [u.underlying_plot, u.identifier]));
  const options = [...plots].sort((a, b) => naturalCompare(a.plot_number, b.plot_number) || a.id - b.id);
  const note = (plot) => {
    const notes = [];
    if (plot.status === "sold") notes.push("sold");
    if (holder.has(plot.id)) notes.push(`already linked to ${holder.get(plot.id)}`);
    return notes.length ? ` (${notes.join(", ")})` : "";
  };

  async function submit(event) {
    event.preventDefault();
    if (!plotId) return;
    setBusy(true);
    setError(null);
    try {
      const payload = { plot: Number(plotId) };
      if (reason.trim()) payload.reason = reason.trim();
      await onDone(await linkUnit(unit.id, payload), options.find((p) => String(p.id) === plotId));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title={`Link ${unit.identifier} to a plot`} onClose={onClose}>
      <form className="edit-form" onSubmit={submit}>
        <p className="muted">
          Choose the plot this house stands on. The list is this estate&apos;s plots as last loaded; the system makes the
          final decision on whether a plot can be linked and will explain if it cannot.
        </p>
        {error ? <p className="form-error" role="alert">{error.message}</p> : null}
        {options.length === 0 ? <p className="muted">This estate has no registered plots to link to.</p> : (
          <label>
            Plot
            <select value={plotId} onChange={(e) => setPlotId(e.target.value)}>
              <option value="">Choose a plot</option>
              {options.map((plot) => <option key={plot.id} value={plot.id}>{`Plot ${plot.plot_number}${note(plot)}`}</option>)}
            </select>
          </label>
        )}
        <label>
          Note (optional)
          <input value={reason} onChange={(e) => setReason(e.target.value)} />
        </label>
        <div className="form-actions">
          <button type="submit" className="btn btn-primary" disabled={!plotId || busy}>{busy ? "Linking…" : "Link to plot"}</button>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Modal>
  );
}
