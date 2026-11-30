// Plot outlines on the site plan: checking them, moving their corners, finding which one a click landed on, and
// wording the API's refusals. Plain functions, no React.
//
// validateOutline / cleanOutline are a PORT of tracker/site_plan_geometry.py and must agree with it exactly: same
// rounding (6 decimals, ties to even, as Python's round does), same exact whole-number arithmetic, same rules in the
// same order, same messages. src/utils/regionGeometry.fixtures.json holds cases produced by the real Python validator,
// and region.test.js requires every one to give the same answer here. The server's check is the one that counts; this
// one only gives the answer before a request is made.

export const SCALE = 1_000_000;
export const DEFAULT_MAX_VERTICES = 64;
export const DEFAULT_MIN_AREA = 0.000001;
export const MIN_CLICK_TRAVEL = 5;            // px: a press that moves less than this is a click, not a drag

// Python's round(): ties go to the even whole number (JavaScript's Math.round sends 0.5 up).
function roundHalfEven(x) {
  const floor = Math.floor(x);
  const diff = x - floor;
  if (diff < 0.5) return floor;
  if (diff > 0.5) return floor + 1;
  return floor % 2 === 0 ? floor : floor + 1;
}

const isNumber = (v) => typeof v === "number";

const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
const within = (p, a, b) => Math.min(a[0], b[0]) <= p[0] && p[0] <= Math.max(a[0], b[0])
  && Math.min(a[1], b[1]) <= p[1] && p[1] <= Math.max(a[1], b[1]);

function segmentsMeet(a, b, c, d) {
  const d1 = cross(c, d, a);
  const d2 = cross(c, d, b);
  const d3 = cross(a, b, c);
  const d4 = cross(a, b, d);
  if (((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0))) return true;
  return (d1 === 0 && within(a, c, d)) || (d2 === 0 && within(b, c, d))
    || (d3 === 0 && within(c, a, b)) || (d4 === 0 && within(d, a, b));
}

function crossesItself(grid) {
  const count = grid.length;
  const edges = grid.map((point, i) => [point, grid[(i + 1) % count]]);
  for (let i = 0; i < count; i += 1) {
    for (let j = i + 1; j < count; j += 1) {
      if (j === i + 1 || (i === 0 && j === count - 1)) continue;          // neighbours share a corner
      if (segmentsMeet(edges[i][0], edges[i][1], edges[j][0], edges[j][1])) return true;
    }
  }
  return false;
}

const reject = (message) => ({ ok: false, message });

/** The outline in its canonical form: {ok: true, points} (corners rounded to 6 decimals) or {ok: false, message}. */
export function cleanOutline(raw, { maxVertices = DEFAULT_MAX_VERTICES, minArea = DEFAULT_MIN_AREA } = {}) {
  if (!Array.isArray(raw)) return reject("The outline must be a list of points.");
  const count = raw.length;
  if (count < 3) return reject("An outline needs at least 3 points.");
  if (count > maxVertices) return reject(`An outline can have at most ${maxVertices} points.`);

  const grid = [];
  for (let index = 0; index < count; index += 1) {
    const number = index + 1;
    const point = raw[index];
    if (!Array.isArray(point) || point.length !== 2) return reject(`Point ${number} must be a pair of numbers, [x, y].`);
    const pair = [];
    for (const value of point) {
      if (!isNumber(value)) return reject(`Point ${number} must contain only numbers.`);
      if (!Number.isFinite(value)) return reject(`Point ${number} is not a usable number.`);
      if (value < 0 || value > 1) return reject(`Point ${number} is outside the plan: x and y must be between 0 and 1.`);
      pair.push(roundHalfEven(value * SCALE));
    }
    grid.push(pair);
  }

  for (let i = 0; i < count; i += 1) {
    const next = grid[(i + 1) % count];
    if (grid[i][0] === next[0] && grid[i][1] === next[1]) {
      if (i === count - 1) return reject("The last point repeats the first. Do not close the outline: it is closed for you.");
      return reject(`Points ${i + 1} and ${i + 2} are the same point.`);
    }
  }

  if (grid.slice(2).every((point) => cross(grid[0], grid[1], point) === 0)) {
    return reject("The points are in a straight line, so they do not enclose an area.");
  }
  if (crossesItself(grid)) {
    return reject("The outline crosses or touches itself. Draw it as one simple shape, "
      + "without crossing lines or a corner resting on another side.");
  }
  let twice = 0;
  for (let i = 0; i < count; i += 1) {
    const next = grid[(i + 1) % count];
    twice += grid[i][0] * next[1] - next[0] * grid[i][1];
  }
  if (Math.abs(twice) / 2 / (SCALE * SCALE) < minArea) return reject("The outline is too small. Zoom in and draw it larger.");
  return { ok: true, points: grid.map(([x, y]) => [x / SCALE, y / SCALE]) };
}

