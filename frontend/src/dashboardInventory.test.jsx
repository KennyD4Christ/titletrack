import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { baseRoutes, json, mockApi, renderApp } from "./test/helpers.jsx";

import mdOn from "./test/fixtures/dashboard_inventory_md.json";
import viewerOn from "./test/fixtures/dashboard_inventory_viewer.json";
import mdOff from "./test/fixtures/dashboard_inventory_md_gate_off.json";

// The heading "Inventory" is also shown while loading, so wait for the loaded content before taking the card.
const section = async () => (await screen.findByRole("heading", { name: "Plots" })).closest("section");
const inventoryCalls = (api) => api.urls().filter((u) => u.includes("/api/dashboard/inventory/"));
const home = (role, inventory) => mockApi(baseRoutes(role, { "GET /api/dashboard/inventory/": inventory }));

describe("inventory summary, units on", () => {
  it("shows plots and property units in separate blocks, never one combined total", async () => {
    home("md", mdOn);
    renderApp("/");
    const card = within(await section());
    const plots = within(card.getByRole("heading", { name: "Plots" }).parentElement);
    const units = within(card.getByRole("heading", { name: "Property units" }).parentElement);
    for (const [label, value] of [["Total", "370"], ["Available", "298"], ["Sold", "72"], ["Part paid", "32"], ["Fully paid", "40"]]) {
      expect(plots.getByText(label).nextSibling).toHaveTextContent(value);
    }
    for (const [label, value] of [["Total", "30"], ["Available", "20"], ["Sold", "10"], ["Part paid", "6"], ["Fully paid", "4"]]) {
      expect(units.getByText(label).nextSibling).toHaveTextContent(value);
    }
    expect(card.queryByText("400")).not.toBeInTheDocument();           // 370 + 30: nothing adds the two
    expect(card.queryByText(/combined|grand total|all inventory/i)).not.toBeInTheDocument();
  });

  it("shows the unit categories with the backend's labels, and the linked and unlinked houses", async () => {
    home("md", mdOn);
    renderApp("/");
    const card = within(await section());
    const table = card.getByRole("table", { name: "Property units by category" });
    expect(within(table).getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("cell")[0].textContent))
      .toEqual(["Apartment", "Detached house", "Terraced house", "Shop", "Office"]);
    const apartment = within(table).getByText("Apartment").closest("tr");
    expect(within(apartment).getAllByRole("cell").map((c) => c.textContent)).toEqual(["Apartment", "14", "9", "5", "3", "2"]);
    expect(card.getByText("Houses: 6 linked to a plot, 4 not linked.")).toBeInTheDocument();
  });

  it("mentions package sales once, as sales, not as a third kind of inventory", async () => {
    home("md", mdOn);
    renderApp("/");
    const card = within(await section());
    expect(card.getByText(/2 package sales \(a house sold together with its plot\)\. Each is one sale: it counts once in Plots sold and once in Property units sold\./)).toBeInTheDocument();
    expect(card.queryByRole("heading", { name: /package/i })).not.toBeInTheDocument();
  });

  it("lists each estate with plots and units counted apart", async () => {
    home("md", mdOn);
    renderApp("/");
    const table = within(await section()).getByRole("table", { name: "Inventory by estate" });
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Estate", "Plots available", "Plots sold", "Units available", "Units sold"]);
    const row = within(table).getByText("Green Valley Estate").closest("tr");
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["Green Valley Estate", "90", "30", "9", "5"]);
  });

  it("is on the manager's home too", async () => {
    home("manager", mdOn);
    renderApp("/");
    expect(within(await section()).getByRole("heading", { name: "Property units" })).toBeInTheDocument();
  });
});

describe("inventory summary, units off", () => {
  it("shows the plots and no property-unit block, category table or package note", async () => {
    home("md", mdOff);
    renderApp("/");
    const card = within(await section());
    expect(card.getByRole("heading", { name: "Plots" })).toBeInTheDocument();
    expect(card.queryByRole("heading", { name: "Property units" })).not.toBeInTheDocument();
    expect(card.queryByRole("table", { name: "Property units by category" })).not.toBeInTheDocument();
    expect(card.queryByText(/package sale/i)).not.toBeInTheDocument();
    const table = card.getByRole("table", { name: "Inventory by estate" });
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Estate", "Plots available", "Plots sold"]);
  });
});

describe("inventory summary and permissions", () => {
  it("shows the viewer counts without the part-paid and fully-paid split", async () => {
    home("viewer", viewerOn);
    renderApp("/");
    const card = within(await section());
    expect(card.getAllByText("Available", { selector: "dt" })).toHaveLength(2);          // plots and units
    expect(card.queryByText(/Part paid|Fully paid/)).not.toBeInTheDocument();
    expect(card.queryByRole("columnheader", { name: /paid/i })).not.toBeInTheDocument();
  });

  it("is not asked for by the roles that cannot see the company-wide dashboard", async () => {
    for (const role of ["staff", "sales"]) {
      const api = home(role, mdOn);
      const { unmount } = renderApp("/");
      await screen.findByRole("heading", { name: /Welcome/ });
      expect(inventoryCalls(api)).toHaveLength(0);
      expect(screen.queryByRole("heading", { name: "Inventory" })).not.toBeInTheDocument();
      unmount();
    }
  });
});

describe("inventory summary failure", () => {
  it("shows its own error with a retry and leaves the rest of the home page working", async () => {
    let attempts = 0;
    mockApi(baseRoutes("md", { "GET /api/dashboard/inventory/": () => (attempts++ === 0 ? json({ detail: "boom" }, 500) : mdOn) }));
    renderApp("/");
    expect(await screen.findByRole("heading", { name: "What needs attention" })).toBeInTheDocument();
    const card = within((await screen.findByRole("heading", { name: "Inventory" })).closest("section"));
    await userEvent.click(await card.findByRole("button", { name: /try again|retry/i }));
    await waitFor(() => expect(within(screen.getByRole("heading", { name: "Inventory" }).closest("section")).getByRole("heading", { name: "Property units" })).toBeInTheDocument());
  });
});
