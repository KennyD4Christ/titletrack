import { api } from "./client.js";

// Property-unit endpoints (apartments, houses, shops, offices). While the server's PROPERTY_UNITS_ENABLED setting is
// off, every route below answers 404 to everybody, so a 404 from getUnitBoard means "not available", not "no units".

/** One estate's units with their live availability. Every category is read; the screen filters. MD and Manager (who
 *  may see sales) also get payment_state and active_sale_id. The response is
 *  {estate, category, truncated, limit, units}: `truncated` says the server's row cap cut the list short. */
export const getUnitBoard = (estateId) => api.get("/api/unit-board/", { estate: estateId });

/** {estate, category, identifier, block?, floor?, bedrooms?, bathrooms?, floor_area_sqm?, details?}. Send only what
 *  was filled in. The server judges every value and answers 400/409 with {detail}. */
export const registerUnit = (payload) => api.post("/api/inventory/units/", payload);
/** Send only what changed: {identifier?, block?, floor?, bedrooms?, bathrooms?, floor_area_sqm?, details?, reason?}.
 *  `details` replaces the whole details object. A unit that has ever had a sale needs a reason. */
export const editUnit = (id, payload) => api.patch(`/api/inventory/units/${id}/`, payload);
/** {reason}: only a unit that never had a sale (cancelled sales count) can be removed. */
export const removeUnit = (id, payload) => api.post(`/api/inventory/units/${id}/remove/`, payload);
/** {plot, reason?}: houses only. The server decides whether this plot is eligible. */
export const linkUnit = (id, payload) => api.post(`/api/inventory/units/${id}/link/`, payload);
/** {reason}: refused once the unit has ever had a sale. */
export const unlinkUnit = (id, payload) => api.post(`/api/inventory/units/${id}/unlink/`, payload);
