"""Phase 4D-1: GET /api/reports/{sales-by-kind, exposure-by-kind, estate-summary}/.

Promises tested: who may read each report (and who may not); company isolation; the exact response keys; that
a package is one sale and is counted once; that cancelled sales are reported apart and never enter collected money or
exposure; that exposure-by-kind reconciles with the existing dashboard exposure; that a role without view_sales
receives no money, price, buyer or sale information; that the reports are not gated by PROPERTY_UNITS_ENABLED while the
unit block of the estate summary is; that the existing dashboard payloads are unchanged; and that the query count
does not grow with the number of sales.
"""
import json
from decimal import Decimal

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from api.tests.test_plot_board_api import FORBIDDEN, all_keys
from api.tests.test_unit_sale_api import UnitSaleApiBase
from tracker import services

D = Decimal
KINDS = ("plot", "unit", "package")
ACTIVE_BLOCK = {"sales", "buyers", "contract_value", "collected", "balance_due", "fully_paid", "part_paid"}
CANCELLED_BLOCK = {"sales", "contract_value", "payments_recorded"}
MONEY_KEYS = {"collected", "contract_value", "balance_due", "payments_recorded", "amount", "fully_paid_amount"}


class ReportsBase(UnitSaleApiBase):
    def fetch(self, name, user=None, enabled=True, **params):
        self.client.force_authenticate(user or self.manager)
        with override_settings(PROPERTY_UNITS_ENABLED=enabled):
            return self.client.get(reverse(name), params)

    def data(self, name, user=None, enabled=True):
        response = self.fetch(name, user, enabled)
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return response.data


class AccessTests(ReportsBase):
    def test_sales_by_kind_is_for_md_manager_and_sales(self):
        for user, status in ((self.md, 200), (self.manager, 200), (self.viewer, 403), (self.staff_legal, 403),
                             (self.sales, 200), (self.outsider, 403)):
            self.assertEqual(self.fetch("reports-sales-by-kind", user).status_code, status, user.role)

    def test_exposure_and_estate_summary_are_for_md_manager_and_viewer(self):
        for name in ("reports-exposure-by-kind", "reports-estate-summary"):
            for user, status in ((self.md, 200), (self.manager, 200), (self.viewer, 200), (self.staff_legal, 403),
                                 (self.sales, 403), (self.outsider, 403)):
                self.assertEqual(self.fetch(name, user).status_code, status, (name, user.role))

    def test_anonymous_callers_are_refused(self):
        self.client.force_authenticate(None)
        for name in ("reports-sales-by-kind", "reports-exposure-by-kind", "reports-estate-summary"):
            self.assertIn(self.client.get(reverse(name)).status_code, (401, 403), name)

    def test_the_reports_are_read_only(self):
        for name in ("reports-sales-by-kind", "reports-exposure-by-kind", "reports-estate-summary"):
            self.client.force_authenticate(self.manager)
            self.assertEqual(self.client.post(reverse(name), {}, format="json").status_code, 405, name)
            self.assertEqual(self.client.delete(reverse(name)).status_code, 405, name)

    def test_the_answers_are_live_and_private(self):
        for name in ("reports-sales-by-kind", "reports-exposure-by-kind", "reports-estate-summary"):
            self.assertEqual(self.fetch(name).headers["Cache-Control"], "private, no-cache", name)

    def test_the_company_comes_from_the_caller_never_from_a_parameter(self):
        mine = self.data("reports-sales-by-kind")
        self.client.force_authenticate(self.manager)
        spoofed = self.client.get(reverse("reports-sales-by-kind"), {"company": self.b.pk}).data
        self.assertEqual(spoofed["active"], mine["active"])


