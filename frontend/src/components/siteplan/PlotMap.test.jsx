// Phase 6: the interactive map as a person meets it. The real panel, viewer, workspace, legend, list and editor, with
// only the network (api/sitePlans.js) and the signed-in user replaced. The page supplies what the map is drawn from
// (the status lookup) and receives the plot that was chosen; both are played here by the test.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { listRegions, listSitePlans } from "../../api/sitePlans.js";
import { useAuth } from "../../context/AuthContext.jsx";
import SitePlanPanel from "./SitePlanPanel.jsx";

vi.mock("../../api/sitePlans.js", () => ({
  listSitePlans: vi.fn(), uploadSitePlan: vi.fn(), activateSitePlan: vi.fn(), listRegions: vi.fn(),
  createRegion: vi.fn(), editRegion: vi.fn(), removeRegion: vi.fn(), reassignRegion: vi.fn(),
  sitePlanImageUrl: (id) => `/api/site-plans/${id}/image/`,
}));
vi.mock("../../context/AuthContext.jsx", () => ({ useAuth: vi.fn() }));

beforeAll(() => {
  if (typeof window.PointerEvent === "undefined") {
    window.PointerEvent = class PointerEvent extends MouseEvent {
      constructor(type, init = {}) { super(type, init); this.pointerId = init.pointerId ?? 1; this.pointerType = init.pointerType ?? "mouse"; }
    };
  }
});
// The stage is 800 x 600 and the plan 4:3: the plan point (x, y) is the screen point (800x, 600y).
beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function box() {
    const stage = this.classList?.contains("siteplan-stage");
    return { width: stage ? 800 : 0, height: stage ? 600 : 0, left: 0, top: 0, right: 0, bottom: 0, x: 0, y: 0, toJSON() {} };
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const ESTATE = { id: 7, name: "Green Valley", location: "Lekki" };
const LIMITS = { max_versions: 10, versions_used: 1, max_upload_bytes: 5 * 1024 * 1024, max_pixels: 12_000_000, max_dimension: 6000, min_dimension: 300 };
const square = (x, y) => [[x, y], [x + 0.1, y], [x + 0.1, y + 0.1], [x, y + 0.1]];
// Four outlines in a row: A1 available, A2 sold and part paid, A3 sold and fully paid, A4 not on the board.
const REGIONS = [
  { id: 501, plot: 1, plot_number: "A1", points: square(0.05, 0.1), revision: 1 },
  { id: 502, plot: 2, plot_number: "A2", points: square(0.25, 0.1), revision: 1 },
  { id: 503, plot: 3, plot_number: "A3", points: square(0.45, 0.1), revision: 1 },
  { id: 504, plot: 4, plot_number: "A4", points: square(0.65, 0.1), revision: 1 },
];
const SALES_LOOKUP = {
  1: { status: "available" }, 2: { status: "sold", payment_state: "part_paid" }, 3: { status: "sold", payment_state: "fully_paid" },
};
const PLAIN_LOOKUP = { 1: { status: "available" }, 2: { status: "sold" }, 3: { status: "sold" } };
const PLOTS = [{ id: 1, plot_number: "A1" }, { id: 2, plot_number: "A2" }, { id: 3, plot_number: "A3" }, { id: 4, plot_number: "A4" }];

const planRow = (status = "active") => ({
  id: 102, estate: 7, version: 2, status, is_active: status === "active", width: 4000, height: 3000,
  activated_at: "2026-11-20T10:00:00Z", mapped_count: 4, note: "", original_filename: "p.png", content_type: "image/png",
  byte_size: 1500000, uploaded_at: "2026-11-20T09:00:00Z", uploaded_by_name: "Ada Obi",
});

function renderMap({
  role = "viewer", regions = REGIONS, editable = true, lookup = PLAIN_LOOKUP, showPaymentStates = false, selectedPlotId = null,
  interactive = true, plots = PLOTS, extra = {},
} = {}) {
  const onSelectPlot = vi.fn();
  const onRefreshStatus = vi.fn();
  const onMappedPlotsChange = vi.fn();
  useAuth.mockReturnValue({ user: { id: 1, role } });
  const manager = role === "md" || role === "manager";
  listSitePlans.mockResolvedValue({ estate: ESTATE, plans: [planRow()], ...(manager ? { limits: LIMITS } : {}) });
  listRegions.mockResolvedValue({ site_plan: 102, regions, ...(manager ? { editable } : {}) });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = (selected, props = {}) => (
    <QueryClientProvider client={client}>
      <SitePlanPanel estate={ESTATE} plots={plots} plotCount={plots.length}
        plotStatuses={lookup} showPaymentStates={showPaymentStates} selectedPlotId={selected}
        onSelectPlot={interactive ? onSelectPlot : undefined} statusAsOf="2026-11-30T10:15:00Z"
        onRefreshStatus={onRefreshStatus} onMappedPlotsChange={onMappedPlotsChange} {...extra} {...props} />
    </QueryClientProvider>
  );
  const result = render(view(selectedPlotId));
  return { ...result, onSelectPlot, onRefreshStatus, onMappedPlotsChange, rerenderWith: (selected, props) => result.rerender(view(selected, props)) };
}

const stage = () => screen.getByRole("group", { name: /site plan of green valley/i });
const clickPlan = (x, y) => {
  const at = { clientX: Math.round(x * 800), clientY: Math.round(y * 600) };
  fireEvent.pointerDown(stage(), { pointerId: 1, button: 0, ...at });
  fireEvent.pointerUp(stage(), { pointerId: 1, ...at });
};
const polygon = (regionId) => document.querySelector(`g[data-layer="regions"] polygon[data-region-id="${regionId}"]`);
const ready = async () => { await screen.findByRole("img"); await waitFor(() => expect(document.querySelectorAll('g[data-layer="regions"] polygon').length).toBeGreaterThan(0)); };
const legend = () => screen.getByRole("list", { name: "Colour key" });

describe("status colours", () => {
  it("draws each outline in the state the plot board gave, and says which in data-status", async () => {
    renderMap({ lookup: SALES_LOOKUP, showPaymentStates: true });
    await ready();
    expect(polygon(501)).toHaveClass("status-available");
    expect(polygon(502)).toHaveClass("status-part_paid");
    expect(polygon(503)).toHaveClass("status-fully_paid");
    expect(polygon(502)).toHaveAttribute("data-status", "part_paid");
  });

  it("a role that is not given payment states sees available and sold, and never a payment state", async () => {
    renderMap({ lookup: PLAIN_LOOKUP, showPaymentStates: false });
    await ready();
    expect(polygon(502)).toHaveClass("status-sold");
    expect(polygon(503)).toHaveClass("status-sold");
    expect(within(legend()).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Available", "Sold", "Status unavailable"]);
    expect(screen.queryByText(/part paid|fully paid/i)).toBeNull();
  });

  it("a role that is given payment states sees them in the legend, in words", async () => {
    renderMap({ role: "md", lookup: SALES_LOOKUP, showPaymentStates: true });
    await ready();
    expect(within(legend()).getAllByRole("listitem").map((li) => li.textContent))
      .toEqual(["Available", "Sold, part paid", "Sold, fully paid", "Status unavailable"]);
  });

  it("an outline whose plot is not on the board is unknown, never available", async () => {
    renderMap({ lookup: PLAIN_LOOKUP });
    await ready();
    expect(polygon(504)).toHaveClass("status-unknown");
    expect(polygon(504)).not.toHaveClass("status-available");
    expect(polygon(504)).toHaveAttribute("data-status", "unknown");
  });

  it("an empty lookup makes every outline unknown", async () => {
    renderMap({ lookup: {} });
    await ready();
    REGIONS.forEach((region) => expect(polygon(region.id)).toHaveClass("status-unknown"));
    expect(document.querySelector("polygon.status-available")).toBeNull();
  });

  it("lists the unavailable state in the legend only when some outline needs it", async () => {
    renderMap({ lookup: { ...PLAIN_LOOKUP, 4: { status: "available" } } });
    await ready();
    expect(within(legend()).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Available", "Sold"]);
  });

  it("says when the status was read, and reads it again on request", async () => {
    const { onRefreshStatus } = renderMap();
    await ready();
    expect(screen.getByText(/Status as of /)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(onRefreshStatus).toHaveBeenCalledTimes(1);
  });

  it("shows the refresh as under way and does not allow a second one", async () => {
    renderMap({ extra: { statusRefreshing: true } });
    await ready();
    expect(screen.getByRole("button", { name: "Refreshing…" })).toBeDisabled();
  });

  it("without a status lookup the outlines are drawn as before, with no legend", async () => {
    renderMap({ lookup: null, interactive: false });
    await ready();
    expect(polygon(501).getAttribute("class")).toBe("siteplan-region");
    expect(screen.queryByRole("list", { name: "Colour key" })).toBeNull();
  });
});

describe("opening a plot from the map", () => {
  it("a click inside an outline chooses that plot, by its id", async () => {
    const { onSelectPlot } = renderMap();
    await ready();
    clickPlan(0.1, 0.15);
    expect(onSelectPlot).toHaveBeenCalledWith(1);
    clickPlan(0.3, 0.15);
    expect(onSelectPlot).toHaveBeenLastCalledWith(2);
  });

  it("a click on empty ground chooses no plot, which closes the details", async () => {
    const { onSelectPlot } = renderMap();
    await ready();
    clickPlan(0.5, 0.8);
    expect(onSelectPlot).toHaveBeenCalledTimes(1);
    expect(onSelectPlot).toHaveBeenCalledWith(null);
  });

  it("a click on an outline whose plot is not on the board opens nothing, and says why", async () => {
    const { onSelectPlot } = renderMap();
    await ready();
    clickPlan(0.7, 0.15);
    expect(onSelectPlot).not.toHaveBeenCalled();
    expect(await screen.findByText(/Plot A4 is on the plan, but its details cannot be opened from here right now/)).toBeInTheDocument();
    clickPlan(0.1, 0.15);                                  // and the note goes when something else is chosen
    expect(screen.queryByText(/Plot A4 is on the plan/)).toBeNull();
  });

  it("a drag is not a click", async () => {
    const { onSelectPlot } = renderMap();
    await ready();
    fireEvent.pointerDown(stage(), { pointerId: 1, button: 0, clientX: 80, clientY: 90 });
    fireEvent.pointerMove(stage(), { pointerId: 1, clientX: 140, clientY: 150 });
    fireEvent.pointerUp(stage(), { pointerId: 1, clientX: 140, clientY: 150 });
    expect(onSelectPlot).not.toHaveBeenCalled();
  });

  it("marks the open plot as a plot (dark line), not as an outline being edited (amber)", async () => {
    renderMap({ selectedPlotId: 2 });
    await ready();
    expect(polygon(502)).toHaveClass("is-plot-selected");
    expect(polygon(502)).not.toHaveClass("is-selected");
    expect(polygon(502)).toHaveClass("status-sold");        // its state still shows
    expect(document.querySelector('[data-label-for="502"]')).toHaveClass("is-plot-selected");
    expect(polygon(501)).not.toHaveClass("is-plot-selected");
  });

  it("a plot that has no outline on this plan marks nothing", async () => {
    renderMap({ selectedPlotId: 99 });
    await ready();
    expect(document.querySelector(".is-plot-selected")).toBeNull();
  });

  it("a viewer has no mode switch and no editor, only the plots", async () => {
    renderMap({ role: "viewer" });
    await ready();
    expect(screen.queryByRole("group", { name: "Map mode" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull();
    expect(screen.queryByTestId("corner-handle")).toBeNull();
  });

  it.each(["sales", "staff"])("%s is a viewer too", async (role) => {
    const { onSelectPlot } = renderMap({ role });
    await ready();
    expect(screen.queryByRole("group", { name: "Map mode" })).toBeNull();
    clickPlan(0.1, 0.15);
    expect(onSelectPlot).toHaveBeenCalledWith(1);
  });
});

describe("View plots and Edit outlines", () => {
  it.each(["md", "manager"])("%s opens on View plots, with no editor", async (role) => {
    renderMap({ role });
    await ready();
    const modes = screen.getByRole("group", { name: "Map mode" });
    expect(within(modes).getByRole("button", { name: "View plots" })).toHaveAttribute("aria-pressed", "true");
    expect(within(modes).getByRole("button", { name: "Edit outlines" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Draw the outline/ })).toBeNull();
  });

  it("in View plots a click opens the plot and selects no outline for editing", async () => {
    const { onSelectPlot } = renderMap({ role: "md" });
    await ready();
    clickPlan(0.1, 0.15);
    expect(onSelectPlot).toHaveBeenCalledWith(1);
    expect(polygon(501)).not.toHaveClass("is-selected");
    expect(screen.queryByRole("button", { name: /Remove the outline/ })).toBeNull();
  });

  it("Edit outlines is the Phase 5B editor: a click selects the outline and opens no plot", async () => {
    const { onSelectPlot } = renderMap({ role: "md" });
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Edit outlines" }));
    expect(await screen.findByRole("region", { name: "Plot outlines" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit outlines" })).toHaveAttribute("aria-pressed", "true");
    clickPlan(0.1, 0.15);
    expect(polygon(501)).toHaveClass("is-selected");
    expect(polygon(501)).not.toHaveClass("is-plot-selected");
    expect(onSelectPlot).not.toHaveBeenCalled();
  });

  it("the editor does not wear the status colours, so it looks as it did", async () => {
    renderMap({ role: "md", lookup: SALES_LOOKUP, showPaymentStates: true });
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Edit outlines" }));
    await screen.findByRole("region", { name: "Plot outlines" });
    expect(polygon(501).getAttribute("class")).toBe("siteplan-region");
    expect(screen.queryByRole("list", { name: "Colour key" })).toBeNull();
  });

  it("going back to View plots drops the selected outline and brings the colours back", async () => {
    renderMap({ role: "md" });
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Edit outlines" }));
    await screen.findByRole("region", { name: "Plot outlines" });
    clickPlan(0.1, 0.15);
    await userEvent.click(screen.getByRole("button", { name: "View plots" }));
    expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull();
    expect(polygon(501)).not.toHaveClass("is-selected");
    expect(polygon(501)).toHaveClass("status-available");
    expect(screen.getByRole("list", { name: "Colour key" })).toBeInTheDocument();
  });

  it("the open plot stays open across a change of mode", async () => {
    const { rerenderWith } = renderMap({ role: "md", selectedPlotId: 1 });
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Edit outlines" }));
    await screen.findByRole("region", { name: "Plot outlines" });
    await userEvent.click(screen.getByRole("button", { name: "View plots" }));
    rerenderWith(1);
    expect(polygon(501)).toHaveClass("is-plot-selected");
  });

  it("cannot leave Edit outlines while an outline is being drawn, and says so", async () => {
    renderMap({ role: "md", regions: [REGIONS[0]] });
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Edit outlines" }));
    await userEvent.click(await screen.findByRole("button", { name: "Draw the outline of plot A2" }));
    expect(screen.getByRole("button", { name: "View plots" })).toBeDisabled();
    expect(screen.getByText(/Finish or cancel the outline you are working on/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Cancel/ }));
    expect(screen.getByRole("button", { name: "View plots" })).toBeEnabled();
  });

  it("a replaced version is read-only history: no switch, no editor, but its plots can still be opened", async () => {
    const { onSelectPlot } = renderMap({ role: "md", editable: false });
    await ready();
    expect(screen.queryByRole("group", { name: "Map mode" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull();
    expect(screen.getByText(/its outlines are read-only history/)).toBeInTheDocument();
    clickPlan(0.1, 0.15);
    expect(onSelectPlot).toHaveBeenCalledWith(1);
  });

  it("without onSelectPlot the editor is there at once, exactly as in Phase 5B", async () => {
    renderMap({ role: "md", interactive: false, lookup: null });
    await ready();
    expect(await screen.findByRole("region", { name: "Plot outlines" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Map mode" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Plots on this plan" })).toBeNull();
  });
});

describe("the list of plots on this plan", () => {
  const MANY = Array.from({ length: 120 }, (_, i) => ({
    id: 1000 + i, plot: 2000 + i, plot_number: `B${i + 1}`, points: square(0.05, 0.05), revision: 1,
  }));
  const MANY_LOOKUP = Object.fromEntries(MANY.map((r, i) => [r.plot, { status: i % 2 ? "sold" : "available" }]));
  const items = () => within(screen.getByRole("list", { name: "Plots on this plan" })).getAllByRole("listitem");

  it("is there for every role, and names each plot with its state in words", async () => {
    renderMap({ role: "viewer", lookup: SALES_LOOKUP, showPaymentStates: true });
    await screen.findByRole("heading", { name: "Plots on this plan" });
    expect(screen.getByRole("button", { name: "Plot A1, Available" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Plot A2, Sold, part paid" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Plot A3, Sold, fully paid" })).toBeInTheDocument();
  });

  it("choosing a plot is the same act as clicking its outline", async () => {
    const { onSelectPlot } = renderMap();
    await userEvent.click(await screen.findByRole("button", { name: "Plot A2, Sold" }));
    expect(onSelectPlot).toHaveBeenCalledWith(2);
  });

  it("marks the open plot as pressed", async () => {
    renderMap({ selectedPlotId: 3 });
    expect(await screen.findByRole("button", { name: "Plot A3, Sold" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Plot A1, Available" })).toHaveAttribute("aria-pressed", "false");
  });

  it("a plot the board did not give is listed, says so, and cannot be opened", async () => {
    const { onSelectPlot } = renderMap();
    const button = await screen.findByRole("button", { name: "Plot A4, Status unavailable" });
    expect(button).toBeDisabled();
    expect(within(button.closest("li")).getByText("Status unavailable")).toBeInTheDocument();
    await userEvent.click(button);
    expect(onSelectPlot).not.toHaveBeenCalled();
  });

  it("reaches every mapped plot: a long list is paged, not cut off", async () => {
    const { onSelectPlot } = renderMap({ regions: MANY, lookup: MANY_LOOKUP, plots: [] });
    await screen.findByRole("heading", { name: "Plots on this plan" });
    expect(items()).toHaveLength(50);
    expect(screen.getByText("Showing 1–50 of 120 mapped plots.")).toBeInTheDocument();
    expect(screen.getByText("Page 1 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous page of plots" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Next page of plots" }));
    expect(screen.getByText("Showing 51–100 of 120 mapped plots.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Next page of plots" }));
    expect(items()).toHaveLength(20);
    expect(screen.getByText("Showing 101–120 of 120 mapped plots.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next page of plots" })).toBeDisabled();
    const last = within(screen.getByRole("list", { name: "Plots on this plan" })).getAllByRole("button").map((b) => b.textContent);
    expect(last).toContain("B120");
    await userEvent.click(screen.getByRole("button", { name: /^Plot B120,/ }));
    expect(onSelectPlot).toHaveBeenCalledWith(2119);
  });

  it("the search reaches plots on every page and returns to the first page", async () => {
    renderMap({ regions: MANY, lookup: MANY_LOOKUP, plots: [] });
    await screen.findByRole("heading", { name: "Plots on this plan" });
    await userEvent.click(screen.getByRole("button", { name: "Next page of plots" }));
    await userEvent.type(screen.getByLabelText("Find a plot on this plan"), "B119");
    expect(items()).toHaveLength(1);
    expect(screen.getByRole("button", { name: /^Plot B119,/ })).toBeInTheDocument();
    expect(screen.getByText("Showing 1–1 of 1 mapped plot that match.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next page of plots" })).toBeNull();
  });

  it("says so when nothing matches, and when nothing is mapped", async () => {
    const view = renderMap();
    await screen.findByRole("heading", { name: "Plots on this plan" });
    await userEvent.type(screen.getByLabelText("Find a plot on this plan"), "ZZZ");
    expect(screen.getByText("No mapped plot matches.")).toBeInTheDocument();
    view.unmount();
    renderMap({ regions: [] });
    expect(await screen.findByText("No plot is mapped on this version yet.")).toBeInTheDocument();
  });

  it("is not in the way of the editor: it is part of View plots only", async () => {
    renderMap({ role: "md" });
    await screen.findByRole("heading", { name: "Plots on this plan" });
    await userEvent.click(screen.getByRole("button", { name: "Edit outlines" }));
    await screen.findByRole("region", { name: "Plot outlines" });
    expect(screen.queryByRole("heading", { name: "Plots on this plan" })).toBeNull();
  });
});

describe("telling the page which plots are outlined here", () => {
  it("reports the plot ids once the outlines are in, and withdraws them when the map goes", async () => {
    const { onMappedPlotsChange, unmount } = renderMap();
    await ready();
    const last = onMappedPlotsChange.mock.calls.filter(([ids]) => ids).pop()[0];
    expect([...last].sort()).toEqual([1, 2, 3, 4]);
    unmount();
    expect(onMappedPlotsChange).toHaveBeenLastCalledWith(null);
  });
});
