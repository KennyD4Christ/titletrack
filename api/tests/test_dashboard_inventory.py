"""Phase 4C-3: GET /api/dashboard/inventory/, the dashboard's inventory summary.

Promises tested: plots and units are counted separately and never added together; the numbers are the boards' own
(they equal the sum of the estates' boards, unregistered plots included, with no row ceiling); a package is one sale,
one sold plot and one sold unit; the part-paid / fully-paid split is for roles with view_sales only; no buyer or money
ever appears; units are absent while PROPERTY_UNITS_ENABLED is off; the existing `home` payload is unchanged.
"""
import json

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from api.tests.test_plot_board_api import FORBIDDEN, all_keys
from api.tests.test_sales_desk_contract import FIXTURES, key_tree
from api.tests.test_unit_sale_api import UnitSaleApiBase
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Company, Estate, Plot, PropertyUnit, Sale

BLOCK = {"total", "available", "sold"}
PAYMENT = {"part_paid", "fully_paid"}


class InventoryBase(UnitSaleApiBase):
    def setUp(self):
        super().setUp()
        # Unregistered plots exist on the board too, so they are counted: make some directly, as an import would.
        self.extra_plots = [Plot.objects.create(company=self.a, estate=self.estate, plot_number=f"E-{i}") for i in range(3)]
        # more available units of several categories
        self.free_apt = ui.register_unit(self.a, self.manager, estate=self.estate, category="apartment", identifier="APT-9")
        self.free_house = ui.register_unit(self.a, self.manager, estate=self.estate, category="terraced_house", identifier="TER-1")
        self.office = ui.register_unit(self.a, self.manager, estate=self.estate2, category="office", identifier="OFF-1")

    def get(self, user=None):
        self.client.force_authenticate(user or self.manager)
        return self.client.get(reverse("dashboard-inventory"))

    def data(self, user=None, enabled=True):
        with override_settings(PROPERTY_UNITS_ENABLED=enabled):
            response = self.get(user)
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return response.data

    def board_totals(self, name, key):
        """Sum the per-estate boards: the independent oracle for the summary's totals."""
        out = {"total": 0, "sold": 0, "fully_paid": 0}
        for estate in (self.estate, self.estate2):
            self.client.force_authenticate(self.manager)
            with override_settings(PROPERTY_UNITS_ENABLED=True):       # the unit board is gated; the plot board is not
                data = self.client.get(reverse(name), {"estate": estate.pk}).data
            for row in data[key]:
                out["total"] += 1
                out["sold"] += row["status"] == "sold"
                out["fully_paid"] += row.get("payment_state") == "fully_paid"
        return out


class AccessTests(InventoryBase):
    def test_md_manager_and_viewer_may_read_it_and_nobody_else(self):
        for user, status in ((self.md, 200), (self.manager, 200), (self.viewer, 200), (self.staff_legal, 403),
                             (self.sales, 403), (self.outsider, 403)):
            self.assertEqual(self.get(user).status_code, status, user.role)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(reverse("dashboard-inventory")).status_code, (401, 403))

    def test_it_is_live_and_private(self):
        self.assertEqual(self.get().headers["Cache-Control"], "private, no-cache")

    def test_the_home_payload_is_unchanged(self):
        self.client.force_authenticate(self.manager)
        home = self.client.get(reverse("dashboard-home")).data
        self.assertNotIn("inventory", home)
        self.assertEqual(set(home), {"role", "as_of", "attention", "exposure", "ageing", "by_estate", "by_type",
                                     "delay_reasons", "oldest", "workload", "cancelled_last_30_days"})