class SalesByKindTests(ReportsBase):
    def test_exact_keys(self):
        data = self.data("reports-sales-by-kind")
        self.assertEqual(set(data), {"as_of", "units_enabled", "refunds_tracked", "active", "cancelled"})
        self.assertEqual(set(data["active"]), {*KINDS, "total"})
        self.assertEqual(set(data["cancelled"]), {*KINDS, "total"})
        for kind in (*KINDS, "total"):
            self.assertEqual(set(data["active"][kind]), ACTIVE_BLOCK, kind)
            self.assertEqual(set(data["cancelled"][kind]), CANCELLED_BLOCK, kind)

    def test_money_is_two_decimal_strings(self):
        active = self.data("reports-sales-by-kind")["active"]
        self.assertEqual(active["plot"]["collected"], "2400.00")
        self.assertEqual(active["package"]["contract_value"], "1000.00")
        self.assertIsInstance(active["total"]["balance_due"], str)

    def test_each_kind_matches_the_fixture(self):
        active = self.data("reports-sales-by-kind")["active"]
        self.assertEqual((active["plot"]["sales"], active["plot"]["collected"], active["plot"]["contract_value"]),
                         (3, "2400.00", "3000.00"))                                   # s1, s2, s3
        self.assertEqual((active["unit"]["sales"], active["unit"]["collected"]), (2, "1000.00"))       # us1, us2
        self.assertEqual((active["package"]["sales"], active["package"]["collected"]), (1, "400.00"))
        self.assertEqual((active["total"]["sales"], active["total"]["collected"]), (6, "3800.00"))
        self.assertEqual((active["plot"]["fully_paid"], active["plot"]["part_paid"]), (2, 1))
        self.assertEqual((active["unit"]["fully_paid"], active["unit"]["part_paid"]), (1, 1))
        self.assertEqual(active["package"]["balance_due"], "600.00")

    def test_a_package_is_one_sale_never_two(self):
        active = self.data("reports-sales-by-kind")["active"]
        self.assertEqual(active["package"]["sales"], 1)
        self.assertEqual(sum(active[k]["sales"] for k in KINDS), active["total"]["sales"])
        from tracker.models import Sale
        self.assertEqual(active["total"]["sales"], Sale.objects.filter(company=self.a, status="active").count())

    def test_another_companys_sale_is_never_counted(self):
        mine = self.data("reports-sales-by-kind")["active"]["total"]
        theirs = self.data("reports-sales-by-kind", self.b_manager)["active"]["total"]
        self.assertEqual((theirs["sales"], theirs["collected"]), (1, "100.00"))
        self.assertEqual(mine["sales"], 6)

    def test_cancelled_sales_are_reported_apart_and_never_in_collected(self):
        before = self.data("reports-sales-by-kind")
        services.cancel_sale(self.package, self.manager, "Changed mind")
        services.cancel_sale(self.us1, self.manager, "Changed mind")
        after = self.data("reports-sales-by-kind")
        self.assertEqual(after["active"]["package"]["sales"], 0)
        self.assertEqual(after["active"]["unit"]["sales"], 1)
        self.assertEqual(after["cancelled"]["package"]["payments_recorded"], "400.00")
        self.assertEqual(after["cancelled"]["unit"]["payments_recorded"], "1000.00")
        self.assertEqual(after["cancelled"]["total"]["sales"], 2)
        self.assertEqual(D(after["active"]["total"]["collected"]),
                         D(before["active"]["total"]["collected"]) - D("1400"))
        self.assertFalse(after["refunds_tracked"])           # the system records no refund, and says so

    def test_it_is_not_gated_by_the_unit_feature(self):
        on = self.data("reports-sales-by-kind", enabled=True)
        off = self.data("reports-sales-by-kind", enabled=False)
        self.assertTrue(on["units_enabled"])
        self.assertFalse(off["units_enabled"])
        for part in ("active", "cancelled"):
            self.assertEqual(on[part], off[part])
        self.assertEqual(off["active"]["unit"]["sales"], 2)            # unit sales stay reported with the gate off


