import PlotStatusBadge from "./PlotStatusBadge.jsx";
import { boardShowsHouses, linkedHouseLabel } from "../../utils/plotBoard.js";

/** The conventional list of plots. It is also the accessible way to reach every plot: each number is a button. */
export default function PlotTable({ estateName, rows, selectedId, onSelect }) {
  // Only while the property-unit feature is on does the board say which plots have a house; otherwise no column.
  const showHouses = boardShowsHouses(rows);
  return (
    <div className="table-wrap">
      <table>
        <caption className="sr-only">{`Plots in ${estateName}`}</caption>
        <thead><tr><th>Plot number</th><th>Status</th>{showHouses ? <th>House</th> : null}</tr></thead>
        <tbody>
          {rows.map((plot) => (
            <tr key={plot.id} className={plot.id === selectedId ? "row-selected" : ""}>
              <td>
                <button type="button" className="linklike" aria-pressed={plot.id === selectedId}
                  onClick={() => onSelect(plot.id)}>
                  {plot.plot_number}
                </button>
              </td>
              <td><PlotStatusBadge plot={plot} /></td>
              {showHouses ? <td>{linkedHouseLabel(plot) || "—"}</td> : null}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
