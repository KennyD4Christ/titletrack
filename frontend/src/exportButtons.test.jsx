import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import { AuthProvider, useAuth } from "./context/AuthContext.jsx";
import ExportButton from "./components/common/ExportButton.jsx";
import { baseRoutes, fixtures, json, mockApi, renderApp } from "./test/helpers.jsx";
import { board, estate } from "./test/inventoryHelpers.jsx";
import { unitBoard, unitList } from "./test/unitFixtures.js";

import salesList from "./test/fixtures/sales_list.json";
import mdOn from "./test/fixtures/dashboard_inventory_md.json";
import viewerOn from "./test/fixtures/dashboard_inventory_viewer.json";
import mdOff from "./test/fixtures/dashboard_inventory_md_gate_off.json";
import viewerOff from "./test/fixtures/dashboard_inventory_viewer_gate_off.json";

// ---------------------------------------------------------------------------------------------- helpers
const SALES = "/api/exports/sales/";
const csvResponse = (name = "titletrack-test-2026-12-14.csv", body = "\ufeffcol\r\n1\r\n") =>
  new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/csv; charset=utf-8", ...(name ? { "Content-Disposition": `attachment; filename="${name}"` } : {}) },
  });
const query = (url) => Object.fromEntries(new URL(url, "http://x").searchParams);
const exportUrls = (api, path) => api.urls().filter((u) => u.split("?")[0] === path);
const downloadButton = (name = "Download CSV") => screen.findByRole("button", { name });

let saved;
let blobs;
beforeEach(() => {
  saved = [];
  blobs = [];
  URL.createObjectURL = vi.fn((blob) => { blobs.push(blob); return "blob:titletrack-test"; });
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function click() {
    saved.push({ download: this.download, href: this.href });
  });
});
afterEach(() => {
  vi.restoreAllMocks();
  delete URL.createObjectURL;
  delete URL.revokeObjectURL;
});

const homeRoutes = (role, inventory, extra = {}) =>
  baseRoutes(role, { "GET /api/dashboard/inventory/": inventory, ...extra });
const salesRoutes = (role, extra = {}) =>
  baseRoutes(role, { "GET /api/sales-desk/": salesList, "GET /api/plot-board/": board(role), ...extra });
const unitsRoutes = (role, extra = {}) =>
  baseRoutes(role, {
    "GET /api/plot-board/": board(role),
    "GET /api/unit-board/": unitBoard({ sales: role === "md" || role === "manager" }),
    "GET /api/units/": unitList(),
    ...extra,
  });
const card = async (name) => screen.findByRole("region", { name });
const exposureCard = () => card("Collected, but documents still owed");
const inventoryCard = async () => { await screen.findByRole("heading", { name: "Plots" }); return card("Inventory"); };

// ---------------------------------------------------------------------------------------------- the dashboard
describe("exposure export on the dashboard", () => {
  it.each(["md", "manager", "viewer"])("is offered to the %s", async (role) => {
    mockApi(homeRoutes(role, role === "viewer" ? viewerOff : mdOff));
    renderApp("/");
    expect(await within(await exposureCard()).findByRole("button", { name: "Download CSV" })).toBeInTheDocument();
  });

  it.each(["staff", "sales"])("is not offered to the %s, who has no exposure card at all", async (role) => {
    mockApi(homeRoutes(role, viewerOff));
    renderApp("/");
    await screen.findByRole("heading", { name: /Welcome/ });
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument();
  });

  it("downloads the exposure file with no parameters, under the server's file name, without leaving the page", async () => {
    const api = mockApi(homeRoutes("md", mdOff, { "GET /api/exports/exposure/": () => csvResponse("titletrack-exposure-2026-12-14.csv") }));
    renderApp("/");
    await userEvent.click(await within(await exposureCard()).findByRole("button", { name: "Download CSV" }));
    expect(await screen.findByText("Downloaded titletrack-exposure-2026-12-14.csv")).toBeInTheDocument();
    expect(api.urls().filter((u) => u.startsWith("/api/exports/"))).toEqual(["/api/exports/exposure/"]);
    expect(saved).toEqual([{ download: "titletrack-exposure-2026-12-14.csv", href: "blob:titletrack-test" }]);
    expect(screen.getByRole("heading", { name: /Welcome/ })).toBeInTheDocument();        // still on the dashboard
  });
});

