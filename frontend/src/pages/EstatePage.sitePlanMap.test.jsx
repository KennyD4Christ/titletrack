// Phase 6 on the estate page: the map's colours come from the plot board, a click on an outline opens the real
// PlotPanel for the real board row, and Add Sale is the existing flow. The network, the signed-in user and the modals
// that are not under test are replaced; the page, the site plan screens and the refresh hook are real.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { getPlotBoard } from "../api/inventory.js";
import { listRegions, listSitePlans } from "../api/sitePlans.js";
import { useAuth } from "../context/AuthContext.jsx";
import EstatePage from "./EstatePage.jsx";

vi.mock("../api/inventory.js", () => ({ getPlotBoard: vi.fn(), removePlot: vi.fn() }));
vi.mock("../api/sitePlans.js", () => ({
  listSitePlans: vi.fn(), uploadSitePlan: vi.fn(), activateSitePlan: vi.fn(), listRegions: vi.fn(),
  createRegion: vi.fn(), editRegion: vi.fn(), removeRegion: vi.fn(), reassignRegion: vi.fn(),
  sitePlanImageUrl: (id) => `/api/site-plans/${id}/image/`,
}));
vi.mock("../context/AuthContext.jsx", () => ({ useAuth: vi.fn() }));
vi.mock("../components/layout/PageHeader.jsx", () => ({ default: ({ title }) => <h1>{title}</h1> }));
vi.mock("../components/common/LoadingState.jsx", () => ({ default: () => <p>Loading…</p> }));
vi.mock("../components/common/ErrorState.jsx", () => ({ default: ({ error }) => <p role="alert">{error?.message}</p> }));
vi.mock("../components/common/EmptyState.jsx", () => ({ default: ({ title }) => <p>{title}</p> }));
vi.mock("../components/obligations/Pagination.jsx", () => ({ default: () => null }));
// The stand-in shows exactly the props the real panel would be given, so a test can see what crossed.
vi.mock("../components/estates/PlotPanel.jsx", () => ({
  default: ({ plot, canAddSale, canManage, removeBlockedReason, onAddSale, onClose }) => (
    <section aria-labelledby="plot-panel-title">
      <h2 id="plot-panel-title">{`Plot ${plot.plot_number}`}</h2>
      <output data-testid="panel-plot">{JSON.stringify(plot)}</output>
      <output data-testid="panel-flags">{JSON.stringify({ canAddSale, canManage, removeBlockedReason: removeBlockedReason ?? null })}</output>
      {canAddSale && plot.status === "available" ? <button type="button" onClick={onAddSale}>Add sale for this plot</button> : null}
      <button type="button" onClick={onClose}>Close plot details</button>
    </section>
  ),
}));
vi.mock("../components/estates/EstateFormModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/RegisterPlotModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/RenamePlotModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/BulkRegisterModal.jsx", () => ({ default: () => null }));
vi.mock("../components/sales/ReasonModal.jsx", () => ({ default: () => null }));
vi.mock("../components/sales/AddSaleModal.jsx", () => ({
  default: ({ initial, onCreated }) => (
    <div role="dialog" aria-label="Add a sale">
      <output data-testid="sale-initial">{JSON.stringify(initial)}</output>
      <button type="button" onClick={onCreated}>Finish the sale</button>
    </div>
  ),
}));

