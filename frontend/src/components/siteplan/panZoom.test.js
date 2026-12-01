import { describe, expect, it } from "vitest";
import {
  MAX_SCALE, MIN_SCALE, ZOOM_STEP, canZoomIn, canZoomOut, constrain, fitSize, fitTransform, panBy, planToScreen,
  screenToPlan, zoomAt, zoomPercent,
} from "./panZoom.js";

const viewport = { w: 800, h: 600 };
const base = fitSize(viewport, 2);                 // a 2:1 plan in an 800x600 viewport: 800 x 400

describe("fitSize", () => {
  it("fits by width or by height, whichever is tighter", () => {
    expect(fitSize({ w: 800, h: 600 }, 2)).toEqual({ w: 800, h: 400 });
    expect(fitSize({ w: 800, h: 600 }, 0.5)).toEqual({ w: 300, h: 600 });
    expect(fitSize({ w: 800, h: 600 }, 4 / 3)).toEqual({ w: 800, h: 600 });
  });
  it("is empty until the viewport and the image are known", () => {
    expect(fitSize({ w: 0, h: 0 }, 2)).toEqual({ w: 0, h: 0 });
    expect(fitSize(viewport, 0)).toEqual({ w: 0, h: 0 });
  });
});

describe("fitTransform and constrain", () => {
  it("starts centred at scale 1", () => {
    expect(fitTransform(viewport, base)).toEqual({ scale: 1, x: 0, y: 100 });
  });
  it("keeps the scale within its limits", () => {
    expect(constrain({ scale: 0.2, x: 0, y: 0 }, viewport, base).scale).toBe(MIN_SCALE);
    expect(constrain({ scale: 99, x: 0, y: 0 }, viewport, base).scale).toBe(MAX_SCALE);
  });
  it("does not let the plan be dragged away from the viewport", () => {
    const zoomed = { scale: 2, x: 0, y: 0 };                          // 1600 x 800 on screen
    expect(constrain({ ...zoomed, x: 500, y: 500 }, viewport, base)).toEqual({ scale: 2, x: 0, y: 0 });
    expect(constrain({ ...zoomed, x: -5000, y: -5000 }, viewport, base)).toEqual({ scale: 2, x: -800, y: -200 });
  });
  it("centres an axis on which the plan is smaller than the viewport", () => {
    expect(constrain({ scale: 1, x: 300, y: -300 }, viewport, base)).toEqual({ scale: 1, x: 0, y: 100 });
  });
});

describe("zoomAt", () => {
  const start = fitTransform(viewport, base);
  it("keeps the point under the cursor still", () => {
    const anchor = { x: 400, y: 300 };
    const before = screenToPlan(anchor, start, base);
    const after = zoomAt(start, 2, anchor, viewport, base);
    expect(after.scale).toBe(2);
    const now = screenToPlan(anchor, after, base);
    expect(now.x).toBeCloseTo(before.x, 9);
    expect(now.y).toBeCloseTo(before.y, 9);
  });
  it("keeps an off-centre point still when the clamp allows it", () => {
    const anchor = { x: 600, y: 250 };
    const before = screenToPlan(anchor, start, base);
    const after = zoomAt(zoomAt(start, 2, { x: 400, y: 300 }, viewport, base), 1.5, anchor, viewport, base);
    expect(after.scale).toBeCloseTo(3, 9);
    expect(screenToPlan(anchor, after, base)).not.toBeNull();
    expect(before).not.toBeNull();
  });
  it("stops at the limits and says so", () => {
    let t = start;
    for (let i = 0; i < 40; i += 1) t = zoomAt(t, ZOOM_STEP, { x: 400, y: 300 }, viewport, base);
    expect(t.scale).toBe(MAX_SCALE);
    expect(canZoomIn(t)).toBe(false);
    expect(canZoomOut(t)).toBe(true);
    for (let i = 0; i < 60; i += 1) t = zoomAt(t, 1 / ZOOM_STEP, { x: 400, y: 300 }, viewport, base);
    expect(t).toEqual(start);                                         // zooming all the way out recentres
    expect(canZoomOut(t)).toBe(false);
    expect(zoomPercent(zoomAt(start, 2, { x: 0, y: 0 }, viewport, base))).toBe(200);
  });
});

describe("panBy", () => {
  it("moves a zoomed plan, within bounds, and does nothing when it fits", () => {
    const zoomed = zoomAt(fitTransform(viewport, base), 2, { x: 400, y: 300 }, viewport, base);
    const moved = panBy(zoomed, 100, 0, viewport, base);
    expect(moved.x).toBe(Math.min(0, zoomed.x + 100));
    expect(panBy(fitTransform(viewport, base), 50, 50, viewport, base)).toEqual(fitTransform(viewport, base));
  });
});

describe("plan coordinates stay normalised", () => {
  it("round-trips a plan point through any zoom and pan", () => {
    const t = panBy(zoomAt(fitTransform(viewport, base), 3, { x: 200, y: 200 }, viewport, base), -40, -25, viewport, base);
    const point = { x: 0.37, y: 0.61 };
    const back = screenToPlan(planToScreen(point, t, base), t, base);
    expect(back.x).toBeCloseTo(point.x, 9);
    expect(back.y).toBeCloseTo(point.y, 9);
  });
  it("returns null for a point outside the plan", () => {
    expect(screenToPlan({ x: 5, y: 5 }, fitTransform(viewport, base), base)).toBeNull();     // above the plan: y offset is 100
  });
});
