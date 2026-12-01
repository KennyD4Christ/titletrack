import { legendEntries } from "../../utils/sitePlanStatus.js";
import { formatWhen } from "../../utils/sitePlan.js";

/** The colour key of the plan, when the board was read, and a way to read it again. The state is always given in
 *  words beside its swatch (colour is never the only signal): the swatches also differ in the style of their line. */
export default function PlotStatusLegend({ showPaymentStates, showUnknown, asOf, refreshing = false, onRefresh }) {
  const when = asOf ? formatWhen(asOf) : "";
  return (
    <div className="siteplan-legend">
      <ul className="siteplan-legend-list" aria-label="Colour key">
        {legendEntries({ showPaymentStates, showUnknown }).map((entry) => (
          <li key={entry.key}>
            <span className={`siteplan-swatch status-${entry.key}`} aria-hidden="true" />
            {entry.label}
          </li>
        ))}
      </ul>
      <p className="muted small">
        {when ? `Status as of ${when}. ` : ""}
        {onRefresh ? (
          <button type="button" className="linklike siteplan-refresh" disabled={refreshing} onClick={onRefresh}>
            {refreshing ? "Refreshing…" : "Refresh status"}
          </button>
        ) : null}
      </p>
    </div>
  );
}
