"""Readers and workflows that used to assume every sale has a plot (Phase 3B): the dashboard report by estate, the
estate-has-sales rule, the importer's duplicate check, and reinstating a cancelled sale.

Sales of units are built as plain valid rows (tracker/unit_sale_support.py); the service that creates them is a later
milestone. Every oracle here is computed in Python from the sales themselves, independently of the SQL under test."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection
from django.test.utils import CaptureQueriesContext

from importer.tests.test_validation_and_commit import ImportBase, row
from importer.validation import validate_import
from tracker import inventory_services as inv
from tracker import reports, services
from tracker import sale_inventory as si
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Company, Estate, Obligation, Plot, Sale, SaleEvent, User
from tracker.test_sale_inventory import SaleInventoryBase
from tracker.unit_sale_support import make_unit_sale


# ------------------------------------------------------------------------------------------------- dashboard reports
class ReportsByEstateTests(SaleInventoryBase):
    def oracle(self):
        """Per estate, worked out in Python from each sale's own estate."""
        out = defaultdict(lambda: {"amount": Decimal("0"), "sales": 0, "buyers": set(), "open": 0})
        for sale in services.exposure_sales(self.a).select_related(*si.select_related_paths()):
            row_ = out[si.estate_id_of(sale)]
            row_["amount"] += sale.amount_paid
            row_["sales"] += 1
            row_["buyers"].add(sale.buyer_id)
        for ob in services.open_obligations(self.a).select_related("sale__plot", "sale__unit"):
            out[si.estate_id_of(ob.sale)]["open"] += 1
        return out

    def test_unit_only_package_and_plot_sales_each_land_in_their_own_estate(self):
        rows = {r["estate_id"]: r for r in reports.by_estate(self.a)}
        self.assertNotIn(None, rows, "no sale may fall into an estate-less group")
        self.assertEqual(set(rows), {self.e1.pk, self.e2.pk})
        self.assertEqual((rows[self.e1.pk]["estate"], rows[self.e2.pk]["estate"]), ("Green Valley", "Palm Heights"))
        for estate_id, expected in self.oracle().items():
            got = rows[estate_id]
            self.assertEqual((got["amount"], got["sales"], got["buyers"], got["open_obligations"]),
                             (expected["amount"], expected["sales"], len(expected["buyers"]), expected["open"]),
                             rows[estate_id]["estate"])
        self.assertEqual(rows[self.e2.pk]["sales"], 1, "the estate that has only a unit-only sale is reported")
        self.assertEqual(rows[self.e2.pk]["amount"], Decimal("1000"))

    def test_every_sale_is_counted_once_across_the_estates(self):
        total = services.exposure(self.a)
        self.assertEqual(sum(r["sales"] for r in reports.by_estate(self.a)), total["sales"])
        self.assertEqual(total["sales"], 4, "unit-only and package sales are part of the exposure")
        self.assertEqual(sum(r["amount"] for r in reports.by_estate(self.a)), total["amount"])

    def test_overdue_and_oldest_follow_a_unit_only_sales_own_estate(self):
        Obligation.objects.filter(sale=self.unit_sale_e2).update(started_on=date(2020, 1, 1), due_date=date(2020, 2, 1))
        rows = {r["estate_id"]: r for r in reports.by_estate(self.a)}
        self.assertGreaterEqual(rows[self.e2.pk]["overdue"], 1)
        self.assertGreater(rows[self.e2.pk]["oldest_days"], 365)
        self.assertLess(rows[self.e1.pk]["oldest_days"], 365)

    def test_oldest_cases_and_my_queue_read_a_unit_sales_estate_without_extra_queries(self):
        Obligation.objects.update(owner=self.mgr)
        with self.assertNumQueries(1):
            cases = list(reports.oldest_cases(self.a, limit=20))
            seen = {(si.estate_name_of(o.sale), si.plot_number_of(o.sale), o.sale.buyer.full_name) for o in cases}
        self.assertIn(("Palm Heights", None, "Unit Buyer"), seen)
        with self.assertNumQueries(1):
            queue = list(services.my_queue(self.mgr))
            [(si.estate_name_of(o.sale), si.plot_number_of(o.sale)) for o in queue]
        self.assertEqual(len(queue), len(cases))

    def test_a_cancelled_unit_sale_leaves_the_report_like_any_cancelled_sale(self):
        services.cancel_sale(self.unit_sale_e2, self.mgr, "buyer withdrew")
        rows = {r["estate_id"]: r for r in reports.by_estate(self.a)}
        self.assertNotIn(self.e2.pk, rows)


