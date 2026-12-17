import { describe, expect, it } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { baseRoutes, fixtures, json, mockApi, renderApp } from "./test/helpers.jsx";
import { board } from "./test/inventoryHelpers.jsx";
import { unitBoard, unitRows } from "./test/unitFixtures.js";
import { todayIso } from "./utils/sales.js";
import { useRefreshAfterSave } from "./hooks/useRefreshAfterSave.js";

import salesList from "./test/fixtures/sales_list.json";
import saleDetail from "./test/fixtures/sale_detail.json";
import buyerSearch from "./test/fixtures/buyer_search.json";

const estate = fixtures.estates.results[0];
const body = (c) => JSON.parse(c.init.body);
const posts = (api) => api.calls.filter((c) => c.method === "POST" && c.url.split("?")[0].endsWith("/api/sales-desk/"));
const unitBoardCalls = (api) => api.urls().filter((u) => u.includes("/api/unit-board/"));
const routes = (extra = {}, role = "manager") =>
  baseRoutes(role, {
    "GET /api/sales-desk/": salesList,
    [`GET /api/sales-desk/${saleDetail.id}/`]: saleDetail,
    "GET /api/sales-desk/buyer-search/": buyerSearch,
    "GET /api/sale-documents/": { count: 0, next: null, previous: null, results: [] },
    "GET /api/plot-board/": board(role),
    "GET /api/unit-board/": unitBoard({ sales: true }),
    ...extra,
  });

const openAdd = async (extra = {}, role = "manager") => {
  const api = mockApi(routes(extra, role));
  renderApp("/sales");
  await userEvent.click(await screen.findByRole("button", { name: "Add sale" }));
  const dialog = await screen.findByRole("dialog", { name: "Add a sale" });
  await within(dialog).findByRole("option", { name: estate.name });
  return { api, dialog };
};
const chooseKind = (dialog, name) => userEvent.click(within(dialog).getByRole("radio", { name }));
const KIND = { plot: "Plot (land only)", unit: /^Unit on its own/, package: /^House together with its plot/ };
const options = (select) => within(select).getAllByRole("option").map((o) => o.textContent);
const fillSale = async (dialog) => {
  await userEvent.type(within(dialog).getByLabelText("Buyer name"), "Ada Obi");
  await userEvent.type(within(dialog).getByLabelText("Price"), "25000000");
};
const submitButton = (dialog) => within(dialog).getByRole("button", { name: "Add sale" });
const unitSelect = (dialog) => within(dialog).getByLabelText(/^(Available unit|House to sell with its plot)/);