describe("inventory and units export on the dashboard", () => {
  it.each([["md", mdOff], ["manager", mdOff], ["viewer", viewerOff]])("offers the inventory file to the %s", async (role, inventory) => {
    mockApi(homeRoutes(role, inventory));
    renderApp("/");
    expect(within(await inventoryCard()).getByRole("button", { name: "Download inventory CSV" })).toBeInTheDocument();
  });

  it.each(["staff", "sales"])("offers nothing to the %s", async (role) => {
    mockApi(homeRoutes(role, viewerOff));
    renderApp("/");
    await screen.findByRole("heading", { name: /Welcome/ });
    expect(screen.queryByRole("button", { name: /inventory csv|units csv/i })).not.toBeInTheDocument();
  });

  it.each([["md", mdOff], ["manager", mdOff], ["viewer", viewerOff]])(
    "does not present the units file to the %s while the unit feature is off", async (role, inventory) => {
      mockApi(homeRoutes(role, inventory));
      renderApp("/");
      const inventoryCardEl = within(await inventoryCard());
      expect(inventoryCardEl.getByRole("button", { name: "Download inventory CSV" })).toBeInTheDocument();
      expect(inventoryCardEl.queryByRole("button", { name: "Download units CSV" })).not.toBeInTheDocument();
    });

  it.each([["md", mdOn], ["manager", mdOn], ["viewer", viewerOn]])("presents the units file to the %s once the feature is on", async (role, inventory) => {
    mockApi(homeRoutes(role, inventory));
    renderApp("/");
    expect(within(await inventoryCard()).getByRole("button", { name: "Download units CSV" })).toBeInTheDocument();
  });

  it("downloads the inventory file and the units file, each from its own endpoint with no parameters", async () => {
    const api = mockApi(homeRoutes("md", mdOn, {
      "GET /api/exports/inventory/": () => csvResponse("titletrack-inventory-2026-12-14.csv"),
      "GET /api/exports/units/": () => csvResponse("titletrack-units-2026-12-14.csv"),
    }));
    renderApp("/");
    const inventory = within(await inventoryCard());
    await userEvent.click(inventory.getByRole("button", { name: "Download inventory CSV" }));
    await screen.findByText("Downloaded titletrack-inventory-2026-12-14.csv");
    await userEvent.click(inventory.getByRole("button", { name: "Download units CSV" }));
    await screen.findByText("Downloaded titletrack-units-2026-12-14.csv");
    expect(api.urls().filter((u) => u.startsWith("/api/exports/"))).toEqual(["/api/exports/inventory/", "/api/exports/units/"]);
    expect(saved.map((s) => s.download)).toEqual(["titletrack-inventory-2026-12-14.csv", "titletrack-units-2026-12-14.csv"]);
  });

  it("shows the server's refusal if the feature was switched off after the page loaded", async () => {
    mockApi(homeRoutes("md", mdOn, { "GET /api/exports/units/": json({ detail: "Not found." }, 404) }));
    renderApp("/");
    await userEvent.click(within(await inventoryCard()).getByRole("button", { name: "Download units CSV" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This export is not available on this system.");
    expect(saved).toEqual([]);
  });
});

// ---------------------------------------------------------------------------------------------- the Sales page
describe("sales export: who sees it", () => {
  it.each(["md", "manager"])("is offered to the %s next to Add sale", async (role) => {
    mockApi(salesRoutes(role));
    renderApp("/sales");
    expect(await downloadButton()).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add sale" })).toBeInTheDocument();
  });

  it.each(["viewer", "staff", "sales"])("is never offered to the %s, who cannot open the page", async (role) => {
    mockApi(salesRoutes(role));
    renderApp("/sales");
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Sales" })).not.toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /download csv/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Bayo Lawal" })).not.toBeInTheDocument();
  });

  it("needs both keys: the export permission and the permission over the data", async () => {
    const renderButton = async (role, needs) => {
      mockApi({ "GET /api/auth/me/": fixtures.me[role] });
      const Ready = ({ children }) => { const { status } = useAuth(); return status === "authenticated" ? <>{children}<i data-testid="ready" /></> : null; };
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const view = render(
        <QueryClientProvider client={client}><MemoryRouter><AuthProvider><Ready>
          <ExportButton path="/api/exports/x/" label="Get file" fallbackName="x.csv" needs={needs} />
        </Ready></AuthProvider></MemoryRouter></QueryClientProvider>,
      );
      await screen.findByTestId("ready");
      const shown = Boolean(screen.queryByRole("button", { name: "Get file" }));
      view.unmount();
      return shown;
    };
    expect(await renderButton("manager", ["view_sales"])).toBe(true);
    expect(await renderButton("viewer", ["view_sales"])).toBe(false);          // has `export`, lacks view_sales
    expect(await renderButton("viewer", ["view_dashboard"])).toBe(true);
    expect(await renderButton("staff", [])).toBe(false);                        // reads plenty, lacks `export`
    expect(await renderButton("sales", ["view_obligations"])).toBe(false);
    expect(await renderButton("md", ["view_sales", "view_dashboard", "view_plot_board"])).toBe(true);
  });
});

