import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { baseRoutes, fixtures, json, mockApi, renderApp } from "./test/helpers.jsx";
import { dashMoney, share } from "./components/dashboard/dashFormat.js";
import { days, formatDate, formatNumber } from "./utils/format.js";

import mdOn from "./test/fixtures/dashboard_inventory_md.json";
import mdOff from "./test/fixtures/dashboard_inventory_md_gate_off.json";
import viewerOn from "./test/fixtures/dashboard_inventory_viewer.json";

const card = (name) => screen.getByRole("heading", { name }).closest("section");
const rowOf = (name) => screen.getByRole("link", { name }).closest("tr");
const cells = (row) => within(row).getAllByRole("cell").map((c) => c.textContent);

/** Wait until the whole executive home, including the separately loaded inventory, is on screen. */
const ready = async () => {
  await screen.findByRole("heading", { name: "What needs attention" });
  await screen.findByRole("heading", { name: "Plots" });
};

describe("dashboard formatting helpers", () => {
  it("writes the exact amount in full, with the naira sign and thousands separators", () => {
    expect(dashMoney("2161920000.00")).toBe("₦2,161,920,000");
    expect(dashMoney(86000000)).toBe("₦86,000,000");
    expect(dashMoney("60000000")).toBe("₦60,000,000");
    expect(dashMoney(0)).toBe("₦0");
    expect(dashMoney(null)).toBe("₦0");
  });
  it("keeps kobo instead of rounding them away, and never abbreviates", () => {
    expect(dashMoney("1250.50")).toBe("₦1,250.50");
    expect(dashMoney("5565000000.00")).not.toMatch(/bn|m$|k$/);
  });
  it("turns a count into a bar width only, clamped to 0-100", () => {
    expect(share(40, 370)).toBeCloseTo(10.81, 1);
    expect(share(5, 0)).toBe(0);
    expect(share(0, 10)).toBe(0);
    expect(share(20, 10)).toBe(100);
  });
});