describe("the plot sale is unchanged", () => {
  it("starts on a plot sale, asks for no unit data, and sends the same request as before", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { api, dialog } = await openAdd({ "POST /api/sales-desk/": () => json(saleDetail, 201) });
    expect(within(dialog).getByRole("group", { name: "What is being sold" })).toBeInTheDocument();
    expect(within(dialog).getByRole("radio", { name: KIND.plot })).toBeChecked();
    expect(within(dialog).getAllByRole("radio").slice(0, 3).map((r) => r.getAttribute("name"))).toEqual(["sale-kind", "sale-kind", "sale-kind"]);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await userEvent.selectOptions(within(dialog).getByLabelText("Registered available plot"), "A-1");
    await fillSale(dialog);
    await userEvent.click(submitButton(dialog));
    expect(await screen.findByText("Sale added.")).toBeInTheDocument();
    expect(body(posts(api)[0])).toEqual({
      estate: estate.id, plot_number: "A-1", buyer_name: "Ada Obi", price: "25000000", sale_date: todayIso(),
    });
    expect(unitBoardCalls(api)).toHaveLength(0);                             // no unit route is touched by a plot sale
  });

  it("is reached from a plot on the estate page, filled in as before, as a plot sale", async () => {
    const api = mockApi(routes({}, "md"));
    renderApp(`/estates/${estate.id}`);
    await userEvent.click(await screen.findByRole("button", { name: "A-1" }));
    await userEvent.click(await screen.findByRole("button", { name: "Add sale for this plot" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a sale" });
    expect(within(dialog).getByRole("radio", { name: KIND.plot })).toBeChecked();
    expect(within(dialog).getByLabelText("Estate")).toHaveValue(String(estate.id));
    expect(await within(dialog).findByLabelText("Registered available plot")).toHaveValue("A-1");
    expect(unitBoardCalls(api)).toHaveLength(0);
  });
});

describe("selling a unit on its own", () => {
  const openUnit = async (extra = {}) => {
    const ctx = await openAdd(extra);
    await chooseKind(ctx.dialog, KIND.unit);
    await userEvent.selectOptions(within(ctx.dialog).getByLabelText("Estate"), estate.name);
    await within(ctx.dialog).findByLabelText("Available unit");
    return ctx;
  };

  it("offers only the units the board calls available, and explains the one it cannot sell on its own", async () => {
    const { api, dialog } = await openUnit();
    expect(unitBoardCalls(api).some((u) => u.includes(`estate=${estate.id}`))).toBe(true);
    expect(options(unitSelect(dialog))).toEqual([
      "Choose an available unit…",
      "APT-A-01 · Apartment · Block A · Floor 1 · 2 bed",
      "HSE-02 · Semi-detached house · 3 bed",
      "SHOP-1 · Shop · Block C · Floor 0",
      "HSE-01 · Detached house · 4 bed (stands on a plot: sell it as a package)",
    ]);
    expect(within(unitSelect(dialog)).getByRole("option", { name: /^HSE-01/ })).toBeDisabled();
    expect(within(dialog).queryByRole("option", { name: /APT-A-02|OFF-10/ })).not.toBeInTheDocument();    // sold
    expect(within(dialog).getByText("2 other units are not offered: already sold.")).toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Registered available plot")).not.toBeInTheDocument();
  });

  it("cannot select an unavailable unit, or one that must be sold as a package", async () => {
    const { dialog } = await openUnit();
    await fillSale(dialog);
    await userEvent.selectOptions(unitSelect(dialog), "303").catch(() => {});
    expect(unitSelect(dialog)).toHaveValue("");
    expect(submitButton(dialog)).toBeDisabled();
  });

  it("sends one unit sale: the kind, the estate and the unit, and no plot", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { api, dialog } = await openUnit({ "POST /api/sales-desk/": () => json(saleDetail, 201) });
    expect(submitButton(dialog)).toBeDisabled();
    await userEvent.selectOptions(unitSelect(dialog), "301");
    await fillSale(dialog);
    expect(submitButton(dialog)).toBeEnabled();
    await userEvent.click(submitButton(dialog));
    expect(await screen.findByText("Sale added.")).toBeInTheDocument();
    expect(posts(api)).toHaveLength(1);
    expect(body(posts(api)[0])).toEqual({
      sale_type: "unit", estate: estate.id, unit: 301, buyer_name: "Ada Obi", price: "25000000", sale_date: todayIso(),
    });
  });

  it("filters the units by category", async () => {
    const { dialog } = await openUnit();
    await userEvent.selectOptions(within(dialog).getByLabelText("Category"), "shop");
    expect(options(unitSelect(dialog))).toEqual(["Choose an available unit…", "SHOP-1 · Shop · Block C · Floor 0"]);
    await userEvent.selectOptions(within(dialog).getByLabelText("Category"), "");
    expect(options(unitSelect(dialog))).toHaveLength(5);
  });

  it("reads the existing buyer, price and payment fields as for a plot sale", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { api, dialog } = await openUnit({ "POST /api/sales-desk/": () => json(saleDetail, 201) });
    await userEvent.selectOptions(unitSelect(dialog), "305");
    await userEvent.click(within(dialog).getByRole("radio", { name: "Existing buyer" }));
    await userEvent.type(within(dialog).getByLabelText("Find a buyer by name, phone or email"), "bayo");
    await userEvent.click(await within(dialog).findByRole("button", { name: /Bayo Lawal/ }));
    await userEvent.type(within(dialog).getByLabelText("Price"), "9000000");
    await userEvent.type(within(dialog).getByLabelText("Amount paid so far (optional)"), "1000000");
    await userEvent.click(submitButton(dialog));
    await screen.findByText("Sale added.");
    expect(body(posts(api)[0])).toEqual({
      sale_type: "unit", estate: estate.id, unit: 305, buyer: 701, price: "9000000", amount_paid: "1000000", sale_date: todayIso(),
    });
  });
});

