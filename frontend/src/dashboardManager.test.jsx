import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { baseRoutes, fixtures, json, mockApi, renderApp } from "./test/helpers.jsx";
import { days, formatNaira, formatNumber } from "./utils/format.js";

import mdOn from "./test/fixtures/dashboard_inventory_md.json";
import mdOff from "./test/fixtures/dashboard_inventory_md_gate_off.json";

const data = fixtures.home.manager;
const card = (name) => screen.getByRole("heading", { name }).closest("section");
const cells = (row) => within(row).getAllByRole("cell").map((c) => c.textContent);
const rowWith = (table, text) => within(table).getAllByRole("row").find((r) => r.textContent.startsWith(text));

/** Wait until the whole Manager home, including the separately loaded inventory, is on screen. */
const ready = async () => {
  await screen.findByRole("heading", { name: "Who holds the ball" });
  await screen.findByRole("heading", { name: "Plots" });
};
const setup = async (inventory = mdOff) => {
  mockApi(baseRoutes("manager", { "GET /api/dashboard/inventory/": inventory }));
  renderApp("/");
  await ready();
};

describe("Manager home: structure", () => {
  it("lays the sections out as overview, workload, ageing, inventory, oldest cases", async () => {
    await setup();
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
      "What needs attention", "Collected, but documents still owed", "Who holds the ball",
      "How long documents have been outstanding", "Inventory", "Oldest cases",
    ]);
  });
});

describe("Manager home: attention", () => {
  it("shows all six categories with their counts and the same filters as before", async () => {
    await setup();
    const panel = within(card("What needs attention"));
    const expected = [
      ["Overdue", "overdue", "/obligations?overdue=1"], ["Due this week", "due_soon", "/obligations?due_within=7"],
      ["Not updated in 14+ days", "stale", "/obligations?stale=1"], ["Waiting on others", "awaiting_external", "/obligations?status=awaiting_external"],
      ["Need an owner or next action", "incomplete", "/obligations?incomplete=1"], ["All open", "open", "/obligations?open=1"],
    ];
    expect(panel.getAllByRole("link")).toHaveLength(6);
    for (const [label, key, href] of expected) {
      const tile = panel.getByText(label).closest("a");
      expect(tile).toHaveTextContent(String(data.attention[key]));
      expect(tile).toHaveAttribute("href", href);
    }
  });

  it("gives overdue the lead tile and colours a non-zero warning tone", async () => {
    await setup();
    const panel = within(card("What needs attention"));
    expect(panel.getByText("Overdue").closest("a")).toHaveClass("is-lead");
    expect(panel.getByText("Due this week").closest("a")).toHaveClass("tone-warn");
    expect(panel.getByText("All open").closest("a")).not.toHaveClass("tone-warn");
  });
});

describe("Manager home: exposure", () => {
  it("shows the exposure figure and its supporting values, formatted as it always was", async () => {
    await setup();
    const exposure = within(card("Collected, but documents still owed"));
    expect(exposure.getByText(formatNaira(data.exposure.amount))).toBeInTheDocument();
    expect(exposure.getByText(`across ${data.exposure.buyers} buyers`)).toBeInTheDocument();
    expect(exposure.getByText(days(Math.round(data.exposure.average_wait_days)))).toBeInTheDocument();
    expect(exposure.getByText(`${formatNumber(data.exposure.fully_paid_buyers)} (${formatNaira(data.exposure.fully_paid_amount)})`)).toBeInTheDocument();
    expect(exposure.getByRole("button", { name: "Download CSV" })).toBeInTheDocument();
  });
});

