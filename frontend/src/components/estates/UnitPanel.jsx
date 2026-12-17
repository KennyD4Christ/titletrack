import { Link } from "react-router-dom";
import PlotStatusBadge from "./PlotStatusBadge.jsx";
import { statusLabel } from "../../utils/plotBoard.js";
import { categoryLabel, detailFields, isHouse, linkedPlotNumber, showDetail } from "../../utils/units.js";

const dash = (value) => (value === null || value === undefined || value === "" ? "—" : value);

/** What is known about one unit: the board's row (status, payment) joined to the unit list's row (details, the plot's
 *  number). The buttons only appear for a person who may manage inventory; the server refuses anyone else anyway.
 *  No button is pre-emptively disabled for sales history: the board cannot see cancelled sales, so the server's own
 *  explanation is shown if it refuses. */
export default function UnitPanel({ estate, unit, plots, canManage, onEdit, onRename, onLink, onUnlink, onRemove, onClose }) {
  const hasSale = unit.active_sale_id !== null && unit.active_sale_id !== undefined;
  const house = isHouse(unit.category);
  const isLinked = unit.underlying_plot !== null && unit.underlying_plot !== undefined;
  const plotNumber = linkedPlotNumber(unit, plots);
  // Both boards name the sale that holds them; one sale on both means the house and its plot were sold as a package.
  const soldWithPlot = hasSale && isLinked && plots?.some((p) => p.id === unit.underlying_plot && p.active_sale_id === unit.active_sale_id);
  const detail = unit.detail;
  const shownDetails = detail ? detailFields(unit.category).filter((f) => detail.details && detail.details[f.key] !== undefined) : [];
  return (
    <section className="card plot-panel" aria-labelledby="unit-panel-title">
      <div className="panel-head">
        <h2 id="unit-panel-title">{`Unit ${unit.identifier}`}</h2>
        <button type="button" className="btn btn-quiet" aria-label="Close unit details" onClick={onClose}>×</button>
      </div>
      <p className="sr-only" role="status">{`Unit ${unit.identifier}, ${statusLabel(unit.status)}`}</p>
      <p><PlotStatusBadge plot={unit} /></p>
      <dl className="facts">
        <div><dt>Estate</dt><dd>{estate.name}</dd></div>
        <div><dt>Category</dt><dd>{categoryLabel(unit.category)}</dd></div>
        <div><dt>Status</dt><dd>{statusLabel(unit.status)}</dd></div>
        <div><dt>Block</dt><dd>{dash(unit.block)}</dd></div>
        <div><dt>Floor</dt><dd>{dash(unit.floor)}</dd></div>
        <div><dt>Bedrooms</dt><dd>{dash(unit.bedrooms)}</dd></div>
        <div><dt>Bathrooms</dt><dd>{dash(unit.bathrooms)}</dd></div>
        <div><dt>Floor area</dt><dd>{unit.floor_area_sqm === null || unit.floor_area_sqm === undefined ? "—" : `${unit.floor_area_sqm} m²`}</dd></div>
        {house ? (
          <div><dt>Plot it stands on</dt><dd>{isLinked ? (plotNumber ? `Plot ${plotNumber}` : "Linked (plot number unavailable)") : "Not linked"}</dd></div>
        ) : null}
      </dl>
      {detail ? (
        shownDetails.length ? (
          <>
            <h3>More details</h3>
            <dl className="facts">
              {shownDetails.map((f) => <div key={f.key}><dt>{f.label}</dt><dd>{showDetail(f, detail.details[f.key])}</dd></div>)}
            </dl>
          </>
        ) : <p className="muted small">No further details recorded.</p>
      ) : (
        <p className="muted small" role="status">The extra details of this unit could not be loaded, so they are not shown and it cannot be edited until they are.</p>
      )}
      {soldWithPlot ? <p className="muted small">{`Sold together with Plot ${plotNumber} in one package sale.`}</p> : null}
      {hasSale ? <p><Link to={`/sales/${unit.active_sale_id}`}>Open the sale</Link></p> : null}
      {canManage ? (
        <>
          <div className="form-actions">
            <button type="button" className="btn" disabled={!detail} onClick={onEdit}>Edit details</button>
            <button type="button" className="btn" onClick={onRename}>Rename unit</button>
            {house && !isLinked ? <button type="button" className="btn" onClick={onLink}>Link to a plot</button> : null}
            {house && isLinked ? <button type="button" className="btn" onClick={onUnlink}>Unlink from plot</button> : null}
            <button type="button" className="btn btn-danger" onClick={onRemove}>Remove unit</button>
          </div>
          <p className="muted small">A unit that has ever had a sale, even a cancelled one, cannot be removed or have its plot link changed.</p>
        </>
      ) : null}
    </section>
  );
}
