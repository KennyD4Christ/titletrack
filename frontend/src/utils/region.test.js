import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client.js";
import fixtures from "./regionGeometry.fixtures.json";
import {
  centroid, cleanOutline, describeRegionError, hitTest, insertVertex, moveVertex, pointInPolygon, pointsAttribute,
  polygonArea, removeVertex, roundCoordinate, roundOutline, sameOutline, validateOutline,
} from "./region.js";

const SQUARE = [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]];

describe("parity with the server's validator (tracker/site_plan_geometry.py)", () => {
  it("has a fixture worth trusting: hundreds of cases, both outcomes, every kind of refusal", () => {
    expect(fixtures.length).toBeGreaterThan(500);
    const refusals = new Set(fixtures.filter((c) => !c.ok).map((c) => c.result.replace(/\d+/g, "N").slice(0, 30)));
    expect(refusals.size).toBeGreaterThanOrEqual(10);
    expect(fixtures.filter((c) => c.ok).length).toBeGreaterThan(100);
  });

  it("gives exactly the server's answer for every case: accept or refuse, the cleaned corners, and the message", () => {
    const disagreements = [];
    fixtures.forEach((fixture, index) => {
      const mine = cleanOutline(fixture.points);
      const same = fixture.ok
        ? mine.ok && JSON.stringify(mine.points) === JSON.stringify(fixture.result)
        : !mine.ok && mine.message === fixture.result;
      if (!same) disagreements.push({ index, points: fixture.points, server: fixture.result, mine: mine.ok ? mine.points : mine.message });
    });
    expect(disagreements).toEqual([]);
  });
});

describe("cleanOutline", () => {
  it("accepts a rectangle, in either direction, and rounds to six decimals with ties to even like Python", () => {
    expect(cleanOutline(SQUARE)).toEqual({ ok: true, points: SQUARE });
    expect(cleanOutline(SQUARE.slice().reverse()).ok).toBe(true);
    expect(cleanOutline([[0.1234564, 0.1], [0.5, 0.1], [0.5, 0.5]]).points[0]).toEqual([0.123456, 0.1]);
    expect(cleanOutline([[0.1234566, 0.1], [0.5, 0.1], [0.5, 0.5]]).points[0]).toEqual([0.123457, 0.1]);
    expect(cleanOutline([[0.0000005, 0.1], [0.5, 0.1], [0.5, 0.5]]).points[0][0]).toBe(0);          // 0.5 -> 0 (even)
    expect(cleanOutline([[0.0000015, 0.1], [0.5, 0.1], [0.5, 0.5]]).points[0][0]).toBe(0.000002);   // 1.5 -> 2 (even)
    expect(cleanOutline([[0.0000025, 0.1], [0.5, 0.1], [0.5, 0.5]]).points[0][0]).toBe(0.000002);   // 2.5 -> 2 (even)
  });

  it("refuses non-finite numbers, which JSON cannot carry (so the fixture cannot cover them)", () => {
    for (const bad of [NaN, Infinity, -Infinity]) {
      expect(cleanOutline([[0.1, 0.1], [bad, 0.1], [0.5, 0.5]])).toEqual({ ok: false, message: "Point 2 is not a usable number." });
    }
  });

  it("applies the limits it is given", () => {
    expect(validateOutline(SQUARE, { maxVertices: 3 })).toBe("An outline can have at most 3 points.");
    expect(validateOutline([[0.5, 0.5], [0.5005, 0.5], [0.5005, 0.5005]])).toMatch(/too small/);
    expect(validateOutline([[0.5, 0.5], [0.5005, 0.5], [0.5005, 0.5005]], { minArea: 1e-9 })).toBe("");
  });

  it("names a bow-tie as crossing itself even when its two lobes cancel to zero area", () => {
    expect(validateOutline([[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]])).toMatch(/crosses or touches itself/);
  });

  it("does not change its input", () => {
    const input = [[0.1234564, 0.1], [0.5, 0.1], [0.5, 0.5]];
    cleanOutline(input);
    expect(input[0][0]).toBe(0.1234564);
  });
});

