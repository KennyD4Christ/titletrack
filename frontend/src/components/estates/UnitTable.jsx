import PlotStatusBadge from "./PlotStatusBadge.jsx";
import { categoryLabel, isHouse, linkedPlotNumber } from "../../utils/units.js";

/** What the table says in the plot column: a plot number, "Not linked" (a house with no plot), or a dash (a category
 *  that cannot be linked). */
export function plotCell(unit, plots) {
  if (!isHouse(unit.category)) return "—";
  if (unit.underlying_plot === null || unit.underlying_plot === undefined) return "Not linked";
  const number = linkedPlotNumber(unit, plots);
  return number ? `Plot ${number}` : "Linked (plot number unavailable)";
}

/** The conventional list of units. Each identifier is a button, so every unit can be reached from the keyboard. */
export default function UnitTable({ estateName, rows, plots, selectedId, onSelect }) {
  return (
    <div className="table-wrap">
      <table>
        <caption className="sr-only">{`Units in ${estateName}`}</caption>
        <thead><tr><th>Unit</th><th>Category</th><th>Block</th><th>Floor</th><th>Status</th><th>Plot</th></tr></thead>
        <tbody>
          {rows.map((unit) => (
            <tr key={unit.id} className={unit.id === selectedId ? "row-selected" : ""}>
              <td>
                <button type="button" className="linklike" aria-pressed={unit.id === selectedId} onClick={() => onSelect(unit.id)}>
                  {unit.identifier}
                </button>
              </td>
              <td>{categoryLabel(unit.category)}</td>
              <td>{unit.block || "—"}</td>
              <td>{unit.floor === null || unit.floor === undefined ? "—" : unit.floor}</td>
              <td><PlotStatusBadge plot={unit} /></td>
              <td>{plotCell(unit, plots)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