describe("sales export: it carries the filters on screen", () => {
  it("sends no parameters when no filter is set", async () => {
    const api = mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse() }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    await screen.findByText(/^Downloaded /);
    expect(exportUrls(api, SALES)).toEqual([SALES]);
  });

  it("sends exactly the five Sales Desk filters, and never the page", async () => {
    const api = mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse() }));
    renderApp("/sales?q=bayo&status=active&estate=1&fully_paid=1&sale_kind=plot&page=3&unrelated=zz");
    await userEvent.click(await downloadButton());
    await screen.findByText(/^Downloaded /);
    const [url] = exportUrls(api, SALES);
    expect(query(url)).toEqual({ q: "bayo", status: "active", estate: "1", fully_paid: "1", sale_kind: "plot" });
    // the list itself was asked for the same filters (plus its own page and page size): the file matches the screen
    const listed = query(api.urls().filter((u) => u.startsWith("/api/sales-desk/?")).at(-1));
    expect(listed).toMatchObject({ q: "bayo", status: "active", estate: "1", fully_paid: "1", sale_kind: "plot", page: "3" });
  });

  it.each([["fully_paid", "0"], ["sale_kind", "package"], ["sale_kind", "unit"], ["status", "cancelled"]])(
    "passes %s=%s as the screen holds it", async (key, value) => {
      const api = mockApi(salesRoutes("md", { [`GET ${SALES}`]: () => csvResponse() }));
      renderApp(`/sales?${key}=${value}`);
      await userEvent.click(await downloadButton());
      await screen.findByText(/^Downloaded /);
      expect(query(exportUrls(api, SALES)[0])).toEqual({ [key]: value });
    });

  it("follows a filter changed on screen, and leaves the search box's unsent text out", async () => {
    const api = mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse() }));
    renderApp("/sales");
    await userEvent.selectOptions(await screen.findByLabelText("Status"), "cancelled");
    await userEvent.selectOptions(screen.getByLabelText("Sale type"), "package");
    await userEvent.type(screen.getByLabelText("Search"), "not submitted yet");
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await screen.findByText(/^Downloaded /);
    expect(query(exportUrls(api, SALES)[0])).toEqual({ status: "cancelled", sale_kind: "package" });
    // submitting the search sends it from then on
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await waitFor(() => expect(exportUrls(api, SALES)).toHaveLength(2));
    expect(query(exportUrls(api, SALES)[1])).toEqual({ status: "cancelled", sale_kind: "package", q: "not submitted yet" });
  });

  it("does not disturb the screen: filters, list and page stay as they were", async () => {
    const api = mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse() }));
    renderApp(`/sales?status=active&estate=${estate.id}`);
    await screen.findByRole("link", { name: "Bayo Lawal" });
    await waitFor(() => expect(screen.getByLabelText("Estate")).toHaveValue(String(estate.id)));
    const listCalls = () => api.urls().filter((u) => u.startsWith("/api/sales-desk/?")).length;
    const before = listCalls();
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await screen.findByText(/^Downloaded /);
    expect(listCalls()).toBe(before);                                                        // no refetch, no reset
    expect(screen.getByLabelText("Status")).toHaveValue("active");
    expect(screen.getByLabelText("Estate")).toHaveValue(String(estate.id));
    expect(screen.getByRole("link", { name: "Bayo Lawal" })).toBeInTheDocument();
    expect(saved).toHaveLength(1);
    expect(saved[0].href).toBe("blob:titletrack-test");                                       // a saved file, not a page address
  });

  it("clears the old result message when a filter changes", async () => {
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse("titletrack-sales-2026-12-14.csv") }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    await screen.findByText("Downloaded titletrack-sales-2026-12-14.csv");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "active");
    await waitFor(() => expect(screen.queryByText(/^Downloaded /)).not.toBeInTheDocument());
  });
});

