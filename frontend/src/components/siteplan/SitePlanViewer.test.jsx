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

// ---------- plot outlines and the editor's layers ----------

const SQ = [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]];
const REGIONS = [
  { id: 1, plot: 11, plot_number: "A1", points: SQ, revision: 1 },
  { id: 2, plot: 12, plot_number: "A2", points: [[0.5, 0.5], [0.8, 0.5], [0.8, 0.9], [0.5, 0.9]], revision: 2 },
];
const EDITOR_IDLE = { mode: "idle", regionId: null, points: [], activeVertex: null };
const withRegions = (props = {}) => render(<SitePlanViewer plan={PLAN} estateName="Green Valley" regions={REGIONS} {...props} />);
const click = (x, y, id = 1) => {
  fireEvent.pointerDown(stage(), { pointerId: id, clientX: x, clientY: y, button: 0 });
  fireEvent.pointerUp(stage(), { pointerId: id, clientX: x, clientY: y });
};

describe("outlines", () => {
  it("draws each outline as an SVG polygon in plan coordinates, inside the plan's own layer", () => {
    const { container } = withRegions();
    const polygons = container.querySelectorAll('g[data-layer="regions"] polygon');
    expect([...polygons].map((p) => p.getAttribute("data-region-id"))).toEqual(["1", "2"]);
    expect(polygons[0].getAttribute("points")).toBe("0.1,0.1 0.3,0.1 0.3,0.3 0.1,0.3");
    expect(container.querySelector("svg.siteplan-overlay")).toHaveAttribute("viewBox", "0 0 1 1");
  });

  it("puts each plot's number at the centre of its outline, as a percentage of the plan", () => {
    const { container } = withRegions();
    const label = container.querySelector('[data-label-for="1"]');
    expect(label).toHaveTextContent("A1");
    expect(label.style.left).toBe("20%");
    expect(label.style.top).toBe("20%");
    expect(label).toHaveAttribute("aria-hidden", "true");
  });

  it("can hide the numbers", () => {
    const { container } = withRegions({ showLabels: false });
    expect(container.querySelector("[data-label-for]")).toBeNull();
    expect(container.querySelectorAll("polygon")).toHaveLength(2);
  });

  it("marks the selected outline and its number", () => {
    const { container } = withRegions({ selectedId: 2 });
    expect(container.querySelector('polygon[data-region-id="2"]')).toHaveClass("is-selected");
    expect(container.querySelector('polygon[data-region-id="1"]')).not.toHaveClass("is-selected");
    expect(container.querySelector('[data-label-for="2"]')).toHaveClass("is-selected");
  });

  it("tells the labels how far the plan is zoomed, so they can stay the same size", async () => {
    withRegions();
    expect(content().style.getPropertyValue("--zoom")).toBe("1");
    await userEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(content().style.getPropertyValue("--zoom")).toBe("1.25");
  });

  it("draws nothing for a viewer-only plan with no outlines, and shows no editor layers", () => {
    const { container } = open();
    expect(container.querySelectorAll("polygon")).toHaveLength(0);
    expect(screen.queryByTestId("corner-handle")).toBeNull();
    expect(screen.queryByTestId("draft-corner")).toBeNull();
  });
});