# ------------------------------------------------------------------------------------------------ estate has sales
class EstateHasSalesTests(SaleInventoryBase):
    def test_an_estate_whose_only_sale_is_of_a_unit_has_sales(self):
        e3 = inv.create_estate(self.a, self.mgr, name="Lake View")
        self.assertFalse(inv.estate_has_sales(e3))
        flat = ui.register_unit(self.a, self.mgr, estate=e3, category="apartment", identifier="L-1")
        make_unit_sale(self.a, flat, status=Sale.Status.CANCELLED, obligations=False)
        self.assertTrue(inv.estate_has_sales(e3), "a cancelled sale is history too")
        self.assertFalse(inv.estate_has_sales(inv.create_estate(self.a, self.mgr, name="Empty Fields")))

    def test_renaming_such_an_estate_needs_a_reason(self):
        e3 = inv.create_estate(self.a, self.mgr, name="Lake View")
        flat = ui.register_unit(self.a, self.mgr, estate=e3, category="apartment", identifier="L-1")
        make_unit_sale(self.a, flat, obligations=False)
        with self.assertRaises(ValueError):
            inv.edit_estate(e3, self.mgr, name="Lake Vista")
        inv.edit_estate(e3, self.mgr, name="Lake Vista", reason="renamed by the developer")
        self.assertEqual(Estate.objects.get(pk=e3.pk).name, "Lake Vista")

    def test_plot_estates_behave_as_before(self):
        self.assertTrue(inv.estate_has_sales(self.e1))
        self.assertTrue(inv.estate_has_sales(self.e2), "its only sale is of a unit")


# -------------------------------------------------------------------------------------------------------- importer
class ImporterWithUnitSalesTests(ImportBase):
    def setUp(self):
        super().setUp()
        self.estate = Estate.objects.create(company=self.co, name="Green Valley")
        flat = ui.register_unit(self.co, self.manager, estate=self.estate, category="apartment", identifier="APT-1")
        self.unit_sale = make_unit_sale(self.co, flat, obligations=False)

    def test_a_unit_only_sale_no_longer_breaks_the_dry_run(self):
        """It used to raise AttributeError (the duplicate check read sale.plot.estate for every active sale)."""
        report, _ = validate_import(self.batch([row(plot="A-1"), row(plot="A-2", buyer="Bayo Lawal")]))
        self.assertEqual(report["summary"]["errors"], 0)
        self.assertEqual(report["summary"]["conflicts"], 0)

    def test_plot_duplicates_are_still_detected_alongside_a_unit_only_sale(self):
        plot = Plot.objects.create(company=self.co, estate=self.estate, plot_number="A-30")
        services.create_sale(self.co, plot, Buyer.objects.create(company=self.co, full_name="Someone Else"),
                             1000, date(2026, 1, 1), 100)
        report, _ = validate_import(self.batch([row(plot="A-30", buyer="Another", price=1000)]))
        self.assertEqual(report["summary"]["conflicts"], 1)
        self.assertTrue(any(i["level"] == "conflict" and "Someone Else" in i["message"] for i in report["issues"]))

    def test_a_unit_whose_identifier_equals_a_plot_number_is_an_identifier_conflict_not_a_sold_plot_conflict(self):
        """Since Stage C a plot row may not share an identifier with a unit of the same estate (the inventory registry would
        refuse it at commit), so the row is a conflict. It must still not be mistaken for a SOLD PLOT: the unit's sale is
        not a sale of any plot, and the message must say what is really in the way."""
        flat = ui.register_unit(self.co, self.manager, estate=self.estate, category="shop", identifier="B-5")
        make_unit_sale(self.co, flat, obligations=False)
        report, _ = validate_import(self.batch([row(plot="B-5")]))
        self.assertEqual((report["summary"]["conflicts"], report["summary"]["errors"], report["summary"]["to_import"]), (1, 0, 0))
        (issue,) = [i for i in report["issues"] if i["level"] == "conflict"]
        self.assertIn("property unit", issue["message"])
        self.assertNotIn("already sold", issue["message"])