describe("Manager home: workload", () => {
  it("shows every department row with all five counts, in the same columns", async () => {
    await setup();
    const workload = card("Who holds the ball");
    const [department] = within(workload).getAllByRole("table");
    expect(within(department).getAllByRole("columnheader").map((h) => h.textContent))
      .toEqual(["Department", "Open", "Overdue", "Not updated", "Waiting on others", "No owner"]);
    for (const d of data.workload.by_department) {
      expect(cells(rowWith(department, d.department))).toEqual([d.department, String(d.open), String(d.overdue), String(d.stale), String(d.awaiting_external), String(d.unowned)]);
    }
  });

  it("shows every person with their departments and counts, and links each to their open work", async () => {
    await setup();
    const [, person] = within(card("Who holds the ball")).getAllByRole("table");
    expect(within(person).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Person", "Departments", "Open", "Overdue", "Not updated"]);
    for (const o of data.workload.by_owner) {
      const row = rowWith(person, o.owner);
      expect(cells(row)).toEqual([o.owner, o.departments.join(", "), String(o.open), String(o.overdue), String(o.stale)]);
      expect(within(row).getByRole("link", { name: o.owner })).toHaveAttribute("href", `/obligations?owner=${o.owner_id}&open=1`);
    }
  });

  it("makes overdue and no-owner counts stand out, and quiets zeros, without changing a number", async () => {
    const workload = {
      by_department: [{ department: "Legal", open: 5, overdue: 2, stale: 0, awaiting_external: 0, unowned: 3 }, { department: "Survey", open: 4, overdue: 0, stale: 1, awaiting_external: 1, unowned: 0 }],
      by_owner: data.workload.by_owner,
    };
    mockApi(baseRoutes("manager", { "GET /api/dashboard/home/": { ...data, workload } }));
    renderApp("/");
    await ready();
    const [department] = within(card("Who holds the ball")).getAllByRole("table");
    const legal = within(rowWith(department, "Legal")).getAllByRole("cell");
    expect(legal[2]).toHaveClass("is-danger");       // overdue 2
    expect(legal[5]).toHaveClass("is-warn");         // no owner 3
    expect(legal[3]).toHaveClass("is-zero");         // not updated 0
    expect(legal.map((c) => c.textContent)).toEqual(["Legal", "5", "2", "0", "0", "3"]);
    const survey = within(rowWith(department, "Survey")).getAllByRole("cell");
    expect(survey[2]).toHaveClass("is-zero");        // overdue 0 is not coloured red
    expect(survey[2]).not.toHaveClass("is-danger");
  });

  it("leaves out the By person table when there are no owners, as before", async () => {
    mockApi(baseRoutes("manager", { "GET /api/dashboard/home/": { ...data, workload: { ...data.workload, by_owner: [] } } }));
    renderApp("/");
    await ready();
    expect(within(card("Who holds the ball")).getAllByRole("table")).toHaveLength(1);
    expect(screen.queryByRole("heading", { name: "By person" })).not.toBeInTheDocument();
  });
});

describe("Manager home: ageing", () => {
  it("shows all four exact counts, each linked to the same filter, beside a bar with no text of its own", async () => {
    await setup();
    const list = within(screen.getByRole("list", { name: "Ageing" }));
    const expected = [
      ["0–30 days", data.ageing.d0_30, "/obligations?age_max=30"], ["31–60 days", data.ageing.d31_60, "/obligations?age_min=31&age_max=60"],
      ["61–90 days", data.ageing.d61_90, "/obligations?age_min=61&age_max=90"], ["Over 90 days", data.ageing.d90_plus, "/obligations?age_min=91"],
    ];
    expect(list.getAllByRole("link")).toHaveLength(4);
    for (const [label, value, href] of expected) {
      const item = list.getByRole("link", { name: label }).closest("li");
      expect(item).toHaveTextContent(String(value));
      expect(list.getByRole("link", { name: label })).toHaveAttribute("href", href);
    }
    const bar = card("How long documents have been outstanding").querySelector(".mgr-seg");
    expect(bar).toHaveAttribute("aria-hidden", "true");
    expect(bar.textContent).toBe("");
    const total = Object.values(data.ageing).reduce((a, b) => a + b, 0);
    const widths = [...bar.querySelectorAll(".mgr-seg-part")].map((p) => parseFloat(p.style.width));
    expect(widths[0]).toBeCloseTo((data.ageing.d0_30 / total) * 100, 3);
  });
});

describe("Manager home: inventory", () => {
  it("shows plots and property units as separate blocks, never one combined total, when the unit feature is on", async () => {
    await setup(mdOn);
    const inventory = within(card("Inventory"));
    const plots = within(screen.getByRole("heading", { name: "Plots" }).parentElement);
    const units = within(screen.getByRole("heading", { name: "Property units" }).parentElement);
    expect(plots.getByText("Total").nextSibling).toHaveTextContent(String(formatNumber(mdOn.plots.total)));
    expect(units.getByText("Total").nextSibling).toHaveTextContent(String(formatNumber(mdOn.units.total)));
    expect(inventory.queryByText(String(mdOn.plots.total + mdOn.units.total))).not.toBeInTheDocument();
    expect(inventory.getByText("Inventory by estate", { selector: "caption" })).toBeInTheDocument();
    expect(inventory.getByText("Property units by category", { selector: "caption" })).toBeInTheDocument();
    expect(inventory.getByRole("button", { name: "Download inventory CSV" })).toBeInTheDocument();
    expect(inventory.getByRole("button", { name: "Download units CSV" })).toBeInTheDocument();
  });

  it("keeps the part-paid and fully-paid counts, the house line and the package-sale explanation when supplied", async () => {
    await setup(mdOn);
    const inventory = within(card("Inventory"));
    const plots = within(screen.getByRole("heading", { name: "Plots" }).parentElement);
    expect(plots.getByText("Part paid").nextSibling).toHaveTextContent(String(mdOn.plots.part_paid));
    expect(plots.getByText("Fully paid").nextSibling).toHaveTextContent(String(mdOn.plots.fully_paid));
    if (mdOn.units.houses.total > 0) expect(inventory.getByText(/Houses: \d+ linked to a plot/)).toBeInTheDocument();
    if (mdOn.units.packages_sold > 0) expect(inventory.getByText(/Each is one sale: it counts once in Plots sold and once in Property units sold/)).toBeInTheDocument();
  });

  it("shows plots only, with no property-unit block or units download, while the unit feature is off", async () => {
    await setup(mdOff);
    const inventory = within(card("Inventory"));
    expect(screen.queryByRole("heading", { name: "Property units" })).not.toBeInTheDocument();
    expect(inventory.queryByRole("button", { name: "Download units CSV" })).not.toBeInTheDocument();
    expect(inventory.getByRole("button", { name: "Download inventory CSV" })).toBeInTheDocument();
    expect(inventory.queryByText("Property units by category", { selector: "caption" })).not.toBeInTheDocument();
  });

  it("uses the Manager's own presentation and never the executive one", async () => {
    await setup(mdOn);
    const section = card("Inventory");
    expect(section).toHaveClass("mgr-card");
    expect(section.querySelector("[class*='dash-']")).toBeNull();
    expect(section.querySelector(".card, .facts")).toBeNull();
  });

  it("shows a loading state first", async () => {
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    mockApi(baseRoutes("manager", { "GET /api/dashboard/inventory/": async () => { await gate; return mdOff; } }));
    renderApp("/");
    await screen.findByRole("heading", { name: "Who holds the ball" });
    expect(within(card("Inventory")).getByRole("status")).toHaveTextContent(/loading/i);
    release();
    await screen.findByRole("heading", { name: "Plots" });
  });

  it("shows its own error with a retry and leaves the rest of the home page working", async () => {
    let fail = true;
    mockApi(baseRoutes("manager", { "GET /api/dashboard/inventory/": () => (fail ? json({ detail: "boom" }, 500) : mdOff) }));
    renderApp("/");
    await screen.findByRole("heading", { name: "Who holds the ball" });
    const section = within((await screen.findByRole("heading", { name: "Inventory" })).closest("section"));
    const retry = await section.findByRole("button", { name: /try again|retry/i });
    expect(screen.getByRole("heading", { name: "What needs attention" })).toBeInTheDocument();
    fail = false;
    await userEvent.click(retry);
    await screen.findByRole("heading", { name: "Plots" });
  });
});

describe("Manager home: oldest cases", () => {
  it("shows the same five columns and every row, linked to its obligation", async () => {
    await setup();
    expect(within(card("Oldest cases")).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Buyer", "Document", "Waiting", "Status", "Owner"]);
    for (const r of data.oldest) {
      const link = screen.getAllByRole("link", { name: r.buyer_name }).find((a) => a.getAttribute("href") === `/obligations/${r.id}`);
      expect(link).toBeTruthy();
      const text = cells(link.closest("tr"));
      expect(text[1]).toBe(r.type_name);
      expect(text[2]).toContain(String(r.days_outstanding));
      expect(text[4]).toBe(r.owner_name || "Unassigned");
    }
  });

  it("marks overdue cases with a row marker and keeps the overdue badge", async () => {
    await setup();
    const overdue = data.oldest.find((r) => r.days_overdue > 0);
    const row = screen.getAllByRole("link", { name: overdue.buyer_name }).map((a) => a.closest("tr")).find((tr) => tr.querySelector(`a[href="/obligations/${overdue.id}"]`));
    expect(row).toHaveClass("is-overdue");
    expect(row).toHaveTextContent(`${overdue.days_overdue} days overdue`);
  });

  it("still shows a case with no owner as Unassigned, once on the page", async () => {
    await setup();
    expect(screen.getByText("Unassigned")).toBeInTheDocument();
  });
});

describe("Manager styling is isolated", () => {
  it("is scoped under .manager-dash and uses no executive class names", async () => {
    await setup(mdOn);
    const root = document.querySelector(".manager-dash");
    expect(root).not.toBeNull();
    expect(root.querySelector("[class*='dash-']")).toBeNull();
    expect(root.querySelector(".mgr-card")).not.toBeNull();
  });

  it.each(["md", "viewer"])("leaves the %s home with the executive layout and none of the Manager classes", async (role) => {
    mockApi(baseRoutes(role));
    renderApp("/");
    await screen.findByRole("heading", { name: "Inventory snapshot" });
    expect(document.querySelector(".manager-dash")).toBeNull();
    expect(document.querySelector("[class*='mgr-']")).toBeNull();
    expect(document.querySelector(".dash")).not.toBeNull();
  });

  it.each(["staff", "sales"])("leaves the %s home without any Manager class", async (role) => {
    mockApi(baseRoutes(role));
    renderApp("/");
    await screen.findByRole("heading", { name: /Welcome/ });
    expect(document.querySelector(".manager-dash")).toBeNull();
    expect(document.querySelector("[class*='mgr-']")).toBeNull();
  });

  it("keeps the Viewer's financial visibility: no part-paid or fully-paid split in its inventory", async () => {
    mockApi(baseRoutes("viewer"));
    renderApp("/");
    await screen.findByRole("heading", { name: "Plots" });
    const plots = within(screen.getByRole("heading", { name: "Plots" }).parentElement);
    expect(plots.queryByText("Part paid")).not.toBeInTheDocument();
    expect(plots.queryByText("Fully paid")).not.toBeInTheDocument();
  });
});