describe.each(["md", "viewer"])("executive home for %s", (role) => {
  const data = fixtures.home[role];
  const setup = async () => {
    mockApi(baseRoutes(role));
    renderApp("/");
    await ready();
  };

  it("lays the sections out in the agreed order", async () => {
    await setup();
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
      "Collected, but documents still owed", "What needs attention", "Inventory snapshot", "Oldest cases",
      "How long documents have been outstanding", "Why things are stuck", "By document", "Inventory", "By estate",
    ]);
  });

  it("still shows every exposure figure, in full", async () => {
    await setup();
    const exposure = within(card("Collected, but documents still owed"));
    expect(exposure.getByText(dashMoney(data.exposure.amount))).toBeInTheDocument();
    expect(exposure.getByText(`across ${data.exposure.buyers} buyers`)).toBeInTheDocument();
    expect(exposure.getByText(days(Math.round(data.exposure.average_wait_days)))).toBeInTheDocument();
    expect(exposure.getByText(`${formatNumber(data.exposure.fully_paid_buyers)} (${dashMoney(data.exposure.fully_paid_amount)})`)).toBeInTheDocument();
    expect(exposure.getByRole("button", { name: "Download CSV" })).toBeInTheDocument();
  });

  it("still shows every attention count, linked to the same lists, and says the counts can overlap", async () => {
    await setup();
    const panel = within(card("What needs attention"));
    const tile = (label) => panel.getByText(label).closest("a");
    const expected = [
      ["Overdue", "overdue", "/obligations?overdue=1"], ["Due this week", "due_soon", "/obligations?due_within=7"],
      ["Not updated in 14+ days", "stale", "/obligations?stale=1"], ["Waiting on others", "awaiting_external", "/obligations?status=awaiting_external"],
      ["Need an owner or next action", "incomplete", "/obligations?incomplete=1"], ["All open", "open", "/obligations?open=1"],
    ];
    for (const [label, key, href] of expected) {
      expect(tile(label)).toHaveTextContent(String(data.attention[key]));
      expect(tile(label)).toHaveAttribute("href", href);
    }
    expect(panel.getByText(/can overlap/)).toBeInTheDocument();
    expect(panel.queryByText(/must not be added together/)).not.toBeInTheDocument();   // that sentence stays the document footnote's alone
  });

  it("keeps the ageing counts, the delay reasons and the per-document footnote", async () => {
    await setup();
    const ageing = within(screen.getByRole("list", { name: "Ageing" }));
    for (const value of Object.values(data.ageing)) expect(ageing.getAllByText(String(value)).length).toBeGreaterThan(0);
    const reasons = within(screen.getByRole("list", { name: "Delay reasons" }));
    for (const r of data.delay_reasons) {
      const item = reasons.getByText(r.reason).closest("li");
      expect(item).toHaveTextContent(String(r.count));
    }
    expect(screen.getAllByText(/must not be added together/)).toHaveLength(1);
    expect(screen.getByText("The same buyer can be waiting on several documents, so these amounts overlap and must not be added together.")).toBeInTheDocument();
  });

  it("keeps every By estate and By document figure, with the exact amounts", async () => {
    await setup();
    for (const r of data.by_estate) {
      expect(cells(rowOf(r.estate))).toEqual([r.estate, dashMoney(r.amount), String(r.buyers), String(r.open_obligations), String(r.overdue), days(r.oldest_days)]);
    }
    for (const r of data.by_type) {
      expect(cells(rowOf(r.type))).toEqual([r.type, String(r.open), String(r.overdue), String(r.buyers), dashMoney(r.amount), days(r.oldest_days)]);
    }
    expect(within(card("By estate")).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Estate", "Money collected", "Buyers", "Open", "Overdue", "Oldest"]);
    expect(within(card("By document")).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Document", "Open", "Overdue", "Buyers waiting", "Money attached", "Oldest"]);
  });

  it("writes the table amounts in full, never abbreviated (checked against literal values, not the formatter)", async () => {
    await setup();
    const literal = { md: { estate: "₦2,161,920,000", type: "₦4,891,250,000" } }[role];
    if (literal) {
      expect(within(rowOf(data.by_estate[0].estate)).getByText(literal.estate)).toBeInTheDocument();
      expect(within(rowOf(data.by_type[0].type)).getByText(literal.type)).toBeInTheDocument();
    }
    for (const name of ["By estate", "By document"]) expect(card(name).textContent).not.toMatch(/₦[\d.,]+\s?(bn|m|k)\b/);
  });

  it("shows the overdue share beside each overdue count as a bar with no text of its own", async () => {
    await setup();
    const r = data.by_estate[0];
    const row = rowOf(r.estate);
    const meter = row.querySelector(".dash-meter");
    expect(meter).toHaveAttribute("aria-hidden", "true");
    expect(meter.textContent).toBe("");
    expect(parseFloat(meter.firstChild.style.width)).toBeCloseTo((r.overdue / r.open_obligations) * 100, 3);
    expect(within(row).getByRole("link", { name: String(r.overdue) })).toHaveAttribute("href", `/obligations?estate=${r.estate_id}&overdue=1`);
  });

  it("shows the oldest cases with when they were last updated and the next action", async () => {
    await setup();
    expect(within(card("Oldest cases")).getAllByRole("columnheader").map((h) => h.textContent))
      .toEqual(["Buyer", "Document", "Waiting", "Status", "Owner", "Last updated", "Next action"]);
    for (const r of data.oldest) {
      const row = screen.getAllByRole("link", { name: r.buyer_name }).map((a) => a.closest("tr")).find((tr) => tr.querySelector(`a[href="/obligations/${r.id}"]`));
      expect(row).toBeTruthy();
      const text = cells(row);
      expect(text[1]).toBe(r.type_name);
      expect(text[5]).toBe(r.last_updated_at ? formatDate(r.last_updated_at) : "—");
      expect(text[6]).toBe(r.next_action || "—");
    }
  });

  it("offers section jump buttons", async () => {
    await setup();
    const nav = within(screen.getByRole("navigation", { name: "Dashboard sections" }));
    expect(nav.getAllByRole("button").map((b) => b.textContent)).toEqual(["Overview", "Oldest cases", "Documents", "Inventory", "Estates"]);
  });
});

describe("executive home details", () => {
  it("mentions cancelled sales only when there are some", async () => {
    mockApi(baseRoutes("md", { "GET /api/dashboard/home/": { ...fixtures.home.md, cancelled_last_30_days: 3 } }));
    renderApp("/");
    await ready();
    expect(screen.getByText(/3 sales cancelled in the last 30 days/)).toBeInTheDocument();
  });

  it("shows an oldest case with no update date or next action as dashes", async () => {
    const oldest = [{ ...fixtures.home.md.oldest[0], last_updated_at: null, next_action: "" }];
    mockApi(baseRoutes("md", { "GET /api/dashboard/home/": { ...fixtures.home.md, oldest } }));
    renderApp("/");
    await ready();
    const text = cells(rowOf(oldest[0].buyer_name));
    expect(text.slice(5)).toEqual(["—", "—"]);
  });

  describe("section buttons", () => {
    afterEach(() => { delete Element.prototype.scrollIntoView; });
    it("scroll to the section and move focus there, without touching the route", async () => {
      const scroll = vi.fn();
      Element.prototype.scrollIntoView = scroll;
      mockApi(baseRoutes("md"));
      renderApp("/");
      await ready();
      await userEvent.click(screen.getByRole("button", { name: "Estates" }));
      expect(scroll).toHaveBeenCalledTimes(1);
      expect(scroll.mock.contexts[0].id).toBe("dash-estates");
      expect(document.activeElement.id).toBe("dash-estates");
      expect(screen.getByRole("heading", { name: "Welcome, Folake" })).toBeInTheDocument();
    });
  });
});

