import { describe, expect, it } from "vitest";
import {
  SALE_KINDS, describeUnit, inventoryPayload, isLinkedHouse, linkedPlot, saleChoices,
} from "./saleUnits.js";
import { unitBoard } from "../test/unitFixtures.js";

const units = unitBoard().units;
const ids = (list) => list.map((u) => u.id);

describe("which units a sale may offer", () => {
  it("offers a unit on its own only when the board says available, and never a linked house", () => {
    const c = saleChoices(units, "unit");
    expect(ids(c.offered)).toEqual([301, 304, 305]);             // not 302 / 306 (sold); not 303 (a linked house)
    expect(ids(c.blocked)).toEqual([303]);                        // shown with its reason, never a choice
    expect(c.notOffered).toBe(2);
  });

  it("offers a package only for an available house that is linked to a plot", () => {
    const c = saleChoices(units, "package");
    expect(ids(c.offered)).toEqual([303]);
    expect(c.blocked).toEqual([]);
    expect(c.notOffered).toBe(5);
  });

  it("never infers availability: a unit without a status is not offered", () => {
    const noStatus = [{ id: 1, identifier: "X-1", category: "shop", underlying_plot: null }];
    expect(saleChoices(noStatus, "unit").offered).toEqual([]);
    expect(saleChoices(undefined, "unit")).toEqual({ offered: [], blocked: [], notOffered: 0 });
  });

  it("sorts by identifier naturally", () => {
    const rows = [
      { id: 1, identifier: "U-10", category: "shop", status: "available", underlying_plot: null },
      { id: 2, identifier: "U-2", category: "shop", status: "available", underlying_plot: null },
    ];
    expect(saleChoices(rows, "unit").offered.map((u) => u.identifier)).toEqual(["U-2", "U-10"]);
  });

  it("knows a linked house", () => {
    expect(units.filter(isLinkedHouse).map((u) => u.id)).toEqual([303]);
  });
});

describe("describing and requesting", () => {
  it("describes a unit from what the board carries", () => {
    expect(describeUnit(units[0])).toBe("Apartment · Block A · Floor 1 · 2 bed");
    expect(describeUnit({ category: "office", block: "", floor: null, bedrooms: null })).toBe("Office");
  });

  it("finds a house's plot in the plot board by id", () => {
    const plots = [{ id: 101, plot_number: "A-1" }, { id: 102, plot_number: "A-2" }];
    expect(linkedPlot(units.find((u) => u.id === 303), plots)).toEqual({ id: 101, plot_number: "A-1" });
    expect(linkedPlot(units.find((u) => u.id === 303), [])).toBeNull();
    expect(linkedPlot(units.find((u) => u.id === 304), plots)).toBeNull();
  });

  it("keeps a plot sale's request exactly as it always was, with no sale_type", () => {
    expect(inventoryPayload("plot", { estate: "5", plotNumber: " A-1 " })).toEqual({ estate: 5, plot_number: "A-1" });
  });

  it("names the kind for a unit sale and sends no plot", () => {
    expect(inventoryPayload("unit", { estate: "5", unitId: "301", plotNumber: "A-1" })).toEqual({ sale_type: "unit", estate: 5, unit: 301 });
  });

  it("sends a package as one request naming the house and its plot", () => {
    expect(inventoryPayload("package", { estate: "5", unitId: "303", packagePlotNumber: "A-1" }))
      .toEqual({ sale_type: "package", estate: 5, unit: 303, plot_number: "A-1" });
  });

  it("has the three kinds, plot first", () => {
    expect(SALE_KINDS.map((k) => k.value)).toEqual(["plot", "unit", "package"]);
  });
});
