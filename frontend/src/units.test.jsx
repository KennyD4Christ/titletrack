import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { baseRoutes, json, mockApi, renderApp } from "./test/helpers.jsx";
import { board, estate } from "./test/inventoryHelpers.jsx";
import { unitBoard, unitList, unitListRows, unitRows } from "./test/unitFixtures.js";

const body = (c) => JSON.parse(c.init.body);
const calls = (api, method, end) => api.calls.filter((c) => c.method === method && c.url.split("?")[0].endsWith(end));
const sees = (role) => role === "md" || role === "manager";
const routes = (extra = {}, role = "md") =>
  baseRoutes(role, {
    "GET /api/plot-board/": board(role),
    "GET /api/unit-board/": unitBoard({ sales: sees(role) }),
    "GET /api/units/": unitList(),
    ...extra,
  });
const open = async (role = "md", extra = {}, url = `/estates/${estate.id}?view=units`) => {
  const api = mockApi(routes(extra, role));
  renderApp(url);
  await screen.findByRole("heading", { name: estate.name });
  return api;
};
const table = () => screen.findByRole("table", { name: `Units in ${estate.name}` });
const identifiers = async () => within(await table()).getAllByRole("button").map((b) => b.textContent);
const pick = async (identifier) => userEvent.click(within(await table()).getByRole("button", { name: identifier }));
const panel = (identifier) => screen.findByRole("region", { name: `Unit ${identifier}` });
const dialog = () => screen.getByRole("dialog");
const inDialog = () => within(dialog());
const updated = (id, patch = {}) => ({ ...unitListRows().find((u) => u.id === id), ...patch });
const BASE = "/api/inventory/units";

