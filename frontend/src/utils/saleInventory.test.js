import { describe, expect, it } from "vitest";
import {
  SALE_KIND_OPTIONS, freedByCancelling, hasPlot, hasUnit, isPackage, placeLine, reinstateCondition, saleTitle, unitLabel,
} from "./saleInventory.js";

const plotOnly = { estate_name: "Green Valley", plot_number: "A-1", sale_kind: "plot", unit: null, unit_identifier: null, unit_category: null, unit_category_label: null };
const unitOnly = { estate_name: "Green Valley", plot_number: null, sale_kind: "unit", unit: 41, unit_identifier: "APT-B2-04", unit_category: "apartment", unit_category_label: "Apartment" };
const pkg = { estate_name: "Green Valley", plot_number: "A-01", sale_kind: "package", unit: 12, unit_identifier: "HSE-01", unit_category: "detached_house", unit_category_label: "Detached house" };

describe("saleTitle", () => {
  it("keeps the plot-only wording exactly", () => {
    expect(saleTitle(plotOnly)).toBe("Plot A-1");
  });
  it("names a unit-only sale by its category label and identifier", () => {
    expect(saleTitle(unitOnly)).toBe("Apartment APT-B2-04");
  });
  it("names a package by its house and its plot", () => {
    expect(saleTitle(pkg)).toBe("Detached house HSE-01 · Plot A-01");
  });
  it("uses the backend's label wording as sent, not its own", () => {
    expect(saleTitle({ ...unitOnly, unit_category_label: "Semi-detached house" })).toBe("Semi-detached house APT-B2-04");
  });
  it("falls back to the identifier alone when the label is missing, and to 'Unit sale' with nothing to name", () => {
    expect(saleTitle({ ...unitOnly, unit_category_label: null })).toBe("APT-B2-04");
    expect(saleTitle({ plot_number: null })).toBe("Unit sale");
    expect(saleTitle({ plot_number: "", unit_identifier: "" })).toBe("Unit sale");
  });
});

describe("placeLine", () => {
  it("keeps 'Estate · A-1' for a plot sale", () => {
    expect(placeLine(plotOnly)).toBe("Green Valley · A-1");
  });
  it("names the unit, or the house and plot, after the estate", () => {
    expect(placeLine(unitOnly)).toBe("Green Valley · Apartment APT-B2-04");
    expect(placeLine(pkg)).toBe("Green Valley · Detached house HSE-01 · Plot A-01");
  });
  it("never prints a missing plot", () => {
    expect(placeLine({ estate_name: "Green Valley", plot_number: null })).toBe("Green Valley · Unit sale");
    expect(placeLine(unitOnly)).not.toMatch(/null|undefined/);
  });
});

describe("predicates and wording", () => {
  it("tells the three kinds apart from the identifiers", () => {
    expect([hasPlot(plotOnly), hasUnit(plotOnly), isPackage(plotOnly)]).toEqual([true, false, false]);
    expect([hasPlot(unitOnly), hasUnit(unitOnly), isPackage(unitOnly)]).toEqual([false, true, false]);
    expect([hasPlot(pkg), hasUnit(pkg), isPackage(pkg)]).toEqual([true, true, true]);
    expect(unitLabel(plotOnly)).toBeNull();
  });
  it("keeps the plot wording of the cancel and reinstate dialogs and varies it for units and packages", () => {
    expect(freedByCancelling(plotOnly)).toBe("the plot can be sold again");
    expect(freedByCancelling(unitOnly)).toBe("the unit can be sold again");
    expect(freedByCancelling(pkg)).toBe("the house and its plot can be sold again");
    expect(reinstateCondition(plotOnly)).toBe("the plot has not been sold again");
    expect(reinstateCondition(unitOnly)).toBe("the unit has not been sold again");
    expect(reinstateCondition(pkg)).toBe("neither the house nor its plot has been sold again");
  });
  it("offers exactly the backend's three sale kinds", () => {
    expect(SALE_KIND_OPTIONS.map((o) => o.value)).toEqual(["plot", "unit", "package"]);
  });
});