/** "" if the outline is acceptable, otherwise the reason. */
export const validateOutline = (points, options) => {
  const result = cleanOutline(points, options);
  return result.ok ? "" : result.message;
};

// ---------- working with the corners ----------

export const clampUnit = (value) => Math.min(1, Math.max(0, value));
export const roundCoordinate = (value) => roundHalfEven(clampUnit(value) * SCALE) / SCALE;
export const roundOutline = (points) => points.map(([x, y]) => [roundCoordinate(x), roundCoordinate(y)]);

export const sameOutline = (a, b) => a.length === b.length
  && roundOutline(a).every(([x, y], i) => {
    const [bx, by] = roundOutline(b)[i];
    return x === bx && y === by;
  });

export const moveVertex = (points, index, [x, y]) =>
  points.map((point, i) => (i === index ? [clampUnit(x), clampUnit(y)] : point));

/** A new corner halfway along the side that starts at `index` (and ends at the next corner, wrapping round). */
export function insertVertex(points, index) {
  const a = points[index];
  const b = points[(index + 1) % points.length];
  const middle = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  return [...points.slice(0, index + 1), middle, ...points.slice(index + 1)];
}

/** Without the corner at `index`; an outline never goes below three corners, so then it is returned unchanged. */
export const removeVertex = (points, index) => (points.length <= 3 ? points : points.filter((_, i) => i !== index));

export const pointsAttribute = (points) => points.map(([x, y]) => `${x},${y}`).join(" ");

export function polygonArea(points) {
  let twice = 0;
  points.forEach(([x, y], i) => {
    const [nx, ny] = points[(i + 1) % points.length];
    twice += x * ny - nx * y;
  });
  return Math.abs(twice) / 2;
}

/** Where to hang the plot's number: the centre of mass of the outline (the average of the corners if it has no area). */
export function centroid(points) {
  let twice = 0;
  let cx = 0;
  let cy = 0;
  points.forEach(([x, y], i) => {
    const [nx, ny] = points[(i + 1) % points.length];
    const f = x * ny - nx * y;
    twice += f;
    cx += (x + nx) * f;
    cy += (y + ny) * f;
  });
  if (Math.abs(twice) < 1e-12) {
    return [points.reduce((s, p) => s + p[0], 0) / points.length, points.reduce((s, p) => s + p[1], 0) / points.length];
  }
  return [cx / (3 * twice), cy / (3 * twice)];
}

/** Even-odd test: is the point inside the polygon? (A point exactly on a side counts as inside.) */
export function pointInPolygon([px, py], points) {
  let inside = false;
  for (let i = 0, j = points.length - 1; i < points.length; j = i, i += 1) {
    const [xi, yi] = points[i];
    const [xj, yj] = points[j];
    const onSide = (px - xi) * (yj - yi) === (py - yi) * (xj - xi)
      && Math.min(xi, xj) <= px && px <= Math.max(xi, xj) && Math.min(yi, yj) <= py && py <= Math.max(yi, yj);
    if (onSide) return true;
    if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** The outline a click landed on (the smallest, if outlines overlap, so a small plot inside a large one wins). */
export function hitTest(point, regions) {
  let best = null;
  let bestArea = Infinity;
  regions.forEach((region) => {
    if (!pointInPolygon(point, region.points)) return;
    const area = polygonArea(region.points);
    if (area < bestArea) {
      best = region;
      bestArea = area;
    }
  });
  return best;
}

// ---------- the API's refusals, in words ----------

const detailOf = (error) => (error?.data && typeof error.data === "object" && typeof error.data.detail === "string"
  ? error.data.detail : "");

/** What went wrong with an outline request, in words for the person, and whether the screen should reload the
 *  outlines and plans. A timeout or dropped connection is "not confirmed", never "failed": the change may have been made. */
export function describeRegionError(error) {
  const status = error?.status;
  const detail = detailOf(error);
  if (status === 0 || status >= 500) {
    return { refresh: true, message: "We could not confirm whether the change was made. The outlines have been "
      + "reloaded: check them before you try again." };
  }
  if (status === 409) return { refresh: true, message: detail || "The outline could not be changed right now." };
  if (status === 404) return { refresh: true, message: "This outline no longer exists. The outlines have been reloaded." };
  if (status === 403) return { refresh: false, message: "You are not allowed to change the site plan." };
  if (status === 400) {
    const fields = error.fieldErrors || {};
    const first = fields.points?.[0] || fields.plot?.[0] || fields.expected_revision?.[0];
    return { refresh: false, message: detail || first || error.message };
  }
  return { refresh: false, message: error?.message || "The change could not be made." };
}
