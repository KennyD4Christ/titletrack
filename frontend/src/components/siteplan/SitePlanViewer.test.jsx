import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import SitePlanViewer from "./SitePlanViewer.jsx";
import { fitSize, fitTransform, panBy, zoomAt } from "./panZoom.js";

// jsdom has no PointerEvent: give it one that carries the coordinates and the pointer id.
beforeAll(() => {
  if (typeof window.PointerEvent === "undefined") {
    window.PointerEvent = class PointerEvent extends MouseEvent {
      constructor(type, init = {}) {
        super(type, init);
        this.pointerId = init.pointerId ?? 1;
        this.pointerType = init.pointerType ?? "mouse";
      }
    };
  }
});

const VIEWPORT = { w: 800, h: 600 };
const PLAN = { id: 5, version: 2, width: 4000, height: 2000 };             // a 2:1 plan
const BASE = fitSize(VIEWPORT, 2);                                          // 800 x 400 inside 800 x 600

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function box() {
    const stage = this.classList?.contains("siteplan-stage");
    return { width: stage ? VIEWPORT.w : 0, height: stage ? VIEWPORT.h : 0, left: 0, top: 0, right: 0, bottom: 0, x: 0, y: 0, toJSON() {} };
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const stage = () => screen.getByRole("group", { name: /site plan of green valley/i });
const content = () => screen.getByTestId("siteplan-content");
const transformOf = (t) => `translate(${t.x}px, ${t.y}px) scale(${t.scale})`;
const open = () => render(<SitePlanViewer plan={PLAN} estateName="Green Valley" />);

describe("the picture and its overlay", () => {
  it("shows the plan's image from the API, with a description", () => {
    open();
    const image = screen.getByRole("img", { name: "Site plan of Green Valley, version 2" });
    expect(image).toHaveAttribute("src", "/api/site-plans/5/image/");
  });

  it("has an SVG layer in the plan's own 0-to-1 coordinates, hidden from assistive technology, ready for regions", () => {
    const { container } = open();
    const svg = container.querySelector("svg.siteplan-overlay");
    expect(svg).toHaveAttribute("viewBox", "0 0 1 1");
    expect(svg).toHaveAttribute("preserveAspectRatio", "none");
    expect(svg).toHaveAttribute("aria-hidden", "true");
    const layer = svg.querySelector('g[data-layer="regions"]');
    expect(layer).toBeInTheDocument();
    expect(layer.childElementCount).toBe(0);
    expect(content()).toContainElement(svg);                     // it moves and zooms with the picture
  });

  it("fits the picture inside the stage, centred, whatever its shape", () => {
    open();
    expect(content()).toHaveStyle({ width: `${BASE.w}px`, height: `${BASE.h}px` });
    expect(content().style.transform).toBe(transformOf(fitTransform(VIEWPORT, BASE)));
  });

  it("says it is loading, then clears when the image arrives", () => {
    open();
    expect(screen.getByText("Loading the site plan…")).toBeInTheDocument();
    fireEvent.load(screen.getByRole("img"));
    expect(screen.queryByText("Loading the site plan…")).not.toBeInTheDocument();
  });

  it("reports a failed image and can try again with a fresh request", async () => {
    open();
    fireEvent.error(screen.getByRole("img"));
    expect(screen.getByRole("alert")).toHaveTextContent("The site plan image could not be loaded.");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByRole("img")).toHaveAttribute("src", "/api/site-plans/5/image/?retry=1");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("zoom controls", () => {
  it("starts fitted: Zoom out and Reset are disabled, Zoom in is not", () => {
    open();
    expect(screen.getByText("Zoom 100%")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Zoom out" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reset view" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Zoom in" })).toBeEnabled();
  });

  it("zooms in and out about the centre of the stage, and resets", async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    const expected = zoomAt(fitTransform(VIEWPORT, BASE), 1.25, { x: 400, y: 300 }, VIEWPORT, BASE);
    expect(screen.getByText("Zoom 125%")).toBeInTheDocument();
    expect(content().style.transform).toBe(transformOf(expected));
    expect(screen.getByRole("button", { name: "Reset view" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Zoom out" }));
    expect(screen.getByText("Zoom 100%")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    await user.click(screen.getByRole("button", { name: "Reset view" }));
    expect(content().style.transform).toBe(transformOf(fitTransform(VIEWPORT, BASE)));
  });

  it("stops zooming in at the maximum", async () => {
    const user = userEvent.setup();
    open();
    for (let i = 0; i < 20; i += 1) {
      if (screen.getByRole("button", { name: "Zoom in" }).disabled) break;
      await user.click(screen.getByRole("button", { name: "Zoom in" }));
    }
    expect(screen.getByText("Zoom 800%")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Zoom in" })).toBeDisabled();
  });
});

describe("keyboard", () => {
  it("is reachable by keyboard and described", () => {
    open();
    expect(stage()).toHaveAttribute("tabindex", "0");
    expect(stage()).toHaveAccessibleName(/plus and minus zoom, arrow keys move, zero resets/i);
  });

  it("zooms with + and -, resets with 0", async () => {
    const user = userEvent.setup();
    open();
    stage().focus();
    await user.keyboard("+");
    expect(screen.getByText("Zoom 125%")).toBeInTheDocument();
    await user.keyboard("=");
    expect(screen.getByText("Zoom 156%")).toBeInTheDocument();
    await user.keyboard("-");
    expect(screen.getByText("Zoom 125%")).toBeInTheDocument();
    await user.keyboard("0");
    expect(screen.getByText("Zoom 100%")).toBeInTheDocument();
  });

  it("moves a zoomed plan with the arrow keys, within bounds, and not when it fits", async () => {
    const user = userEvent.setup();
    open();
    stage().focus();
    const fitted = content().style.transform;
    await user.keyboard("{ArrowLeft}{ArrowUp}");
    expect(content().style.transform).toBe(fitted);                         // nothing to move yet
    await user.keyboard("++");
    const zoomed = zoomAt(zoomAt(fitTransform(VIEWPORT, BASE), 1.25, { x: 400, y: 300 }, VIEWPORT, BASE), 1.25, { x: 400, y: 300 }, VIEWPORT, BASE);
    expect(content().style.transform).toBe(transformOf(zoomed));
    await user.keyboard("{ArrowRight}");                                      // right: see more of the right
    expect(content().style.transform).toBe(transformOf(panBy(zoomed, -40, 0, VIEWPORT, BASE)));
  });

  it("leaves other keys alone", async () => {
    const user = userEvent.setup();
    open();
    stage().focus();
    const before = content().style.transform;
    await user.keyboard("a{Tab}");
    expect(content().style.transform).toBe(before);
  });
});

describe("pointer and wheel", () => {
  it("Ctrl + scroll zooms about the pointer; a plain scroll does nothing (the page scrolls)", () => {
    open();
    const before = content().style.transform;
    const plain = new WheelEvent("wheel", { deltaY: -100, clientX: 200, clientY: 200, bubbles: true, cancelable: true });
    stage().dispatchEvent(plain);
    expect(plain.defaultPrevented).toBe(false);
    expect(content().style.transform).toBe(before);

    const zoom = new WheelEvent("wheel", { deltaY: -100, ctrlKey: true, clientX: 200, clientY: 200, bubbles: true, cancelable: true });
    fireEvent(stage(), zoom);
    expect(zoom.defaultPrevented).toBe(true);                                 // the browser's own page zoom is not triggered
    expect(screen.getByText(/Zoom (\d+)%/).textContent).not.toBe("Zoom 100%");
  });

  it("drags a zoomed plan by the distance the pointer moved (within bounds)", async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    const zoomed = zoomAt(zoomAt(fitTransform(VIEWPORT, BASE), 1.25, { x: 400, y: 300 }, VIEWPORT, BASE), 1.25, { x: 400, y: 300 }, VIEWPORT, BASE);
    fireEvent.pointerDown(stage(), { pointerId: 1, clientX: 400, clientY: 300, button: 0 });
    expect(stage()).toHaveClass("is-dragging");
    fireEvent.pointerMove(stage(), { pointerId: 1, clientX: 380, clientY: 290 });
    fireEvent.pointerUp(stage(), { pointerId: 1, clientX: 380, clientY: 290 });
    expect(stage()).not.toHaveClass("is-dragging");
    expect(content().style.transform).toBe(transformOf(panBy(zoomed, -20, -10, VIEWPORT, BASE)));
  });

  it("ignores a drag that does not start on the stage, and a right-button press", () => {
    open();
    const before = content().style.transform;
    fireEvent.pointerMove(stage(), { pointerId: 1, clientX: 100, clientY: 100 });
    fireEvent.pointerDown(stage(), { pointerId: 2, clientX: 400, clientY: 300, button: 2 });
    expect(stage()).not.toHaveClass("is-dragging");
    expect(content().style.transform).toBe(before);
  });

  it("pinches: two pointers moving apart zoom in", () => {
    open();
    fireEvent.pointerDown(stage(), { pointerId: 1, pointerType: "touch", clientX: 350, clientY: 300 });
    fireEvent.pointerDown(stage(), { pointerId: 2, pointerType: "touch", clientX: 450, clientY: 300 });
    fireEvent.pointerMove(stage(), { pointerId: 2, pointerType: "touch", clientX: 470, clientY: 300 });   // starts the gesture
    fireEvent.pointerMove(stage(), { pointerId: 2, pointerType: "touch", clientX: 550, clientY: 300 });   // spreads it
    expect(Number(/(\d+)%/.exec(screen.getByText(/Zoom \d+%/).textContent)[1])).toBeGreaterThan(100);
    fireEvent.pointerUp(stage(), { pointerId: 1, pointerType: "touch", clientX: 350, clientY: 300 });
    fireEvent.pointerUp(stage(), { pointerId: 2, pointerType: "touch", clientX: 550, clientY: 300 });
    expect(stage()).not.toHaveClass("is-dragging");
  });

  it("double-click zooms in at the point, and a double-click at the maximum goes back to the fit", () => {
    open();
    const double = () => fireEvent.doubleClick(stage(), { clientX: 400, clientY: 300 });
    double();
    expect(screen.getByText("Zoom 200%")).toBeInTheDocument();
    double();
    expect(screen.getByText("Zoom 400%")).toBeInTheDocument();
    double();
    expect(screen.getByText("Zoom 800%")).toBeInTheDocument();       // the maximum
    double();
    expect(screen.getByText("Zoom 100%")).toBeInTheDocument();       // back to the fit
    expect(content().style.transform).toBe(transformOf(fitTransform(VIEWPORT, BASE)));
  });
});
