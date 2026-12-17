import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { baseRoutes, fixtures, json, mockApi, renderApp } from "./test/helpers.jsx";
import { board } from "./test/inventoryHelpers.jsx";
import { todayIso } from "./utils/sales.js";

import salesList from "./test/fixtures/sales_list.json";
import saleDetail from "./test/fixtures/sale_detail.json";
import saleDetailPackage from "./test/fixtures/sale_detail_package.json";
import buyerSearch from "./test/fixtures/buyer_search.json";
import housesMd from "./test/fixtures/plot_board_houses_md.json";
import housesViewer from "./test/fixtures/plot_board_houses_viewer.json";

const estate = fixtures.estates.results[0];
const NONE = { linked_house: null, linked_house_identifier: null, linked_house_category: null, linked_house_category_label: null };
// Gate-on board with one more available plot (A-3, no house) so there is something sellable beside A-1 (a house on it).
const withFree = (b) => ({ ...b, count: b.count + 1, plots: [...b.plots, { id: 130, plot_number: "A-30", status: "available", inventory_registered: true, ...(b.plots[0].payment_state !== undefined ? { payment_state: null, active_sale_id: null } : {}), ...NONE }] });

const routes = (extra = {}, role = "md", plotBoard = withFree(housesMd)) =>
  baseRoutes(role, {
    "GET /api/plot-board/": plotBoard,
    "GET /api/sales-desk/": salesList,
    "GET /api/sales-desk/613/": saleDetailPackage,
    [`GET /api/sales-desk/${saleDetail.id}/`]: saleDetail,
    "GET /api/sales-desk/buyer-search/": buyerSearch,
    "GET /api/sale-documents/": { count: 0, next: null, previous: null, results: [] },
    ...extra,
  });

const rowOf = (name) => within(screen.getByRole("table")).getByRole("button", { name }).closest("tr");
const openEstate = async (extra, role, plotBoard) => {
  const api = mockApi(routes(extra, role, plotBoard));
  renderApp(`/estates/${estate.id}`);
  await screen.findByRole("button", { name: "A-1" });
  return api;
};

describe("the plot list names the house on a plot, only while the feature is on", () => {
  it("adds a House column with each plot's house, or a dash", async () => {
    await openEstate();
    const table = screen.getByRole("table");
    expect(within(table).getByRole("columnheader", { name: "House" })).toBeInTheDocument();
    expect(within(rowOf("A-1")).getByText("Detached house HSE-01")).toBeInTheDocument();
    expect(within(rowOf("A-10")).getByText("Detached house HSE-05")).toBeInTheDocument();
    expect(within(rowOf("A-30")).getByText("—")).toBeInTheDocument();
  });

  it("shows no such column when the board carries no house fields (the feature is off)", async () => {
    await openEstate({}, "md", board("md"));
    expect(within(screen.getByRole("table")).queryByRole("columnheader", { name: "House" })).not.toBeInTheDocument();
  });

  it("shows the viewer the house but no sale information", async () => {
    await openEstate({}, "viewer", withFree(housesViewer));
    expect(within(rowOf("A-1")).getByText("Detached house HSE-01")).toBeInTheDocument();
    expect(screen.queryByText(/Part paid|Fully paid/)).not.toBeInTheDocument();
  });
});

