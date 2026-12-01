import { describe, expect, it } from "vitest";
import { buildStatusLookup, hasStatus, legendEntries, statusKey, statusText, UNKNOWN } from "./sitePlanStatus.js";

const ROWS = [
  { id: 1, plot_number: "A1", status: "available", payment_state: null, active_sale_id: null },
  { id: 2, plot_number: "A2", status: "sold", payment_state: "part_paid", active_sale_id: 99 },
  { id: 3, plot_number: "A3", status: "sold", payment_state: "fully_paid", active_sale_id: 100 },
  { id: 4, plot_number: "A4", status: "sold" },
];

describe("buildStatusLookup", () => {
  it("keeps the status, the payment state where there is one, and nothing else", () => {
    expect(buildStatusLookup(ROWS)).toEqual({
      1: { status: "available" },
      2: { status: "sold", payment_state: "part_paid" },
      3: { status: "sold", payment_state: "fully_paid" },
      4: { status: "sold" },
    });
  });
  it("never carries a sale id, a plot number or any other field", () => {
    const text = JSON.stringify(buildStatusLookup(ROWS));
    expect(text).not.toMatch(/sale|99|100|A1|plot_number/);
  });
  it("is empty for no plots", () => {
    expect(buildStatusLookup([])).toEqual({});
    expect(buildStatusLookup()).toEqual({});
  });
});

describe("hasStatus", () => {
  const lookup = buildStatusLookup(ROWS);
  it("is true only for a plot the board gave", () => {
    expect(hasStatus(lookup, 1)).toBe(true);
    expect(hasStatus(lookup, 999)).toBe(false);
    expect(hasStatus(undefined, 1)).toBe(false);
    expect(hasStatus(null, 1)).toBe(false);
  });
  it("is not fooled by names every object has", () => {
    expect(hasStatus({}, "constructor")).toBe(false);
    expect(hasStatus({}, "toString")).toBe(false);
  });
  it("is false for an entry without a status", () => {
    expect(hasStatus({ 5: {} }, 5)).toBe(false);
  });
});

describe("statusKey: anything the board did not clearly say is unknown, never available", () => {
  it.each([
    [{ status: "available" }, "available"],
    [{ status: "sold" }, "sold"],
    [{ status: "sold", payment_state: "part_paid" }, "part_paid"],
    [{ status: "sold", payment_state: "fully_paid" }, "fully_paid"],
    [{ status: "sold", payment_state: "something_new" }, "sold"],
    [undefined, UNKNOWN],
    [null, UNKNOWN],
    [{}, UNKNOWN],
    [{ status: "reserved" }, UNKNOWN],
    [{ status: "" }, UNKNOWN],
    [{ status: "AVAILABLE" }, UNKNOWN],
  ])("%j -> %s", (entry, key) => expect(statusKey(entry)).toBe(key));

  it("an available plot is not turned into a payment state by a stray field", () => {
    expect(statusKey({ status: "available", payment_state: "fully_paid" })).toBe("available");
  });
});

describe("statusText", () => {
  it.each([
    [{ status: "available" }, "Available"],
    [{ status: "sold" }, "Sold"],
    [{ status: "sold", payment_state: "part_paid" }, "Sold, part paid"],
    [{ status: "sold", payment_state: "fully_paid" }, "Sold, fully paid"],
    [undefined, "Status unavailable"],
  ])("%j -> %s", (entry, text) => expect(statusText(entry)).toBe(text));
});

describe("legendEntries", () => {
  const keys = (options) => legendEntries(options).map((entry) => entry.key);
  it("lists available and sold for a role that is not given payment states", () => {
    expect(keys({ showPaymentStates: false })).toEqual(["available", "sold"]);
    expect(keys()).toEqual(["available", "sold"]);
  });
  it("lists the two payment states instead of a single sold for a role that is", () => {
    expect(keys({ showPaymentStates: true })).toEqual(["available", "part_paid", "fully_paid"]);
  });
  it("lists the unavailable state only when asked", () => {
    expect(keys({ showUnknown: true })).toEqual(["available", "sold", "unknown"]);
    expect(legendEntries({ showUnknown: true }).pop().label).toBe("Status unavailable");
  });
  it("says every state in words", () => {
    expect(legendEntries({ showPaymentStates: true }).map((entry) => entry.label)).toEqual(["Available", "Sold, part paid", "Sold, fully paid"]);
  });
});
