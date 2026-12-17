/** How a sale says WHAT it sells, in one place (Phase 4C).
 *
 *  The backend sends five flat fields beside `plot_number` on every row that describes a sale (a Sales desk row, an
 *  obligation, a sale document): `sale_kind`, `unit`, `unit_identifier`, `unit_category` and `unit_category_label`.
 *  Labels are built here from the identifiers the backend sent, using the backend's own category label, so the
 *  wording is the same everywhere:
 *
 *    plot only      "Plot A-1"                                    (exactly as it always read)
 *    unit only      "Apartment APT-B2-04"
 *    package        "Detached house HSE-01 · Plot A-01"           (the house and the plot it stands on, one sale)
 *
 *  A row that carries neither a plot number nor a unit identifier (an older payload) reads "Unit sale", as before.
 *  Nothing here decides whether anything is sold, paid or available: that always comes from the backend. */

const present = (value) => value !== null && value !== undefined && value !== "";

/** The sale kinds the Sales desk filter accepts. The values are the backend's own `sale_kind` values. */
export const SALE_KIND_OPTIONS = [
  { value: "plot", label: "Plot" },
  { value: "unit", label: "Unit" },
  { value: "package", label: "Package" },
];

export function hasPlot(row) {
  return present(row?.plot_number);
}

export function hasUnit(row) {
  return present(row?.unit_identifier);
}

/** "Detached house HSE-01", or just "HSE-01" when the category label is missing; null when there is no unit. */
export function unitLabel(row) {
  if (!hasUnit(row)) return null;
  return present(row.unit_category_label) ? `${row.unit_category_label} ${row.unit_identifier}` : row.unit_identifier;
}

/** What the sale sells, in words. */
export function saleTitle(row) {
  if (hasUnit(row) && hasPlot(row)) return `${unitLabel(row)} · Plot ${row.plot_number}`;
  if (hasUnit(row)) return unitLabel(row);
  if (hasPlot(row)) return `Plot ${row.plot_number}`;
  return "Unit sale";
}

/** The line under a buyer in a queue: the estate, then the property. A plot sale keeps its old form, "Estate · A-1". */
export function placeLine(row) {
  if (hasPlot(row) && !hasUnit(row)) return `${row.estate_name} · ${row.plot_number}`;
  return `${row.estate_name} · ${saleTitle(row)}`;
}

/** True for a house-plus-plot package sale. */
export function isPackage(row) {
  return hasUnit(row) && hasPlot(row);
}

/** What cancelling frees, in the words of the cancel dialog. A plot sale keeps its old wording. */
export function freedByCancelling(row) {
  if (isPackage(row)) return "the house and its plot can be sold again";
  return hasUnit(row) || !hasPlot(row) ? "the unit can be sold again" : "the plot can be sold again";
}

/** The condition for reinstating, in the words of the reinstate dialog. A plot sale keeps its old wording. */
export function reinstateCondition(row) {
  if (isPackage(row)) return "neither the house nor its plot has been sold again";
  return hasUnit(row) || !hasPlot(row) ? "the unit has not been sold again" : "the plot has not been sold again";
}