class ExposureByKindTests(ReportsBase):
    def test_exact_keys(self):
        data = self.data("reports-exposure-by-kind")
        self.assertEqual(set(data), {"as_of", "units_enabled", "amount", "buyers", "sales", "fully_paid_amount",
                                     "fully_paid_buyers", "by_kind"})
        self.assertEqual([r["kind"] for r in data["by_kind"]], list(KINDS))
        for row in data["by_kind"]:
            self.assertEqual(set(row), {"kind", "label", "amount", "buyers", "sales", "fully_paid_amount"})

    def test_it_reconciles_with_the_existing_dashboard_exposure(self):
        data = self.data("reports-exposure-by-kind")
        self.client.force_authenticate(self.manager)
        existing = self.client.get(reverse("dashboard-exposure")).data
        for key in ("amount", "buyers", "sales", "fully_paid_amount", "fully_paid_buyers"):
            self.assertEqual(data[key], existing[key], key)
        self.assertEqual(sum(D(r["amount"]) for r in data["by_kind"]), D(data["amount"]))
        self.assertEqual(sum(r["sales"] for r in data["by_kind"]), data["sales"])
        self.assertEqual(sum(D(r["fully_paid_amount"]) for r in data["by_kind"]), D(data["fully_paid_amount"]))

    def test_exposure_is_money_collected_not_contract_value_or_balance(self):
        data = self.data("reports-exposure-by-kind")
        self.assertEqual(data["amount"], "3800.00")                      # collected on the six active sales
        sales = self.data("reports-sales-by-kind")["active"]["total"]
        self.assertNotEqual(data["amount"], sales["contract_value"])
        self.assertNotEqual(data["amount"], sales["balance_due"])

    def test_a_package_counts_once(self):
        rows = {r["kind"]: r for r in self.data("reports-exposure-by-kind")["by_kind"]}
        self.assertEqual((rows["package"]["sales"], rows["package"]["amount"]), (1, "400.00"))

    def test_a_cancelled_package_leaves_exposure(self):
        before = self.data("reports-exposure-by-kind")
        services.cancel_sale(self.package, self.manager, "Changed mind")
        after = self.data("reports-exposure-by-kind")
        self.assertEqual(D(after["amount"]), D(before["amount"]) - D("400"))
        self.assertEqual(after["sales"], before["sales"] - 1)

    def test_it_is_aggregate_only_for_every_role(self):
        for role in (self.manager, self.viewer):
            body = json.loads(self.fetch("reports-exposure-by-kind", role).content)
            self.assertFalse(FORBIDDEN & set(all_keys(body)), role.role)
            text = json.dumps(body)
            for secret in ("Dayo Unit", "Efe Shop", "Femi Package", "Ada Obi", "APT-1", "HSE-1", "PK-1"):
                self.assertNotIn(secret, text)

    def test_it_is_not_gated_by_the_unit_feature(self):
        on, off = self.data("reports-exposure-by-kind", enabled=True), self.data("reports-exposure-by-kind", enabled=False)
        self.assertEqual({k: v for k, v in on.items() if k not in ("as_of", "units_enabled")},
                         {k: v for k, v in off.items() if k not in ("as_of", "units_enabled")})


class EstateSummaryTests(ReportsBase):
    def rows(self, user=None, enabled=True):
        data = self.data("reports-estate-summary", user, enabled)
        return data, {r["estate"]: r for r in data["by_estate"]}

    def test_exact_keys_for_a_role_that_may_see_sales(self):
        data, rows = self.rows()
        self.assertEqual(set(data), {"as_of", "units_enabled", "sales", "by_estate"})
        self.assertEqual(set(data["sales"]), {"plot", "unit", "package", "total", "cancelled", "collected", "contract_value"})
        self.assertEqual(set(rows["Green Valley"]), {"estate_id", "estate", "plots", "units", "sales"})

    def test_the_sales_per_estate_by_kind(self):
        _, rows = self.rows()
        green, royal = rows["Green Valley"]["sales"], rows["Royal Gardens"]["sales"]
        self.assertEqual((green["plot"], green["unit"], green["package"], green["total"]), (2, 1, 0, 3))
        self.assertEqual((royal["plot"], royal["unit"], royal["package"], royal["total"]), (1, 1, 1, 3))
        self.assertEqual(royal["collected"], "1400.00")                  # R-1 1000 + shop 0 + package 400

    def test_a_package_is_one_sale_but_its_plot_and_unit_are_both_sold_in_the_inventory_blocks(self):
        _, rows = self.rows()
        royal = rows["Royal Gardens"]
        self.assertEqual(royal["sales"]["package"], 1)
        self.assertEqual(royal["plots"]["sold"], 2)           # R-1 and PK-1
        self.assertEqual(royal["units"]["sold"], 2)           # SHOP-1 and HSE-1
        self.assertEqual(royal["sales"]["total"], 3)          # three sales, not four

    def test_the_inventory_blocks_equal_the_dashboard_inventory_summary(self):
        _, rows = self.rows()
        self.client.force_authenticate(self.manager)
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            summary = self.client.get(reverse("dashboard-inventory")).data
        for estate in summary["by_estate"]:
            self.assertEqual(rows[estate["estate"]]["plots"], estate["plots"])
            self.assertEqual(rows[estate["estate"]]["units"], estate["units"])

    def test_the_estate_rows_add_up_to_the_totals(self):
        data, rows = self.rows()
        for key in ("plot", "unit", "package", "total", "cancelled"):
            self.assertEqual(sum(r["sales"][key] for r in rows.values()), data["sales"][key], key)
        self.assertEqual(sum(D(r["sales"]["collected"]) for r in rows.values()), D(data["sales"]["collected"]))

    def test_cancelled_sales_are_counted_apart_and_not_in_the_active_figures(self):
        services.cancel_sale(self.package, self.manager, "Changed mind")
        data, rows = self.rows()
        self.assertEqual(rows["Royal Gardens"]["sales"]["cancelled"], 1)
        self.assertEqual(rows["Royal Gardens"]["sales"]["package"], 0)
        self.assertEqual(rows["Royal Gardens"]["sales"]["collected"], "1000.00")

    def test_units_are_null_with_the_gate_off_and_sales_are_still_reported(self):
        data, rows = self.rows(enabled=False)
        self.assertFalse(data["units_enabled"])
        self.assertTrue(all(r["units"] is None for r in rows.values()))
        self.assertEqual(rows["Green Valley"]["sales"]["unit"], 1)
        self.assertEqual(rows["Royal Gardens"]["sales"]["package"], 1)
        self.assertNotIn("APT-1", json.dumps(data))

    def test_a_viewer_gets_counts_only_no_money_and_no_sale_information(self):
        for enabled in (True, False):
            response = self.fetch("reports-estate-summary", self.viewer, enabled)
            body = json.loads(response.content)
            keys = set(all_keys(body))
            self.assertFalse(keys & MONEY_KEYS, keys & MONEY_KEYS)
            self.assertFalse(FORBIDDEN & keys)
            text = json.dumps(body)
            for secret in ("Dayo Unit", "Efe Shop", "Femi Package", "Ada Obi", "Bayo"):
                self.assertNotIn(secret, text)
            self.assertEqual(set(body["sales"]), {"plot", "unit", "package", "total", "cancelled"})
            self.assertEqual(body["by_estate"][0]["sales"].keys(), body["sales"].keys())

    def test_a_viewer_sees_the_same_counts_as_a_manager(self):
        _, manager_rows = self.rows(self.manager)
        _, viewer_rows = self.rows(self.viewer)
        for name in manager_rows:
            for key in ("plot", "unit", "package", "total", "cancelled"):
                self.assertEqual(manager_rows[name]["sales"][key], viewer_rows[name]["sales"][key])
            self.assertEqual(manager_rows[name]["plots"], viewer_rows[name]["plots"])

    def test_another_companys_estates_are_never_listed(self):
        data, rows = self.rows()
        self.assertNotIn("B Estate", rows)
        self.assertEqual(set(rows), {"Green Valley", "Royal Gardens"})


