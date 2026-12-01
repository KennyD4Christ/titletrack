import { useMemo, useState } from "react";
import { filterPlots, sortPlots } from "../../utils/plotBoard.js";
import { hasStatus, statusText } from "../../utils/sitePlanStatus.js";
import PlotStatusBadge from "../estates/PlotStatusBadge.jsx";

export const LIST_PAGE_SIZE = 50;

/** Every plot that has an outline on this version, as a searchable, paged list of buttons. It is the way to reach a
 *  mapped plot without a pointer (the picture is not keyboard-reachable plot by plot), and it is complete: a long
 *  list is paged, never cut off, and the search reaches every page. Choosing a plot is the same act as clicking its
 *  outline. A plot whose state the board did not give cannot be opened from here (its details come from the board),
 *  and says so. */
export default function MappedPlotList({ regions, plotStatuses, selectedPlotId, onSelectPlot }) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);

  const rows = useMemo(
    () => sortPlots(regions.map((region) => ({ id: region.id, plot: region.plot, plot_number: region.plot_number }))),
    [regions],
  );
  const matches = useMemo(() => filterPlots(rows, { q: query }), [rows, query]);
  const pages = Math.max(1, Math.ceil(matches.length / LIST_PAGE_SIZE));
  const current = Math.min(page, pages);
  const first = (current - 1) * LIST_PAGE_SIZE;
  const shown = matches.slice(first, first + LIST_PAGE_SIZE);

  let summary = "No plot is mapped on this version yet.";
  if (rows.length && !matches.length) summary = "No mapped plot matches.";
  else if (matches.length) {
    summary = `Showing ${first + 1}–${first + shown.length} of ${matches.length} mapped ${matches.length === 1 ? "plot" : "plots"}`
      + `${query.trim() ? " that match" : ""}.`;
  }

  return (
    <section className="siteplan-mapped" aria-labelledby="siteplan-mapped-title">
      <h3 id="siteplan-mapped-title">Plots on this plan</h3>
      <label>
        Find a plot on this plan
        <input type="search" value={query} placeholder="Plot number"
          onChange={(event) => { setQuery(event.target.value); setPage(1); }} />
      </label>
      <p className="muted small" role="status">{summary}</p>
      {shown.length ? (
        <ul className="siteplan-plotlist siteplan-mapped-list" aria-label="Plots on this plan">
          {shown.map((row) => {
            const known = hasStatus(plotStatuses, row.plot);
            const entry = known ? plotStatuses[row.plot] : null;
            const selected = row.plot === selectedPlotId;
            return (
              <li key={row.id} className={selected ? "is-selected" : ""}>
                <button type="button" className="btn siteplan-plot-button" aria-pressed={selected} disabled={!known}
                  aria-label={`Plot ${row.plot_number}, ${statusText(entry)}`} onClick={() => onSelectPlot(row.plot)}>
                  {row.plot_number}
                </button>
                <span>{known ? <PlotStatusBadge plot={entry} /> : <span className="badge badge-unknown">Status unavailable</span>}</span>
              </li>
            );
          })}
        </ul>
      ) : null}
      {pages > 1 ? (
        <div className="siteplan-pager">
          <button type="button" className="btn" aria-label="Previous page of plots" disabled={current <= 1}
            onClick={() => setPage(current - 1)}>Previous</button>
          <span className="muted small">{`Page ${current} of ${pages}`}</span>
          <button type="button" className="btn" aria-label="Next page of plots" disabled={current >= pages}
            onClick={() => setPage(current + 1)}>Next</button>
        </div>
      ) : null}
    </section>
  );
}
