// Fixtures for the property-unit screens, in the exact shapes api/views/units.py answers with.

const base = { block: "", floor: null, bedrooms: null, bathrooms: null, floor_area_sqm: null };

const rows = [
  { id: 301, identifier: "APT-A-01", category: "apartment", block: "A", floor: 1, bedrooms: 2, bathrooms: 2, floor_area_sqm: "85.50",
    underlying_plot: null, status: "available", payment_state: null, active_sale_id: null,
    details: { balcony: true, parking_spaces: 1 } },
  { id: 302, identifier: "APT-A-02", category: "apartment", block: "A", floor: 2, bedrooms: 3, bathrooms: 2, floor_area_sqm: "110.00",
    underlying_plot: null, status: "sold", payment_state: "part_paid", active_sale_id: 9001, details: {} },
  { id: 303, identifier: "HSE-01", category: "detached_house", ...base, bedrooms: 4, bathrooms: 4,
    underlying_plot: 101, status: "available", payment_state: null, active_sale_id: null, details: { storeys: 2 } },
  { id: 304, identifier: "HSE-02", category: "semi_detached_house", ...base, bedrooms: 3,
    underlying_plot: null, status: "available", payment_state: null, active_sale_id: null, details: {} },
  { id: 305, identifier: "SHOP-1", category: "shop", block: "C", floor: 0, bedrooms: null, bathrooms: null, floor_area_sqm: "40.00",
    underlying_plot: null, status: "available", payment_state: null, active_sale_id: null, details: { power_supply: "three-phase" } },
  { id: 306, identifier: "OFF-10", category: "office", ...base,
    underlying_plot: null, status: "sold", payment_state: "fully_paid", active_sale_id: 9002, details: {} },
];
const plotNumbers = { 101: "A-1" };

/** What GET /api/unit-board/ answers for these rows. `sales` false is the shape for roles that may not see sales. */
export function unitBoard({ sales = true, units = rows, truncated = false, limit = 5000 } = {}) {
  return {
    estate: { id: 5, name: "Green Valley Estate" },
    category: null,
    truncated,
    limit,
    units: units.map(({ details, ...u }) => {
      const out = { ...u };
      if (!sales) { delete out.payment_state; delete out.active_sale_id; }
      return out;
    }),
  };
}

/** What GET /api/units/ answers: the same units with details and the linked plot's number, but no status. */
export function unitListRows(units = rows) {
  return units.map((u) => ({
    id: u.id, estate: 5, estate_name: "Green Valley Estate", category: u.category, identifier: u.identifier, block: u.block,
    floor: u.floor, bedrooms: u.bedrooms, bathrooms: u.bathrooms, floor_area_sqm: u.floor_area_sqm, details: u.details,
    underlying_plot: u.underlying_plot, underlying_plot_number: u.underlying_plot ? plotNumbers[u.underlying_plot] ?? null : null,
  }));
}
export const unitList = (units = rows) => {
  const results = unitListRows(units);
  return { count: results.length, next: null, previous: null, results };
};

export const unitRows = rows;
