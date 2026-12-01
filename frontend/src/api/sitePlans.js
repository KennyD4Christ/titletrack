import { api } from "./client.js";

/** The versions of one estate's site plan. A viewer gets only the active one (with width and height, which the map
 *  needs); MD and Manager get every version, who uploaded it and when, and the upload limits. Never cached. */
export const listSitePlans = (estateId) => api.get("/api/site-plans/", { estate: estateId });

/** Upload a new version: multipart, because the image is a file. The first plan of an estate becomes active at
 *  once; every later one is a draft. A 504 or a dropped connection does NOT mean it failed: look at the list. */
export function uploadSitePlan({ estate, image, note }) {
  const body = new FormData();
  body.append("estate", String(estate));
  body.append("image", image);
  if (note) body.append("note", note);
  return api.post("/api/site-plans/", body);
}

/** Make a version the active one. `expectedActiveId` is the id of the plan the person saw as active when they
 *  decided (null if they saw none). If someone else changed it meanwhile the answer is 409, carrying
 *  `active_plan`, and nothing changes. */
export const activateSitePlan = (id, expectedActiveId) =>
  api.post(`/api/site-plans/${id}/activate/`, { expected_active_id: expectedActiveId });

/** Where the browser loads a version's image from. The session cookie goes with it (same origin), and the answer
 *  carries an ETag, so a repeat visit costs a 304. Use it as an <img src>, never through the JSON helper. */
export const sitePlanImageUrl = (id) => `/api/site-plans/${id}/image/`;

// ---------- plot outlines ----------

/** The outlines on one version: {site_plan, regions: [{id, plot, plot_number, points, revision}], editable?}.
 *  `editable` (managers only) is false for a replaced version, whose outlines are read-only. Never cached. */
export const listRegions = (planId) => api.get(`/api/site-plans/${planId}/regions/`);

/** Map a plot: give it an outline. `points` are [x, y] corners, 0 to 1 from the top-left of the plan. */
export const createRegion = (planId, { plot, points }) =>
  api.post(`/api/site-plans/${planId}/regions/`, { plot, points });

/** Change an outline. `expectedRevision` is the revision the person read: if someone changed it since, the answer is
 *  409 carrying the current outline, and nothing is saved. */
export const editRegion = (planId, regionId, { points, expectedRevision }) =>
  api.patch(`/api/site-plans/${planId}/regions/${regionId}/`, { points, expected_revision: expectedRevision });

/** Take a plot off the plan (the plot stays in the inventory). */
export const removeRegion = (planId, regionId, expectedRevision) =>
  api.post(`/api/site-plans/${planId}/regions/${regionId}/remove/`, { expected_revision: expectedRevision });

/** Move an outline to another plot of the estate, in one step. */
export const reassignRegion = (planId, regionId, { plot, expectedRevision }) =>
  api.post(`/api/site-plans/${planId}/regions/${regionId}/reassign/`, { plot, expected_revision: expectedRevision });
