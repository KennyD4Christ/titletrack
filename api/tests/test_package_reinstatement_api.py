"""Phase 4D-4 Stage D1: cancelling and reinstating a house-plus-plot package through the API.

No business rule changes here; these tests pin what already holds. A package is ONE sale. Cancelling it takes it out of
every active figure (exposure, collected money, sold inventory) and puts it in the cancelled ones; reinstating puts back
exactly what was there, with nothing counted twice and the house still linked to its plot. A package that was resold
cannot be reinstated, and a sale that is already active cannot be reinstated again.
"""
import csv
import io
from decimal import Decimal

from django.urls import reverse

from api.tests.test_exports_api import ExportBase
from tracker import sales_reports, services
from tracker.models import Obligation, Sale, SaleEvent
from tracker.unit_sale_support import make_unit_sale

D = Decimal
EXPORTS = ("exports-sales", "exports-exposure", "exports-inventory", "exports-units")


class PackageReinstatementBase(ExportBase):
    def csv_rows(self, name, **params):
        text = self.ok(name, **params).content.decode("utf-8").lstrip("\ufeff")
        return list(csv.DictReader(io.StringIO(text)))

    def snapshot(self):
        """Everything a package touches, as plain data, so before / during / after can be compared."""
        sales = self.csv_rows("exports-sales")
        return {
            "sales_by_kind": sales_reports.sales_by_kind(self.a),
            "exposure_by_kind": sales_reports.exposure_by_kind(self.a),
            "estate_summary": sales_reports.estate_summary(self.a, include_payment=True, units_enabled=True),
            "sales_csv": sales,
            "exposure_csv": self.csv_rows("exports-exposure"),
            "inventory_csv": self.csv_rows("exports-inventory"),
            "units_csv": self.csv_rows("exports-units"),
            "package_row": next(r for r in sales if int(r["sale_id"]) == self.package.pk),
            "obligations": Obligation.objects.filter(sale=self.package).count(),
            "active_on_plot": Sale.objects.filter(plot=self.house_plot, status="active").count(),
            "active_on_unit": Sale.objects.filter(unit=self.package.unit, status="active").count(),
            "package_sales_rows": len(Sale.objects.filter(plot=self.house_plot)),
        }

    def reinstate(self, sale=None, note="Cancelled by mistake"):
        return self.post("sales-desk-reinstate", (sale or self.package).pk, {"note": note})

    def cancel(self, sale=None):
        response = self.post("sales-desk-cancel", (sale or self.package).pk, {"reason": "Buyer withdrew"})
        self.assertEqual(response.status_code, 200, response.data)

    def can_reinstate(self, sale=None):
        return self.call("sales-desk-detail", (sale or self.package).pk).data["can"]["reinstate"]

    def inventory(self, estate_name):
        return next(r for r in self.csv_rows("exports-inventory") if r["estate"] == estate_name)

    def unit_row(self, identifier):
        return next(r for r in self.csv_rows("exports-units") if r["unit_identifier"] == identifier)