# ------------------------------------------------------------------------------------------------ reinstatement
class ReinstatementBase(SaleInventoryBase):
    def cancel(self, sale):
        services.cancel_sale(sale, self.mgr, "entered by mistake")
        return Sale.objects.get(pk=sale.pk)


class ReinstatementHelperTests(ReinstatementBase):
    def test_a_unit_only_sale_is_not_blocked_by_another_units_active_sale(self):
        """The bug this replaces: reinstate asked for active sales on `plot=None`, which means "plot IS NULL", so ANY other
        active unit-only sale wrongly blocked it."""
        cancelled = self.cancel(self.unit_sale_e1)
        self.assertEqual(Sale.objects.filter(unit__isnull=False, plot__isnull=True, status="active").count(), 1)
        self.assertIsNone(services.reinstatement_blocker(cancelled))

    def test_a_unit_only_sale_is_blocked_when_its_own_unit_was_sold_again(self):
        cancelled = self.cancel(self.unit_sale_e1)
        make_unit_sale(self.a, self.flat1, obligations=False)
        self.assertEqual(services.reinstatement_blocker(cancelled),
                         "The unit has been sold again, so this cancelled sale cannot be reinstated.")

    def test_a_plot_sale_keeps_its_original_wording(self):
        cancelled = self.cancel(self.plot_sale)
        self.assertIsNone(services.reinstatement_blocker(cancelled))
        buyer = Buyer.objects.create(company=self.a, full_name="Second Buyer")
        services.create_sale(self.a, self.plot_sale.plot, buyer, 1000, date(2026, 2, 1), 0)
        self.assertEqual(services.reinstatement_blocker(cancelled),
                         "The plot has been sold again, so this cancelled sale cannot be reinstated.")

    def test_a_package_sale_is_blocked_by_a_second_package_sale_of_the_same_house(self):
        cancelled = self.cancel(self.package)
        self.assertIsNone(services.reinstatement_blocker(cancelled))
        make_unit_sale(self.a, self.house, plot=self.house_plot, obligations=False)
        self.assertIn("has been sold again", services.reinstatement_blocker(cancelled))

    def test_the_sale_itself_never_blocks_itself(self):
        self.assertIsNone(services.reinstatement_blocker(self.unit_sale_e1))        # active, and the only one on its unit
        self.assertIsNone(services.reinstatement_blocker(self.plot_sale))

    def test_the_helper_is_read_only_and_takes_no_lock(self):
        cancelled = self.cancel(self.package)
        with CaptureQueriesContext(connection) as queries:
            services.reinstatement_blocker(cancelled)
        sql = " ".join(q["sql"] for q in queries).upper()
        self.assertEqual(len(queries), 2, "one question for the plot, one for the unit")
        self.assertNotIn("FOR UPDATE", sql)
        self.assertNotIn("FOR NO KEY UPDATE", sql)
        self.assertNotRegex(sql, r"\b(INSERT|UPDATE|DELETE)\b")