describe("working with corners", () => {
  it("rounds and clamps a coordinate onto the plan", () => {
    expect(roundCoordinate(0.1234564)).toBe(0.123456);
    expect(roundCoordinate(-0.2)).toBe(0);
    expect(roundCoordinate(1.7)).toBe(1);
    expect(roundOutline([[0.1234564, -1], [2, 0.5]])).toEqual([[0.123456, 0], [1, 0.5]]);
  });

  it("compares outlines as the server would store them", () => {
    expect(sameOutline(SQUARE, SQUARE.map(([x, y]) => [x + 0.0000001, y]))).toBe(true);           // rounds to the same corners
    expect(sameOutline(SQUARE, moveVertex(SQUARE, 0, [0.11, 0.1]))).toBe(false);
    expect(sameOutline(SQUARE, SQUARE.slice(1))).toBe(false);
  });

  it("moves one corner, keeping it on the plan, without touching the original", () => {
    const moved = moveVertex(SQUARE, 2, [0.9, 1.4]);
    expect(moved[2]).toEqual([0.9, 1]);
    expect(moved[0]).toBe(SQUARE[0]);
    expect(SQUARE[2]).toEqual([0.5, 0.5]);
  });

  it("adds a corner halfway along a side, including the closing side", () => {
    expect(insertVertex(SQUARE, 0)).toEqual([[0.1, 0.1], [0.3, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]]);
    expect(insertVertex(SQUARE, 3)).toEqual([[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5], [0.1, 0.3]]);
  });

  it("removes a corner, but never below three", () => {
    expect(removeVertex(SQUARE, 1)).toEqual([[0.1, 0.1], [0.5, 0.5], [0.1, 0.5]]);
    const triangle = [[0.1, 0.1], [0.9, 0.1], [0.5, 0.8]];
    expect(removeVertex(triangle, 0)).toBe(triangle);
  });

  it("writes the corners for an SVG polygon", () => {
    expect(pointsAttribute(SQUARE)).toBe("0.1,0.1 0.5,0.1 0.5,0.5 0.1,0.5");
  });
});

describe("shape queries", () => {
  it("measures area and finds the centre", () => {
    expect(polygonArea(SQUARE)).toBeCloseTo(0.16, 12);
    const [cx, cy] = centroid(SQUARE);
    expect(cx).toBeCloseTo(0.3, 12);
    expect(cy).toBeCloseTo(0.3, 12);
    const [lx, ly] = centroid([[0.1, 0.1], [0.6, 0.1], [0.6, 0.3], [0.3, 0.3], [0.3, 0.6], [0.1, 0.6]]);
    expect(lx).toBeLessThan(0.35);
    expect(ly).toBeLessThan(0.35);
  });

  it("falls back to the average of the corners for a flat shape", () => {
    expect(centroid([[0.1, 0.1], [0.3, 0.3], [0.5, 0.5]])).toEqual([0.3, 0.3]);
  });

  it("tells inside from outside, and counts a point on a side as inside", () => {
    expect(pointInPolygon([0.3, 0.3], SQUARE)).toBe(true);
    expect(pointInPolygon([0.7, 0.3], SQUARE)).toBe(false);
    expect(pointInPolygon([0.5, 0.3], SQUARE)).toBe(true);
    expect(pointInPolygon([0.1, 0.1], SQUARE)).toBe(true);
    const l = [[0.1, 0.1], [0.6, 0.1], [0.6, 0.3], [0.3, 0.3], [0.3, 0.6], [0.1, 0.6]];
    expect(pointInPolygon([0.5, 0.5], l)).toBe(false);                      // in the notch of the L
    expect(pointInPolygon([0.2, 0.5], l)).toBe(true);
  });

  it("finds the outline under a click, preferring the smallest when they overlap", () => {
    const big = { id: 1, points: [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]] };
    const small = { id: 2, points: [[0.4, 0.4], [0.5, 0.4], [0.5, 0.5], [0.4, 0.5]] };
    expect(hitTest([0.45, 0.45], [big, small]).id).toBe(2);
    expect(hitTest([0.2, 0.2], [big, small]).id).toBe(1);
    expect(hitTest([0.95, 0.95], [big, small])).toBeNull();
  });
});

describe("describeRegionError", () => {
  const error = (status, data) => new ApiError(status, data);
  it("never calls a timeout or a dropped connection a failure: it may have happened", () => {
    for (const status of [0, 500, 502, 504]) {
      const result = describeRegionError(error(status, status === 504 ? "<html>x</html>" : null));
      expect(result.refresh).toBe(true);
      expect(result.message).toMatch(/could not confirm whether the change was made/);
    }
  });
  it("passes the server's words for conflicts and for a rejected outline", () => {
    expect(describeRegionError(error(409, { detail: "This outline was changed by someone else after you opened it." })))
      .toEqual({ refresh: true, message: "This outline was changed by someone else after you opened it." });
    expect(describeRegionError(error(400, { detail: "The outline crosses or touches itself. Draw it as one simple shape." })))
      .toEqual({ refresh: false, message: "The outline crosses or touches itself. Draw it as one simple shape." });
    expect(describeRegionError(error(400, { plot: ["Invalid pk."] })).message).toBe("Invalid pk.");
  });
  it("covers a vanished outline, a refusal and odd input", () => {
    expect(describeRegionError(error(404, {})).refresh).toBe(true);
    expect(describeRegionError(error(403, {})).message).toMatch(/not allowed/);
    expect(describeRegionError(undefined).message).toBeTruthy();
    expect(describeRegionError(new Error("boom")).message).toBe("boom");
  });
});