describe("clicks on the plan", () => {
  it("reports a click as a point on the plan, however the plan is zoomed", async () => {
    const onPlanClick = vi.fn();
    withRegions({ onPlanClick });
    click(400, 300);                                                    // the middle of the picture
    expect(onPlanClick).toHaveBeenLastCalledWith([0.5, 0.5]);
    click(200, 200);                                                    // 800x400 picture at y offset 100: (0.25, 0.25)
    expect(onPlanClick.mock.calls[1][0][0]).toBeCloseTo(0.25, 9);
    expect(onPlanClick.mock.calls[1][0][1]).toBeCloseTo(0.25, 9);
    await userEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    onPlanClick.mockClear();
    click(400, 300);                                                    // the zoom is about the centre: still the middle
    expect(onPlanClick.mock.calls[0][0][0]).toBeCloseTo(0.5, 9);
  });

  it("does not report a click that lands beside the picture", () => {
    const onPlanClick = vi.fn();
    withRegions({ onPlanClick });
    click(400, 50);                                                     // above the 800x400 picture (it starts at y = 100)
    click(400, 560);                                                    // below it
    expect(onPlanClick).not.toHaveBeenCalled();
  });

  it("does not report a drag as a click, and still pans", async () => {
    const onPlanClick = vi.fn();
    withRegions({ onPlanClick });
    await userEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    const before = content().style.transform;
    fireEvent.pointerDown(stage(), { pointerId: 1, clientX: 400, clientY: 300, button: 0 });
    fireEvent.pointerMove(stage(), { pointerId: 1, clientX: 380, clientY: 300 });
    fireEvent.pointerUp(stage(), { pointerId: 1, clientX: 380, clientY: 300 });
    expect(onPlanClick).not.toHaveBeenCalled();
    expect(content().style.transform).not.toBe(before);
  });

  it("treats a tiny wobble as a click", () => {
    const onPlanClick = vi.fn();
    withRegions({ onPlanClick });
    fireEvent.pointerDown(stage(), { pointerId: 1, clientX: 400, clientY: 300, button: 0 });
    fireEvent.pointerMove(stage(), { pointerId: 1, clientX: 402, clientY: 301 });
    fireEvent.pointerUp(stage(), { pointerId: 1, clientX: 402, clientY: 301 });
    expect(onPlanClick).toHaveBeenCalledTimes(1);
  });

  it("does not report a pinch", () => {
    const onPlanClick = vi.fn();
    withRegions({ onPlanClick });
    fireEvent.pointerDown(stage(), { pointerId: 1, pointerType: "touch", clientX: 350, clientY: 300 });
    fireEvent.pointerDown(stage(), { pointerId: 2, pointerType: "touch", clientX: 450, clientY: 300 });
    fireEvent.pointerUp(stage(), { pointerId: 2, pointerType: "touch", clientX: 450, clientY: 300 });
    fireEvent.pointerUp(stage(), { pointerId: 1, pointerType: "touch", clientX: 350, clientY: 300 });
    expect(onPlanClick).not.toHaveBeenCalled();
  });

  it("two quick clicks zoom normally, but are two corners when drawing", () => {
    const { unmount } = withRegions({ onPlanClick: vi.fn() });
    fireEvent.doubleClick(stage(), { clientX: 400, clientY: 300 });
    expect(screen.getByText("Zoom 200%")).toBeInTheDocument();
    unmount();
    cleanup();
    withRegions({ onPlanClick: vi.fn(), editor: { ...EDITOR_IDLE, mode: "drawing", plotId: 11 } });
    fireEvent.doubleClick(stage(), { clientX: 400, clientY: 300 });
    expect(screen.getByText("Zoom 100%")).toBeInTheDocument();
  });
});

describe("drawing a new outline", () => {
  const drawing = (points) => ({ ...EDITOR_IDLE, mode: "drawing", plotId: 11, points });

  it("shows each corner placed so far, and says what to do", () => {
    withRegions({ editor: drawing([[0.1, 0.1], [0.3, 0.1]]) });
    expect(screen.getAllByTestId("draft-corner")).toHaveLength(2);
    expect(screen.getByText("Click the plan to place each corner.")).toBeInTheDocument();
    expect(stage()).toHaveClass("is-drawing");
  });

  it("draws a line for two corners and a shape from three", () => {
    const { rerender } = withRegions({ editor: drawing([[0.1, 0.1], [0.3, 0.1]]) });
    expect(screen.getByTestId("draft-line")).toBeInTheDocument();
    expect(screen.queryByTestId("draft-outline")).toBeNull();
    rerender(<SitePlanViewer plan={PLAN} estateName="Green Valley" regions={REGIONS} editor={drawing([[0.1, 0.1], [0.3, 0.1], [0.3, 0.3]])} />);
    expect(screen.getByTestId("draft-outline")).toHaveAttribute("points", "0.1,0.1 0.3,0.1 0.3,0.3");
    expect(screen.queryByTestId("draft-line")).toBeNull();
  });
});