beforeAll(() => {
  if (typeof window.PointerEvent === "undefined") {
    window.PointerEvent = class PointerEvent extends MouseEvent {
      constructor(type, init = {}) { super(type, init); this.pointerId = init.pointerId ?? 1; this.pointerType = init.pointerType ?? "mouse"; }
    };
  }
});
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
const PLAN = { id: 102, estate: 7, version: 2, status: "active", is_active: true, width: 4000, height: 3000, activated_at: "2026-11-20T10:00:00Z", mapped_count: 4, note: "" };
// A1 available, A2 sold and part paid (sale 99), A3 sold and fully paid (sale 100), A5 available and not outlined.
// A4 has an outline but is not on the board.
const BOARD_FOR_SALES = {
  estate: ESTATE, count: 4, truncated: false, as_of: "2026-11-30T10:15:00Z",
  plots: [
    { id: 1, plot_number: "A1", status: "available", payment_state: null, active_sale_id: null },
    { id: 2, plot_number: "A2", status: "sold", payment_state: "part_paid", active_sale_id: 99 },
    { id: 3, plot_number: "A3", status: "sold", payment_state: "fully_paid", active_sale_id: 100 },
    { id: 5, plot_number: "A5", status: "available", payment_state: null, active_sale_id: null },
  ],
};
const BOARD_FOR_OTHERS = {
  ...BOARD_FOR_SALES,
  plots: BOARD_FOR_SALES.plots.map(({ id, plot_number, status }) => ({ id, plot_number, status })),
};
const REGIONS = {
  site_plan: 102, editable: true,
  regions: [
    { id: 501, plot: 1, plot_number: "A1", points: square(0.05, 0.1), revision: 1 },
    { id: 502, plot: 2, plot_number: "A2", points: square(0.25, 0.1), revision: 1 },
    { id: 503, plot: 3, plot_number: "A3", points: square(0.45, 0.1), revision: 1 },
    { id: 504, plot: 4, plot_number: "A4", points: square(0.65, 0.1), revision: 1 },
  ],
};

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.search}</output>;
}
function renderPage({ role = "md", url = "/estates/7?view=plan", board } = {}) {
  const manages = role === "md" || role === "manager";            // manage_site_plan
  const sees = manages || role === "sales";                          // view_sales: the board carries payment state and the sale
  useAuth.mockReturnValue({ user: { id: 1, role } });
  getPlotBoard.mockResolvedValue(board ?? (sees ? BOARD_FOR_SALES : BOARD_FOR_OTHERS));
  listSitePlans.mockResolvedValue({ estate: ESTATE, plans: [PLAN], ...(manages ? { limits: LIMITS } : {}) });
  listRegions.mockResolvedValue(manages ? REGIONS : { site_plan: 102, regions: REGIONS.regions });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <Routes><Route path="/estates/:id" element={<><EstatePage /><Where /></>} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { client, ...result };
}
const where = () => screen.getByTestId("where").textContent;
const stage = () => screen.getByRole("group", { name: /site plan of green valley/i });
const clickPlan = (x, y) => {
  const at = { clientX: Math.round(x * 800), clientY: Math.round(y * 600) };
  fireEvent.pointerDown(stage(), { pointerId: 1, button: 0, ...at });
  fireEvent.pointerUp(stage(), { pointerId: 1, ...at });
};
const polygon = (regionId) => document.querySelector(`g[data-layer="regions"] polygon[data-region-id="${regionId}"]`);
const ready = async () => {
  await screen.findByRole("img");
  await waitFor(() => expect(document.querySelectorAll('g[data-layer="regions"] polygon').length).toBe(4));
};
const panelPlot = () => JSON.parse(screen.getByTestId("panel-plot").textContent);
const panelFlags = () => JSON.parse(screen.getByTestId("panel-flags").textContent);

describe("the overlay comes from the plot board", () => {
  it("colours each outline from the board, and an outline whose plot is not on the board is unknown", async () => {
    renderPage();
    await ready();
    expect(polygon(501)).toHaveClass("status-available");
    expect(polygon(502)).toHaveClass("status-part_paid");
    expect(polygon(503)).toHaveClass("status-fully_paid");
    expect(polygon(504)).toHaveClass("status-unknown");
    expect(screen.getByText(/Status as of /)).toBeInTheDocument();
  });

  it.each(["viewer", "staff"])("%s: only available and sold, and no payment wording anywhere on the map", async (role) => {
    renderPage({ role });
    await ready();
    expect(polygon(502)).toHaveClass("status-sold");
    expect(polygon(503)).toHaveClass("status-sold");
    expect(screen.queryByText(/part paid|fully paid/i)).toBeNull();
    expect(within(screen.getByRole("list", { name: "Colour key" })).getByText("Sold")).toBeInTheDocument();
  });

  it("sales: the map shows the payment state, as the board gives it to a role that may see sales", async () => {
    renderPage({ role: "sales" });
    await ready();
    expect(polygon(502)).toHaveClass("status-part_paid");
    expect(polygon(503)).toHaveClass("status-fully_paid");
  });

  it("reads the board again when the person asks, and the map follows", async () => {
    renderPage();
    await ready();
    getPlotBoard.mockResolvedValue({
      ...BOARD_FOR_SALES, plots: BOARD_FOR_SALES.plots.map((p) => (p.id === 1 ? { ...p, status: "sold", payment_state: "part_paid", active_sale_id: 101 } : p)),
    });
    await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() => expect(polygon(501)).toHaveClass("status-part_paid"));
    expect(getPlotBoard).toHaveBeenCalledTimes(2);
  });

  it("reads the board every minute while the site plan is open, and not while the plot list is", async () => {
    const plan = renderPage();
    await ready();
    const interval = () => plan.client.getQueryCache().find({ queryKey: ["plot-board", "7"] }).observers[0].options.refetchInterval;
    expect(interval()).toBe(60_000);
    plan.unmount();
    const list = renderPage({ url: "/estates/7" });
    await screen.findByRole("table");
    expect(list.client.getQueryCache().find({ queryKey: ["plot-board", "7"] }).observers[0].options.refetchInterval).toBe(false);
  });

  it("keeps showing the last status, with a notice, when a refresh fails, and recovers", async () => {
    renderPage();
    await ready();
    getPlotBoard.mockRejectedValueOnce(new Error("offline"));
    await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(await screen.findByText(/The latest status could not be loaded/)).toBeInTheDocument();
    expect(polygon(502)).toHaveClass("status-part_paid");          // the map is still there, with what was last known
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(/The latest status could not be loaded/)).toBeNull());
  });

  it("a board that never loaded is still the error page", async () => {
    useAuth.mockReturnValue({ user: { id: 1, role: "md" } });
    getPlotBoard.mockRejectedValue(new Error("down"));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/estates/7?view=plan"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
          <Routes><Route path="/estates/:id" element={<EstatePage />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("down");
  });
});

