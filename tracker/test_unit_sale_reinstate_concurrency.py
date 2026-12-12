"""Reinstating a cancelled sale shares the row-lock protocol of selling (Phase 3B).

reinstate_sale now locks what the sale holds, in the order create_sale and the inventory services use (the plot, then
the unit, each FOR NO KEY UPDATE) before it looks at the sale's own row, so a reinstatement and a new sale of the same
plot or unit run one at a time and the check it makes is exact. Before, it locked only the sale's own row: two such
transactions could both pass the check, and the database's unique index then failed one of them with an unexplained
IntegrityError.

The order is established for real, with separate connections and no mocking: one transaction holds the plot or unit open,
the test waits until pg_stat_activity shows the other blocked on that row, and only then lets the first commit (the same
helpers as tracker/test_sale_plot_locking.py). A new SALE OF A UNIT is created here by a small stand-in that follows the
protocol the future service will (lock the unit, then insert), because that service does not exist yet."""
from datetime import date
from unittest import skipUnless

from django.db import connection, transaction
from django.test import TransactionTestCase

from importer.tests.helpers import make_company_with_types
from tracker import inventory_services as inv
from tracker import services
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, PropertyUnit, Sale
from tracker.test_sale_plot_locking import Held, Runner, wait_until_blocked
from tracker.unit_sale_support import make_unit_sale


@skipUnless(connection.vendor == "postgresql", "needs row-level locks and separate connections")
class ReinstateVersusNewSaleTests(TransactionTestCase):
    PLOT_LOCK = ("tracker_plot", "FOR NO KEY UPDATE")
    UNIT_LOCK = ("tracker_propertyunit", "FOR NO KEY UPDATE")

    def setUp(self):
        self.a, self.mgr = make_company_with_types()
        self.estate = inv.create_estate(self.a, self.mgr, name="Green Valley")
        self.plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="A-5")
        self.buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        self.flat = ui.register_unit(self.a, self.mgr, estate=self.estate, category="apartment", identifier="APT-1")
        self._held, self._running = [], []
        self.addCleanup(self._tidy)

    def _tidy(self):
        for held in self._held:
            held.release()
        for runner in self._running:
            runner.join(30)

    def hold(self, work):
        held = Held(work)
        self._held.append(held)
        return held.start()

    def run_in_thread(self, work):
        runner = Runner(work)
        self._running.append(runner)
        runner.start()
        return runner

    def cancelled_plot_sale(self):
        sale = services.create_sale(self.a, self.plot, self.buyer, 1000, date(2026, 1, 5), actor=self.mgr)
        return services.cancel_sale(sale, self.mgr, "entered by mistake")

    def cancelled_unit_sale(self):
        sale = make_unit_sale(self.a, self.flat, obligations=False)
        return services.cancel_sale(sale, self.mgr, "entered by mistake")

    def new_plot_sale(self):
        """The way a person records a sale (add_sale), so a duplicate is reported as PlotOccupied."""
        return lambda: services.add_sale(self.a, self.mgr, estate=self.estate, plot_number="A-5", price=1000,
                                         sale_date=date(2026, 2, 1), buyer=self.buyer)

    def new_unit_sale(self):
        def work():                                   # the protocol: lock the unit, then insert
            with transaction.atomic():
                PropertyUnit.objects.select_for_update(no_key=True, of=("self",)).get(pk=self.flat.pk)
                return make_unit_sale(self.a, self.flat, obligations=False)
        return work

    def active_on_plot(self):
        return Sale.objects.filter(plot=self.plot, status=Sale.Status.ACTIVE).count()

    def active_on_unit(self):
        return Sale.objects.filter(unit=self.flat, status=Sale.Status.ACTIVE).count()

    def test_a_reinstatement_that_commits_first_makes_the_new_plot_sale_say_so(self):
        cancelled = self.cancelled_plot_sale()
        reinstate = self.hold(lambda: services.reinstate_sale(cancelled, self.mgr))
        sale = self.run_in_thread(self.new_plot_sale())
        wait_until_blocked(*self.PLOT_LOCK)
        self.assertTrue(sale.is_alive(), "the new sale waits for the reinstatement")
        reinstate.release()
        sale.finish()
        self.assertIsNone(reinstate.error)
        self.assertIsInstance(sale.error, services.PlotOccupied, sale.error)
        self.assertEqual(self.active_on_plot(), 1)

    def test_a_new_plot_sale_that_commits_first_makes_the_reinstatement_say_so(self):
        cancelled = self.cancelled_plot_sale()
        sale = self.hold(self.new_plot_sale())
        reinstate = self.run_in_thread(lambda: services.reinstate_sale(cancelled, self.mgr))
        wait_until_blocked(*self.PLOT_LOCK)
        self.assertTrue(reinstate.is_alive(), "the reinstatement waits for the new sale")
        sale.release()
        reinstate.finish()
        self.assertIsNone(sale.error)
        self.assertIsInstance(reinstate.error, services.SaleStateError, reinstate.error)
        self.assertIn("plot has been sold again", str(reinstate.error))
        self.assertEqual(self.active_on_plot(), 1)
        self.assertEqual(Sale.objects.get(pk=cancelled.pk).status, Sale.Status.CANCELLED)

    def test_a_new_unit_sale_that_commits_first_makes_the_unit_reinstatement_say_so(self):
        cancelled = self.cancelled_unit_sale()
        sale = self.hold(self.new_unit_sale())
        reinstate = self.run_in_thread(lambda: services.reinstate_sale(cancelled, self.mgr))
        wait_until_blocked(*self.UNIT_LOCK)
        self.assertTrue(reinstate.is_alive(), "the reinstatement waits on the UNIT's lock")
        sale.release()
        reinstate.finish()
        self.assertIsNone(sale.error)
        self.assertIsInstance(reinstate.error, services.SaleStateError, reinstate.error)
        self.assertIn("unit has been sold again", str(reinstate.error))
        self.assertEqual(self.active_on_unit(), 1)
        self.assertEqual(Sale.objects.get(pk=cancelled.pk).status, Sale.Status.CANCELLED)

    def test_a_unit_reinstatement_that_commits_first_holds_the_unit_against_a_new_sale(self):
        cancelled = self.cancelled_unit_sale()
        reinstate = self.hold(lambda: services.reinstate_sale(cancelled, self.mgr))
        sale = self.run_in_thread(self.new_unit_sale())
        wait_until_blocked(*self.UNIT_LOCK)
        self.assertTrue(sale.is_alive())
        reinstate.release()
        sale.finish()
        self.assertIsNone(reinstate.error)
        self.assertIsNotNone(sale.error, "the unit is sold again by the reinstated sale: the new one cannot be recorded")
        self.assertEqual(self.active_on_unit(), 1)

    def test_two_reinstatements_of_two_cancelled_sales_of_one_plot_leave_exactly_one_active(self):
        first = self.cancelled_plot_sale()
        second = services.cancel_sale(services.create_sale(self.a, self.plot, self.buyer, 900, date(2026, 3, 1),
                                                           actor=self.mgr), self.mgr, "also a mistake")
        winner = self.hold(lambda: services.reinstate_sale(first, self.mgr))
        loser = self.run_in_thread(lambda: services.reinstate_sale(second, self.mgr))
        wait_until_blocked(*self.PLOT_LOCK)
        winner.release()
        loser.finish()
        self.assertIsNone(winner.error)
        self.assertIsInstance(loser.error, services.SaleStateError, loser.error)   # not an unexplained IntegrityError
        self.assertEqual(self.active_on_plot(), 1)