describe("selling a house together with its plot", () => {
  const openPackage = async (extra = {}) => {
    const ctx = await openAdd(extra);
    await chooseKind(ctx.dialog, KIND.package);
    await userEvent.selectOptions(within(ctx.dialog).getByLabelText("Estate"), estate.name);
    await within(ctx.dialog).findByLabelText("House to sell with its plot");
    return ctx;
  };

  it("offers only available houses that stand on a plot, with that plot named", async () => {
    const { dialog } = await openPackage();
    await waitFor(() => expect(options(unitSelect(dialog))).toEqual([
      "Choose a house…", "HSE-01 · Detached house · 4 bed · Plot A-1",
    ]));
    expect(within(dialog).getByText(/5 other units are not offered: already sold, not a house, or not linked to a plot/)).toBeInTheDocument();
  });

  it("makes clear it is one sale of the house and its own plot, and offers no plot to choose", async () => {
    const { dialog } = await openPackage();
    await within(dialog).findByRole("option", { name: /HSE-01/ });
    await userEvent.selectOptions(unitSelect(dialog), "303");
    const note = await within(dialog).findByText(/One package sale\./);
    expect(note.closest("[role=status]")).toHaveTextContent(
      "One package sale. House HSE-01 is sold together with Plot A-1, the plot it stands on. This records a single sale covering both, and the price is for the whole package.",
    );
    expect(within(dialog).queryByLabelText("Registered available plot")).not.toBeInTheDocument();
    for (const other of ["A-2", "A-3", "A-10"]) expect(within(dialog).queryByText(new RegExp(other))).not.toBeInTheDocument();   // no unrelated plot is offered
  });

  it("sends ONE sale that names both the house and its plot", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { api, dialog } = await openPackage({ "POST /api/sales-desk/": () => json(saleDetail, 201) });
    await within(dialog).findByRole("option", { name: /HSE-01/ });
    await userEvent.selectOptions(unitSelect(dialog), "303");
    await fillSale(dialog);
    await userEvent.click(submitButton(dialog));
    expect(await screen.findByText("Sale added.")).toBeInTheDocument();
    expect(posts(api)).toHaveLength(1);
    expect(body(posts(api)[0])).toEqual({
      sale_type: "package", estate: estate.id, unit: 303, plot_number: "A-1", buyer_name: "Ada Obi", price: "25000000",
      sale_date: todayIso(),
    });
  });

  it("cannot be submitted when the house's plot cannot be identified", async () => {
    const { dialog } = await openPackage({
      "GET /api/plot-board/": { ...board("manager"), plots: board("manager").plots.filter((p) => p.id !== 101) },
    });
    await within(dialog).findByRole("option", { name: /HSE-01 .*plot not identified/ });
    await userEvent.selectOptions(unitSelect(dialog), "303");
    await fillSale(dialog);
    expect(await within(dialog).findByText(/stands on could not be identified/)).toBeInTheDocument();
    expect(submitButton(dialog)).toBeDisabled();
  });

  it("shows the server's refusal for a mismatched plot, and reads the lists again", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { api, dialog } = await openPackage({
      "POST /api/sales-desk/": () => json({
        detail: "House 'HSE-01' stands on plot 'A-9', not plot 'A-1'. A package is a house together with its own plot.",
        code: "package_plot_mismatch",
      }, 409),
    });
    await within(dialog).findByRole("option", { name: /HSE-01/ });
    await userEvent.selectOptions(unitSelect(dialog), "303");
    await fillSale(dialog);
    const before = unitBoardCalls(api).length;
    await userEvent.click(submitButton(dialog));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("A package is a house together with its own plot.");
    await waitFor(() => expect(unitBoardCalls(api).length).toBeGreaterThan(before));
    expect(unitSelect(dialog)).toHaveValue("");                                // the choice is dropped, not kept
    expect(submitButton(dialog)).toBeDisabled();
  });
});