class CancelAndReinstateTests(PackageReinstatementBase):
    def test_reinstating_puts_back_exactly_what_was_there_in_every_report_and_export(self):
        before = self.snapshot()
        self.cancel()
        response = self.reinstate()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "active")
        after = self.snapshot()
        for key in before:
            self.assertEqual(after[key], before[key], key)

    def test_while_cancelled_the_package_is_in_the_cancelled_figures_only(self):
        before = self.snapshot()
        self.cancel()
        mid = self.snapshot()
        report = mid["sales_by_kind"]
        self.assertEqual((report["active"]["package"]["sales"], report["cancelled"]["package"]["sales"]), (0, 1))
        self.assertEqual(report["cancelled"]["package"]["payments_recorded"], D("400"))
        self.assertEqual(report["active"]["total"]["sales"], before["sales_by_kind"]["active"]["total"]["sales"] - 1)
        self.assertEqual(report["active"]["total"]["collected"], before["sales_by_kind"]["active"]["total"]["collected"] - D("400"))
        exposure = mid["exposure_by_kind"]
        self.assertEqual(exposure["amount"], before["exposure_by_kind"]["amount"] - D("400"))
        self.assertEqual(exposure["sales"], before["exposure_by_kind"]["sales"] - 1)
        self.assertEqual({r["kind"]: r["sales"] for r in exposure["by_kind"]}["package"], 0)
        royal = {r["estate"]: r for r in mid["estate_summary"]["by_estate"]}["Royal Gardens"]["sales"]
        self.assertEqual((royal["package"], royal["cancelled"]), (0, 1))

    def test_while_cancelled_the_sales_export_keeps_one_row_with_no_collected_money(self):
        self.cancel()
        rows = [r for r in self.csv_rows("exports-sales") if r["sale_kind"] == "package"]
        self.assertEqual(len(rows), 1)                                         # still ONE row, not two
        row = rows[0]
        self.assertEqual((row["status"], row["plot_number"], row["unit_identifier"]), ("cancelled", "PK-1", "HSE-1"))
        self.assertEqual((row["collected"], row["balance_due"], row["payment_state"]), ("", "", ""))
        self.assertEqual(row["payments_on_cancelled_sale"], "400.00")
        self.assertNotEqual(row["cancelled_on"], "")

    def test_while_cancelled_the_plot_and_the_house_are_both_available_again_and_the_exposure_file_drops_it(self):
        before_inventory = self.inventory("Royal Gardens")
        self.cancel()
        royal = self.inventory("Royal Gardens")
        self.assertEqual(int(royal["plots_sold"]), int(before_inventory["plots_sold"]) - 1)       # PK-1 is free
        self.assertEqual(int(royal["units_sold"]), int(before_inventory["units_sold"]) - 1)       # HSE-1 is free
        self.assertEqual(int(royal["plots_available"]), int(before_inventory["plots_available"]) + 1)
        self.assertEqual(int(royal["units_available"]), int(before_inventory["units_available"]) + 1)
        self.assertEqual(self.unit_row("HSE-1")["status"], "available")
        package_line = next(r for r in self.csv_rows("exports-exposure") if r["name"] == "House and plot package")
        self.assertEqual((package_line["sales"], package_line["amount"]), ("0", "0.00"))

    def test_after_reinstating_the_house_is_sold_again_still_linked_to_its_plot_and_nothing_is_double_counted(self):
        self.cancel()
        self.assertEqual(self.reinstate().status_code, 200)
        self.assertEqual(self.unit_row("HSE-1")["status"], "sold")
        self.assertEqual(self.unit_row("HSE-1")["linked_plot_number"], "PK-1")
        unit = self.package.unit
        unit.refresh_from_db()
        self.assertEqual(unit.underlying_plot_id, self.house_plot.pk)
        self.assertEqual(Sale.objects.filter(plot=self.house_plot).count(), 1)         # one Sale row for house AND plot
        self.assertEqual(Sale.objects.filter(unit=unit).count(), 1)
        self.assertEqual(Sale.objects.filter(plot=self.house_plot, status="active").count(), 1)
        self.assertEqual(Sale.objects.filter(unit=unit, status="active").count(), 1)
        report = sales_reports.sales_by_kind(self.a)
        self.assertEqual((report["active"]["package"]["sales"], report["cancelled"]["package"]["sales"]), (1, 0))
        self.assertEqual(report["active"]["total"]["sales"], 6)
        royal = self.inventory("Royal Gardens")
        self.assertEqual((royal["plots_sold"], royal["units_sold"]), ("2", "2"))       # the plot and the house, each once

    def test_the_sale_record_is_restored_and_the_history_shows_both_steps(self):
        obligations_before = Obligation.objects.filter(sale=self.package).count()
        self.assertFalse(self.can_reinstate())                                         # active: not offered
        self.cancel()
        sale = Sale.objects.get(pk=self.package.pk)
        self.assertEqual(sale.status, "cancelled")
        self.assertIsNotNone(sale.cancelled_at)
        self.assertEqual(sale.cancel_reason, "Buyer withdrew")
        self.assertTrue(self.can_reinstate())                                          # cancelled and free: offered
        self.assertEqual(self.reinstate(note="Cancelled by mistake").status_code, 200)
        sale = Sale.objects.get(pk=self.package.pk)
        self.assertEqual((sale.status, sale.cancelled_at, sale.cancelled_by_id, sale.cancel_reason), ("active", None, None, ""))
        actions = list(sale.events.order_by("id").values_list("action", flat=True))
        self.assertEqual(actions[-2:], [SaleEvent.Action.CANCELLED, SaleEvent.Action.REINSTATED])
        self.assertEqual(actions.count(SaleEvent.Action.REINSTATED), 1)
        self.assertEqual(Obligation.objects.filter(sale=sale).count(), obligations_before)     # none duplicated, none lost
        self.assertFalse(self.can_reinstate())

    def test_a_fully_paid_package_returns_its_full_payment_and_its_post_sale_work(self):
        package = Sale.objects.get(pk=self.package.pk)
        services.record_payment(package, self.manager, D("600"))                     # the remaining 600 of 1,000
        package = Sale.objects.get(pk=self.package.pk)
        self.assertEqual(package.amount_paid, package.price)
        before = self.snapshot()
        self.assertEqual(before["package_row"]["payment_state"], "fully_paid")
        self.assertGreater(before["obligations"], 1)                                 # post-sale work exists (deed etc.)
        self.cancel()
        mid = self.snapshot()
        self.assertEqual(mid["package_row"]["payments_on_cancelled_sale"], "1000.00")
        self.assertEqual(mid["exposure_by_kind"]["amount"], before["exposure_by_kind"]["amount"] - D("1000"))
        self.assertEqual(self.reinstate().status_code, 200)
        self.assertEqual(self.snapshot(), before)


