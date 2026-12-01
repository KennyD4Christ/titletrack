// Plain functions for the plot status overlay on the site plan: no React, easy to test.
//
// The plot board (GET /api/plot-board/) stays the only source of a plot's state. The site plan never computes or
// stores one: it is handed a lookup built from the board's rows and only reads it. The lookup holds exactly what is
// needed to draw and to say the state in words: `status` for every role, and `payment_state` only when the board
// gave it (MD and Manager). It never holds a sale id or anything else from the row.
import { paymentLabel, statusLabel } from "./plotBoard.js";

export const UNKNOWN = "unknown";

/** {plotId: {status, payment_state?}} from the board's rows. */
export function buildStatusLookup(plots = []) {
  const lookup = {};
  plots.forEach((plot) => {
    const entry = { status: plot.status };
    if (typeof plot.payment_state === "string" && plot.payment_state) entry.payment_state = plot.payment_state;
    lookup[plot.id] = entry;
  });
  return lookup;
}

/** True when the board gave this plot's state. A plot that is missing (a board cut at its ceiling, or one that
 *  changed since the board was read) has no state, and must never be drawn or described as available. */
export const hasStatus = (lookup, plotId) =>
  Boolean(lookup) && Object.prototype.hasOwnProperty.call(lookup, plotId) && Boolean(lookup[plotId]?.status);

/** One of available, sold, part_paid, fully_paid or unknown. Anything the board did not clearly say is unknown. */
export function statusKey(entry) {
  if (!entry) return UNKNOWN;
  if (entry.status === "available") return "available";
  if (entry.status === "sold") {
    return entry.payment_state === "part_paid" || entry.payment_state === "fully_paid" ? entry.payment_state : "sold";
  }
  return UNKNOWN;
}

/** The state in words, for labels and screen readers. */
export function statusText(entry) {
  const key = statusKey(entry);
  if (key === UNKNOWN) return "Status unavailable";
  if (key === "part_paid" || key === "fully_paid") return `${statusLabel("sold")}, ${paymentLabel(key).toLowerCase()}`;
  return statusLabel(key);
}

/** What the legend lists. A role that is not given payment states sees one "Sold"; one that is sees the two
 *  payment states instead. "Status unavailable" is listed only when some outline on the plan has no state. */
export function legendEntries({ showPaymentStates = false, showUnknown = false } = {}) {
  const entries = [{ key: "available", label: statusLabel("available") }];
  if (showPaymentStates) {
    entries.push({ key: "part_paid", label: `${statusLabel("sold")}, ${paymentLabel("part_paid").toLowerCase()}` });
    entries.push({ key: "fully_paid", label: `${statusLabel("sold")}, ${paymentLabel("fully_paid").toLowerCase()}` });
  } else {
    entries.push({ key: "sold", label: statusLabel("sold") });
  }
  if (showUnknown) entries.push({ key: UNKNOWN, label: "Status unavailable" });
  return entries;
}
