"""Phase 4D-2: GET /api/exports/{sales,exposure,inventory,units}/ (CSV files).

Promises tested: the two-key rule (`export` AND the data's own read permission, so a Viewer can never download sale-level
data and a role with the read permission but not `export` gets nothing); the exact fixed headers, which never change with
the unit feature gate; that a package is ONE sales row, cancelled sales never enter the `collected` column, and the file
reconciles with the reports of Phase 4D-1; that the aggregate files carry no buyer, price, payment or sale information;
that the units file is inventory only and does not exist (404) while the gate is off; formula-injection protection; the
row cap; the audit log line; no database writes; company isolation; and that nothing else in the API uses `export`.
"""
import csv
import io
import pathlib
from decimal import Decimal
from unittest import mock

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

import api.permissions as permissions
from api.tests.test_unit_sale_api import UnitSaleApiBase
from tracker import export_data, services
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Estate, PropertyUnit, Sale
from tracker.unit_sale_support import make_unit_sale

D = Decimal
LOGGER = "titletrack.export_audit"


class ExportBase(UnitSaleApiBase):
    def get(self, name, user=None, enabled=True, **params):
        self.client.force_authenticate(user)
        with override_settings(PROPERTY_UNITS_ENABLED=enabled):
            return self.client.get(reverse(name), params)

    def ok(self, name, user=None, enabled=True, **params):
        response = self.get(name, user or self.manager, enabled, **params)
        self.assertEqual(response.status_code, 200, getattr(response, "content", b"")[:300])
        return response

    @staticmethod
    def text(response):
        return response.content.decode("utf-8")

    def table(self, response):
        """(header, [dict per row]) of a CSV response, byte-order mark removed."""
        reader = csv.reader(io.StringIO(self.text(response).lstrip("\ufeff")))
        header = next(reader)
        return header, [dict(zip(header, row)) for row in reader]


class AccessTests(ExportBase):
    def test_sales_export_is_for_md_and_manager_only(self):
        for user, status in ((self.md, 200), (self.manager, 200), (self.viewer, 403), (self.staff_legal, 403),
                             (self.sales, 403), (self.outsider, 403)):
            self.assertEqual(self.get("exports-sales", user).status_code, status, user.role)

    def test_the_aggregate_exports_are_for_md_manager_and_viewer(self):
        for name in ("exports-exposure", "exports-inventory", "exports-units"):
            for user, status in ((self.md, 200), (self.manager, 200), (self.viewer, 200), (self.staff_legal, 403),
                                 (self.sales, 403), (self.outsider, 403)):
                self.assertEqual(self.get(name, user).status_code, status, (name, user.role))

    def test_anonymous_callers_are_refused(self):
        for name in ("exports-sales", "exports-exposure", "exports-inventory", "exports-units"):
            self.assertIn(self.get(name, None).status_code, (401, 403), name)

    def test_the_export_permission_alone_is_never_enough(self):
        # Give EVERY role the export permission: the data's own permission still decides.
        widened = {**permissions.MATRIX, "export": set(permissions.ALL_ROLES)}
        with mock.patch.dict(permissions.MATRIX, widened):
            # Staff and Viewer have no view_sales. (Sales has view_sales since the Sales role permissions, so with
            # `export` widened like this it would pass: its refusal rests on `export`, tested in
            # test_sales_role_permissions and test_sales_export_is_for_md_and_manager_only.)
            for user in (self.staff_legal, self.viewer):
                self.assertEqual(self.get("exports-sales", user).status_code, 403, user.role)
            self.assertEqual(self.get("exports-exposure", self.staff_legal).status_code, 403)    # no view_dashboard
            self.assertEqual(self.get("exports-exposure", self.sales).status_code, 403)          # no view_dashboard
            self.assertEqual(self.get("exports-sales", self.manager).status_code, 200)

    def test_the_read_permission_alone_is_never_enough_either(self):
        narrowed = {**permissions.MATRIX, "export": {permissions.MD}}
        with mock.patch.dict(permissions.MATRIX, narrowed):
            for name in ("exports-sales", "exports-exposure", "exports-inventory", "exports-units"):
                self.assertEqual(self.get(name, self.manager).status_code, 403, name)     # manager still reads all of it
                self.assertEqual(self.get(name, self.md).status_code, 200, name)

    def test_the_permission_matrix_is_unchanged(self):
        self.assertEqual(permissions.MATRIX["export"], {permissions.MD, permissions.MANAGER, permissions.VIEWER})
        self.assertEqual(permissions.MATRIX["view_sales"], {permissions.MD, permissions.MANAGER, permissions.SALES})

    def test_nothing_else_in_the_api_uses_the_export_permission(self):
        views = pathlib.Path(__file__).resolve().parents[1] / "views"
        users = sorted(p.name for p in views.glob("*.py") if '"export"' in p.read_text() or "'export'" in p.read_text())
        self.assertEqual(users, ["exports.py"])

    def test_the_exports_are_read_only(self):
        self.client.force_authenticate(self.manager)
        for name in ("exports-sales", "exports-exposure", "exports-inventory", "exports-units"):
            for method in (self.client.post, self.client.put, self.client.delete):
                self.assertEqual(method(reverse(name)).status_code, 405, name)

    def test_the_company_comes_from_the_caller_never_from_a_parameter(self):
        mine = self.text(self.ok("exports-sales"))
        spoofed = self.text(self.ok("exports-sales", company=self.b.pk))
        self.assertEqual(mine, spoofed)