describe("clicking a mapped plot", () => {
  it("opens the real board row of that plot, with its sale id where the role is given one", async () => {
    renderPage();
    await ready();
    expect(screen.queryByTestId("panel-plot")).toBeNull();
    clickPlan(0.3, 0.15);
    expect(await screen.findByRole("heading", { name: "Plot A2" })).toBeInTheDocument();
    expect(where()).toBe("?view=plan&plot=2");
    expect(panelPlot()).toEqual({ id: 2, plot_number: "A2", status: "sold", payment_state: "part_paid", active_sale_id: 99 });
    expect(polygon(502)).toHaveClass("is-plot-selected");
  });

  it("sales: the panel gets the sale to open and may add a sale, but may not manage the plot", async () => {
    renderPage({ role: "sales" });
    await ready();
    clickPlan(0.3, 0.15);
    await screen.findByRole("heading", { name: "Plot A2" });
    expect(panelPlot()).toEqual({ id: 2, plot_number: "A2", status: "sold", payment_state: "part_paid", active_sale_id: 99 });
    expect(panelFlags().canAddSale).toBe(true);
    expect(panelFlags().canManage).toBe(false);
  });

  it.each(["viewer", "staff"])("%s: the panel is given the board row as the board gave it, with no sale id or payment state", async (role) => {
    renderPage({ role });
    await ready();
    clickPlan(0.3, 0.15);
    await screen.findByRole("heading", { name: "Plot A2" });
    expect(panelPlot()).toEqual({ id: 2, plot_number: "A2", status: "sold" });
    expect(screen.getByTestId("panel-plot").textContent).not.toMatch(/sale|payment|99/);
    expect(panelFlags().canAddSale).toBe(false);
    expect(panelFlags().canManage).toBe(false);
  });

  it("an empty click closes the details", async () => {
    renderPage({ url: "/estates/7?view=plan&plot=2" });
    await ready();
    expect(await screen.findByRole("heading", { name: "Plot A2" })).toBeInTheDocument();
    clickPlan(0.5, 0.8);
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Plot A2" })).toBeNull());
    expect(where()).toBe("?view=plan");
    expect(screen.getByText(/Select a plot on the map, or in the list below it/)).toBeInTheDocument();
  });

  it("an outline whose plot is not on the board opens nothing", async () => {
    renderPage();
    await ready();
    clickPlan(0.7, 0.15);
    expect(await screen.findByText(/Plot A4 is on the plan, but its details cannot be opened/)).toBeInTheDocument();
    expect(where()).toBe("?view=plan");
    expect(screen.queryByTestId("panel-plot")).toBeNull();
  });

  it("opens straight on a plot from a link, without taking focus", async () => {
    renderPage({ url: "/estates/7?view=plan&plot=3" });
    await ready();
    expect(await screen.findByRole("heading", { name: "Plot A3" })).toBeInTheDocument();
    expect(polygon(503)).toHaveClass("is-plot-selected");
    expect(document.body).toHaveFocus();
  });

  it("in View plots no outline is selected for editing, and Edit outlines still works afterwards", async () => {
    renderPage();
    await ready();
    clickPlan(0.1, 0.15);
    await screen.findByRole("heading", { name: "Plot A1" });
    expect(polygon(501)).not.toHaveClass("is-selected");
    await userEvent.click(screen.getByRole("button", { name: "Edit outlines" }));
    expect(await screen.findByRole("region", { name: "Plot outlines" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Plot A1" })).toBeInTheDocument();     // the open plot stays open
    clickPlan(0.3, 0.15);
    expect(polygon(502)).toHaveClass("is-selected");
    expect(where()).toBe("?view=plan&plot=1");                                          // and the click did not change it
  });
});

describe("the list of mapped plots opens the same panel, with focus handled", () => {
  it("choosing a plot moves focus to its details, and closing them returns focus to the list", async () => {
    renderPage({ role: "viewer" });
    await ready();
    const button = await screen.findByRole("button", { name: "Plot A3, Sold" });
    button.focus();
    await userEvent.click(button);
    const heading = await screen.findByRole("heading", { name: "Plot A3" });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(where()).toBe("?view=plan&plot=3");
    await userEvent.click(screen.getByRole("button", { name: "Close plot details" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Plot A3" })).toBeNull());
    expect(screen.getByRole("button", { name: "Plot A3, Sold" })).toHaveFocus();
  });

  it("choosing another plot while one is open keeps the first place to return to", async () => {
    renderPage({ role: "viewer" });
    await ready();
    const first = await screen.findByRole("button", { name: "Plot A2, Sold" });
    first.focus();
    await userEvent.click(first);
    await screen.findByRole("heading", { name: "Plot A2" });
    await userEvent.click(screen.getByRole("button", { name: "Plot A3, Sold" }));
    const heading = await screen.findByRole("heading", { name: "Plot A3" });
    await waitFor(() => expect(heading).toHaveFocus());
    await userEvent.click(screen.getByRole("button", { name: "Close plot details" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Plot A3" })).toBeNull());
    expect(document.activeElement).not.toBe(document.body);
  });
});

describe("Add Sale from the map", () => {
  it("is the existing Add Sale, given the selected plot, and the overlay updates when the sale is made", async () => {
    renderPage();
    await ready();
    clickPlan(0.1, 0.15);
    await userEvent.click(await screen.findByRole("button", { name: "Add sale for this plot" }));
    expect(JSON.parse(screen.getByTestId("sale-initial").textContent)).toEqual({ estateId: 7, plotNumber: "A1" });
    expect(panelFlags().canAddSale).toBe(true);
    // The server records the sale; the next read of the board has the plot sold.
    getPlotBoard.mockResolvedValue({
      ...BOARD_FOR_SALES, plots: BOARD_FOR_SALES.plots.map((p) => (p.id === 1 ? { ...p, status: "sold", payment_state: "part_paid", active_sale_id: 101 } : p)),
    });
    await userEvent.click(screen.getByRole("button", { name: "Finish the sale" }));
    expect(await screen.findByText("Sale added.")).toBeInTheDocument();
    await waitFor(() => expect(polygon(501)).toHaveClass("status-part_paid"));
    expect(screen.queryByRole("dialog", { name: "Add a sale" })).toBeNull();
    expect(panelPlot()).toMatchObject({ id: 1, status: "sold", active_sale_id: 101 });
    expect(screen.queryByRole("button", { name: "Add sale for this plot" })).toBeNull();
  });

  it("is not offered for a sold plot, and not at all to a role that may not add a sale", async () => {
    renderPage();
    await ready();
    clickPlan(0.3, 0.15);
    await screen.findByRole("heading", { name: "Plot A2" });
    expect(screen.queryByRole("button", { name: "Add sale for this plot" })).toBeNull();
    cleanup();
    renderPage({ role: "viewer" });
    await ready();
    clickPlan(0.1, 0.15);
    await screen.findByRole("heading", { name: "Plot A1" });
    expect(screen.queryByRole("button", { name: "Add sale for this plot" })).toBeNull();
  });
});

describe("removing a mapped plot", () => {
  it("explains that the outline must come off first, for a plot that has one on the plan being shown", async () => {
    renderPage();
    await ready();
    clickPlan(0.1, 0.15);
    await screen.findByRole("heading", { name: "Plot A1" });
    await waitFor(() => expect(panelFlags().removeBlockedReason).toMatch(/Plot A1 has an outline on the site plan, so it cannot be removed/));
    expect(panelFlags().removeBlockedReason).toMatch(/Take its outline off the plan first/);
    expect(panelFlags().canManage).toBe(true);                       // Rename and the rest stay available
  });

  it("gives no reason for a plot with no outline", async () => {
    renderPage({ url: "/estates/7?view=plan&plot=5" });
    await ready();
    await screen.findByRole("heading", { name: "Plot A5" });
    expect(panelFlags().removeBlockedReason).toBeNull();
  });

  it("gives no reason on the plot list, which is as it was", async () => {
    renderPage({ url: "/estates/7?plot=1" });
    await screen.findByRole("heading", { name: "Plot A1" });
    expect(panelFlags().removeBlockedReason).toBeNull();
  });

  it("stops giving the reason once the outline is gone from the plan", async () => {
    renderPage({ url: "/estates/7?view=plan&plot=1" });
    await ready();
    await waitFor(() => expect(panelFlags().removeBlockedReason).not.toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Plots" }));
    await waitFor(() => expect(panelFlags().removeBlockedReason).toBeNull());
  });
});