class RefusalTests(PackageReinstatementBase):
    def resell(self):
        return make_unit_sale(self.a, self.package.unit, plot=self.house_plot, price=2000, paid=300)

    def test_a_package_that_was_resold_cannot_be_reinstated_and_the_figures_do_not_double_count(self):
        self.cancel()
        again = self.resell()
        self.assertFalse(self.can_reinstate())
        response = self.reinstate()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["detail"], "The plot has been sold again, so this cancelled sale cannot be reinstated.")
        self.assertEqual(Sale.objects.get(pk=self.package.pk).status, "cancelled")
        self.assertEqual(Sale.objects.get(pk=again.pk).status, "active")
        report = sales_reports.sales_by_kind(self.a)
        self.assertEqual((report["active"]["package"]["sales"], report["cancelled"]["package"]["sales"]), (1, 1))
        self.assertEqual(sales_reports.exposure_by_kind(self.a)["by_kind"][2]["sales"], 1)        # the new package only
        rows = [r for r in self.csv_rows("exports-sales") if r["sale_kind"] == "package"]
        self.assertEqual(sorted(r["status"] for r in rows), ["active", "cancelled"])             # two sales, two rows
        royal = self.inventory("Royal Gardens")
        self.assertEqual((royal["plots_sold"], royal["units_sold"]), ("2", "2"))                 # held once, by the new sale

    def test_a_failed_reinstatement_changes_nothing(self):
        self.cancel()
        self.resell()
        before = self.snapshot()
        events = SaleEvent.objects.filter(sale=self.package).count()
        self.assertEqual(self.reinstate().status_code, 409)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(SaleEvent.objects.filter(sale=self.package).count(), events)

    def test_once_the_resale_is_cancelled_the_original_can_be_reinstated_again(self):
        self.cancel()
        again = self.resell()
        self.assertEqual(self.reinstate().status_code, 409)
        self.cancel(again)
        self.assertTrue(self.can_reinstate())
        self.assertEqual(self.reinstate().status_code, 200)
        report = sales_reports.sales_by_kind(self.a)
        self.assertEqual((report["active"]["package"]["sales"], report["cancelled"]["package"]["sales"]), (1, 1))

    def test_an_already_active_sale_cannot_be_reinstated_and_nothing_changes(self):
        before = self.snapshot()
        events = SaleEvent.objects.filter(sale=self.package).count()
        response = self.reinstate()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["detail"], "Only a cancelled sale can be reinstated.")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(SaleEvent.objects.filter(sale=self.package).count(), events)

    def test_reinstating_twice_is_refused_the_second_time_and_the_figures_stay_those_of_one_active_sale(self):
        self.cancel()
        self.assertEqual(self.reinstate().status_code, 200)
        after_first = self.snapshot()
        second = self.reinstate()
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.data["detail"], "Only a cancelled sale can be reinstated.")
        self.assertEqual(self.snapshot(), after_first)
        self.assertEqual(Sale.objects.get(pk=self.package.pk).events.filter(action=SaleEvent.Action.REINSTATED).count(), 1)

    def test_another_companys_manager_cannot_reinstate_it(self):
        self.cancel()
        self.client.force_authenticate(self.b_manager)
        response = self.client.post(reverse("sales-desk-reinstate", args=[self.package.pk]), {}, format="json")
        self.assertIn(response.status_code, (403, 404))
        self.assertEqual(Sale.objects.get(pk=self.package.pk).status, "cancelled")
