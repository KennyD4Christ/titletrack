// Pure helpers for property-unit inventory: categories, the category-specific `details` fields, form parsing,
// filtering and counting. No React, so they are easy to test.
//
// THE BACKEND OWNS THE RULES. This file only (a) labels things and (b) builds the request a form describes. Every
// value is judged again by the server (tracker/unit_inventory_services.py, tracker/property_categories.py), and
// whatever the server refuses is shown to the person as the server worded it.
//
// DETAIL_FIELDS below is a hand-kept copy of `SPECS` in tracker/property_categories.py (no endpoint serves it).
// Keep the two in step: when a category or a detail key is added, changed or removed there, change it here too.
// Where they differ the server wins; a stale copy can only make a form offer a field the server then refuses, or
// leave out one it would accept. Nothing is mandatory here: the server requires no typed field and no detail for
// any category today (`required_fields` is empty for all six), and neither does this file.

import { naturalCompare } from "./plotBoard.js";

export const CATEGORY_LABELS = {
  apartment: "Apartment",
  detached_house: "Detached house",
  semi_detached_house: "Semi-detached house",
  terraced_house: "Terraced house",
  shop: "Shop",
  office: "Office",
};
export const CATEGORIES = Object.keys(CATEGORY_LABELS);
export const categoryLabel = (code) => CATEGORY_LABELS[code] || code;

/** Categories that may be linked to the plot they stand on (HOUSE_CATEGORIES in property_categories.py). */
export const HOUSE_CATEGORIES = ["detached_house", "semi_detached_house", "terraced_house"];
export const isHouse = (category) => HOUSE_CATEGORIES.includes(category);

// What a form shows. A presentation choice, not a server rule: the server accepts every typed field on every
// category. Bedrooms and bathrooms are offered for homes only; a value already stored on another category is still
// shown when editing it (see visibleTypedFields).
const HOME_CATEGORIES = ["apartment", ...HOUSE_CATEGORIES];
export const TYPED_FIELDS = [
  { name: "block", label: "Block", kind: "text", maxLength: 50 },
  { name: "floor", label: "Floor", kind: "int", min: -32768, max: 32767, homesOnly: false },
  { name: "bedrooms", label: "Bedrooms", kind: "int", min: 0, max: 99, homesOnly: true },
  { name: "bathrooms", label: "Bathrooms", kind: "int", min: 0, max: 99, homesOnly: true },
  { name: "floor_area_sqm", label: "Floor area (m²)", kind: "area", homesOnly: false },
];

export function visibleTypedFields(category, current = {}) {
  const home = HOME_CATEGORIES.includes(category);
  return TYPED_FIELDS.filter((f) => !f.homesOnly || home || (current[f.name] !== null && current[f.name] !== undefined && current[f.name] !== ""));
}

const storeys = { key: "storeys", kind: "int", label: "Storeys", min: 1, max: 10 };
const sharedWall = { key: "shared_wall", kind: "bool", label: "Shared wall" };

/** The optional `details` of each category: key, kind (bool, int, number, text, choice), label and limits. */
export const DETAIL_FIELDS = {
  apartment: [
    { key: "balcony", kind: "bool", label: "Balcony" },
    { key: "parking_spaces", kind: "int", label: "Parking spaces", min: 0, max: 20 },
    { key: "view", kind: "text", label: "View", maxLength: 50 },
  ],
  detached_house: [
    storeys,
    { key: "boys_quarters", kind: "bool", label: "Boys' quarters" },
    { key: "garage_spaces", kind: "int", label: "Garage spaces", min: 0, max: 10 },
  ],
  semi_detached_house: [storeys, sharedWall],
  terraced_house: [storeys, sharedWall],
  shop: [
    { key: "frontage_m", kind: "number", label: "Frontage (m)", min: 0, max: 200 },
    { key: "ceiling_height_m", kind: "number", label: "Ceiling height (m)", min: 0, max: 20 },
    { key: "power_supply", kind: "choice", label: "Power supply", choices: ["single-phase", "three-phase"] },
  ],
  office: [
    { key: "open_plan", kind: "bool", label: "Open plan" },
    { key: "meeting_rooms", kind: "int", label: "Meeting rooms", min: 0, max: 50 },
    { key: "lift_access", kind: "bool", label: "Lift access" },
  ],
};
export const detailFields = (category) => DETAIL_FIELDS[category] || [];

/** A stored detail value as a form string ("" = not stated; booleans are "true" / "false"). */
const toText = (value) => (value === null || value === undefined ? "" : String(value));

export function detailsToForm(category, details) {
  const out = {};
  for (const f of detailFields(category)) out[f.key] = toText(details?.[f.key]);
  return out;
}

/** A stored detail value in words, for the unit's page. */
export function showDetail(field, value) {
  if (field.kind === "bool") return value ? "Yes" : "No";
  return String(value);
}

const WHOLE = /^-?\d+$/;
const DECIMAL = /^-?\d+(\.\d+)?$/;

/** Turn the details form (strings) into the object to send, leaving out whatever was not filled in, and report what
 *  is plainly wrong (a letter in a number, a value outside the server's range) before sending. The server checks again. */
