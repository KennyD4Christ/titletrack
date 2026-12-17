// Pure helpers for selling a property unit (Phase 4B): which units the sale screen may offer, how to describe them,
// and what request each kind of sale sends. No React.
//
// The server decides everything that matters (POST /api/sales-desk/, tracker/services.py add_sale). This file only
// decides what is OFFERED, using the unit board's own `status` ("available" or "sold") and plot link. Nothing here
// treats a unit as available because a field is missing, and the server re-checks every rule when the sale is sent.

import { categoryLabel, isHouse } from "./units.js";
import { naturalCompare } from "./plotBoard.js";

export const SALE_KIND_PLOT = "plot";
export const SALE_KIND_UNIT = "unit";
export const SALE_KIND_PACKAGE = "package";

export const SALE_KINDS = [
  { value: SALE_KIND_PLOT, label: "Plot (land only)" },
  { value: SALE_KIND_UNIT, label: "Unit on its own (apartment, house, shop or office)" },
  { value: SALE_KIND_PACKAGE, label: "House together with its plot (one package sale)" },
];

const linked = (unit) => unit.underlying_plot !== null && unit.underlying_plot !== undefined;
const available = (unit) => unit.status === "available";

/** A house that stands on a registered plot. The server only sells it together with that plot. */
export const isLinkedHouse = (unit) => isHouse(unit.category) && linked(unit);

/** What can be chosen, and what is shown but cannot be.
 *  unit kind:    every AVAILABLE unit except a linked house (which the server only sells as a package);
 *                a linked house is listed as `blocked` with the reason, never as a choice.
 *  package kind: every AVAILABLE house that is linked to a plot.
 *  A sold unit is in neither list (it is counted in `notOffered`). */
export function saleChoices(boardUnits, kind) {
  const units = [...(boardUnits || [])].sort((a, b) => naturalCompare(a.identifier, b.identifier) || a.id - b.id);
  const open = units.filter(available);
  const offered = kind === SALE_KIND_PACKAGE ? open.filter(isLinkedHouse) : open.filter((u) => !isLinkedHouse(u));
  const blocked = kind === SALE_KIND_UNIT ? open.filter(isLinkedHouse) : [];
  return { offered, blocked, notOffered: units.length - offered.length - blocked.length };
}

/** "Apartment · Block A · Floor 2 · 3 bed" from what the unit board carries. */
export function describeUnit(unit) {
  const parts = [categoryLabel(unit.category)];
  if (unit.block) parts.push(`Block ${unit.block}`);
  if (unit.floor !== null && unit.floor !== undefined) parts.push(`Floor ${unit.floor}`);
  if (unit.bedrooms !== null && unit.bedrooms !== undefined) parts.push(`${unit.bedrooms} bed`);
  return parts.join(" · ");
}

/** The plot a linked house stands on, found in the estate's plot board (the unit board carries only its id). */
export const linkedPlot = (unit, plots) => (linked(unit) ? (plots || []).find((p) => p.id === unit.underlying_plot) || null : null);

/** The inventory part of the request. A plot sale keeps the exact request it always had (no `sale_type`), so
 *  nothing changes for it. `sale_type` is mandatory whenever a `unit` is sent: what the price covers is never guessed.
 *  A package names the house AND its plot, and the server refuses a plot that is not the house's own. */
export function inventoryPayload(kind, { estate, plotNumber = "", unitId = "", packagePlotNumber = "" }) {
  if (kind === SALE_KIND_UNIT) return { sale_type: "unit", estate: Number(estate), unit: Number(unitId) };
  if (kind === SALE_KIND_PACKAGE) {
    return { sale_type: "package", estate: Number(estate), unit: Number(unitId), plot_number: packagePlotNumber };
  }
  return { estate: Number(estate), plot_number: String(plotNumber).trim() };
}
