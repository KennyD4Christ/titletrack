import { describe, expect, it } from "vitest";
import { can } from "./permissions.js";
import matrix from "./permissions.matrix.json";

describe("permissions (generated from the backend matrix)", () => {
  it("answers per role", () => {
    expect(can({ role: "md" }, "view_dashboard")).toBe(true);
    expect(can({ role: "staff" }, "view_dashboard")).toBe(false);
    expect(can({ role: "staff" }, "view_my_queue")).toBe(true);
    expect(can({ role: "sales" }, "view_my_queue")).toBe(false);
    expect(can({ role: "viewer" }, "import_data")).toBe(false);
    expect(can({ role: "manager" }, "import_data")).toBe(true);
  });
  it("gives Sales the four sales actions and nothing management-level", () => {
    const sales = { role: "sales" };
    for (const action of ["view_sales", "add_sale", "record_payment", "edit_buyer"]) {
      expect(can(sales, action)).toBe(true);
      expect(can({ role: "staff" }, action)).toBe(false);
      expect(can({ role: "viewer" }, action)).toBe(false);
    }
    for (const action of ["reverse_payment", "manage_sales", "manage_inventory", "manage_sale_documents", "issue_document",
      "manage_site_plan", "view_dashboard", "export", "manage_users", "manage_settings", "import_data", "view_sales_financials"]) {
      expect(can(sales, action)).toBe(false);
      expect(can({ role: "manager" }, action) || ["view_dashboard", "export"].includes(action)).toBe(true);
    }
  });
  it("denies unknown actions and signed-out users", () => {
    expect(can({ role: "md" }, "made_up")).toBe(false);
    expect(can(null, "view_home")).toBe(false);
  });
  it("only references known roles", () => {
    for (const roles of Object.values(matrix.actions)) {
      for (const role of roles) expect(matrix.roles).toContain(role);
    }
  });
});