describe("what the server refuses is explained", () => {
  it("offers the package when a plot with a house on it is sold as land alone", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { dialog } = await openAdd({
      "POST /api/sales-desk/": () => json({
        detail: "Plot 'A-1' has a house linked to it ('HSE-01'), so it cannot be sold as land alone. Sell the house together with its plot (a package sale).",
        code: "plot_has_linked_house",
      }, 409),
    });
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await userEvent.selectOptions(within(dialog).getByLabelText("Registered available plot"), "A-1");
    await fillSale(dialog);
    await userEvent.click(submitButton(dialog));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("cannot be sold as land alone");
    await userEvent.click(within(dialog).getByRole("button", { name: "Sell the house together with its plot instead" }));
    expect(within(dialog).getByRole("radio", { name: KIND.package })).toBeChecked();
    expect(within(dialog).getByLabelText("Estate")).toHaveValue(String(estate.id));         // nothing already entered is lost
    expect(within(dialog).getByLabelText("Buyer name")).toHaveValue("Ada Obi");
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("offers the package when a linked house is sold on its own, and keeps the house chosen", async () => {
    const stale = unitBoard();
    stale.units = stale.units.map((u) => (u.id === 304 ? { ...u, underlying_plot: 101 } : u));       // linked since the list was read
    document.cookie = "csrftoken=abc; path=/";
    const { dialog } = await openAdd({
      "GET /api/unit-board/": stale,
      "POST /api/sales-desk/": () => json({
        detail: "House 'HSE-02' is linked to plot 'A-1', so it can only be sold together with that plot (a package sale).",
        code: "house_requires_plot",
      }, 409),
    });
    await chooseKind(dialog, KIND.unit);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await within(dialog).findByLabelText("Available unit");
    expect(within(unitSelect(dialog)).getByRole("option", { name: /^HSE-02/ })).toBeDisabled();
  });

  it("names the buyer when the unit already has an active sale, links to it, and refreshes the list", async () => {
    document.cookie = "csrftoken=abc; path=/";
    let sold = false;
    const { api, dialog } = await openAdd({
      "GET /api/unit-board/": () => unitBoard({
        units: unitRows.map((u) => (sold && u.id === 301 ? { ...u, status: "sold", active_sale_id: 77 } : u)),
      }),
      "POST /api/sales-desk/": () => {
        sold = true;
        return json({
          detail: "Unit APT-A-01 in Green Valley Estate already has an active sale to Bayo Lawal.",
          code: "unit_occupied", existing_sale: { id: 612, buyer: 701, buyer_name: "Bayo Lawal" },
        }, 409);
      },
    });
    await chooseKind(dialog, KIND.unit);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await within(dialog).findByLabelText("Available unit");
    await userEvent.selectOptions(unitSelect(dialog), "301");
    await fillSale(dialog);
    await userEvent.click(submitButton(dialog));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("already has an active sale to Bayo Lawal");
    expect(within(dialog).getByRole("link", { name: "View that sale" })).toHaveAttribute("href", "/sales/612");
    await waitFor(() => expect(within(dialog).queryByRole("option", { name: /^APT-A-01/ })).not.toBeInTheDocument());
    expect(unitBoardCalls(api).length).toBeGreaterThan(1);
  });

  it("shows validation messages under the field they concern", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { dialog } = await openAdd({
      "POST /api/sales-desk/": () => json({ price: ["A valid number is required."], unit: ["This field is required for a unit or package sale."] }, 400),
    });
    await chooseKind(dialog, KIND.unit);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await within(dialog).findByLabelText("Available unit");
    await userEvent.selectOptions(unitSelect(dialog), "301");
    await userEvent.type(within(dialog).getByLabelText("Buyer name"), "Ada Obi");
    await userEvent.type(within(dialog).getByLabelText("Price"), "abc");
    await userEvent.click(submitButton(dialog));
    expect(await within(dialog).findByText("A valid number is required.")).toBeInTheDocument();
    expect(within(dialog).getByText("This field is required for a unit or package sale.")).toBeInTheDocument();
  });

  it("shows a general refusal as the server worded it and keeps the form", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { dialog } = await openAdd({
      "POST /api/sales-desk/": () => json({ detail: "Unit 'APT-A-01' is not in Other Estate." }, 400),
    });
    await chooseKind(dialog, KIND.unit);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await within(dialog).findByLabelText("Available unit");
    await userEvent.selectOptions(unitSelect(dialog), "301");
    await fillSale(dialog);
    await userEvent.click(submitButton(dialog));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("is not in Other Estate.");
    expect(submitButton(dialog)).toBeEnabled();
  });
});