class FileTests(ExportBase):
    def test_it_is_a_downloadable_csv_with_a_byte_order_mark_and_is_never_cached(self):
        response = self.ok("exports-sales")
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(response["Content-Disposition"],
                         f'attachment; filename="titletrack-sales-{timezone.localdate().isoformat()}.csv"')
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertTrue(self.text(response).startswith("\ufeff"))
        for name, report in (("exports-exposure", "exposure"), ("exports-inventory", "inventory"), ("exports-units", "units")):
            self.assertIn(f'filename="titletrack-{report}-', self.ok(name)["Content-Disposition"])

    def test_the_headers_are_fixed(self):
        self.assertEqual(self.table(self.ok("exports-sales"))[0], list(export_data.SALES_COLUMNS))
        self.assertEqual(self.table(self.ok("exports-exposure"))[0], list(export_data.EXPOSURE_COLUMNS))
        self.assertEqual(self.table(self.ok("exports-inventory"))[0], list(export_data.INVENTORY_COLUMNS))
        self.assertEqual(self.table(self.ok("exports-units"))[0], list(export_data.UNIT_COLUMNS))
        self.assertEqual(list(export_data.SALES_COLUMNS), [
            "sale_id", "status", "sale_kind", "estate", "plot_number", "unit_identifier", "unit_category", "unit_block",
            "unit_floor", "buyer_name", "sale_date", "price", "collected", "balance_due", "payment_state",
            "fully_paid_on", "cancelled_on", "payments_on_cancelled_sale"])

    def test_a_file_with_no_rows_is_just_its_header(self):
        header, rows = self.table(self.ok("exports-sales", self.b_manager, status="cancelled"))
        self.assertEqual((header, rows), (list(export_data.SALES_COLUMNS), []))

    def test_serving_a_file_writes_nothing_to_the_database(self):
        for name in ("exports-sales", "exports-exposure", "exports-inventory", "exports-units"):
            with CaptureQueriesContext(connection) as queries:
                self.ok(name)
            writes = [q["sql"] for q in queries if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
            self.assertEqual(writes, [], name)

    def test_each_serve_is_one_line_in_the_audit_log_without_buyer_data(self):
        with self.assertLogs(LOGGER, "INFO") as captured:
            self.ok("exports-sales")
            self.ok("exports-exposure", self.viewer)
        first, second = captured.output
        self.assertIn("report=sales rows=6", first)
        self.assertIn(f"user_id={self.manager.pk} username={self.manager.get_username()} role=manager", first)
        self.assertIn(f"company_id={self.a.pk}", first)
        self.assertRegex(first, r"at=\d{4}-\d{2}-\d{2}T")
        self.assertIn("report=exposure", second)
        self.assertIn("role=viewer", second)
        for secret in ("Dayo Unit", "Efe Shop", "Femi Package", "APT-1", "Green Valley"):
            self.assertNotIn(secret, first + second)

    def test_a_refused_request_is_not_logged_as_a_served_file(self):
        with self.assertNoLogs(LOGGER, "INFO"):
            self.assertEqual(self.get("exports-sales", self.viewer).status_code, 403)
            self.assertEqual(self.get("exports-sales", self.manager, status="bogus").status_code, 400)


class SalesExportTests(ExportBase):
    def sales_rows(self, user=None, **params):
        return self.table(self.ok("exports-sales", user, **params))[1]

    def test_one_row_per_sale_of_the_callers_company_only(self):
        rows = self.sales_rows()
        self.assertEqual({int(r["sale_id"]) for r in rows},
                         set(Sale.objects.filter(company=self.a).values_list("pk", flat=True)))
        self.assertEqual(len(rows), 6)
        self.assertNotIn(str(self.b_sale.pk), {r["sale_id"] for r in rows})
        theirs = self.sales_rows(self.b_manager)
        self.assertEqual([r["sale_id"] for r in theirs], [str(self.b_sale.pk)])

    def test_a_package_is_one_row_with_both_its_plot_and_its_unit(self):
        rows = {int(r["sale_id"]): r for r in self.sales_rows()}
        package = rows[self.package.pk]
        self.assertEqual((package["sale_kind"], package["plot_number"], package["unit_identifier"], package["estate"]),
                         ("package", "PK-1", "HSE-1", "Royal Gardens"))
        self.assertEqual(package["unit_category"], "Detached house")
        self.assertEqual(sum(1 for r in rows.values() if r["sale_kind"] == "package"), 1)
        self.assertEqual(Sale.objects.filter(plot=self.house_plot).count(), 1)

    def test_a_plot_sale_has_no_unit_cells_and_a_unit_sale_has_no_plot_number(self):
        rows = {int(r["sale_id"]): r for r in self.sales_rows()}
        plot, unit = rows[self.s1.pk], rows[self.us1.pk]
        self.assertEqual((plot["sale_kind"], plot["plot_number"], plot["unit_identifier"], plot["unit_category"],
                          plot["unit_block"], plot["unit_floor"]), ("plot", "A-1", "", "", "", ""))
        self.assertEqual((unit["sale_kind"], unit["plot_number"], unit["unit_identifier"], unit["unit_category"],
                          unit["estate"], unit["buyer_name"]), ("unit", "", "APT-1", "Apartment", "Green Valley", "Dayo Unit"))

    def test_the_money_columns_for_an_active_sale(self):
        rows = {int(r["sale_id"]): r for r in self.sales_rows()}
        part, paid = rows[self.s2.pk], rows[self.s1.pk]
        self.assertEqual((part["status"], part["price"], part["collected"], part["balance_due"], part["payment_state"],
                          part["fully_paid_on"]), ("active", "1000.00", "400.00", "600.00", "part_paid", ""))
        self.assertEqual((paid["collected"], paid["balance_due"], paid["payment_state"]),
                         ("1000.00", "0.00", "fully_paid"))
        self.assertEqual(paid["fully_paid_on"], Sale.objects.get(pk=self.s1.pk).fully_paid_on.isoformat())
        self.assertEqual((part["cancelled_on"], part["payments_on_cancelled_sale"]), ("", ""))

    def test_a_cancelled_sale_never_puts_money_in_collected_or_balance(self):
        services.cancel_sale(self.package, self.manager, "Changed mind")
        rows = {int(r["sale_id"]): r for r in self.sales_rows()}
        cancelled = rows[self.package.pk]
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual((cancelled["collected"], cancelled["balance_due"], cancelled["payment_state"]), ("", "", ""))
        self.assertEqual(cancelled["payments_on_cancelled_sale"], "400.00")
        self.assertEqual(cancelled["cancelled_on"], timezone.localdate().isoformat())
        self.assertEqual(cancelled["price"], "1000.00")

    def test_it_reconciles_with_the_sales_report_of_phase_4d_1(self):
        services.cancel_sale(self.us1, self.manager, "Changed mind")
        rows = self.sales_rows()
        self.client.force_authenticate(self.manager)
        report = self.client.get(reverse("reports-sales-by-kind")).data
        active = [r for r in rows if r["status"] == "active"]
        for kind in ("plot", "unit", "package"):
            mine = [r for r in active if r["sale_kind"] == kind]
            self.assertEqual(len(mine), report["active"][kind]["sales"], kind)
            self.assertEqual(sum(D(r["collected"]) for r in mine), D(report["active"][kind]["collected"]), kind)
            self.assertEqual(sum(D(r["price"]) for r in mine), D(report["active"][kind]["contract_value"]), kind)
            self.assertEqual(sum(D(r["balance_due"]) for r in mine), D(report["active"][kind]["balance_due"]), kind)
        cancelled = [r for r in rows if r["status"] == "cancelled"]
        self.assertEqual(len(cancelled), report["cancelled"]["total"]["sales"])
        self.assertEqual(sum(D(r["payments_on_cancelled_sale"]) for r in cancelled),
                         D(report["cancelled"]["total"]["payments_recorded"]))

    def test_it_uses_the_sales_desks_own_filters_and_ordering(self):
        for params in ({"sale_kind": "package"}, {"sale_kind": "unit"}, {"estate": self.estate2.pk},
                       {"fully_paid": "true"}, {"q": "hse-1"}, {"q": "A-1"}, {"status": "active"}):
            desk = {r["id"] for r in self.call("sales-desk-list", params=params).data["results"]}
            exported = {int(r["sale_id"]) for r in self.sales_rows(**params)}
            self.assertEqual(exported, desk, params)
            self.assertTrue(exported, params)
        ordered = [int(r["sale_id"]) for r in self.sales_rows()]
        desk_order = [r["id"] for r in self.call("sales-desk-list").data["results"]]
        self.assertEqual(ordered, desk_order)

    def test_a_bad_filter_value_is_a_400_not_an_empty_file(self):
        for params in ({"sale_kind": "house"}, {"status": "bogus"}):
            self.assertEqual(self.get("exports-sales", self.manager, **params).status_code, 400, params)

    def test_the_file_is_identical_with_the_unit_gate_on_or_off(self):
        self.assertEqual(self.text(self.ok("exports-sales", enabled=True)), self.text(self.ok("exports-sales", enabled=False)))
        self.assertEqual(len([r for r in self.sales_rows() if r["sale_kind"] != "plot"]), 3)

    def test_the_query_count_does_not_grow_with_the_number_of_sales(self):
        with CaptureQueriesContext(connection) as small:
            self.ok("exports-sales")
        self.more_unit_sales(6)
        with CaptureQueriesContext(connection) as large:
            self.ok("exports-sales")
        self.assertEqual(len(large), len(small))


class ExposureExportTests(ExportBase):
    def rows(self, user=None):
        return self.table(self.ok("exports-exposure", user))[1]

    def test_the_company_kind_and_estate_rows(self):
        rows = self.rows()
        self.assertEqual([r["level"] for r in rows], ["company", "kind", "kind", "kind", "estate", "estate"])
        self.assertEqual((rows[0]["name"], rows[0]["amount"], rows[0]["sales"]), ("All sales", "3800.00", "6"))
        self.assertEqual([r["name"] for r in rows[1:4]], ["Plot only", "Unit only", "House and plot package"])
        self.assertEqual(sum(D(r["amount"]) for r in rows[1:4]), D(rows[0]["amount"]))
        self.assertEqual(sum(int(r["sales"]) for r in rows[1:4]), int(rows[0]["sales"]))
        self.assertEqual(sum(D(r["fully_paid_amount"]) for r in rows[1:4]), D(rows[0]["fully_paid_amount"]))
        self.assertEqual([r["fully_paid_amount"] for r in rows[4:]], ["", ""])

    def test_a_package_counts_once(self):
        package = self.rows()[3]
        self.assertEqual((package["name"], package["sales"], package["amount"]), ("House and plot package", "1", "400.00"))

    def test_it_equals_the_dashboard_exposure_and_the_reports_of_phase_4d_1(self):
        rows = self.rows()
        self.client.force_authenticate(self.manager)
        dash = self.client.get(reverse("dashboard-exposure")).data
        self.assertEqual((rows[0]["amount"], int(rows[0]["buyers"]), int(rows[0]["sales"]), rows[0]["fully_paid_amount"]),
                         (dash["amount"], dash["buyers"], dash["sales"], dash["fully_paid_amount"]))
        by_estate = {r["estate"]: r for r in self.client.get(reverse("dashboard-by-estate")).data}
        for row in rows[4:]:
            self.assertEqual((row["amount"], int(row["buyers"]), int(row["sales"])),
                             (by_estate[row["name"]]["amount"], by_estate[row["name"]]["buyers"], by_estate[row["name"]]["sales"]))
        kinds = self.client.get(reverse("reports-exposure-by-kind")).data["by_kind"]
        self.assertEqual([r["amount"] for r in rows[1:4]], [k["amount"] for k in kinds])

    def test_a_cancelled_package_leaves_exposure(self):
        services.cancel_sale(self.package, self.manager, "Changed mind")
        rows = self.rows()
        self.assertEqual((rows[0]["amount"], rows[0]["sales"]), ("3400.00", "5"))
        self.assertEqual((rows[3]["sales"], rows[3]["amount"]), ("0", "0.00"))

    def test_it_is_aggregate_only_for_every_role_that_may_download_it(self):
        manager_file = self.text(self.ok("exports-exposure", self.manager))
        viewer_file = self.text(self.ok("exports-exposure", self.viewer))
        self.assertEqual(manager_file, viewer_file)
        for secret in ("Dayo Unit", "Efe Shop", "Femi Package", "Ada Obi", "Bayo", "APT-1", "SHOP-1", "HSE-1", "A-1", "PK-1",
                       "phone", "email", "price", "sale_id", "buyer_name"):
            self.assertNotIn(secret, viewer_file)

    def test_the_file_is_the_same_with_the_gate_on_or_off(self):
        self.assertEqual(self.text(self.ok("exports-exposure", enabled=True)), self.text(self.ok("exports-exposure", enabled=False)))

    def test_another_companys_money_is_never_included(self):
        rows = self.rows(self.b_manager)
        self.assertEqual(rows[0]["name"], "All sales")
        self.assertNotIn("3800.00", [r["amount"] for r in rows])


class InventoryExportTests(ExportBase):
    def rows(self, user=None, enabled=True):
        return {r["estate"]: r for r in self.table(self.ok("exports-inventory", user, enabled))[1]}

    def test_counts_per_estate_equal_the_dashboard_inventory_summary(self):
        rows = self.rows()
        self.client.force_authenticate(self.manager)
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            summary = self.client.get(reverse("dashboard-inventory")).data
        for estate in summary["by_estate"]:
            row = rows[estate["estate"]]
            self.assertEqual((int(row["plots_total"]), int(row["plots_available"]), int(row["plots_sold"])),
                             (estate["plots"]["total"], estate["plots"]["available"], estate["plots"]["sold"]))
            self.assertEqual((int(row["units_total"]), int(row["units_available"]), int(row["units_sold"])),
                             (estate["units"]["total"], estate["units"]["available"], estate["units"]["sold"]))

    def test_a_packages_plot_and_house_are_both_sold_in_the_inventory(self):
        royal = self.rows()["Royal Gardens"]
        self.assertEqual((royal["plots_sold"], royal["units_sold"]), ("2", "2"))       # R-1 + PK-1, SHOP-1 + HSE-1

    def test_unit_columns_are_empty_while_the_gate_is_off_and_the_header_is_unchanged(self):
        response = self.ok("exports-inventory", enabled=False)
        header, rows = self.table(response)
        self.assertEqual(header, list(export_data.INVENTORY_COLUMNS))
        for row in rows:
            self.assertEqual((row["units_total"], row["units_available"], row["units_sold"]), ("", "", ""))
            self.assertNotEqual(row["plots_total"], "")

    def test_a_viewer_gets_the_same_file_and_it_holds_counts_only(self):
        manager_file = self.text(self.ok("exports-inventory", self.manager))
        viewer_file = self.text(self.ok("exports-inventory", self.viewer))
        self.assertEqual(manager_file, viewer_file)
        for secret in ("Dayo Unit", "APT-1", "HSE-1", "PK-1", "price", "paid"):
            self.assertNotIn(secret, viewer_file)

    def test_other_companies_estates_are_never_listed(self):
        self.assertEqual(set(self.rows()), {"Green Valley", "Royal Gardens"})


class UnitsExportTests(ExportBase):
    def rows(self, user=None, **params):
        return self.table(self.ok("exports-units", user, **params))[1]

    def test_one_row_per_unit_of_the_company(self):
        rows = self.rows()
        self.assertEqual(sorted(r["unit_identifier"] for r in rows), ["APT-1", "HSE-1", "SHOP-1"])
        self.assertEqual(len(rows), PropertyUnit.objects.filter(company=self.a).count())

    def test_status_category_and_the_house_to_plot_link(self):
        rows = {r["unit_identifier"]: r for r in self.rows()}
        self.assertEqual((rows["APT-1"]["estate"], rows["APT-1"]["category"], rows["APT-1"]["status"],
                          rows["APT-1"]["linked_plot_number"]), ("Green Valley", "Apartment", "sold", ""))
        self.assertEqual((rows["HSE-1"]["category"], rows["HSE-1"]["linked_plot_number"], rows["HSE-1"]["status"]),
                         ("Detached house", "PK-1", "sold"))
        self.assertEqual(rows["SHOP-1"]["status"], "sold")

    def test_a_unit_whose_sale_was_cancelled_is_available_again(self):
        services.cancel_sale(self.us2, self.manager, "Changed mind")
        self.assertEqual({r["unit_identifier"]: r["status"] for r in self.rows()}["SHOP-1"], "available")

    def test_an_unsold_unit_and_the_block_and_floor_cells(self):
        ui.register_unit(self.a, self.manager, estate=self.estate, category="apartment", identifier="APT-B2-04",
                         block="B2", floor=-1)
        row = {r["unit_identifier"]: r for r in self.rows()}["APT-B2-04"]
        self.assertEqual((row["status"], row["block"], row["floor"]), ("available", "B2", "-1"))   # a number: not apostrophe'd

    def test_it_is_inventory_only_no_buyer_price_payment_or_sale_id(self):
        header, _ = self.table(self.ok("exports-units"))
        self.assertEqual(header, ["estate", "unit_identifier", "category", "block", "floor", "status", "linked_plot_number"])
        text = self.text(self.ok("exports-units"))
        for secret in ("Dayo Unit", "Efe Shop", "Femi Package", "price", "paid", "sale", "buyer", "balance", "1000", "400.00"):
            self.assertNotIn(secret, text)
        self.assertNotIn(str(self.us1.pk) + ",", text.replace("\r", ""))

    def test_md_manager_and_viewer_get_the_same_file(self):
        files = {self.text(self.ok("exports-units", user)) for user in (self.md, self.manager, self.viewer)}
        self.assertEqual(len(files), 1)

    def test_estate_and_category_narrow_it_as_on_the_unit_board(self):
        self.assertEqual([r["unit_identifier"] for r in self.rows(estate=self.estate.pk)], ["APT-1"])
        self.assertEqual(sorted(r["unit_identifier"] for r in self.rows(estate=self.estate2.pk)), ["HSE-1", "SHOP-1"])
        self.assertEqual([r["unit_identifier"] for r in self.rows(category="shop")], ["SHOP-1"])
        self.assertEqual(self.get("exports-units", self.manager, category="castle").status_code, 400)
        self.assertEqual(self.get("exports-units", self.manager, estate="abc").status_code, 400)
        self.assertEqual(self.get("exports-units", self.manager, estate=999999).status_code, 404)
        other = Estate.objects.create(company=self.b, name="Other estate")
        self.assertEqual(self.get("exports-units", self.manager, estate=other.pk).status_code, 404)

    def test_another_companys_units_never_appear(self):
        ui.register_unit(self.b, self.b_manager, estate=Estate.objects.create(company=self.b, name="B2"),
                         category="shop", identifier="B-SHOP")
        self.assertNotIn("B-SHOP", self.text(self.ok("exports-units")))
        self.assertEqual([r["unit_identifier"] for r in self.rows(self.b_manager)], ["B-SHOP"])

    def test_while_the_gate_is_off_it_does_not_exist_for_anyone(self):
        for user in (self.md, self.manager, self.viewer, self.staff_legal, self.outsider, None):
            self.assertEqual(self.get("exports-units", user, enabled=False).status_code, 404, getattr(user, "role", None))

    def test_the_query_count_does_not_grow_with_the_number_of_units(self):
        with CaptureQueriesContext(connection) as small:
            self.ok("exports-units")
        self.more_unit_sales(6)
        with CaptureQueriesContext(connection) as large:
            self.ok("exports-units")
        self.assertEqual(len(large), len(small))


class FormulaInjectionTests(ExportBase):
    NASTY = ('=HYPERLINK("http://evil","x")', "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd", "\nlater")

    def test_every_text_cell_is_defanged_in_every_file(self):
        estate = Estate.objects.create(company=self.a, name="=EstateFormula")
        for i, name in enumerate(self.NASTY):
            unit = ui.register_unit(self.a, self.manager, estate=estate, category="shop", identifier=f"=U{i}", block=f"@B{i}")
            make_unit_sale(self.a, unit, buyer=Buyer.objects.create(company=self.a, full_name=name), price=10, paid=1)
        sales_text = self.table(self.ok("exports-sales"))[1]
        for row in sales_text:
            for column in ("buyer_name", "unit_identifier", "estate", "unit_block"):
                value = row[column]
                self.assertFalse(value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")), (column, value))
        names = {r["buyer_name"] for r in sales_text}
        self.assertIn("'=HYPERLINK(\"http://evil\",\"x\")", names)
        self.assertIn("'-2+3", names)
        self.assertIn("'@SUM(A1)", names)
        units = self.table(self.ok("exports-units"))[1]
        self.assertTrue({"'=U0", "'=U6"} <= {r["unit_identifier"] for r in units})
        self.assertTrue(all(r["estate"] == "'=EstateFormula" for r in units if r["unit_identifier"].startswith("'=U")))
        self.assertIn("'=EstateFormula", {r["estate"] for r in self.table(self.ok("exports-inventory"))[1]})
        self.assertIn("'=EstateFormula", {r["name"] for r in self.table(self.ok("exports-exposure"))[1]})

    def test_numbers_are_never_turned_into_text(self):
        rows = self.table(self.ok("exports-sales"))[1]
        for row in rows:
            for column in ("price", "collected", "balance_due"):
                if row[column]:
                    D(row[column])                                    # parses as a number: no leading apostrophe


class CapTests(ExportBase):
    def test_a_file_over_the_cap_is_refused_with_a_message_and_not_logged(self):
        with override_settings(REPORT_EXPORT_MAX_ROWS=5), self.assertNoLogs(LOGGER, "INFO"):
            response = self.get("exports-sales", self.manager)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.data["code"], "export_too_large")
        self.assertEqual(response.data["limit"], 5)
        self.assertIn("Narrow it", response.data["detail"])

    def test_a_file_exactly_at_the_cap_is_served_and_a_filter_brings_it_under(self):
        with override_settings(REPORT_EXPORT_MAX_ROWS=6):
            self.assertEqual(self.get("exports-sales", self.manager).status_code, 200)
        with override_settings(REPORT_EXPORT_MAX_ROWS=5):
            self.assertEqual(self.get("exports-sales", self.manager, sale_kind="plot").status_code, 200)

    def test_the_units_export_has_the_same_cap(self):
        with override_settings(REPORT_EXPORT_MAX_ROWS=2):
            self.assertEqual(self.get("exports-units", self.manager).status_code, 413)
            self.assertEqual(self.get("exports-units", self.manager, estate=self.estate.pk).status_code, 200)

    def test_the_default_cap_is_five_thousand_rows(self):
        from api.views import exports
        self.assertEqual(exports.max_rows(), 5000)


class RowLimitSettingTests(ExportBase):
    """REPORT_EXPORT_MAX_ROWS: a whole number of 1 or more is honoured; anything else falls back to 5,000 with one warning."""

    INVALID = ("abc", "", "   ", None, [], [5], 0, "0", -1, -5, "-5", 1.5, 5.0, "1.5", "1e3", True, False, "٥", "5_0", "+5", object)

    def setUp(self):
        super().setUp()
        from api.views import exports
        self.exports = exports
        exports._warned_limits.clear()

    def tearDown(self):
        self.exports._warned_limits.clear()
        super().tearDown()

    def test_a_valid_limit_is_used_exactly(self):
        for value, expected in ((6, 6), ("6", 6), (" 6 ", 6), ("0006", 6), (1, 1), (10 ** 12, 10 ** 12), (str(10 ** 15), 10 ** 15)):
            with override_settings(REPORT_EXPORT_MAX_ROWS=value):
                self.assertEqual(self.exports.max_rows(), expected, repr(value))

    def test_every_invalid_value_falls_back_to_the_default_of_five_thousand(self):
        self.assertEqual(self.exports.DEFAULT_MAX_ROWS, 5000)
        for value in self.INVALID:
            with override_settings(REPORT_EXPORT_MAX_ROWS=value), self.assertLogs(LOGGER, "WARNING"):
                self.exports._warned_limits.clear()
                self.assertEqual(self.exports.max_rows(), 5000, repr(value))

    def test_a_string_of_thousands_of_digits_is_invalid_not_a_server_error(self):
        with override_settings(REPORT_EXPORT_MAX_ROWS="9" * 6000), self.assertLogs(LOGGER, "WARNING") as captured:
            self.assertEqual(self.exports.max_rows(), 5000)
        self.assertLess(len(captured.output[0]), 400)                              # the logged value is shortened

    def test_the_export_is_served_not_a_500_or_a_misleading_413_for_each_invalid_value(self):
        self.client.raise_request_exception = False
        for value in self.INVALID:
            with override_settings(REPORT_EXPORT_MAX_ROWS=value):
                self.exports._warned_limits.clear()
                with self.assertLogs(LOGGER, "WARNING"):
                    self.assertEqual(self.get("exports-sales", self.manager).status_code, 200, repr(value))
                self.assertEqual(self.get("exports-units", self.manager).status_code, 200, repr(value))   # same limit, gate on

    def test_one_warning_per_distinct_invalid_value(self):
        with override_settings(REPORT_EXPORT_MAX_ROWS="abc"):
            with self.assertLogs(LOGGER, "WARNING") as first:
                self.exports.max_rows()
                self.exports.max_rows()
                self.get("exports-sales", self.manager)
            warnings = [line for line in first.output if line.startswith("WARNING")]
            self.assertEqual(len(warnings), 1)
            self.assertIn("REPORT_EXPORT_MAX_ROWS='abc'", warnings[0])
            self.assertIn("default of 5000", warnings[0])
        with override_settings(REPORT_EXPORT_MAX_ROWS="xyz"), self.assertLogs(LOGGER, "WARNING") as second:
            self.exports.max_rows()
            self.exports.max_rows()
        self.assertEqual(len([line for line in second.output if line.startswith("WARNING")]), 1)   # a different value warns again
        with override_settings(REPORT_EXPORT_MAX_ROWS="abc"), self.assertNoLogs(LOGGER, "WARNING"):
            self.exports.max_rows()                                                 # already reported

    def test_a_valid_or_unset_limit_logs_no_warning(self):
        with self.assertNoLogs(LOGGER, "WARNING"):
            self.exports.max_rows()
            with override_settings(REPORT_EXPORT_MAX_ROWS=" 40 "):
                self.exports.max_rows()
            with override_settings(REPORT_EXPORT_MAX_ROWS=None):
                pass

    def test_the_413_for_a_valid_limit_is_unchanged_including_as_a_digit_string(self):
        for value in (5, "5", " 5 "):
            with override_settings(REPORT_EXPORT_MAX_ROWS=value):
                response = self.get("exports-sales", self.manager)
            self.assertEqual(response.status_code, 413, repr(value))
            self.assertEqual((response.data["code"], response.data["limit"]), ("export_too_large", 5))
        with override_settings(REPORT_EXPORT_MAX_ROWS=" 6 "):
            self.assertEqual(self.get("exports-sales", self.manager).status_code, 200)

    def test_an_invalid_limit_does_not_turn_a_small_file_into_a_refusal_and_the_audit_line_still_logs(self):
        with override_settings(REPORT_EXPORT_MAX_ROWS=0), self.assertLogs(LOGGER, "INFO") as captured:
            self.assertEqual(self.get("exports-sales", self.manager).status_code, 200)
        self.assertTrue(any("export report=sales rows=6" in line for line in captured.output), captured.output)
        self.assertTrue(any(line.startswith("WARNING") for line in captured.output))