class GateOffTests(InventoryBase):
    def test_units_are_absent_and_plots_are_still_summarised(self):
        data = self.data(enabled=False)
        self.assertFalse(data["units_enabled"])
        self.assertIsNone(data["units"])
        self.assertTrue(all(row["units"] is None for row in data["by_estate"]))
        self.assertEqual(data["plots"]["total"], Plot.objects.filter(company=self.a).count())

    def test_no_unit_is_read_or_named_while_the_gate_is_off(self):
        with override_settings(PROPERTY_UNITS_ENABLED=False), CaptureQueriesContext(connection) as queries:
            response = self.get()
        self.assertFalse([q for q in queries if "tracker_propertyunit" in q["sql"]])
        self.assertNotIn("APT-9", str(response.data))


class CountTests(InventoryBase):
    def test_plots_and_units_are_separate_blocks_with_no_combined_total(self):
        data = self.data()
        self.assertTrue(data["units_enabled"])
        self.assertEqual(set(data), {"as_of", "units_enabled", "plots", "units", "by_estate"})
        self.assertLessEqual(BLOCK, set(data["plots"]))
        self.assertLessEqual(BLOCK, set(data["units"]))
        keys = {k.lower() for k in all_keys(data)}
        self.assertFalse({k for k in keys if "combined" in k or "grand" in k or k in {"inventory_total", "all"}})
        self.assertNotEqual(data["plots"]["total"], data["plots"]["total"] + data["units"]["total"])

    def test_plot_numbers_match_the_boards_including_unregistered_plots(self):
        data = self.data()
        oracle = self.board_totals("plot-board", "plots")
        self.assertEqual(data["plots"]["total"], oracle["total"])
        self.assertEqual(data["plots"]["sold"], oracle["sold"])
        self.assertEqual(data["plots"]["available"], oracle["total"] - oracle["sold"])
        self.assertEqual(data["plots"]["fully_paid"], oracle["fully_paid"])
        self.assertEqual(data["plots"]["part_paid"], oracle["sold"] - oracle["fully_paid"])
        self.assertGreaterEqual(data["plots"]["total"], len(self.extra_plots) + 3)

    def test_unit_numbers_match_the_boards(self):
        data = self.data()
        oracle = self.board_totals("unit-board", "units")
        self.assertEqual((data["units"]["total"], data["units"]["sold"], data["units"]["fully_paid"]),
                         (oracle["total"], oracle["sold"], oracle["fully_paid"]))
        self.assertEqual(data["units"]["available"], oracle["total"] - oracle["sold"])
        self.assertEqual(data["units"]["part_paid"], oracle["sold"] - oracle["fully_paid"])

    def test_the_estate_rows_add_up_to_the_totals_for_each_kind_separately(self):
        data = self.data()
        for kind in ("plots", "units"):
            for field in BLOCK:
                self.assertEqual(sum(row[kind][field] for row in data["by_estate"]), data[kind][field], (kind, field))
        by_name = {row["estate"]: row for row in data["by_estate"]}
        self.assertEqual(by_name["Green Valley"]["plots"], {"total": 2 + 3, "available": 3, "sold": 2})
        self.assertEqual(by_name["Royal Gardens"]["plots"], {"total": 2, "available": 0, "sold": 2})

    def test_categories_are_reported_with_their_backend_labels_in_a_stable_order(self):
        categories = self.data()["units"]["by_category"]
        self.assertEqual([c["category"] for c in categories], ["apartment", "detached_house", "terraced_house", "shop", "office"])
        labels = {c["category"]: c["label"] for c in categories}
        self.assertEqual(labels["detached_house"], "Detached house")
        apartment = categories[0]
        self.assertEqual((apartment["total"], apartment["sold"], apartment["available"]), (2, 1, 1))     # APT-1 sold, APT-9 free
        self.assertEqual(sum(c["total"] for c in categories), self.data()["units"]["total"])

    def test_houses_are_split_into_linked_and_unlinked(self):
        houses = self.data()["units"]["houses"]
        self.assertEqual(houses, {"total": 2, "linked": 1, "unlinked": 1})      # HSE-1 stands on PK-1; TER-1 stands on nothing

    def test_the_numbers_stay_correct_beyond_the_boards_row_ceiling(self):
        with override_settings(INVENTORY_BOARD_MAX_PLOTS=2):
            self.client.force_authenticate(self.manager)
            board = self.client.get(reverse("plot-board"), {"estate": self.estate.pk}).data
            self.assertTrue(board["truncated"])
            data = self.data()
        self.assertEqual(data["plots"]["total"], Plot.objects.filter(company=self.a).count())

    def test_the_query_count_does_not_grow_with_the_inventory(self):
        def count():
            with override_settings(PROPERTY_UNITS_ENABLED=True), CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.get().status_code, 200)
            return len(queries)
        before = count()
        for i in range(6):
            Plot.objects.create(company=self.a, estate=self.estate, plot_number=f"N-{i}")
            ui.register_unit(self.a, self.manager, estate=self.estate, category="shop", identifier=f"S-{i}")
        self.assertEqual(count(), before)