describe("downloading the file", () => {
  it("saves the bytes the server sent, byte-order mark included, under the server's name", async () => {
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse("titletrack-sales-2026-12-14.csv", "\ufeffsale_id,status\r\n1,active\r\n") }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    await screen.findByText("Downloaded titletrack-sales-2026-12-14.csv");
    expect(saved).toEqual([{ download: "titletrack-sales-2026-12-14.csv", href: "blob:titletrack-test" }]);
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:titletrack-test");
    const bytes = new Uint8Array(await blobs[0].arrayBuffer());
    expect([...bytes.slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);
    expect(new TextDecoder().decode(bytes.slice(3))).toBe("sale_id,status\r\n1,active\r\n");
    expect(document.querySelector("a[download]")).toBeNull();                                 // the temporary link is removed
  });

  it("falls back to a sensible name when the server sends none", async () => {
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse(null) }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    await screen.findByText("Downloaded titletrack-sales.csv");
    expect(saved[0].download).toBe("titletrack-sales.csv");
  });

  it("keeps the name of an accented extended filename", async () => {
    const response = () => new Response("a\r\n", { status: 200, headers: {
      "Content-Type": "text/csv", "Content-Disposition": "attachment; filename*=UTF-8''Ad%C3%A9b%C3%A1y%C3%B2.csv" } });
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: response }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    await screen.findByText("Downloaded Adébáyò.csv");
  });
});