class ContractAndPerformanceTests(ReportsBase):
    def test_the_existing_dashboard_payloads_are_unchanged(self):
        self.client.force_authenticate(self.manager)
        home = self.client.get(reverse("dashboard-home")).data
        self.assertEqual(set(home), {"role", "as_of", "attention", "exposure", "ageing", "by_estate", "by_type",
                                     "delay_reasons", "oldest", "workload", "cancelled_last_30_days"})
        self.assertEqual(set(home["exposure"]), {"amount", "buyers", "sales", "fully_paid_amount",
                                                 "fully_paid_buyers", "average_wait_days"})
        self.assertEqual(set(home["by_estate"][0]), {"estate_id", "estate", "amount", "buyers", "sales",
                                                     "open_obligations", "overdue", "oldest_days"})
        self.assertEqual(set(home["by_type"][0]), {"type_id", "type", "open", "overdue", "buyers", "amount", "oldest_days"})

    def test_the_by_estate_money_equals_the_estate_summarys_money_for_exposed_sales(self):
        self.client.force_authenticate(self.manager)
        by_estate = {r["estate"]: r for r in self.client.get(reverse("dashboard-by-estate")).data}
        _, rows = EstateSummaryTests.rows(self)
        for name, row in by_estate.items():          # every active sale here has open work, so the two agree
            self.assertEqual(row["amount"], rows[name]["sales"]["collected"], name)
            self.assertEqual(row["sales"], rows[name]["sales"]["total"], name)

    def test_the_query_count_does_not_grow_with_the_number_of_sales(self):
        counts = {}
        for name in ("reports-sales-by-kind", "reports-exposure-by-kind", "reports-estate-summary"):
            with CaptureQueriesContext(connection) as small:
                self.assertEqual(self.fetch(name).status_code, 200)
            counts[name] = len(small)
        self.more_unit_sales(6)
        for name, before in counts.items():
            with CaptureQueriesContext(connection) as large:
                self.assertEqual(self.fetch(name).status_code, 200)
            self.assertEqual(len(large), before, name)
