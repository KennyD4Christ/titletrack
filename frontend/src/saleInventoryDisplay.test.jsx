import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { baseRoutes, fixtures, mockApi, renderApp } from "./test/helpers.jsx";
import { board } from "./test/inventoryHelpers.jsx";

import salesListKinds from "./test/fixtures/sales_list_kinds.json";
import obligationsKinds from "./test/fixtures/obligations_list_kinds.json";
import saleDetail from "./test/fixtures/sale_detail.json";
import saleDetailUnit from "./test/fixtures/sale_detail_unit.json";
import saleDetailPackage from "./test/fixtures/sale_detail_package.json";

const [plotSale, unitSale, packageSale] = salesListKinds.results;
const [plotOb, unitOb, packageOb] = obligationsKinds.results;
const lastListUrl = (api, prefix) => api.urls().filter((u) => u.startsWith(prefix)).at(-1);
const emptyDocs = { count: 0, next: null, previous: null, results: [] };

const salesRoutes = (extra = {}, role = "manager") => baseRoutes(role, {
  "GET /api/sales-desk/": salesListKinds,
  "GET /api/sale-documents/": emptyDocs,
  "GET /api/plot-board/": board(role),
  ...extra,
});

describe("Sales list shows what each sale sells", () => {
  it("keeps 'Plot A-2' for a plot sale, names the unit, and names a package's house and plot", async () => {
    mockApi(salesRoutes());
    renderApp("/sales");
    const row = async (name) => (await screen.findByRole("link", { name })).closest("tr");
    expect(within(await row(plotSale.buyer_name)).getByText("Plot A-2")).toBeInTheDocument();
    const unitRow = await row(unitSale.buyer_name);
    expect(within(unitRow).getByText("Apartment APT-B2-04")).toBeInTheDocument();
    expect(unitRow).not.toHaveTextContent(/null|Unit sale/);
    expect(within(await row(packageSale.buyer_name)).getByText("Detached house HSE-01 · Plot A-01")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Estate and property" })).toBeInTheDocument();
  });

  it("offers the three backend sale kinds and sends the chosen one, leaving the other filters as they were", async () => {
    const api = mockApi(salesRoutes());
    renderApp("/sales?status=active");
    await screen.findByRole("link", { name: plotSale.buyer_name });
    const select = screen.getByLabelText("Sale type");
    expect(within(select).getAllByRole("option").map((o) => o.value)).toEqual(["", "plot", "unit", "package"]);
    await userEvent.selectOptions(select, "package");
    await waitFor(() => expect(lastListUrl(api, "/api/sales-desk/?")).toContain("sale_kind=package"));
    const params = Object.fromEntries(new URL(lastListUrl(api, "/api/sales-desk/?"), "http://x").searchParams);
    expect(params).toEqual({ status: "active", sale_kind: "package", page: "1", page_size: "25" });
  });

  it("turns the address into the sale_kind filter, drops an unknown key, and clears it", async () => {
    const api = mockApi(salesRoutes());
    renderApp("/sales?sale_kind=unit&junk=1");
    await screen.findByRole("link", { name: plotSale.buyer_name });
    await waitFor(() => expect(lastListUrl(api, "/api/sales-desk/?")).toBeTruthy());
    expect(Object.fromEntries(new URL(lastListUrl(api, "/api/sales-desk/?"), "http://x").searchParams)).toEqual({
      sale_kind: "unit", page: "1", page_size: "25",
    });
    expect(screen.getByLabelText("Sale type")).toHaveValue("unit");
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(lastListUrl(api, "/api/sales-desk/?")).not.toContain("sale_kind"));
  });

  it("says the search covers plots and units", async () => {
    mockApi(salesRoutes());
    renderApp("/sales");
    expect(await screen.findByPlaceholderText("Buyer, phone, plot or unit")).toBeInTheDocument();
  });
});

