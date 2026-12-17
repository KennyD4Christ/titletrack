import { describe, expect, it } from "vitest";
import {
  CATEGORIES, DETAIL_FIELDS, buildDetails, buildTyped, detailFields, filterUnits, isHouse, linkedPlotNumber, mergeUnits,
  sortUnits, summariseUnits, TYPED_FIELDS, visibleTypedFields,
} from "./units.js";
import { unitBoard, unitListRows } from "../test/unitFixtures.js";

const rows = unitBoard().units;

describe("categories and details", () => {
  it("knows the six categories, and that only the three houses can be linked", () => {
    expect(CATEGORIES).toEqual(["apartment", "detached_house", "semi_detached_house", "terraced_house", "shop", "office"]);
    expect(CATEGORIES.filter(isHouse)).toEqual(["detached_house", "semi_detached_house", "terraced_house"]);
  });

  it("has detail fields for every category, matching the keys the backend defines", () => {
    expect(Object.keys(DETAIL_FIELDS).sort()).toEqual([...CATEGORIES].sort());
    expect(detailFields("apartment").map((f) => f.key)).toEqual(["balcony", "parking_spaces", "view"]);
    expect(detailFields("detached_house").map((f) => f.key)).toEqual(["storeys", "boys_quarters", "garage_spaces"]);
    expect(detailFields("terraced_house").map((f) => f.key)).toEqual(["storeys", "shared_wall"]);
    expect(detailFields("shop").map((f) => f.key)).toEqual(["frontage_m", "ceiling_height_m", "power_supply"]);
    expect(detailFields("office").map((f) => f.key)).toEqual(["open_plan", "meeting_rooms", "lift_access"]);
    expect(detailFields("garage")).toEqual([]);
  });

  it("offers bedrooms and bathrooms for homes only, unless a value is already stored", () => {
    const names = (category, current) => visibleTypedFields(category, current).map((f) => f.name);
    expect(names("apartment")).toEqual(TYPED_FIELDS.map((f) => f.name));
    expect(names("shop")).toEqual(["block", "floor", "floor_area_sqm"]);
    expect(names("office", { bedrooms: 2 })).toEqual(["block", "floor", "bedrooms", "floor_area_sqm"]);
  });

  it("requires nothing: an empty form builds an empty request", () => {
    for (const category of CATEGORIES) {
      expect(buildDetails(category, {})).toEqual({ details: {}, errors: {} });
    }
    expect(buildTyped(TYPED_FIELDS, {})).toEqual({ values: {}, errors: {} });
  });
});

describe("buildDetails", () => {
  it("builds typed values and leaves blanks out", () => {
    const { details, errors } = buildDetails("apartment", { balcony: "true", parking_spaces: "2", view: "  Lagoon ", });
    expect(errors).toEqual({});
    expect(details).toEqual({ balcony: true, parking_spaces: 2, view: "Lagoon" });
    expect(buildDetails("apartment", { balcony: "false", parking_spaces: "", view: "" }).details).toEqual({ balcony: false });
  });

  it("reports what is plainly wrong and sends nothing for it", () => {
    const r = buildDetails("detached_house", { storeys: "11", garage_spaces: "1.5", boys_quarters: "" });
    expect(r.errors.storeys).toBe("Storeys must be at most 10.");
    expect(r.errors.garage_spaces).toBe("Garage spaces must be a whole number.");
    expect(r.details).toEqual({});
    expect(buildDetails("shop", { frontage_m: "x" }).errors.frontage_m).toBe("Frontage (m) must be a number.");
    expect(buildDetails("shop", { power_supply: "two-phase" }).errors.power_supply).toMatch(/must be one of/);
    expect(buildDetails("apartment", { view: "x".repeat(51) }).errors.view).toBe("View must be at most 50 characters.");
  });

  it("accepts decimals for number kinds and a choice", () => {
    expect(buildDetails("shop", { frontage_m: "4.5", ceiling_height_m: "3", power_supply: "three-phase" }).details)
      .toEqual({ frontage_m: 4.5, ceiling_height_m: 3, power_supply: "three-phase" });
  });
});