describe("loading, duplicate clicks and errors", () => {
  const deferred = () => {
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    return { gate, release };
  };

  it("shows that the file is being prepared and disables the button until it arrives", async () => {
    const { gate, release } = deferred();
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: async () => { await gate; return csvResponse(); } }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    const busy = await screen.findByRole("button", { name: "Preparing…" });
    expect(busy).toBeDisabled();
    expect(busy).toHaveAttribute("aria-busy", "true");
    expect(saved).toEqual([]);
    release();
    expect(await screen.findByRole("button", { name: "Download CSV" })).toBeEnabled();
    expect(saved).toHaveLength(1);
  });

  it("starts one download however fast it is clicked", async () => {
    const { gate, release } = deferred();
    const api = mockApi(salesRoutes("manager", { [`GET ${SALES}`]: async () => { await gate; return csvResponse(); } }));
    renderApp("/sales");
    const button = await downloadButton();
    await act(async () => { button.click(); button.click(); button.click(); });                 // all before React re-renders
    await userEvent.dblClick(screen.getByRole("button", { name: "Preparing…" }));
    release();
    await screen.findByText(/^Downloaded /);
    expect(exportUrls(api, SALES)).toHaveLength(1);
    expect(saved).toHaveLength(1);
  });

  it("allows another download once the first has finished", async () => {
    const api = mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse() }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    await screen.findByText(/^Downloaded /);
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await waitFor(() => expect(exportUrls(api, SALES)).toHaveLength(2));
    await waitFor(() => expect(saved).toHaveLength(2));
  });

  it("shows the server's message when the file is too big, saves nothing, and lets the person try again", async () => {
    let attempt = 0;
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => {
      attempt += 1;
      return attempt === 1
        ? json({ detail: "This export has more than 5000 rows. Narrow it with a filter and try again.", code: "export_too_large", limit: 5000 }, 413)
        : csvResponse();
    } }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("This export has more than 5000 rows. Narrow it with a filter and try again.");
    expect(saved).toEqual([]);
    expect(screen.getByRole("button", { name: "Download CSV" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await screen.findByText(/^Downloaded /);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();                              // the old error is gone
    expect(saved).toHaveLength(1);
  });

  it("shows the server's refusal when the backend says no, even though the screen offered the button", async () => {
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: json({ detail: "You do not have permission to perform this action." }, 403) }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have permission to perform this action.");
    expect(saved).toEqual([]);
    expect(screen.getByRole("heading", { name: "Sales" })).toBeInTheDocument();                // still signed in, still here
  });

  it("explains a lost connection and a bad answer, and stays usable", async () => {
    let attempt = 0;
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => {
      attempt += 1;
      if (attempt === 1) throw new TypeError("Failed to fetch");
      return new Response("<html></html>", { status: 200, headers: { "Content-Type": "text/html" } });
    } }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not reach the server. Check your connection.");
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("The server did not send a CSV file."));
    expect(saved).toEqual([]);
    expect(screen.getByRole("button", { name: "Download CSV" })).toBeEnabled();
  });

  it("reports a failure to save the file", async () => {
    URL.createObjectURL = vi.fn(() => { throw new Error("Blob URLs are unavailable."); });
    mockApi(salesRoutes("manager", { [`GET ${SALES}`]: () => csvResponse() }));
    renderApp("/sales");
    await userEvent.click(await downloadButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("Blob URLs are unavailable.");
    expect(screen.getByRole("button", { name: "Download CSV" })).toBeEnabled();
  });
});