export function buildDetails(category, form) {
  const details = {};
  const errors = {};
  for (const f of detailFields(category)) {
    const raw = String(form?.[f.key] ?? "").trim();
    if (raw === "") continue;
    if (f.kind === "bool") {
      details[f.key] = raw === "true";
    } else if (f.kind === "int" || f.kind === "number") {
      const ok = f.kind === "int" ? WHOLE.test(raw) : DECIMAL.test(raw);
      if (!ok) { errors[f.key] = `${f.label} must be ${f.kind === "int" ? "a whole number" : "a number"}.`; continue; }
      const n = Number(raw);
      if (f.min !== undefined && n < f.min) errors[f.key] = `${f.label} must be at least ${f.min}.`;
      else if (f.max !== undefined && n > f.max) errors[f.key] = `${f.label} must be at most ${f.max}.`;
      else details[f.key] = n;
    } else if (f.kind === "text") {
      if (f.maxLength && raw.length > f.maxLength) errors[f.key] = `${f.label} must be at most ${f.maxLength} characters.`;
      else details[f.key] = raw;
    } else if (f.kind === "choice") {
      if (!f.choices.includes(raw)) errors[f.key] = `${f.label} must be one of: ${f.choices.join(", ")}.`;
      else details[f.key] = raw;
    }
  }
  return { details, errors };
}

const isBlank = (value) => value === null || value === undefined || String(value).trim() === "";

/** The typed fields of a form (strings) as request values. `clearBlank` (editing) sends null / "" for an emptied
 *  field so the server clears it; registering simply leaves a blank field out. */
export function buildTyped(fields, form, { clearBlank = false } = {}) {
  const values = {};
  const errors = {};
  for (const f of fields) {
    const raw = form?.[f.name];
    if (isBlank(raw)) {
      if (clearBlank) values[f.name] = f.kind === "text" ? "" : null;
      continue;
    }
    const text = String(raw).trim();
    if (f.kind === "text") {
      if (text.length > f.maxLength) errors[f.name] = `${f.label} must be at most ${f.maxLength} characters.`;
      else values[f.name] = text;
    } else if (f.kind === "int") {
      if (!WHOLE.test(text)) errors[f.name] = `${f.label} must be a whole number.`;
      else if (Number(text) < f.min || Number(text) > f.max) errors[f.name] = `${f.label} must be between ${f.min} and ${f.max}.`;
      else values[f.name] = Number(text);
    } else if (f.kind === "area") {
      if (!/^\d+(\.\d{1,2})?$/.test(text)) errors[f.name] = "Floor area must be a number with at most two decimal places.";
      else if (Number(text) <= 0) errors[f.name] = "Floor area must be greater than zero.";
      else values[f.name] = text;                       // sent as text: the server reads it as an exact decimal
    }
  }
  return { values, errors };
}

/** The typed attributes of a unit as form strings. */
export function typedToForm(unit) {
  const out = {};
  for (const f of TYPED_FIELDS) out[f.name] = toText(unit?.[f.name]);
  return out;
}

// ---------- the inventory ----------

export const sortUnits = (units) =>
  [...units].sort((a, b) => naturalCompare(a.identifier, b.identifier) || a.id - b.id);

const squash = (text) => String(text || "").replace(/\s+/g, " ").trim().toLowerCase();

/** `q`: case- and spacing-insensitive match on the identifier. `category` and `status` are exact. `link`: "linked"
 *  or "unlinked" apply to houses only (the only units that can be linked). Status is the board's own `status`. */
export function filterUnits(units, { q = "", category = "", status = "", link = "" } = {}) {
  const needle = squash(q);
  return units.filter((unit) => {
    if (needle && !squash(unit.identifier).includes(needle)) return false;
    if (category && unit.category !== category) return false;
    if (status && unit.status !== status) return false;
    if (link === "linked" && !(isHouse(unit.category) && unit.underlying_plot !== null && unit.underlying_plot !== undefined)) return false;
    if (link === "unlinked" && !(isHouse(unit.category) && (unit.underlying_plot === null || unit.underlying_plot === undefined))) return false;
    return true;
  });
}

const linked = (unit) => unit.underlying_plot !== null && unit.underlying_plot !== undefined;

/** Counts of the rows given. Status and payment come from the board; nothing is worked out from sales. */
export function summariseUnits(units) {
  const count = (test) => units.filter(test).length;
  const houses = units.filter((u) => isHouse(u.category));
  return {
    total: units.length,
    available: count((u) => u.status === "available"),
    sold: count((u) => u.status === "sold"),
    partPaid: count((u) => u.payment_state === "part_paid"),
    fullyPaid: count((u) => u.payment_state === "fully_paid"),
    housesLinked: houses.filter(linked).length,
    housesUnlinked: houses.filter((u) => !linked(u)).length,
    byCategory: CATEGORIES.map((code) => ({ code, label: categoryLabel(code), count: count((u) => u.category === code) })),
  };
}

/** Board rows (status, payment, plot id) joined by unit id to the unit list (details, the plot's number). A board row
 *  with no list row keeps `detail: null`: the screen then says the details are missing rather than showing a blank. */
export function mergeUnits(boardUnits, listRows) {
  const byId = new Map((listRows || []).map((row) => [row.id, row]));
  return boardUnits.map((unit) => ({ ...unit, detail: byId.get(unit.id) || null }));
}

/** The plot number a unit is linked to: the list's, else the estate's plot board's, else null. */
export function linkedPlotNumber(unit, plots) {
  if (!linked(unit)) return null;
  return unit.detail?.underlying_plot_number ?? plots?.find((p) => p.id === unit.underlying_plot)?.plot_number ?? null;
}