class PackageTests(InventoryBase):
    def test_a_package_is_one_sold_plot_one_sold_unit_and_one_package_never_a_third_kind(self):
        data = self.data()
        self.assertEqual(data["units"]["packages_sold"], 1)
        self.assertEqual(Sale.objects.filter(company=self.a, plot__isnull=False, unit__isnull=False).count(), 1)
        # the package's plot (PK-1) is a sold plot and its house (HSE-1) a sold unit: counted in each, once
        self.client.force_authenticate(self.manager)
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            plots = {r["plot_number"]: r for r in self.client.get(reverse("plot-board"), {"estate": self.estate2.pk}).data["plots"]}
            units = {r["identifier"]: r for r in self.client.get(reverse("unit-board"), {"estate": self.estate2.pk}).data["units"]}
        self.assertEqual((plots["PK-1"]["status"], units["HSE-1"]["status"]), ("sold", "sold"))
        self.assertEqual(plots["PK-1"]["active_sale_id"], units["HSE-1"]["active_sale_id"])
        self.assertNotIn("packages", data["plots"])

    def test_cancelling_the_package_frees_the_plot_and_the_house_and_removes_it_from_the_count(self):
        before = self.data()
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.client.post(reverse("sales-desk-cancel", args=[self.package.pk]), {"reason": "Buyer defaulted"}).status_code, 200)
        after = self.data()
        self.assertEqual(after["units"]["packages_sold"], 0)
        self.assertEqual(before["plots"]["sold"] - after["plots"]["sold"], 1)
        self.assertEqual(before["units"]["sold"] - after["units"]["sold"], 1)
        self.assertEqual(after["plots"]["total"], before["plots"]["total"])
        self.assertEqual(after["units"]["total"], before["units"]["total"])

    def test_a_cancelled_unit_only_sale_is_not_a_package_and_not_sold(self):
        before = self.data()
        self.client.force_authenticate(self.manager)
        response = self.client.post(reverse("sales-desk-cancel", args=[self.us1.pk]), {"reason": "Buyer defaulted"})
        self.assertEqual(response.status_code, 200, response.data)
        after = self.data()
        self.assertEqual(before["units"]["sold"] - after["units"]["sold"], 1)
        self.assertEqual(before["units"]["packages_sold"], after["units"]["packages_sold"])
        self.assertEqual(before["plots"]["sold"], after["plots"]["sold"])