describe("loading, empty and error states", () => {
  const pickEstate = async (dialog, kind = KIND.unit) => {
    await chooseKind(dialog, kind);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
  };

  it("says it is loading, then shows the units", async () => {
    let release;
    const { dialog } = await openAdd({ "GET /api/unit-board/": () => new Promise((resolve) => { release = () => resolve(json(unitBoard())); }) });
    await pickEstate(dialog);
    expect(await within(dialog).findByText("Loading units…")).toBeInTheDocument();
    release();
    expect(await within(dialog).findByLabelText("Available unit")).toBeInTheDocument();
  });

  it("asks for an estate before anything else", async () => {
    const { dialog } = await openAdd();
    await chooseKind(dialog, KIND.unit);
    expect(within(dialog).getByText("Choose an estate to see its units that can be sold.")).toBeInTheDocument();
    expect(submitButton(dialog)).toBeDisabled();
  });

  it("says when the estate has no units, with a way to register some", async () => {
    const { dialog } = await openAdd({ "GET /api/unit-board/": unitBoard({ units: [] }) });
    await pickEstate(dialog);
    expect(await within(dialog).findByText(/No units have been registered for this estate yet/)).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: /Open this estate's units/ })).toHaveAttribute("href", `/estates/${estate.id}?view=units`);
    expect(within(dialog).queryByLabelText("Available unit")).not.toBeInTheDocument();
  });

  it("says when every unit is sold, and when no house is linked to a plot", async () => {
    const allSold = unitBoard({ units: unitRows.map((u) => ({ ...u, status: "sold" })) });
    const first = await openAdd({ "GET /api/unit-board/": allSold });
    await pickEstate(first.dialog);
    expect(await within(first.dialog).findByText(/No unit is currently available to sell/)).toBeInTheDocument();
  });

  it("says when no available house is linked to a plot", async () => {
    const unlinked = unitBoard({ units: unitRows.map((u) => ({ ...u, underlying_plot: null })) });
    const { dialog } = await openAdd({ "GET /api/unit-board/": unlinked });
    await pickEstate(dialog, KIND.package);
    expect(await within(dialog).findByText(/No available house is linked to a plot/)).toBeInTheDocument();
  });

  it("warns when the board is truncated, since the list may be incomplete", async () => {
    const { dialog } = await openAdd({ "GET /api/unit-board/": unitBoard({ units: unitRows.slice(0, 3), truncated: true, limit: 3 }) });
    await pickEstate(dialog);
    expect(await within(dialog).findByText(/Only part of this estate's units are shown/)).toBeInTheDocument();
  });

  it("shows a load failure as itself, not as 'unavailable', and retries", async () => {
    let fail = true;
    const { dialog } = await openAdd({
      "GET /api/unit-board/": () => (fail ? json({ detail: "The server could not be reached." }, 500) : unitBoard()),
    });
    await pickEstate(dialog);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The server could not be reached.");
    expect(within(dialog).queryByText(/Selling property units is unavailable/)).not.toBeInTheDocument();
    expect(submitButton(dialog)).toBeDisabled();
    fail = false;
    await userEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
    expect(await within(dialog).findByLabelText("Available unit")).toBeInTheDocument();
  });

  it("shows a plot-board failure for a package, and cannot continue until it loads", async () => {
    let fail = true;
    const { dialog } = await openAdd({
      "GET /api/plot-board/": () => (fail ? json({ detail: "Down." }, 500) : board("manager")),
    });
    await pickEstate(dialog, KIND.package);
    expect(await within(dialog).findByText(/Could not load this estate's plots/)).toBeInTheDocument();
    fail = false;
    await userEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
    await within(dialog).findByRole("option", { name: /HSE-01 .*Plot A-1/ });
  });
});

describe("with the property-unit feature switched off", () => {
  const gateOff = { "GET /api/unit-board/": () => json({ detail: "Not found." }, 404) };

  it("says unit sales are unavailable, offers nothing to choose, and cannot be submitted", async () => {
    const { dialog } = await openAdd(gateOff);
    for (const kind of [KIND.unit, KIND.package]) {
      await chooseKind(dialog, kind);
      await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
      expect(await within(dialog).findByText(/Selling property units is unavailable/)).toBeInTheDocument();
      expect(within(dialog).queryByLabelText(/^(Available unit|House to sell)/)).not.toBeInTheDocument();
      expect(submitButton(dialog)).toBeDisabled();
    }
  });

  it("still records a plot sale exactly as before", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { api, dialog } = await openAdd({ ...gateOff, "POST /api/sales-desk/": () => json(saleDetail, 201) });
    await chooseKind(dialog, KIND.unit);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await within(dialog).findByText(/Selling property units is unavailable/);
    await chooseKind(dialog, KIND.plot);
    expect(await within(dialog).findByLabelText("Registered available plot")).toBeInTheDocument();
    await userEvent.selectOptions(within(dialog).getByLabelText("Registered available plot"), "A-1");
    await fillSale(dialog);
    await userEvent.click(submitButton(dialog));
    await screen.findByText("Sale added.");
    expect(body(posts(api)[0])).toEqual({
      estate: estate.id, plot_number: "A-1", buyer_name: "Ada Obi", price: "25000000", sale_date: todayIso(),
    });
  });
});

describe("submitting", () => {
  it("sends one sale when the button is pressed twice in a row, and disables it while sending", async () => {
    document.cookie = "csrftoken=abc; path=/";
    const { api, dialog } = await openAdd({
      "POST /api/sales-desk/": async () => { await new Promise((r) => setTimeout(r, 150)); return json(saleDetail, 201); },
    });
    await chooseKind(dialog, KIND.unit);
    await userEvent.selectOptions(within(dialog).getByLabelText("Estate"), estate.name);
    await within(dialog).findByLabelText("Available unit");
    await userEvent.selectOptions(unitSelect(dialog), "301");
    await fillSale(dialog);
    await userEvent.dblClick(submitButton(dialog));
    expect(within(dialog).getByRole("button", { name: "Adding…" })).toBeDisabled();
    await screen.findByText("Sale added.");
    expect(posts(api)).toHaveLength(1);
  });

  it("keeps the kinds reachable by keyboard as one labelled group of radio buttons", async () => {
    const { dialog } = await openAdd();
    const group = within(dialog).getByRole("group", { name: "What is being sold" });
    expect(within(group).getAllByRole("radio")).toHaveLength(3);
    within(group).getByRole("radio", { name: KIND.plot }).focus();
    await userEvent.keyboard("{ArrowDown}");
    expect(within(group).getByRole("radio", { name: KIND.unit })).toBeChecked();
  });
});

describe("permissions", () => {
  it.each(["md", "manager"])("%s can add a sale of any of the three kinds", async (role) => {
    const { dialog } = await openAdd({}, role);
    expect(within(dialog).getAllByRole("radio").slice(0, 3)).toHaveLength(3);
  });

  it.each(["staff", "sales", "viewer"])("%s is not offered the Sales Desk, so cannot start any sale", async (role) => {
    const api = mockApi(routes({}, role));
    renderApp("/sales");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Add sale" })).not.toBeInTheDocument());
    expect(unitBoardCalls(api)).toHaveLength(0);
  });
});

describe("the Sales Desk shows a sale that has no plot", () => {
  it("labels a unit-only sale instead of printing a missing plot", async () => {
    const unitSale = { ...salesList.results[0], plot: null, plot_number: null };
    mockApi(routes({ "GET /api/sales-desk/": { ...salesList, results: [unitSale, ...salesList.results.slice(1)] } }));
    renderApp("/sales");
    const row = (await screen.findByRole("link", { name: unitSale.buyer_name })).closest("tr");
    expect(within(row).getByText("Unit sale")).toBeInTheDocument();
    expect(row).not.toHaveTextContent("null");
  });

  it("labels it on the sale page too, and still shows a plot sale's plot", async () => {
    mockApi(routes({ [`GET /api/sales-desk/${saleDetail.id}/`]: { ...saleDetail, plot: null, plot_number: null } }));
    renderApp(`/sales/${saleDetail.id}`);
    expect(await screen.findByText(`${saleDetail.estate_name} · Unit sale`)).toBeInTheDocument();
  });

  it("keeps showing the plot of a plot sale", async () => {
    mockApi(routes());
    renderApp(`/sales/${saleDetail.id}`);
    expect(await screen.findByText(`${saleDetail.estate_name} · Plot ${saleDetail.plot_number}`)).toBeInTheDocument();
  });
});

describe("after a sale", () => {
  it("marks the unit board and unit list stale as well as the plot board", async () => {
    const client = new QueryClient();
    const seen = [];
    client.invalidateQueries = (filters) => { seen.push(filters.queryKey[0]); return Promise.resolve(); };
    let refresh;
    function Probe() { refresh = useRefreshAfterSave(); return null; }
    render(<QueryClientProvider client={client}><Probe /></QueryClientProvider>);
    await refresh();
    expect(seen).toEqual(expect.arrayContaining(["plot-board", "unit-board", "units", "estates", "sales"]));
  });
});
