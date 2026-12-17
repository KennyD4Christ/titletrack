import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { mockApi } from "./test/helpers.jsx";
import PlotPanel from "./components/estates/PlotPanel.jsx";
import UnitPanel from "./components/estates/UnitPanel.jsx";

import saleDetail from "./test/fixtures/sale_detail.json";
import saleDetailPackage from "./test/fixtures/sale_detail_package.json";

const estate = { id: 5, name: "Green Valley Estate" };
const renderIn = (ui) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0 } } })}>
    <MemoryRouter>{ui}</MemoryRouter>
  </QueryClientProvider>,
);
const plotProps = (plot) => ({ estate, plot, canAddSale: false, canManage: false, onAddSale() {}, onRename() {}, onRemove() {}, onClose() {} });
const unitProps = (unit, plots) => ({ estate, unit, plots, canManage: false, onEdit() {}, onRename() {}, onLink() {}, onUnlink() {}, onRemove() {}, onClose() {} });
const house = { id: 12, identifier: "HSE-01", category: "detached_house", status: "sold", payment_state: "part_paid", active_sale_id: 913, underlying_plot: 881, detail: null };

describe("Plot panel", () => {
  it("says a plot was sold in a package, naming the house that stands on it", async () => {
    mockApi({ "GET /api/sales-desk/913/": saleDetailPackage });
    renderIn(<PlotPanel {...plotProps({ id: 881, plot_number: "A-01", status: "sold", payment_state: "part_paid", active_sale_id: 913 })} />);
    const section = (await screen.findByRole("heading", { name: "The sale" })).closest("section");
    expect(within(section).getByText("Sold together with")).toBeInTheDocument();
    expect(within(section).getByText("Detached house HSE-01")).toBeInTheDocument();
    expect(within(section).getByText(/sold in one package sale with the house that stands on it/)).toBeInTheDocument();
  });

  it("shows a plain plot sale exactly as before, with no package note", async () => {
    mockApi({ "GET /api/sales-desk/612/": saleDetail });
    renderIn(<PlotPanel {...plotProps({ id: 880, plot_number: "A-2", status: "sold", payment_state: "part_paid", active_sale_id: 612 })} />);
    const section = (await screen.findByRole("heading", { name: "The sale" })).closest("section");
    expect(within(section).queryByText("Sold together with")).not.toBeInTheDocument();
    expect(within(section).queryByText(/package sale/)).not.toBeInTheDocument();
  });
});

describe("Unit panel", () => {
  it("says a house was sold together with its plot when the boards name one sale on both", () => {
    renderIn(<UnitPanel {...unitProps(house, [{ id: 881, plot_number: "A-01", active_sale_id: 913 }])} />);
    expect(screen.getByText("Sold together with Plot A-01 in one package sale.")).toBeInTheDocument();
  });

  it("says nothing of a package when the plot is on no sale, another sale, or the house is not sold", () => {
    const { unmount } = renderIn(<UnitPanel {...unitProps(house, [{ id: 881, plot_number: "A-01", active_sale_id: null }])} />);
    expect(screen.queryByText(/package sale/)).not.toBeInTheDocument();
    unmount();
    const other = renderIn(<UnitPanel {...unitProps(house, [{ id: 881, plot_number: "A-01", active_sale_id: 7 }])} />);
    expect(screen.queryByText(/package sale/)).not.toBeInTheDocument();
    other.unmount();
    renderIn(<UnitPanel {...unitProps({ ...house, status: "available", payment_state: null, active_sale_id: null }, [{ id: 881, plot_number: "A-01", active_sale_id: null }])} />);
    expect(screen.queryByText(/package sale/)).not.toBeInTheDocument();
  });

  it("says nothing of a package for a role that is not given sale ids", () => {
    const { active_sale_id, payment_state, ...noSales } = house;
    renderIn(<UnitPanel {...unitProps(noSales, [{ id: 881, plot_number: "A-01" }])} />);
    expect(screen.queryByText(/package sale/)).not.toBeInTheDocument();
  });
});