class PermissionTests(InventoryBase):
    def keys_in(self, block):
        return set(block)

    def test_md_and_manager_get_the_payment_split_and_the_viewer_does_not(self):
        for user in (self.md, self.manager):
            data = self.data(user)
            self.assertLessEqual(PAYMENT, set(data["plots"]))
            self.assertLessEqual(PAYMENT, set(data["units"]))
            self.assertTrue(all(PAYMENT <= set(c) for c in data["units"]["by_category"]))
        viewer = self.data(self.viewer)
        self.assertFalse(PAYMENT & set(viewer["plots"]))
        self.assertFalse(PAYMENT & set(viewer["units"]))
        self.assertFalse(any(PAYMENT & set(c) for c in viewer["units"]["by_category"]))
        self.assertFalse(any(PAYMENT & set(r["plots"]) for r in viewer["by_estate"]))
        self.assertEqual(set(viewer["plots"]), BLOCK)

    def test_the_viewers_counts_are_the_same_numbers_without_the_split(self):
        md, viewer = self.data(self.md), self.data(self.viewer)
        for kind in ("plots", "units"):
            for field in BLOCK:
                self.assertEqual(md[kind][field], viewer[kind][field])

    def test_no_buyer_money_date_or_sale_detail_appears_for_any_role(self):
        for user in (self.md, self.manager, self.viewer):
            data = self.data(user)
            self.assertFalse(set(all_keys(data)) & FORBIDDEN, user.role)
            text = str(data)
            for buyer in Buyer.objects.filter(company=self.a):
                self.assertNotIn(buyer.full_name, text)
            self.assertNotIn("amount", " ".join(all_keys(data)))
            self.assertNotIn("price", " ".join(all_keys(data)))
            self.assertNotIn("active_sale_id", all_keys(data))


class IsolationTests(InventoryBase):
    def test_another_companys_inventory_is_never_counted(self):
        before = self.data()
        theirs = Estate.objects.create(company=self.b, name="Their Estate")
        for i in range(4):
            Plot.objects.create(company=self.b, estate=theirs, plot_number=f"T-{i}")
        ui.register_unit(self.b, self.b_manager, estate=theirs, category="shop", identifier="THEIR-1")
        again = self.data()
        self.assertEqual({k: v for k, v in again.items() if k != "as_of"}, {k: v for k, v in before.items() if k != "as_of"})
        theirs_view = self.data(self.b_manager)
        self.assertEqual(theirs_view["plots"]["total"], 4 + 1)      # their own 4, plus the plot the fixture made for them
        self.assertEqual(theirs_view["units"]["total"], 1)
        self.assertNotIn("Green Valley", str(theirs_view))

    def test_a_plot_whose_estate_belongs_to_another_company_is_not_counted(self):
        Plot.objects.filter(pk=self.extra_plots[0].pk).update(company=self.b)
        self.assertEqual(self.data()["plots"]["total"], Plot.objects.filter(company=self.a, estate__company=self.a).count())


class FixtureContractTests(InventoryBase):
    """The React tests of the inventory card run on saved responses. Each saved response must have exactly the real
    API's fields, for each role and for the gate on and off, so the two cannot drift apart unnoticed."""

    def saved(self, name):
        path = FIXTURES / name
        if not path.exists():
            self.skipTest("frontend fixtures not present")
        return json.loads(path.read_text())

    def test_each_inventory_fixture_has_the_real_fields(self):
        cases = {"md": (self.manager, True), "viewer": (self.viewer, True),
                 "md_gate_off": (self.manager, False), "viewer_gate_off": (self.viewer, False)}
        for suffix, (user, enabled) in cases.items():
            real, saved = self.data(user, enabled), self.saved(f"dashboard_inventory_{suffix}.json")
            self.assertEqual(key_tree(real), key_tree(saved), suffix)

    def test_the_saved_numbers_are_internally_consistent(self):
        for suffix in ("md", "viewer", "md_gate_off", "viewer_gate_off"):
            saved = self.saved(f"dashboard_inventory_{suffix}.json")
            for kind in ("plots", "units"):
                block = saved[kind]
                if block is None:
                    continue
                self.assertEqual(block["available"] + block["sold"], block["total"], (suffix, kind))
                self.assertEqual(sum(r[kind]["total"] for r in saved["by_estate"]), block["total"], (suffix, kind))
                if "fully_paid" in block:
                    self.assertEqual(block["part_paid"] + block["fully_paid"], block["sold"], (suffix, kind))
            if saved["units"]:
                self.assertEqual(sum(c["total"] for c in saved["units"]["by_category"]), saved["units"]["total"])
                houses = saved["units"]["houses"]
                self.assertEqual(houses["linked"] + houses["unlinked"], houses["total"])