describe("editing an outline's corners", () => {
  const editing = (extra = {}) => ({ mode: "editing", regionId: 1, points: [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]], activeVertex: null, ...extra });

  it("replaces the saved outline with the one being edited, and gives every corner a handle and every side a +", () => {
    const { container } = withRegions({ editor: editing({ points: [[0.15, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]] }) });
    expect(container.querySelector('polygon[data-region-id="1"]')).toBeNull();
    expect(screen.getByTestId("editing-outline")).toHaveAttribute("points", "0.15,0.1 0.3,0.1 0.3,0.3 0.1,0.3");
    expect(screen.getAllByTestId("corner-handle")).toHaveLength(4);
    expect(screen.getAllByTestId("add-corner")).toHaveLength(4);
    expect(container.querySelector('[data-label-for="1"]')).toBeNull();          // its number is out of the way while editing
    expect(screen.getByRole("button", { name: /Corner 2 of 4\. Drag it, or use the arrow keys to move it\. Delete removes it\./ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add a corner between corner 4 and corner 1" })).toBeInTheDocument();
  });

  it("places each handle at its corner, as a percentage of the plan", () => {
    withRegions({ editor: editing() });
    const handle = screen.getAllByTestId("corner-handle")[2];
    expect([handle.style.left, handle.style.top]).toEqual(["30%", "30%"]);
  });

  it("marks the active corner", () => {
    withRegions({ editor: editing({ activeVertex: 1 }) });
    expect(screen.getAllByTestId("corner-handle")[1]).toHaveClass("is-active");
    expect(screen.getAllByTestId("corner-handle")[0]).not.toHaveClass("is-active");
  });

  it("moves a corner to wherever it is dragged, kept on the plan, without moving the plan itself", () => {
    const onVertexMove = vi.fn();
    withRegions({ editor: editing(), onVertexMove, onActiveVertex: vi.fn() });
    const before = content().style.transform;
    const handle = screen.getAllByTestId("corner-handle")[2];
    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 240, clientY: 220, button: 0 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 400, clientY: 300 });
    expect(onVertexMove).toHaveBeenLastCalledWith(2, [0.5, 0.5]);
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 5000, clientY: -300 });       // far off the plan
    expect(onVertexMove).toHaveBeenLastCalledWith(2, [1, 0]);                             // kept on it
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 5000, clientY: -300 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 400, clientY: 300 });          // no longer dragging
    expect(onVertexMove).toHaveBeenCalledTimes(2);
    expect(content().style.transform).toBe(before);                                       // the plan did not pan
    expect(stage()).not.toHaveClass("is-dragging");
  });

  it("a press on a handle is never a click on the plan", () => {
    const onPlanClick = vi.fn();
    withRegions({ editor: editing(), onPlanClick, onActiveVertex: vi.fn() });
    const handle = screen.getAllByTestId("corner-handle")[0];
    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 80, clientY: 160, button: 0 });
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 80, clientY: 160 });
    expect(onPlanClick).not.toHaveBeenCalled();
  });

  it("moves a focused corner with the arrow keys (bigger steps with Shift) and the plan stays put", async () => {
    const onVertexMove = vi.fn();
    withRegions({ editor: editing(), onVertexMove, onActiveVertex: vi.fn() });
    const before = content().style.transform;
    const handle = screen.getAllByTestId("corner-handle")[0];
    handle.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(onVertexMove).toHaveBeenLastCalledWith(0, [0.102, 0.1]);
    await userEvent.keyboard("{ArrowDown}");
    expect(onVertexMove).toHaveBeenLastCalledWith(0, [0.1, 0.102]);
    await userEvent.keyboard("{Shift>}{ArrowLeft}{/Shift}");
    expect(onVertexMove).toHaveBeenLastCalledWith(0, [0.09, 0.1]);
    expect(content().style.transform).toBe(before);                                       // the arrow keys did not pan the stage
  });

  it("keeps a keyboard-moved corner on the plan", async () => {
    const onVertexMove = vi.fn();
    withRegions({ editor: editing({ points: [[0, 0.5], [0.3, 0.1], [0.3, 0.3]] }), onVertexMove, onActiveVertex: vi.fn() });
    screen.getAllByTestId("corner-handle")[0].focus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(onVertexMove).toHaveBeenLastCalledWith(0, [0, 0.5]);
  });

  it("removes a focused corner with Delete or Backspace, and + adds one", async () => {
    const onVertexRemove = vi.fn();
    const onVertexInsert = vi.fn();
    withRegions({ editor: editing(), onVertexRemove, onVertexInsert, onActiveVertex: vi.fn() });
    screen.getAllByTestId("corner-handle")[1].focus();
    await userEvent.keyboard("{Delete}");
    expect(onVertexRemove).toHaveBeenLastCalledWith(1);
    await userEvent.keyboard("{Backspace}");
    expect(onVertexRemove).toHaveBeenCalledTimes(2);
    await userEvent.click(screen.getByRole("button", { name: "Add a corner between corner 1 and corner 2" }));
    expect(onVertexInsert).toHaveBeenCalledWith(0);
  });

  it("tells the editor which corner has focus", async () => {
    const onActiveVertex = vi.fn();
    withRegions({ editor: editing(), onActiveVertex });
    screen.getAllByTestId("corner-handle")[3].focus();
    expect(onActiveVertex).toHaveBeenCalledWith(3);
  });

  it("offers no editing layers when no editor state is given", () => {
    withRegions({ editor: null });
    expect(screen.queryByTestId("corner-handle")).toBeNull();
    expect(screen.queryByTestId("add-corner")).toBeNull();
  });
});