describe("inventory snapshot", () => {
  const blocks = () => [...card("Inventory snapshot").querySelectorAll(".dash-snap-block")].map((b) => b.textContent);
  const snapshot = async () => { await screen.findByRole("heading", { name: "Inventory snapshot" }); await screen.findByRole("heading", { name: "Plots" }); };

  it("shows plots and property units apart, never one combined total, when the unit feature is on", async () => {
    mockApi(baseRoutes("md", { "GET /api/dashboard/inventory/": mdOn }));
    renderApp("/");
    await snapshot();
    expect(blocks()).toEqual([
      "Plots370 in totalFully paid40Part paid32Available298",
      "Property units30 in totalFully paid4Part paid6Available20",
    ]);
    expect(card("Inventory snapshot")).not.toHaveTextContent("400");
  });

  it("draws each part of the bar as its count out of the total", async () => {
    mockApi(baseRoutes("md", { "GET /api/dashboard/inventory/": mdOn }));
    renderApp("/");
    await snapshot();
    const widths = [...card("Inventory snapshot").querySelector(".dash-snap-block").querySelectorAll(".dash-seg-part")].map((p) => parseFloat(p.style.width));
    expect(widths[0]).toBeCloseTo((40 / 370) * 100, 3);
    expect(widths[1]).toBeCloseTo((32 / 370) * 100, 3);
    expect(widths[2]).toBeCloseTo((298 / 370) * 100, 3);
  });

  it("shows plots only, with no property-unit block, while the unit feature is off", async () => {
    mockApi(baseRoutes("md", { "GET /api/dashboard/inventory/": mdOff }));
    renderApp("/");
    await snapshot();
    expect(blocks()).toHaveLength(1);
    expect(blocks()[0]).toMatch(/^Plots/);
    expect(card("Inventory snapshot")).not.toHaveTextContent(/Property units/);
  });

  it("shows the Viewer sold and available only, because the API sends no part-paid or fully-paid split", async () => {
    mockApi(baseRoutes("viewer", { "GET /api/dashboard/inventory/": viewerOn }));
    renderApp("/");
    await snapshot();
    const text = card("Inventory snapshot").textContent;
    expect(text).not.toMatch(/Part paid|Fully paid/);
    expect(blocks()[0]).toBe(`Plots${viewerOn.plots.total} in totalSold${viewerOn.plots.sold}Available${viewerOn.plots.available}`);
  });

  it("does not ask the API for inventory a second time", async () => {
    const api = mockApi(baseRoutes("md", { "GET /api/dashboard/inventory/": mdOn }));
    renderApp("/");
    await snapshot();
    expect(api.urls().filter((u) => u.includes("/api/dashboard/inventory/"))).toHaveLength(1);
  });

  it("stays out of the way when inventory fails; the detailed section carries the error and the retry", async () => {
    mockApi(baseRoutes("md", { "GET /api/dashboard/inventory/": () => json({ detail: "boom" }, 500) }));
    renderApp("/");
    await screen.findByRole("heading", { name: "What needs attention" });
    const detail = within((await screen.findByRole("heading", { name: "Inventory" })).closest("section"));
    expect(await detail.findByRole("button", { name: /try again|retry/i })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Inventory snapshot" })).not.toBeInTheDocument();
  });
});

describe("homes that keep their own layout", () => {
  it("gives the Manager none of the new executive pieces", async () => {
    mockApi(baseRoutes("manager", { "GET /api/dashboard/inventory/": mdOn }));
    renderApp("/");
    await screen.findByRole("heading", { name: "Property units" });
    expect(screen.queryByRole("heading", { name: "Inventory snapshot" })).not.toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Dashboard sections" })).not.toBeInTheDocument();
    expect(document.querySelector("[class*='dash-']")).toBeNull();
  });

  it.each(["staff", "sales"])("gives %s none of the new executive pieces", async (role) => {
    mockApi(baseRoutes(role));
    renderApp("/");
    await screen.findByRole("heading", { name: /Welcome/ });
    expect(document.querySelector("[class*='dash-']")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Inventory snapshot" })).not.toBeInTheDocument();
  });
});