describe("opening the Units tab", () => {
  it("is reached from the estate list and asks the unit board for that estate", async () => {
    const api = mockApi(routes());
    renderApp("/estates");
    await userEvent.click(await screen.findByRole("link", { name: estate.name }));
    await screen.findByRole("heading", { name: estate.name });
    expect(api.urls().some((u) => u.includes("/api/unit-board/"))).toBe(false);          // the plot view never touches unit routes
    await userEvent.click(within(screen.getByRole("navigation", { name: "Estate views" })).getByRole("button", { name: "Units" }));
    await table();
    expect(api.urls().some((u) => u.includes("/api/unit-board/") && u.includes(`estate=${estate.id}`))).toBe(true);
    expect(api.urls().some((u) => u.includes("/api/units/") && u.includes(`estate=${estate.id}`))).toBe(true);
  });

  it("lists every unit in natural order with its category, status and plot", async () => {
    await open();
    expect(await identifiers()).toEqual(["APT-A-01", "APT-A-02", "HSE-01", "HSE-02", "OFF-10", "SHOP-1"]);
    const row = (id) => within(screen.getByRole("table")).getByRole("button", { name: id }).closest("tr");
    expect(within(row("APT-A-02")).getByText("Sold")).toBeInTheDocument();
    expect(within(row("APT-A-02")).getByText("Part paid")).toBeInTheDocument();
    expect(within(row("APT-A-01")).getByText("Available")).toBeInTheDocument();
    expect(within(row("HSE-01")).getByText("Plot A-1")).toBeInTheDocument();
    expect(within(row("HSE-02")).getByText("Not linked")).toBeInTheDocument();
    expect(within(row("SHOP-1")).getByText("—", { selector: "td" })).toBeInTheDocument();         // a shop cannot be linked
  });

  it("totals come from the board: units, status, payment, linked and unlinked houses, categories", async () => {
    await open();
    await table();
    const totals = within(screen.getByRole("region", { name: "Unit totals" }));
    const tile = (label) => totals.getByText(label).previousSibling.textContent;
    expect(tile("Units")).toBe("6");
    expect(tile("Available")).toBe("4");
    expect(tile("Sold")).toBe("2");
    expect(tile("Part paid")).toBe("1");
    expect(tile("Fully paid")).toBe("1");
    expect(tile("Houses linked to a plot")).toBe("1");
    expect(tile("Houses not linked")).toBe("1");
    expect(totals.getByText("Apartment: 2")).toBeInTheDocument();
    expect(totals.getByText("Shop: 1")).toBeInTheDocument();
    expect(totals.queryByText(/Terraced/)).not.toBeInTheDocument();                  // a category with no units is not listed
  });

  it("shows a loading state, then the units", async () => {
    let release;
    mockApi(routes({ "GET /api/unit-board/": () => new Promise((resolve) => { release = () => resolve(json(unitBoard())); }) }));
    renderApp(`/estates/${estate.id}?view=units`);
    expect(await screen.findByText("Loading the units…")).toBeInTheDocument();
    release();
    await table();
  });

  it("says plainly when an estate has no units, and what a manager can do", async () => {
    await open("md", { "GET /api/unit-board/": unitBoard({ units: [] }), "GET /api/units/": unitList([]) });
    expect(await screen.findByText("No units registered yet.")).toBeInTheDocument();
    expect(screen.getByText(/Register this estate's apartments, houses, shops and offices/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Register unit" })).toBeInTheDocument();
  });

  it("tells a role that cannot register to wait, with no register button", async () => {
    await open("viewer", { "GET /api/unit-board/": unitBoard({ units: [], sales: false }), "GET /api/units/": unitList([]) });
    expect(await screen.findByText("Units appear here once they have been registered.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Register unit" })).not.toBeInTheDocument();
  });
});

describe("when the feature or the server fails", () => {
  it("reports 'unavailable' on a 404, keeps the tab, and offers no management action", async () => {
    await open("md", { "GET /api/unit-board/": json({ detail: "Not found." }, 404) });
    expect(await screen.findByText("Property-unit inventory is unavailable.")).toBeInTheDocument();
    expect(screen.getByText(/may be switched off for this system/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Units" })).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("button", { name: "Register unit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Plots" }));                          // the plots are untouched
    expect(await screen.findByRole("table", { name: `Plots in ${estate.name}` })).toBeInTheDocument();
  });

  it("does not treat any other failure as 'disabled': it shows the error and can try again", async () => {
    let fail = true;
    await open("md", { "GET /api/unit-board/": () => (fail ? json({ detail: "The server could not be reached." }, 500) : unitBoard()) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The server could not be reached.");
    expect(screen.queryByText("Property-unit inventory is unavailable.")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Register unit" })).not.toBeInTheDocument();
    fail = false;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await table();
  });

  it("shows a refusal (403) as the server worded it", async () => {
    await open("md", { "GET /api/unit-board/": json({ detail: "You do not have permission to perform this action." }, 403) });
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have permission to perform this action.");
  });

  it("never presents a truncated board as the whole inventory", async () => {
    await open("md", { "GET /api/unit-board/": unitBoard({ units: unitRows.slice(0, 3), truncated: true, limit: 3 }) });
    expect(await screen.findByText(/Only the first 3 of 6 are listed/)).toBeInTheDocument();
    expect(await identifiers()).toHaveLength(3);
  });

  it("keeps showing status, and says so, when the unit details cannot be loaded; editing waits for them", async () => {
    await open("md", { "GET /api/units/": json({ detail: "boom" }, 500) });
    expect(await screen.findByText(/could not be loaded\. Status is still shown/)).toBeInTheDocument();
    await table();
    await pick("HSE-01");
    const p = within(await panel("HSE-01"));
    expect(p.getByText("Plot it stands on").nextSibling).toHaveTextContent("Plot A-1");               // from the plot board instead
    expect(p.getByText(/extra details of this unit could not be loaded/)).toBeInTheDocument();
    expect(p.getByRole("button", { name: "Edit details" })).toBeDisabled();
    expect(p.getByRole("button", { name: "Rename unit" })).toBeEnabled();
  });

  it("follows every page of the unit list, and says when it is incomplete", async () => {
    const all = unitListRows();
    const paged = (url) => {
      if (url.includes("page=2")) return { count: 6, next: null, previous: "x", results: all.slice(3) };
      return { count: 6, next: "http://x/api/units/?page=2", previous: null, results: all.slice(0, 3) };
    };
    const api = await open("md", { "GET /api/units/": paged });
    await table();
    await pick("OFF-10");                                                                       // a unit from the second page
    await panel("OFF-10");
    await waitFor(() => expect(api.urls().filter((u) => u.includes("/api/units/"))).toHaveLength(2));
    expect(screen.queryByText(/details could be loaded/)).not.toBeInTheDocument();
  });

  it("flags a list and a board that disagree", async () => {
    const extra = [...unitListRows(), { ...unitListRows()[0], id: 399, identifier: "NEW-1" }];
    await open("md", { "GET /api/units/": { count: 7, next: null, previous: null, results: extra } });
    expect(await screen.findByText(/disagree, so units may have just been added or removed/)).toBeInTheDocument();
  });
});

describe("search and filters", () => {
  it("searches by identifier, ignoring case and spacing", async () => {
    await open();
    await table();
    await userEvent.type(screen.getByLabelText("Search unit identifier"), "  hse ");
    expect(await identifiers()).toEqual(["HSE-01", "HSE-02"]);
  });

  it("filters by category, status and plot link, and clears them", async () => {
    await open();
    await table();
    await userEvent.selectOptions(screen.getByLabelText("Category"), "apartment");
    expect(await identifiers()).toEqual(["APT-A-01", "APT-A-02"]);
    await userEvent.selectOptions(screen.getByLabelText("Status"), "sold");
    expect(await identifiers()).toEqual(["APT-A-02"]);
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await identifiers()).toHaveLength(6);
    await userEvent.selectOptions(screen.getByLabelText("Plot link"), "linked");
    expect(await identifiers()).toEqual(["HSE-01"]);
    await userEvent.selectOptions(screen.getByLabelText("Plot link"), "unlinked");
    expect(await identifiers()).toEqual(["HSE-02"]);
  });

  it("says so when nothing matches", async () => {
    await open();
    await table();
    await userEvent.type(screen.getByLabelText("Search unit identifier"), "zzz");
    expect(await screen.findByText("No units match these filters.")).toBeInTheDocument();
  });

  it("keeps the filters in the address, apart from the plot filters", async () => {
    await open("md", {}, `/estates/${estate.id}?view=units&uq=shop&ucat=shop`);
    expect(await identifiers()).toEqual(["SHOP-1"]);
    expect(screen.getByLabelText("Category")).toHaveValue("shop");
  });
});

describe("unit details", () => {
  it("joins the board's status to the list's details and the linked plot's number", async () => {
    await open();
    await table();
    await pick("APT-A-01");
    const p = within(await panel("APT-A-01"));
    expect(p.getByText("Apartment")).toBeInTheDocument();
    expect(p.getByText("85.50 m²")).toBeInTheDocument();
    expect(p.getByText("Balcony").nextSibling).toHaveTextContent("Yes");
    expect(p.getByText("Parking spaces").nextSibling).toHaveTextContent("1");
    await userEvent.click(p.getByRole("button", { name: "Close unit details" }));
    await pick("HSE-01");
    const h = within(await panel("HSE-01"));
    expect(h.getByText("Plot it stands on").nextSibling).toHaveTextContent("Plot A-1");
    expect(h.getByText("Storeys").nextSibling).toHaveTextContent("2");
  });

  it("links a sold unit to its sale, for roles that may see sales", async () => {
    await open();
    await table();
    await pick("APT-A-02");
    expect(within(await panel("APT-A-02")).getByRole("link", { name: "Open the sale" })).toHaveAttribute("href", "/sales/9001");
  });
});

describe("registering a unit", () => {
  const openRegister = async (extra = {}) => {
    const api = await open("md", extra);
    await table();
    await userEvent.click(screen.getByRole("button", { name: "Register unit" }));
    return api;
  };
  const field = (label) => inDialog().getByLabelText(label);

  it("shows the fields that belong to the chosen category", async () => {
    await openRegister();
    expect(inDialog().getByText(/Choose a category to see the fields/)).toBeInTheDocument();
    await userEvent.selectOptions(field("Category"), "apartment");
    for (const l of ["Block", "Floor", "Bedrooms", "Bathrooms", "Floor area (m²)", "Balcony", "Parking spaces", "View"]) expect(field(l)).toBeInTheDocument();
    await userEvent.selectOptions(field("Category"), "shop");
    for (const l of ["Block", "Floor", "Floor area (m²)", "Frontage (m)", "Ceiling height (m)", "Power supply"]) expect(field(l)).toBeInTheDocument();
    expect(inDialog().queryByLabelText("Bedrooms")).not.toBeInTheDocument();
    expect(inDialog().queryByLabelText("Balcony")).not.toBeInTheDocument();
    await userEvent.selectOptions(field("Category"), "detached_house");
    for (const l of ["Storeys", "Boys' quarters", "Garage spaces", "Bedrooms"]) expect(field(l)).toBeInTheDocument();
    await userEvent.selectOptions(field("Category"), "office");
    for (const l of ["Open plan", "Meeting rooms", "Lift access"]) expect(field(l)).toBeInTheDocument();
  });

  it.each([
    "apartment", "detached_house", "semi_detached_house", "terraced_house", "shop", "office",
  ])("registers a %s with only the required fields", async (category) => {
    const api = await openRegister({ [`POST ${BASE}/`]: () => json(updated(301, { id: 400, category, identifier: "NEW-1" }), 201) });
    await userEvent.selectOptions(field("Category"), category);
    await userEvent.type(field("Unit identifier"), "  NEW-1 ");
    await userEvent.click(inDialog().getByRole("button", { name: "Register unit" }));
    await waitFor(() => expect(calls(api, "POST", `${BASE}/`)).toHaveLength(1));
    expect(body(calls(api, "POST", `${BASE}/`)[0])).toEqual({ estate: estate.id, category, identifier: "NEW-1" });
    expect(await screen.findByText("Unit NEW-1 registered.")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("sends the typed fields and details that were filled in, and nothing else", async () => {
    const api = await openRegister({ [`POST ${BASE}/`]: () => json(updated(301, { id: 400, identifier: "APT-C-01" }), 201) });
    await userEvent.selectOptions(field("Category"), "apartment");
    await userEvent.type(field("Unit identifier"), "APT-C-01");
    await userEvent.type(field("Block"), "C");
    await userEvent.type(field("Floor"), "3");
    await userEvent.type(field("Bedrooms"), "2");
    await userEvent.type(field("Floor area (m²)"), "85.5");
    await userEvent.selectOptions(field("Balcony"), "true");
    await userEvent.type(field("Parking spaces"), "2");
    await userEvent.click(inDialog().getByRole("button", { name: "Register unit" }));
    await waitFor(() => expect(calls(api, "POST", `${BASE}/`)).toHaveLength(1));
    expect(body(calls(api, "POST", `${BASE}/`)[0])).toEqual({
      estate: estate.id, category: "apartment", identifier: "APT-C-01", block: "C", floor: 3, bedrooms: 2, floor_area_sqm: "85.5",
      details: { balcony: true, parking_spaces: 2 },
    });
  });

  it("will not submit without a category and identifier, and catches plainly bad values before sending", async () => {
    const api = await openRegister();
    expect(inDialog().getByRole("button", { name: "Register unit" })).toBeDisabled();
    await userEvent.selectOptions(field("Category"), "detached_house");
    await userEvent.type(field("Unit identifier"), "HSE-9");
    await userEvent.type(field("Storeys"), "11");
    await userEvent.type(field("Floor"), "1.5");
    await userEvent.click(inDialog().getByRole("button", { name: "Register unit" }));
    expect(await inDialog().findByText("Storeys must be at most 10.")).toBeInTheDocument();
    expect(inDialog().getByText("Floor must be a whole number.")).toBeInTheDocument();
    expect(calls(api, "POST", `${BASE}/`)).toHaveLength(0);
  });

  it("shows the server's refusal and keeps the form open", async () => {
    await openRegister({ [`POST ${BASE}/`]: () => json({ detail: "A unit named 'HSE-01' already exists in this estate.", existing: { id: 303 } }, 409) });
    await userEvent.selectOptions(field("Category"), "detached_house");
    await userEvent.type(field("Unit identifier"), "HSE-01");
    await userEvent.click(inDialog().getByRole("button", { name: "Register unit" }));
    expect(await inDialog().findByRole("alert")).toHaveTextContent("A unit named 'HSE-01' already exists in this estate.");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("shows the server's wording for a rule the screen does not know", async () => {
    await openRegister({ [`POST ${BASE}/`]: () => json({ detail: "This estate already has 3000 units, the most it can hold." }, 409) });
    await userEvent.selectOptions(field("Category"), "shop");
    await userEvent.type(field("Unit identifier"), "SHOP-9");
    await userEvent.click(inDialog().getByRole("button", { name: "Register unit" }));
    expect(await inDialog().findByRole("alert")).toHaveTextContent("the most it can hold");
  });
});

describe("editing and renaming", () => {
  const field = (label) => inDialog().getByLabelText(label);
  const reasonField = () => inDialog().getByLabelText(/Reason for the change/);
  const start = async (identifier, button, extra = {}) => {
    const api = await open("md", extra);
    await table();
    await pick(identifier);
    await userEvent.click(within(await panel(identifier)).getByRole("button", { name: button }));
    return api;
  };
  const save = (name) => inDialog().getByRole("button", { name });

  it("edits only what changed, with a reason, and cannot change the category", async () => {
    const api = await start("APT-A-01", "Edit details", { [`PATCH ${BASE}/301/`]: () => updated(301, { bedrooms: 3 }) });
    expect(inDialog().queryByLabelText("Category")).not.toBeInTheDocument();
    expect(inDialog().getByText(/The category cannot be changed/)).toBeInTheDocument();
    expect(field("Bedrooms")).toHaveValue("2");
    expect(save("Save changes")).toBeDisabled();                                                  // nothing changed yet
    await userEvent.clear(field("Bedrooms"));
    await userEvent.type(field("Bedrooms"), "3");
    expect(save("Save changes")).toBeDisabled();                                                  // changed, but no reason yet
    await userEvent.type(reasonField(), "Corrected from the plan");
    await userEvent.click(save("Save changes"));
    await waitFor(() => expect(calls(api, "PATCH", "/301/")).toHaveLength(1));
    expect(body(calls(api, "PATCH", "/301/")[0])).toEqual({ bedrooms: 3, reason: "Corrected from the plan" });
    expect(await screen.findByText("Unit APT-A-01 saved.")).toBeInTheDocument();
  });

  it("sends the whole details object when one detail changes, and clears an emptied field", async () => {
    const api = await start("APT-A-01", "Edit details", { [`PATCH ${BASE}/301/`]: () => updated(301) });
    await userEvent.selectOptions(field("Balcony"), "false");
    await userEvent.clear(field("Block"));
    await userEvent.type(reasonField(), "Survey update");
    await userEvent.click(save("Save changes"));
    await waitFor(() => expect(calls(api, "PATCH", "/301/")).toHaveLength(1));
    expect(body(calls(api, "PATCH", "/301/")[0])).toEqual({
      block: "", details: { balcony: false, parking_spaces: 1 }, reason: "Survey update",
    });
  });

  it("does not count 85.50 retyped as 85.5 as a change", async () => {
    await start("APT-A-01", "Edit details");
    await userEvent.clear(field("Floor area (m²)"));
    await userEvent.type(field("Floor area (m²)"), "85.5");
    await userEvent.type(reasonField(), "Retyped");
    expect(save("Save changes")).toBeDisabled();
  });

  // APT-A-01 has no active sale; APT-A-02 has one. The board cannot show a cancelled-only history, so both must be
  // treated alike: a reason is always required, and `active_sale_id` plays no part.
  const cases = [
    ["a unit with no active sale", "APT-A-01", 301],
    ["a unit with an active sale", "APT-A-02", 302],
  ];

  describe.each(cases)("%s", (_label, identifier, id) => {
    it("will not rename without a valid reason, and says why", async () => {
      const api = await start(identifier, "Rename unit", { [`PATCH ${BASE}/${id}/`]: () => updated(id, { identifier: "NEW-ID" }) });
      await userEvent.clear(field("New identifier"));
      await userEvent.type(field("New identifier"), "NEW-ID");
      expect(save("Rename unit")).toBeDisabled();                                                 // no reason
      await userEvent.type(reasonField(), "ab");
      expect(save("Rename unit")).toBeDisabled();                                                 // too short
      await userEvent.clear(reasonField());
      await userEvent.type(reasonField(), "   ");
      expect(save("Rename unit")).toBeDisabled();                                                 // spaces only
      await userEvent.type(field("New identifier"), "{Enter}");                                   // submitting by keyboard is blocked too
      expect(calls(api, "PATCH", `/${id}/`)).toHaveLength(0);
    });

    it("will not save an edit without a valid reason", async () => {
      const api = await start(identifier, "Edit details", { [`PATCH ${BASE}/${id}/`]: () => updated(id) });
      await userEvent.clear(field("Block"));
      await userEvent.type(field("Block"), "Z");
      expect(save("Save changes")).toBeDisabled();
      await userEvent.type(reasonField(), "no");
      expect(save("Save changes")).toBeDisabled();
      await userEvent.type(field("Block"), "{Enter}");
      expect(calls(api, "PATCH", `/${id}/`)).toHaveLength(0);
    });

    it("submits the reason with a rename", async () => {
      const api = await start(identifier, "Rename unit", { [`PATCH ${BASE}/${id}/`]: () => updated(id, { identifier: "NEW-ID" }) });
      await userEvent.clear(field("New identifier"));
      await userEvent.type(field("New identifier"), "NEW-ID");
      await userEvent.type(reasonField(), "  Corrected after survey ");
      await userEvent.click(save("Rename unit"));
      await waitFor(() => expect(calls(api, "PATCH", `/${id}/`)).toHaveLength(1));
      expect(body(calls(api, "PATCH", `/${id}/`)[0])).toEqual({ identifier: "NEW-ID", reason: "Corrected after survey" });
      expect(await screen.findByText("Unit renamed to NEW-ID.")).toBeInTheDocument();
    });

    it("submits the reason with an edit", async () => {
      const api = await start(identifier, "Edit details", { [`PATCH ${BASE}/${id}/`]: () => updated(id, { block: "Z" }) });
      await userEvent.clear(field("Block"));
      await userEvent.type(field("Block"), "Z");
      await userEvent.type(reasonField(), "Block was wrong");
      await userEvent.click(save("Save changes"));
      await waitFor(() => expect(calls(api, "PATCH", `/${id}/`)).toHaveLength(1));
      expect(body(calls(api, "PATCH", `/${id}/`)[0])).toEqual({ block: "Z", reason: "Block was wrong" });
    });

    it("words the requirement for every unit, not only those with an active sale", async () => {
      await start(identifier, "Rename unit");
      expect(inDialog().getByLabelText("Reason for the change (required, at least 3 characters)")).toBeInTheDocument();
      expect(inDialog().getByText(/needed for every change here/)).toBeInTheDocument();
      expect(inDialog().getByText(/including a cancelled one/)).toBeInTheDocument();
      expect(inDialog().queryByText(/this unit has an active sale/)).not.toBeInTheDocument();
    });
  });

  it("still shows the server's refusal when it rejects a change that had a reason", async () => {
    await start("APT-A-01", "Rename unit", {
      [`PATCH ${BASE}/301/`]: () => json({ detail: "A unit named 'APT-A-02' already exists in this estate." }, 409),
    });
    await userEvent.clear(field("New identifier"));
    await userEvent.type(field("New identifier"), "APT-A-02");
    await userEvent.type(reasonField(), "Renumbering");
    await userEvent.click(save("Rename unit"));
    expect(await inDialog().findByRole("alert")).toHaveTextContent("already exists in this estate");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});

describe("linking and unlinking houses", () => {
  const start = async (identifier, button, extra = {}) => {
    const api = await open("md", extra);
    await table();
    await pick(identifier);
    await userEvent.click(within(await panel(identifier)).getByRole("button", { name: button }));
    return api;
  };

  it("offers linking to houses only, and unlinking only to a linked house", async () => {
    await open();
    await table();
    await pick("APT-A-01");
    expect(within(await panel("APT-A-01")).queryByRole("button", { name: /Link to a plot|Unlink/ })).not.toBeInTheDocument();
    await pick("HSE-02");
    expect(within(await panel("HSE-02")).getByRole("button", { name: "Link to a plot" })).toBeInTheDocument();
    expect(within(await panel("HSE-02")).queryByRole("button", { name: "Unlink from plot" })).not.toBeInTheDocument();
    await pick("HSE-01");
    expect(within(await panel("HSE-01")).getByRole("button", { name: "Unlink from plot" })).toBeInTheDocument();
    expect(within(await panel("HSE-01")).queryByRole("button", { name: "Link to a plot" })).not.toBeInTheDocument();
  });

  it("lists the estate's plots with what is known, says the server decides, and links the chosen plot", async () => {
    const api = await start("HSE-02", "Link to a plot", { [`POST ${BASE}/304/link/`]: () => updated(304, { underlying_plot: 103, underlying_plot_number: "A-3" }) });
    expect(inDialog().getByText(/the system makes the\s+final decision/)).toBeInTheDocument();
    const select = inDialog().getByLabelText("Plot");
    const labels = within(select).getAllByRole("option").map((o) => o.textContent);
    expect(labels).toEqual(["Choose a plot", "Plot A-1 (already linked to HSE-01)", "Plot A-2 (sold)", "Plot A-3", "Plot A-10 (sold)"]);
    expect(inDialog().getByRole("button", { name: "Link to plot" })).toBeDisabled();
    await userEvent.selectOptions(select, "103");
    await userEvent.click(inDialog().getByRole("button", { name: "Link to plot" }));
    await waitFor(() => expect(calls(api, "POST", "/304/link/")).toHaveLength(1));
    expect(body(calls(api, "POST", "/304/link/")[0])).toEqual({ plot: 103 });
    expect(await screen.findByText("Unit HSE-02 linked to plot A-3.")).toBeInTheDocument();
  });

  it("shows the server's reason when a plot cannot be linked", async () => {
    await start("HSE-02", "Link to a plot", { [`POST ${BASE}/304/link/`]: () => json({ detail: "Plot 'A-2' has sales history, so a house cannot be linked to it." }, 409) });
    await userEvent.selectOptions(inDialog().getByLabelText("Plot"), "102");
    await userEvent.click(inDialog().getByRole("button", { name: "Link to plot" }));
    expect(await inDialog().findByRole("alert")).toHaveTextContent("has sales history");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("unlinks with a reason", async () => {
    const api = await start("HSE-01", "Unlink from plot", { [`POST ${BASE}/303/unlink/`]: () => updated(303, { underlying_plot: null, underlying_plot_number: null }) });
    const confirm = inDialog().getByRole("button", { name: "Unlink from plot" });
    expect(confirm).toBeDisabled();
    await userEvent.type(inDialog().getByLabelText("Reason for unlinking it"), "Linked to the wrong plot");
    await userEvent.click(confirm);
    await waitFor(() => expect(calls(api, "POST", "/303/unlink/")).toHaveLength(1));
    expect(body(calls(api, "POST", "/303/unlink/")[0])).toEqual({ reason: "Linked to the wrong plot" });
    expect(await screen.findByText("Unit HSE-01 unlinked from its plot.")).toBeInTheDocument();
  });

  it("shows the server's explanation when unlinking is refused", async () => {
    await start("HSE-01", "Unlink from plot", { [`POST ${BASE}/303/unlink/`]: () => json({ detail: "Unit 'HSE-01' has sales history, so its plot link can no longer change." }, 409) });
    await userEvent.type(inDialog().getByLabelText("Reason for unlinking it"), "Wrong plot");
    await userEvent.click(inDialog().getByRole("button", { name: "Unlink from plot" }));
    expect(await inDialog().findByRole("alert")).toHaveTextContent("has sales history, so its plot link can no longer change");
  });
});

describe("removing a unit", () => {
  const start = async (identifier, extra = {}) => {
    const api = await open("md", extra);
    await table();
    await pick(identifier);
    await userEvent.click(within(await panel(identifier)).getByRole("button", { name: "Remove unit" }));
    return api;
  };

  it("removes a unit after a reason, and says so", async () => {
    const api = await start("SHOP-1", { [`POST ${BASE}/305/remove/`]: () => ({ id: 305, identifier: "SHOP-1", removed: true }) });
    expect(inDialog().getByText(/Only a unit that never had a sale can be removed/)).toBeInTheDocument();
    const confirm = inDialog().getByRole("button", { name: "Remove unit" });
    expect(confirm).toBeDisabled();
    await userEvent.type(inDialog().getByLabelText("Reason for removing it"), "Registered twice");
    await userEvent.click(confirm);
    await waitFor(() => expect(calls(api, "POST", "/305/remove/")).toHaveLength(1));
    expect(body(calls(api, "POST", "/305/remove/")[0])).toEqual({ reason: "Registered twice" });
    expect(await screen.findByText("Unit SHOP-1 removed.")).toBeInTheDocument();
  });

  it("shows the server's explanation when removal is refused, and keeps the unit", async () => {
    await start("APT-A-02", { [`POST ${BASE}/302/remove/`]: () => json({ detail: "Unit 'APT-A-02' has had a sale (even a cancelled one), so it cannot be removed." }, 409) });
    await userEvent.type(inDialog().getByLabelText("Reason for removing it"), "Registered twice");
    await userEvent.click(inDialog().getByRole("button", { name: "Remove unit" }));
    expect(await inDialog().findByRole("alert")).toHaveTextContent("so it cannot be removed");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});

describe("permissions", () => {
  it.each(["md", "manager"])("%s can register, edit, rename, link and remove", async (role) => {
    await open(role);
    await table();
    expect(screen.getByRole("button", { name: "Register unit" })).toBeInTheDocument();
    await pick("HSE-02");
    const p = within(await panel("HSE-02"));
    for (const name of ["Edit details", "Rename unit", "Link to a plot", "Remove unit"]) expect(p.getByRole("button", { name })).toBeInTheDocument();
  });

  it.each(["staff", "sales", "viewer"])("%s can look at units but change nothing", async (role) => {
    await open(role);
    await table();
    expect(screen.getByRole("button", { name: "Units" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Register unit" })).not.toBeInTheDocument();
    await pick("HSE-01");
    const p = within(await panel("HSE-01"));
    expect(p.getByText("Plot it stands on")).toBeInTheDocument();
    expect(p.queryByRole("button", { name: /Edit details|Rename unit|Link to a plot|Unlink from plot|Remove unit/ })).not.toBeInTheDocument();
  });

  it("shows payment detail and the sale link only to roles the board gives them to", async () => {
    await open("viewer");
    await table();
    const totals = within(screen.getByRole("region", { name: "Unit totals" }));
    expect(totals.queryByText("Part paid")).not.toBeInTheDocument();
    await pick("APT-A-02");
    expect(within(await panel("APT-A-02")).queryByRole("link", { name: "Open the sale" })).not.toBeInTheDocument();
    expect(within(await panel("APT-A-02")).getByText("Sold", { selector: "dd" })).toBeInTheDocument();
  });

  it("leaves the server in charge: a refused change is shown even to a role the screen allowed", async () => {
    await open("manager", { [`POST ${BASE}/305/remove/`]: () => json({ detail: "You do not have permission to perform this action." }, 403) });
    await table();
    await pick("SHOP-1");
    await userEvent.click(within(await panel("SHOP-1")).getByRole("button", { name: "Remove unit" }));
    await userEvent.type(inDialog().getByLabelText("Reason for removing it"), "Registered twice");
    await userEvent.click(inDialog().getByRole("button", { name: "Remove unit" }));
    expect(await inDialog().findByRole("alert")).toHaveTextContent("You do not have permission to perform this action.");
  });
});

describe("the plot workflow is untouched", () => {
  it("opens on the plots, with plot actions, and never asks for units", async () => {
    const api = await open("md", {}, `/estates/${estate.id}`);
    expect(await screen.findByRole("table", { name: `Plots in ${estate.name}` })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Plot totals" })).toBeInTheDocument();
    for (const name of ["Register plot", "Register many plots", "Edit estate"]) expect(screen.getByRole("button", { name })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Plots" })).toHaveAttribute("aria-current", "page");
    expect(api.urls().some((u) => u.includes("/api/unit-board/") || u.includes("/api/units/"))).toBe(false);
  });

  it("puts the plot-only controls away on the Units tab and brings them back", async () => {
    await open();
    await table();
    expect(screen.queryByRole("button", { name: "Register plot" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Plot totals" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit estate" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Plots" }));
    expect(await screen.findByRole("button", { name: "Register plot" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Plot totals" })).toBeInTheDocument();
  });

  it("still registers a plot from the Plots tab", async () => {
    const api = await open("md", { "POST /api/inventory/plots/": () => json({ id: 777, plot_number: "Z-1" }, 201) }, `/estates/${estate.id}`);
    await userEvent.click(await screen.findByRole("button", { name: "Register plot" }));
    await userEvent.type(within(screen.getByRole("dialog")).getByLabelText("Plot number"), "Z-1");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Register plot" }));
    await waitFor(() => expect(calls(api, "POST", "/api/inventory/plots/")).toHaveLength(1));
    expect(body(calls(api, "POST", "/api/inventory/plots/")[0])).toEqual({ estate: estate.id, plot_number: "Z-1" });
  });

  it("falls back to the plots for a view it does not know", async () => {
    await open("md", {}, `/estates/${estate.id}?view=bogus`);
    expect(await screen.findByRole("table", { name: `Plots in ${estate.name}` })).toBeInTheDocument();
  });
});