describe("Sale page", () => {
  const open = async (detail) => {
    mockApi(salesRoutes({ [`GET /api/sales-desk/${detail.id}/`]: detail }));
    renderApp(`/sales/${detail.id}`);
    await screen.findByRole("heading", { name: detail.buyer_name });
  };

  it("keeps '· Plot A-2' for a plot sale and its original cancel wording", async () => {
    await open(saleDetail);
    expect(screen.getByText(`${saleDetail.estate_name} · Plot A-2`)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel sale" }));
    expect(await screen.findByText(/and the plot can be sold again\./)).toBeInTheDocument();
  });

  it("names the unit on a unit-only sale and says the unit is freed", async () => {
    await open(saleDetailUnit);
    expect(screen.getByText(`${saleDetailUnit.estate_name} · Apartment APT-B2-04`)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel sale" }));
    expect(await screen.findByText(/and the unit can be sold again\./)).toBeInTheDocument();
  });

  it("names the house and the plot on a package and says both are freed", async () => {
    await open(saleDetailPackage);
    expect(screen.getByText(`${saleDetailPackage.estate_name} · Detached house HSE-01 · Plot A-01`)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel sale" }));
    expect(await screen.findByText(/and the house and its plot can be sold again\./)).toBeInTheDocument();
  });

  it("words the reinstate dialog for a cancelled package", async () => {
    await open({ ...saleDetailPackage, status: "cancelled", cancelled_at: "2026-09-01T10:00:00+01:00", cancel_reason: "Buyer defaulted", can: { ...saleDetailPackage.can, reinstate: true } });
    await userEvent.click(screen.getByRole("button", { name: "Reinstate sale" }));
    expect(await screen.findByText(/only possible while neither the house nor its plot has been sold again\./)).toBeInTheDocument();
  });
});

describe("Obligation views name the property", () => {
  const listRoutes = (role = "manager", extra = {}) => baseRoutes(role, { "GET /api/obligations/": obligationsKinds, ...extra });

  it("shows the estate and property under each buyer in the obligations list", async () => {
    mockApi(listRoutes());
    renderApp("/obligations");
    const row = async (ob) => (await screen.findByRole("link", { name: ob.buyer_name })).closest("tr");
    expect(within(await row(plotOb)).getByText(`${plotOb.estate_name} · ${plotOb.plot_number}`)).toBeInTheDocument();
    const unitRow = await row(unitOb);
    expect(within(unitRow).getByText(`${unitOb.estate_name} · Apartment APT-B2-04`)).toBeInTheDocument();
    expect(unitRow).not.toHaveTextContent(/null/);
    expect(within(await row(packageOb)).getByText(`${packageOb.estate_name} · Detached house HSE-01 · Plot A-01`)).toBeInTheDocument();
  });

  it("shows the same line in the quick update dialog", async () => {
    mockApi(listRoutes());
    renderApp("/obligations");
    await userEvent.click(await screen.findByRole("button", { name: `Update ${unitOb.buyer_name}, ${unitOb.type_name}` }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(`${unitOb.estate_name} · Apartment APT-B2-04`)).toBeInTheDocument();
  });

  it("shows it on My Queue", async () => {
    const group = { ...fixtures.queue, overdue: [unitOb], due_soon: [packageOb], counts: fixtures.queue.counts };
    mockApi(baseRoutes("manager", { "GET /api/me/queue/": group }));
    renderApp("/queue");
    expect(await screen.findByText(`${unitOb.estate_name} · Apartment APT-B2-04`)).toBeInTheDocument();
    expect(screen.getByText(`${packageOb.estate_name} · Detached house HSE-01 · Plot A-01`)).toBeInTheDocument();
  });

  it("no longer prints 'Plot null' on a unit sale's obligation page, and names the package", async () => {
    const detail = (ob) => ({ ...fixtures.obligationDetail, ...ob, id: fixtures.obligationDetail.id });
    for (const [ob, expected] of [[unitOb, "Apartment APT-B2-04"], [packageOb, "Detached house HSE-01 · Plot A-01"]]) {
      const d = detail(ob);
      mockApi(baseRoutes("manager", { [`GET /api/obligations/${d.id}/`]: d, [`GET /api/obligations/${d.id}/events/`]: fixtures.obligationEvents }));
      const { unmount } = renderApp(`/obligations/${d.id}`);
      expect(await screen.findByText(`${d.estate_name} · ${expected}`)).toBeInTheDocument();
      expect(document.body).not.toHaveTextContent("Plot null");
      unmount();
    }
    const plot = fixtures.obligationDetail;
    mockApi(baseRoutes("manager", { [`GET /api/obligations/${plot.id}/`]: plot, [`GET /api/obligations/${plot.id}/events/`]: fixtures.obligationEvents }));
    renderApp(`/obligations/${plot.id}`);
    expect(await screen.findByText(`${plot.estate_name} · Plot ${plot.plot_number}`)).toBeInTheDocument();
  });

  it("says plot or unit in the search box", async () => {
    mockApi(listRoutes());
    renderApp("/obligations");
    expect(await screen.findByPlaceholderText("Buyer, plot, unit or external party")).toBeInTheDocument();
  });
});

describe("Dashboard oldest cases", () => {
  it("names the unit or package of an old case and keeps the plot form for a plot sale", async () => {
    const home = { ...fixtures.home.manager, oldest: [plotOb, unitOb, packageOb] };
    mockApi(baseRoutes("manager", { "GET /api/dashboard/home/": home }));
    renderApp("/");
    expect(await screen.findByText(`${plotOb.estate_name} · ${plotOb.plot_number}`)).toBeInTheDocument();
    expect(screen.getByText(`${unitOb.estate_name} · Apartment APT-B2-04`)).toBeInTheDocument();
    expect(screen.getByText(`${packageOb.estate_name} · Detached house HSE-01 · Plot A-01`)).toBeInTheDocument();
  });
});

describe("Sales role landing page", () => {
  it("says the search is by plot or unit", async () => {
    mockApi(baseRoutes("sales"));
    renderApp("/");
    expect(await screen.findByText(/Search by buyer name, plot or unit/)).toBeInTheDocument();
  });
});