describe("buildTyped", () => {
  it("sends area as text and numbers as numbers", () => {
    expect(buildTyped(TYPED_FIELDS, { block: " B2 ", floor: "3", bedrooms: "2", bathrooms: "1", floor_area_sqm: "85.5" }).values)
      .toEqual({ block: "B2", floor: 3, bedrooms: 2, bathrooms: 1, floor_area_sqm: "85.5" });
  });

  it("clears an emptied field only when editing", () => {
    const form = { block: "", floor: "", bedrooms: "", bathrooms: "", floor_area_sqm: "" };
    expect(buildTyped(TYPED_FIELDS, form).values).toEqual({});
    expect(buildTyped(TYPED_FIELDS, form, { clearBlank: true }).values)
      .toEqual({ block: "", floor: null, bedrooms: null, bathrooms: null, floor_area_sqm: null });
  });

  it("reports out-of-range and malformed values", () => {
    const { errors } = buildTyped(TYPED_FIELDS, { floor: "1.5", bedrooms: "100", floor_area_sqm: "0" });
    expect(errors.floor).toBe("Floor must be a whole number.");
    expect(errors.bedrooms).toBe("Bedrooms must be between 0 and 99.");
    expect(errors.floor_area_sqm).toBe("Floor area must be greater than zero.");
    expect(buildTyped(TYPED_FIELDS, { floor_area_sqm: "1.234" }).errors.floor_area_sqm).toMatch(/two decimal places/);
  });
});

describe("the inventory", () => {
  const merged = mergeUnits(rows, unitListRows());

  it("sorts identifiers naturally", () => {
    expect(sortUnits([{ id: 1, identifier: "U-10" }, { id: 2, identifier: "U-2" }]).map((u) => u.identifier)).toEqual(["U-2", "U-10"]);
  });

  it("joins the board to the list by id, and keeps a row the list lacks", () => {
    expect(merged.find((u) => u.id === 301).detail.details).toEqual({ balcony: true, parking_spaces: 1 });
    expect(mergeUnits(rows, unitListRows().slice(1)).find((u) => u.id === 301).detail).toBeNull();
    expect(mergeUnits(rows, undefined).every((u) => u.detail === null)).toBe(true);
  });

  it("finds a linked plot's number from the list, else from the plot board", () => {
    const house = merged.find((u) => u.id === 303);
    expect(linkedPlotNumber(house, [])).toBe("A-1");
    expect(linkedPlotNumber({ ...house, detail: null }, [{ id: 101, plot_number: "A-1" }])).toBe("A-1");
    expect(linkedPlotNumber({ ...house, detail: null }, [])).toBeNull();
    expect(linkedPlotNumber(merged.find((u) => u.id === 304), [])).toBeNull();
  });

  it("filters by identifier, category, board status and link", () => {
    const ids = (f) => filterUnits(merged, f).map((u) => u.id);
    expect(ids({ q: "apt-a" })).toEqual([301, 302]);
    expect(ids({ q: "  APT-A-01 " })).toEqual([301]);
    expect(ids({ category: "shop" })).toEqual([305]);
    expect(ids({ status: "sold" })).toEqual([302, 306]);
    expect(ids({ link: "linked" })).toEqual([303]);
    expect(ids({ link: "unlinked" })).toEqual([304]);              // an apartment is not an "unlinked house"
    expect(ids({ q: "zzz" })).toEqual([]);
  });

  it("counts from the board's own status, and never from the absence of a sale", () => {
    const t = summariseUnits(merged);
    expect(t).toMatchObject({ total: 6, available: 4, sold: 2, partPaid: 1, fullyPaid: 1, housesLinked: 1, housesUnlinked: 1 });
    expect(t.byCategory.find((c) => c.code === "apartment").count).toBe(2);
    expect(summariseUnits([{ id: 1, category: "shop" }])).toMatchObject({ available: 0, sold: 0 });
  });
});
