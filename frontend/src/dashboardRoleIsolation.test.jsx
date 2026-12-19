import { describe, expect, it } from "vitest";
import { screen } from "@testing-library/react";
import { baseRoutes, mockApi, renderApp } from "./test/helpers.jsx";
import mdOn from "./test/fixtures/dashboard_inventory_md.json";

// The dashboard redesign is for the Managing Director (and the Viewer, who shares that layout). These tests pin the exact
// markup the Manager, Staff and Sales homes produce, so any change to them (a new class name, a moved element) fails here.
// The snapshot files were generated from the code as it stood BEFORE the redesign. The page header (greeting and date) is
// left out: it is not part of the dashboard body and its date text depends on the machine's locale data.
const body = (container) => {
  const main = container.querySelector("main").cloneNode(true);
  main.querySelector(".page-header")?.remove();
  return main.innerHTML.replace(/></g, ">\n<") + "\n";
};

describe("homes the redesign must leave unchanged", () => {
  it("Manager home, unit feature off", async () => {
    mockApi(baseRoutes("manager"));
    const { container } = renderApp("/");
    await screen.findByRole("heading", { name: "Who holds the ball" });
    await screen.findByRole("heading", { name: "Plots" });
    await expect(body(container)).toMatchFileSnapshot("./__snapshots__/roleIsolation/manager_units_off.html");
  });

  it("Manager home, unit feature on", async () => {
    mockApi(baseRoutes("manager", { "GET /api/dashboard/inventory/": mdOn }));
    const { container } = renderApp("/");
    await screen.findByRole("heading", { name: "Who holds the ball" });
    await screen.findByRole("heading", { name: "Property units" });
    await expect(body(container)).toMatchFileSnapshot("./__snapshots__/roleIsolation/manager_units_on.html");
  });

  it("Staff home", async () => {
    mockApi(baseRoutes("staff"));
    const { container } = renderApp("/");
    await screen.findByRole("heading", { name: "Your work" });
    await expect(body(container)).toMatchFileSnapshot("./__snapshots__/roleIsolation/staff.html");
  });

  it("Sales home", async () => {
    mockApi(baseRoutes("sales"));
    const { container } = renderApp("/");
    await screen.findByRole("heading", { name: "Find a buyer's document status" });
    await expect(body(container)).toMatchFileSnapshot("./__snapshots__/roleIsolation/sales.html");
  });
});
