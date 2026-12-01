// What EstatePage hands the site plan view from the plot board. The board's rows carry availability for every role and,
// for roles that may see sales, payment state and a sale id. The outline editor needs none of it, so `plots` carries
// only the id and number. The map's colours come from a separate lookup built from the board's rows: it holds the
// status, and the payment state only where the board gave it, and never a sale id.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { getPlotBoard } from "../api/inventory.js";
import { useAuth } from "../context/AuthContext.jsx";
import EstatePage from "./EstatePage.jsx";

const received = [];
vi.mock("../components/siteplan/SitePlanPanel.jsx", () => ({
  default: (props) => { received.push(props); return <p>site plan panel</p>; },
}));
vi.mock("../api/inventory.js", () => ({ getPlotBoard: vi.fn(), removePlot: vi.fn() }));
vi.mock("../api/sitePlans.js", () => ({}));
vi.mock("../context/AuthContext.jsx", () => ({ useAuth: vi.fn() }));
vi.mock("../components/layout/PageHeader.jsx", () => ({ default: ({ title }) => <h1>{title}</h1> }));
vi.mock("../components/common/LoadingState.jsx", () => ({ default: () => <p>Loading…</p> }));
vi.mock("../components/common/ErrorState.jsx", () => ({ default: () => null }));
vi.mock("../components/common/EmptyState.jsx", () => ({ default: () => null }));
vi.mock("../components/obligations/Pagination.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/PlotPanel.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/EstateFormModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/RegisterPlotModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/RenamePlotModal.jsx", () => ({ default: () => null }));
vi.mock("../components/estates/BulkRegisterModal.jsx", () => ({ default: () => null }));
vi.mock("../components/sales/AddSaleModal.jsx", () => ({ default: () => null }));
vi.mock("../components/sales/ReasonModal.jsx", () => ({ default: () => null }));

const BOARD = {
  estate: { id: 7, name: "Green Valley", location: "Lekki" }, count: 3, truncated: false,
  plots: [
    { id: 1, plot_number: "A1", status: "available" },
    { id: 2, plot_number: "A2", status: "sold", payment_state: "part_paid", active_sale_id: 99 },
    { id: 3, plot_number: "A3", status: "sold", payment_state: "fully_paid", active_sale_id: 100 },
  ],
};

beforeEach(() => { received.length = 0; vi.clearAllMocks(); });
afterEach(cleanup);

it.each(["md", "manager", "sales", "staff", "viewer"])("%s: the panel gets the plot count and ids and numbers only", async (role) => {
  useAuth.mockReturnValue({ user: { id: 1, role } });
  getPlotBoard.mockResolvedValue(BOARD);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/estates/7?view=plan"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <Routes><Route path="/estates/:id" element={<EstatePage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByText("site plan panel")).toBeInTheDocument();
  const props = received[received.length - 1];
  expect(props.plotCount).toBe(3);
  expect(props.plots).toEqual([{ id: 1, plot_number: "A1" }, { id: 2, plot_number: "A2" }, { id: 3, plot_number: "A3" }]);
  props.plots.forEach((plot) => expect(Object.keys(plot).sort()).toEqual(["id", "plot_number"]));
  expect(JSON.stringify(props.plots)).not.toMatch(/status|sold|paid|sale/);
});

it.each([
  ["md", true], ["manager", true], ["sales", false], ["staff", false], ["viewer", false],
])("%s: the status lookup holds only what is drawn, with payment state only where the board gave it (%s)", async (role, sees) => {
  useAuth.mockReturnValue({ user: { id: 1, role } });
  // The board gives payment_state and active_sale_id only to roles that may see sales.
  getPlotBoard.mockResolvedValue(sees ? BOARD : {
    ...BOARD, plots: BOARD.plots.map(({ id, plot_number, status }) => ({ id, plot_number, status })),
  });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/estates/7?view=plan"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <Routes><Route path="/estates/:id" element={<EstatePage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByText("site plan panel")).toBeInTheDocument();
  const props = received[received.length - 1];
  expect(props.showPaymentStates).toBe(sees);
  expect(props.plotStatuses[1]).toEqual({ status: "available" });
  Object.values(props.plotStatuses).forEach((entry) => {
    expect(Object.keys(entry).every((key) => key === "status" || key === "payment_state")).toBe(true);
  });
  if (sees) {
    expect(props.plotStatuses[2]).toEqual({ status: "sold", payment_state: "part_paid" });
    expect(props.plotStatuses[3]).toEqual({ status: "sold", payment_state: "fully_paid" });
  } else {
    expect(props.plotStatuses[2]).toEqual({ status: "sold" });
  }
  expect(JSON.stringify(props.plotStatuses)).not.toMatch(/sale|99|100/);
});