// ---------------------------------------------------------------------------------------------- the Units tab
describe("units export on an estate's Units tab", () => {
  const open = async (role, extra = {}) => {
    const api = mockApi(unitsRoutes(role, extra));
    renderApp(`/estates/${estate.id}?view=units`);
    await screen.findByRole("heading", { name: estate.name });
    return api;
  };

  it.each(["md", "manager", "viewer"])("is offered to the %s when the feature is on", async (role) => {
    await open(role);
    await screen.findByRole("table", { name: `Units in ${estate.name}` });
    expect(screen.getByRole("button", { name: "Download units CSV" })).toBeInTheDocument();
  });

  it.each(["staff", "sales"])("is not offered to the %s, who may read the units but not export", async (role) => {
    await open(role);
    await screen.findByRole("table", { name: `Units in ${estate.name}` });
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument();
  });

  it.each(["md", "manager", "viewer"])("is not presented to the %s while the feature is off (the unit board answers 404)", async (role) => {
    await open(role, { "GET /api/unit-board/": json({ detail: "Not found." }, 404) });
    expect(await screen.findByText("Property-unit inventory is unavailable.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument();
  });

  it("asks for this estate's units only, and does not touch the tab's filters", async () => {
    const api = await open("manager", { "GET /api/exports/units/": () => csvResponse("titletrack-units-2026-12-14.csv") });
    await screen.findByRole("table", { name: `Units in ${estate.name}` });
    await userEvent.selectOptions(screen.getByLabelText("Category"), screen.getByRole("option", { name: "Shop" }));
    await userEvent.click(screen.getByRole("button", { name: "Download units CSV" }));
    await screen.findByText("Downloaded titletrack-units-2026-12-14.csv");
    expect(exportUrls(api, "/api/exports/units/").map(query)).toEqual([{ estate: String(estate.id) }]);
    expect(screen.getByLabelText("Category")).toHaveValue("shop");                              // the filter is still set
    expect(saved).toEqual([{ download: "titletrack-units-2026-12-14.csv", href: "blob:titletrack-test" }]);
  });

  it("shows a refusal (for example the feature turned off since the tab opened) and stays on the tab", async () => {
    await open("md", { "GET /api/exports/units/": json({ detail: "Not found." }, 404) });
    await screen.findByRole("table", { name: `Units in ${estate.name}` });
    await userEvent.click(screen.getByRole("button", { name: "Download units CSV" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This export is not available on this system.");
    expect(screen.getByRole("table", { name: `Units in ${estate.name}` })).toBeInTheDocument();
  });
});

describe("the plots view is untouched", () => {
  it("has no export control and calls no export route", async () => {
    const api = mockApi(unitsRoutes("md"));
    renderApp(`/estates/${estate.id}`);
    await screen.findByRole("heading", { name: estate.name });
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument();
    expect(api.urls().some((u) => u.startsWith("/api/exports/"))).toBe(false);
  });
});

// ---------------------------------------------------------------------------------------------- Stage D2: each role, end to end
describe("export click-through for each role that may export", () => {
  const routeFor = (path, name) => ({ [`GET ${path}`]: () => csvResponse(name) });
  const homeFor = (role, inventory, extra = {}) => homeRoutes(role, inventory, extra);

  it.each(["manager", "viewer"])("the %s's exposure card downloads the exposure file: one request, no parameters, the server's name", async (role) => {
    const api = mockApi(homeFor(role, role === "viewer" ? viewerOff : mdOff, routeFor("/api/exports/exposure/", `titletrack-exposure-${role}.csv`)));
    renderApp("/");
    await userEvent.click(await within(await exposureCard()).findByRole("button", { name: "Download CSV" }));
    expect(await screen.findByText(`Downloaded titletrack-exposure-${role}.csv`)).toBeInTheDocument();
    expect(api.urls().filter((u) => u.startsWith("/api/exports/"))).toEqual(["/api/exports/exposure/"]);   // no query string at all
    expect(saved).toEqual([{ download: `titletrack-exposure-${role}.csv`, href: "blob:titletrack-test" }]);
    expect(screen.getByRole("heading", { name: /Welcome/ })).toBeInTheDocument();                            // still on the dashboard
  });

  it.each([["manager", mdOff], ["viewer", viewerOff]])("the %s's inventory card downloads the inventory file, and offers no units file while the feature is off", async (role, inventory) => {
    const api = mockApi(homeFor(role, inventory, routeFor("/api/exports/inventory/", `titletrack-inventory-${role}.csv`)));
    renderApp("/");
    const card = within(await inventoryCard());
    expect(card.queryByRole("button", { name: "Download units CSV" })).not.toBeInTheDocument();
    await userEvent.click(card.getByRole("button", { name: "Download inventory CSV" }));
    expect(await screen.findByText(`Downloaded titletrack-inventory-${role}.csv`)).toBeInTheDocument();
    expect(api.urls().filter((u) => u.startsWith("/api/exports/"))).toEqual(["/api/exports/inventory/"]);
    expect(saved.map((s) => s.download)).toEqual([`titletrack-inventory-${role}.csv`]);
  });

  it.each([["manager", mdOn], ["viewer", viewerOn]])("the %s's inventory card also downloads the units file once the feature is on, each from its own endpoint", async (role, inventory) => {
    const api = mockApi(homeFor(role, inventory, {
      ...routeFor("/api/exports/inventory/", `titletrack-inventory-${role}.csv`),
      ...routeFor("/api/exports/units/", `titletrack-units-${role}.csv`),
    }));
    renderApp("/");
    const card = within(await inventoryCard());
    await userEvent.click(card.getByRole("button", { name: "Download inventory CSV" }));
    await screen.findByText(`Downloaded titletrack-inventory-${role}.csv`);
    await userEvent.click(card.getByRole("button", { name: "Download units CSV" }));
    await screen.findByText(`Downloaded titletrack-units-${role}.csv`);
    expect(api.urls().filter((u) => u.startsWith("/api/exports/"))).toEqual(["/api/exports/inventory/", "/api/exports/units/"]);
    expect(saved.map((s) => s.download)).toEqual([`titletrack-inventory-${role}.csv`, `titletrack-units-${role}.csv`]);
  });

  it("the Viewer's Units tab downloads this estate's units when the feature is on, and nothing else", async () => {
    const api = mockApi(unitsRoutes("viewer", routeFor("/api/exports/units/", "titletrack-units-viewer.csv")));
    renderApp(`/estates/${estate.id}?view=units`);
    await screen.findByRole("table", { name: `Units in ${estate.name}` });
    await userEvent.click(screen.getByRole("button", { name: "Download units CSV" }));
    expect(await screen.findByText("Downloaded titletrack-units-viewer.csv")).toBeInTheDocument();
    expect(api.urls().filter((u) => u.startsWith("/api/exports/")).map(query)).toEqual([{ estate: String(estate.id) }]);
    expect(api.urls().filter((u) => u.startsWith("/api/exports/")).map((u) => u.split("?")[0])).toEqual(["/api/exports/units/"]);
    expect(saved).toEqual([{ download: "titletrack-units-viewer.csv", href: "blob:titletrack-test" }]);
  });

  it.each(["manager", "viewer"])("the %s's Units tab shows no export control while the feature is off, and makes no export request", async (role) => {
    const api = mockApi(unitsRoutes(role, { "GET /api/unit-board/": json({ detail: "Not found." }, 404) }));
    renderApp(`/estates/${estate.id}?view=units`);
    expect(await screen.findByText("Property-unit inventory is unavailable.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument();
    expect(api.urls().some((u) => u.startsWith("/api/exports/"))).toBe(false);
  });
});

describe("a Viewer can never trigger a sale-level export", () => {
  const allExports = {
    "GET /api/exports/exposure/": () => csvResponse("titletrack-exposure.csv"),
    "GET /api/exports/inventory/": () => csvResponse("titletrack-inventory.csv"),
    "GET /api/exports/units/": () => csvResponse("titletrack-units.csv"),
    "GET /api/exports/sales/": () => csvResponse("titletrack-sales.csv"),
  };

  it("pressing every download button on the Viewer's dashboard requests only the three aggregate exports", async () => {
    const api = mockApi(homeRoutes("viewer", viewerOn, allExports));
    renderApp("/");
    await inventoryCard();
    const buttons = await screen.findAllByRole("button", { name: /^Download/ });
    expect(buttons.map((b) => b.textContent)).toEqual(["Download CSV", "Download inventory CSV", "Download units CSV"]);
    for (const [index, button] of buttons.entries()) {
      await userEvent.click(button);
      await waitFor(() => expect(saved).toHaveLength(index + 1));
    }
    const requested = api.urls().filter((u) => u.startsWith("/api/exports/")).map((u) => u.split("?")[0]);
    expect(requested).toEqual(["/api/exports/exposure/", "/api/exports/inventory/", "/api/exports/units/"]);
    expect(requested.some((u) => u.includes("sales"))).toBe(false);
    expect(api.urls().some((u) => u.startsWith("/api/sales-desk/") || u.startsWith("/api/sales/"))).toBe(false);
  });

  it("the Viewer's whole Units tab and dashboard together never reach the sales export or the Sales Desk", async () => {
    const api = mockApi(unitsRoutes("viewer", allExports));
    renderApp(`/estates/${estate.id}?view=units`);
    await screen.findByRole("table", { name: `Units in ${estate.name}` });
    await userEvent.click(screen.getByRole("button", { name: "Download units CSV" }));
    await screen.findByText(/^Downloaded /);
    expect(api.urls().some((u) => u.includes("/exports/sales") || u.startsWith("/api/sales-desk/"))).toBe(false);
  });

  it("opening the Sales page directly shows the forbidden page, no export control, and calls neither the Sales Desk nor the sales export", async () => {
    const api = mockApi(salesRoutes("viewer", allExports));
    renderApp("/sales");
    await screen.findByRole("heading", { name: "You do not have access to this page" });
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument();
    expect(api.urls().some((u) => u.startsWith("/api/sales-desk/") || u.includes("/exports/sales"))).toBe(false);
  });
});