class ReinstateSaleTests(ReinstatementBase):
    def test_a_unit_only_sale_is_reinstated_and_recorded_like_any_other(self):
        cancelled = self.cancel(self.unit_sale_e1)
        other_active = Sale.objects.filter(status="active").exclude(pk=cancelled.pk).count()
        sale = services.reinstate_sale(cancelled, self.mgr, "cancelled by mistake")
        self.assertEqual(sale.status, Sale.Status.ACTIVE)
        self.assertEqual((sale.cancelled_at, sale.cancelled_by, sale.cancel_reason), (None, None, ""))
        self.assertEqual(Sale.objects.filter(status="active").count(), other_active + 1)
        self.assertEqual(sale.events.filter(action=SaleEvent.Action.REINSTATED).count(), 1)
        self.assertTrue(Obligation.objects.filter(sale=sale).exists())

    def test_a_unit_only_sale_is_refused_when_its_unit_was_sold_again_and_nothing_changes(self):
        cancelled = self.cancel(self.unit_sale_e1)
        make_unit_sale(self.a, self.flat1, obligations=False)
        with self.assertRaises(services.SaleStateError) as caught:
            services.reinstate_sale(cancelled, self.mgr)
        self.assertIn("unit has been sold again", str(caught.exception))
        self.assertEqual(Sale.objects.get(pk=cancelled.pk).status, Sale.Status.CANCELLED)
        self.assertEqual(cancelled.events.filter(action=SaleEvent.Action.REINSTATED).count(), 0)

    def test_a_package_sale_is_reinstated_when_its_house_and_plot_are_free(self):
        cancelled = self.cancel(self.package)
        self.assertEqual(services.reinstate_sale(cancelled, self.mgr).status, Sale.Status.ACTIVE)

    def test_a_plot_sale_is_reinstated_and_refused_exactly_as_before(self):
        cancelled = self.cancel(self.plot_sale)
        buyer = Buyer.objects.create(company=self.a, full_name="Second Buyer")
        second = services.create_sale(self.a, self.plot_sale.plot, buyer, 1000, date(2026, 2, 1), 0)
        with self.assertRaises(services.SaleStateError) as caught:
            services.reinstate_sale(cancelled, self.mgr)
        self.assertEqual(str(caught.exception),
                         "The plot has been sold again, so this cancelled sale cannot be reinstated.")
        services.cancel_sale(second, self.mgr, "second buyer withdrew")
        self.assertEqual(services.reinstate_sale(cancelled, self.mgr).status, Sale.Status.ACTIVE)

    def test_the_other_refusals_are_unchanged(self):
        with self.assertRaises(services.SaleStateError) as caught:
            services.reinstate_sale(self.unit_sale_e1, self.mgr)                    # active: nothing to reinstate
        self.assertEqual(str(caught.exception), "Only a cancelled sale can be reinstated.")
        other = User.objects.create_user("outsider", password="x", company=Company.objects.create(name="B"), role="manager")
        cancelled = self.cancel(self.unit_sale_e1)
        with self.assertRaises(PermissionDenied):
            services.reinstate_sale(cancelled, other)
        with self.assertRaises(Sale.DoesNotExist):
            services.reinstate_sale(Sale(pk=10 ** 9), self.mgr)

    def test_a_writer_that_bypassed_the_checks_is_still_answered_accurately(self):
        """The check is made to pass here (as if a writer got in after it), so it is the database's unique index that
        refuses; the service then asks again, outside the failed savepoint, and reports it as sold again."""
        cancelled = self.cancel(self.unit_sale_e1)
        make_unit_sale(self.a, self.flat1, obligations=False)
        real, calls = services.reinstatement_blocker, []

        def first_call_misses_it(sale):
            calls.append(sale.pk)
            return None if len(calls) == 1 else real(sale)

        with mock.patch.object(services, "reinstatement_blocker", side_effect=first_call_misses_it), \
                self.assertRaises(services.SaleStateError) as caught:
            services.reinstate_sale(cancelled, self.mgr)
        self.assertIn("unit has been sold again", str(caught.exception))
        self.assertEqual(len(calls), 2)
        self.assertEqual(Sale.objects.get(pk=cancelled.pk).status, Sale.Status.CANCELLED)

    def test_an_integrity_error_that_is_not_a_resale_is_raised_unchanged(self):
        cancelled = self.cancel(self.unit_sale_e1)
        error = IntegrityError("boom")
        with mock.patch.object(Sale, "save", side_effect=error), self.assertRaises(IntegrityError) as caught:
            services.reinstate_sale(cancelled, self.mgr)
        self.assertIs(caught.exception, error)