describe("the plot panel", () => {
  it("names the house and will not start a plot-only sale of a plot that has one", async () => {
    await openEstate();
    await userEvent.click(screen.getByRole("button", { name: "A-1" }));
    const panel = within((await screen.findByRole("heading", { name: "Plot A-1" })).closest("section"));
    expect(panel.getByText("House on this plot")).toBeInTheDocument();
    expect(panel.getByText("Detached house HSE-01")).toBeInTheDocument();
    const button = panel.getByRole("button", { name: "Add sale for this plot" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("House HSE-01 stands here: sell it as a package.");
  });

  it("names the house of a plot that is already sold", async () => {
    await openEstate();
    await userEvent.click(screen.getByRole("button", { name: "A-10" }));
    const panel = within((await screen.findByRole("heading", { name: "Plot A-10" })).closest("section"));
    expect(panel.getByText("House on this plot")).toBeInTheDocument();
    expect(panel.getByText("Detached house HSE-05")).toBeInTheDocument();
  });

  it("keeps a plot with no house exactly as before", async () => {
    await openEstate();
    await userEvent.click(screen.getByRole("button", { name: "A-30" }));
    const panel = within((await screen.findByRole("heading", { name: "Plot A-30" })).closest("section"));
    expect(panel.queryByText("House on this plot")).not.toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Add sale for this plot" })).toBeEnabled();
  });

  it("keeps every plot sellable as before while the feature is off", async () => {
    await openEstate({}, "md", board("md"));
    await userEvent.click(screen.getByRole("button", { name: "A-1" }));
    const panel = within((await screen.findByRole("heading", { name: "Plot A-1" })).closest("section"));
    expect(panel.queryByText("House on this plot")).not.toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Add sale for this plot" })).toBeEnabled();
  });
});

describe("the plot picker in Add a sale", () => {
  const openAdd = async (plotBoard) => {
    document.cookie = "csrftoken=abc; path=/";
    const api = mockApi(routes({ "POST /api/sales-desk/": () => json(saleDetail, 201) }, "manager", plotBoard));
    renderApp("/sales");
    await userEvent.click(await screen.findByRole("button", { name: "Add sale" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a sale" });
    await within(dialog).findByRole("option", { name: estate.name });
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    const select = await within(dialog).findByLabelText("Registered available plot");
    await waitFor(() => expect(within(select).getAllByRole("option").length).toBeGreaterThan(1));
    return { api, dialog, select };
  };

  it("disables a plot with a house, says why, and still sells a free plot exactly as before", async () => {
    const { api, dialog, select } = await openAdd(withFree(housesMd));
    const blocked = within(select).getByRole("option", { name: "A-1 (House HSE-01 stands here: sell it as a package.)" });
    expect(blocked).toBeDisabled();
    expect(within(select).getByRole("option", { name: "A-30" })).toBeEnabled();
    expect(within(dialog).getByText(/One available plot has a house standing on it and cannot be sold as land alone/)).toBeInTheDocument();
    await userEvent.selectOptions(select, "A-30");
    await userEvent.type(within(dialog).getByLabelText("Buyer name"), "Ada Obi");
    await userEvent.type(within(dialog).getByLabelText("Price"), "25000000");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add sale" }));
    expect(await screen.findByText("Sale added.")).toBeInTheDocument();
    const post = api.calls.find((c) => c.method === "POST" && c.url.endsWith("/api/sales-desk/"));
    expect(JSON.parse(post.init.body)).toEqual({ estate: estate.id, plot_number: "A-30", buyer_name: "Ada Obi", price: "25000000", sale_date: todayIso() });
  });


  it("does not offer an available plot that is not registered", async () => {
    const boardWithUnregistered = withFree(housesMd);

    boardWithUnregistered.plots = boardWithUnregistered.plots.map((plot) =>
      plot.plot_number === "A-30"
        ? { ...plot, inventory_registered: false }
        : plot
    );

    const { select } = await openAdd(boardWithUnregistered);

    // A-30 is available by status, but is not registered for sale.
    expect(
      within(select).queryByRole("option", { name: "A-30" })
    ).not.toBeInTheDocument();
  });

  it("lists plain plots, with no note, while the feature is off", async () => {
    const { dialog, select } = await openAdd(board("manager"));
    expect(within(select).getByRole("option", { name: "A-1" })).toBeEnabled();
    expect(within(dialog).queryByText(/house standing on it/)).not.toBeInTheDocument();
    expect(within(select).queryByRole("option", { name: /stands here/ })).not.toBeInTheDocument();
  });

  it("counts several blocked plots", async () => {
    const two = withFree(housesMd);
    two.plots = two.plots.map((p) => (p.plot_number === "A-30" ? { ...p, ...NONE, linked_house: 9, linked_house_identifier: "HSE-09", linked_house_category: "detached_house", linked_house_category_label: "Detached house" } : p));
    const { dialog } = await openAdd(two);
    expect(within(dialog).getByText(/2 available plots have a house standing on them/)).toBeInTheDocument();
  });
});
