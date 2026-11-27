// How the site plan view sits inside the estate page: the Plots / Site plan switch, deep links, and what is (and is
// not) loaded. The plot list itself is covered by the estate page's own tests. The components this page pulls in
// that are not under test here are replaced by minimal stand-ins, so this test does not depend on their markup.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { getPlotBoard } from "../api/inventory.js";
import { listSitePlans } from "../api/sitePlans.js";
import { useAuth } from "../context/AuthContext.jsx";
import EstatePage from "./EstatePage.jsx";

vi.mock("../api/inventory.js", () => ({ getPlotBoard: vi.fn(), removePlot: vi.fn() }));
vi.mock("../api/sitePlans.js", () => ({
  listSitePlans: vi.fn(), uploadSitePlan: vi.fn(), activateSitePlan: vi.fn(),
  sitePlanImageUrl: (id) => `/api/site-plans/${id}/image/`,
}));
vi.mock("../context/AuthContext.jsx", () => ({ useAuth: vi.fn() }));
vi.mock("../components/layout/PageHeader.jsx", () => ({ default: ({ title }) => <h1>{title}</h1> }));
vi.mock("../components/common/LoadingState.jsx", () => ({ default: () => <p>Loading…</p> }));
vi.mock("../components/common/ErrorState.jsx", () => ({ default: ({ error }) => <p role="alert">{error?.message}</p> }));
vi.mock("../components/common/EmptyState.jsx", () => ({ default: ({ title }) => <p>{title}</p> }));
vi.mock("../components/obligations/Pagination.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/PlotPanel.jsx", () => ({ default: ({ plot }) => <aside>{`Panel for ${plot.plot_number}`}</aside> }));
vi.mock("../components/estates/EstateFormModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/RegisterPlotModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/RenamePlotModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/BulkRegisterModal.jsx", () => ({ default: () => null }));
vi.mock("../components/sales/AddSaleModal.jsx", () => ({ default: () => null }));
vi.mock("../components/sales/ReasonModal.jsx", () => ({ default: () => null }));

const ESTATE = { id: 7, name: "Green Valley", location: "Lekki" };
const BOARD = {
  estate: ESTATE, count: 2, truncated: false,
  plots: [{ id: 1, plot_number: "A1", status: "available" }, { id: 2, plot_number: "A2", status: "sold" }],
};
const PLAN_DATA = {
  estate: ESTATE,
  plans: [{ id: 102, estate: 7, version: 2, status: "active", is_active: true, width: 4000, height: 3000, activated_at: "2026-11-20T10:00:00Z" }],
};

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.search}</output>;
}

function renderPage({ role = "viewer", url = "/estates/7" } = {}) {
  useAuth.mockReturnValue({ user: { id: 1, role } });
  getPlotBoard.mockResolvedValue(BOARD);
  listSitePlans.mockResolvedValue(PLAN_DATA);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <Routes><Route path="/estates/:id" element={<><EstatePage /><Where /></>} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const tab = (name) => within(screen.getByRole("navigation", { name: "Estate views" })).getByRole("button", { name });
const where = () => screen.getByTestId("where").textContent;

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("the Plots / Site plan switch", () => {
  it("opens on the plot list, as before, and does not load the site plan until it is asked for", async () => {
    renderPage();
    expect(await screen.findByRole("table", { name: "Plots in Green Valley" })).toBeInTheDocument();
    expect(tab("Plots")).toHaveAttribute("aria-current", "page");
    expect(tab("Site plan")).not.toHaveAttribute("aria-current");
    expect(screen.queryByRole("heading", { name: "Site plan" })).not.toBeInTheDocument();
    expect(listSitePlans).not.toHaveBeenCalled();
  });

  it("switches to the site plan, keeps the totals, and records the view in the address", async () => {
    renderPage();
    await screen.findByRole("table");
    await userEvent.click(tab("Site plan"));
    expect(await screen.findByRole("img", { name: "Site plan of Green Valley, version 2" })).toBeInTheDocument();
    expect(listSitePlans).toHaveBeenCalledWith(7);
    expect(screen.queryByRole("table", { name: "Plots in Green Valley" })).not.toBeInTheDocument();
    expect(screen.getByText("Available")).toBeInTheDocument();                  // the totals above are shared
    expect(tab("Site plan")).toHaveAttribute("aria-current", "page");
    expect(where()).toBe("?view=plan");
  });

  it("goes back to the plot list, and removes the view from the address", async () => {
    renderPage({ url: "/estates/7?view=plan" });
    await screen.findByRole("img");
    await userEvent.click(tab("Plots"));
    expect(await screen.findByRole("table", { name: "Plots in Green Valley" })).toBeInTheDocument();
    expect(where()).toBe("");
  });

  it("opens straight on the site plan from a link", async () => {
    renderPage({ url: "/estates/7?view=plan" });
    expect(await screen.findByRole("img")).toBeInTheDocument();
    expect(tab("Site plan")).toHaveAttribute("aria-current", "page");
  });

  it("keeps the other settings of the page when switching (a selected plot, a search)", async () => {
    renderPage({ url: "/estates/7?plot=1&q=A" });
    await screen.findByRole("table");
    await userEvent.click(tab("Site plan"));
    await screen.findByRole("img");
    expect(new URLSearchParams(where()).get("plot")).toBe("1");
    expect(new URLSearchParams(where()).get("q")).toBe("A");
    await userEvent.click(tab("Plots"));
    expect(new URLSearchParams(where()).get("plot")).toBe("1");
    expect(await screen.findByText("Panel for A1")).toBeInTheDocument();
  });

  it("ignores a view it does not know", async () => {
    renderPage({ url: "/estates/7?view=nonsense" });
    expect(await screen.findByRole("table", { name: "Plots in Green Valley" })).toBeInTheDocument();
    expect(listSitePlans).not.toHaveBeenCalled();
  });

  it("the plot list is one click away from the map's notice, as the complete inventory", async () => {
    renderPage({ url: "/estates/7?view=plan" });
    await screen.findByRole("img");
    expect(screen.getByText(/Refer to the plot list for the complete inventory\./)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show the plot list" }));
    expect(await screen.findByRole("table", { name: "Plots in Green Valley" })).toBeInTheDocument();
  });

  it("tells the panel how many plots there are (so it can say the map is incomplete)", async () => {
    renderPage({ url: "/estates/7?view=plan" });
    expect(await screen.findByText(/Site plan mapping is in progress\./)).toBeInTheDocument();
  });
});

describe("who gets the switch", () => {
  it.each(["md", "manager", "sales", "staff", "viewer"])("%s sees it (everyone who can view the plot board may view the plan)", async (role) => {
    renderPage({ role });
    await screen.findByRole("table");
    expect(tab("Site plan")).toBeInTheDocument();
  });

  it("a role the permission matrix does not know gets no switch, and a plan link falls back to the plots", async () => {
    renderPage({ role: "intern", url: "/estates/7?view=plan" });
    expect(await screen.findByRole("table", { name: "Plots in Green Valley" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Estate views" })).not.toBeInTheDocument();
    expect(listSitePlans).not.toHaveBeenCalled();
  });
});
