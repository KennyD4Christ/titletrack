"""Selling units and packages while other transactions run (Phase 3C): the order is established for real.

Same method as tracker/test_sale_plot_locking.py and tracker/test_unit_link_concurrency.py: separate connections, no
mocking of locks. One transaction holds its locks open while another is started; the test waits until
pg_stat_activity shows the second one BLOCKED on a row lock in a statement against the table in question, and only
then lets the first commit. A sale takes its locks in the order plot -> unit (FOR NO KEY UPDATE), which is also the
order of reinstate_sale and of the link services, so none of these can deadlock; the tests would hang (and fail by
timeout) if they could.

What is asserted is always the OUTCOME: exactly one winner, the loser's refusal is a domain error (never an
unexplained IntegrityError), and the loser wrote nothing at all (not even its buyer).
"""
import threading
from datetime import date
from unittest import skipUnless

from django.db import connection
from django.test import TransactionTestCase

from importer.tests.helpers import make_company_with_types
from tracker import inventory_services as inv
from tracker import services
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Payment, PropertyUnit, Sale, SaleEvent
from tracker.test_sale_plot_locking import Held, Runner, wait_until_blocked


@skipUnless(connection.vendor == "postgresql", "needs row-level locks, triggers and separate connections")
class UnitSaleConcurrencyTests(TransactionTestCase):
    PLOT_SALE_LOCK = ("tracker_plot", "FOR NO KEY UPDATE")                 # a sale waiting for the plot
    UNIT_SALE_LOCK = ("tracker_propertyunit", "FOR NO KEY UPDATE")         # a sale waiting for the unit
    PLOT_LINK_LOCK = ("tracker_plot", "FOR UPDATE")                        # a link change waiting for the plot
    UNIT_LINK_LOCK = ("tracker_propertyunit", "FOR UPDATE")                # a link change waiting for the unit

    def setUp(self):
        self.a, self.mgr = make_company_with_types()
        self.estate = inv.create_estate(self.a, self.mgr, name="Green Valley")
        self.plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="A-5")
        self.house_plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="H-1")
        self.flat = ui.register_unit(self.a, self.mgr, estate=self.estate, category="apartment", identifier="APT-1")
        self.house = ui.register_unit(self.a, self.mgr, estate=self.estate, category="detached_house",
                                      identifier="HSE-1", underlying_plot=self.house_plot)
        self.free_house = ui.register_unit(self.a, self.mgr, estate=self.estate, category="terraced_house",
                                           identifier="HSE-2")
        self._held, self._running = [], []
        self.addCleanup(self._tidy)

    # ---- plumbing (as in the other concurrency tests) ----

    def _tidy(self):
        """A failing test must never hang the suite: let every held transaction commit, then wait for the runners."""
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

    def sale_of(self, unit, kind, buyer_name, plot_number=None):
        """A real sale through the real entry point, as a callable for a thread."""
        return lambda: services.add_sale(
            self.a, self.mgr, unit=unit, sale_type=kind, plot_number=plot_number, estate=self.estate, price="1000",
            sale_date=date.today(), buyer_name=buyer_name, require_registered_plot=True)

    def plot_sale_of(self, plot_number, buyer_name):
        return lambda: services.add_sale(
            self.a, self.mgr, plot_number=plot_number, estate=self.estate, price="1000", sale_date=date.today(),
            buyer_name=buyer_name, require_registered_plot=True)

    def assert_wrote_nothing_for(self, buyer_name):
        self.assertFalse(Buyer.objects.filter(full_name=buyer_name).exists(), buyer_name)

    def active(self, **filters):
        return Sale.objects.filter(status="active", **filters)

    # ---- two sales of one unit ----

    def test_two_unit_only_sales_of_one_unit_are_serialised_and_the_second_gets_unit_occupied(self):
        first = self.hold(self.sale_of(self.flat, "unit", "First Buyer"))
        second = self.run_in_thread(self.sale_of(self.flat, "unit", "Second Buyer"))
        wait_until_blocked(*self.UNIT_SALE_LOCK)
        self.assertTrue(second.is_alive())
        first.release()
        second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, services.UnitOccupied, second.error)
        self.assertEqual(second.error.sale.buyer.full_name, "First Buyer")
        self.assertEqual(self.active(unit=self.flat).count(), 1)
        self.assert_wrote_nothing_for("Second Buyer")
        self.assertEqual(SaleEvent.objects.filter(action="created").count(), 1)

    def test_two_package_sales_of_one_house_are_serialised_on_the_plot(self):
        first = self.hold(self.sale_of(self.house, "package", "First Buyer"))
        second = self.run_in_thread(self.sale_of(self.house, "package", "Second Buyer"))
        wait_until_blocked(*self.PLOT_SALE_LOCK)
        self.assertTrue(second.is_alive())
        first.release()
        second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, services.UnitOccupied, second.error)
        self.assertEqual(self.active(unit=self.house, plot=self.house_plot).count(), 1)
        self.assertEqual(Sale.objects.count(), 1)
        self.assert_wrote_nothing_for("Second Buyer")

    def test_a_package_and_a_unit_only_sale_of_the_same_linked_house_cannot_both_win(self):
        """The unit-only attempt is refused straight away (a linked house needs its plot); either way one sale."""
        first = self.hold(self.sale_of(self.house, "package", "First Buyer"))
        second = self.run_in_thread(self.sale_of(self.house, "unit", "Second Buyer"))
        second.finish()
        first.release()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, services.SaleInventoryConflict, second.error)
        self.assertEqual(second.error.code, "house_requires_plot")
        self.assertEqual(Sale.objects.count(), 1)

    # ---- a sale and a change of the house's link ----

    def test_a_package_sale_that_commits_first_makes_unlinking_impossible(self):
        first = self.hold(self.sale_of(self.house, "package", "First Buyer"))
        unlink = self.run_in_thread(lambda: ui.clear_underlying_plot(self.house, self.mgr, reason="try to unlink"))
        wait_until_blocked(*self.PLOT_LINK_LOCK)
        first.release()
        unlink.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(unlink.error, ui.LinkRefused, unlink.error)
        self.assertEqual(PropertyUnit.objects.get(pk=self.house.pk).underlying_plot_id, self.house_plot.pk)
        self.assertEqual(Sale.objects.get().plot_id, self.house_plot.pk)

    def test_an_unlink_that_commits_first_makes_the_package_sale_impossible(self):
        unlink = self.hold(lambda: ui.clear_underlying_plot(self.house, self.mgr, reason="not on this plot"))
        sale = self.run_in_thread(self.sale_of(self.house, "package", "Second Buyer"))
        wait_until_blocked(*self.PLOT_SALE_LOCK)
        unlink.release()
        sale.finish()
        self.assertIsNone(unlink.error)
        self.assertIsInstance(sale.error, services.UnitChanged, sale.error)      # its plot link changed under it
        self.assertFalse(sale.error.removed)
        self.assertFalse(Sale.objects.exists())
        self.assert_wrote_nothing_for("Second Buyer")

    def test_a_unit_only_sale_that_commits_first_makes_linking_impossible(self):
        plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="L-1")
        first = self.hold(self.sale_of(self.free_house, "unit", "First Buyer"))
        link = self.run_in_thread(lambda: ui.set_underlying_plot(self.free_house, self.mgr, plot=plot))
        wait_until_blocked(*self.UNIT_LINK_LOCK)
        first.release()
        link.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(link.error, ui.LinkRefused, link.error)
        self.assertIsNone(PropertyUnit.objects.get(pk=self.free_house.pk).underlying_plot_id)

    def test_a_link_that_commits_first_makes_the_unit_only_sale_impossible(self):
        """The house was unlinked when the sale was prepared, and is linked by the time the sale has its locks: the
        sale is refused (nothing written) instead of selling a linked house without its plot."""
        plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="L-1")
        link = self.hold(lambda: ui.set_underlying_plot(self.free_house, self.mgr, plot=plot))
        sale = self.run_in_thread(self.sale_of(self.free_house, "unit", "Second Buyer"))
        wait_until_blocked(*self.UNIT_SALE_LOCK)
        link.release()
        sale.finish()
        self.assertIsNone(link.error)
        self.assertIsInstance(sale.error, services.UnitChanged, sale.error)
        self.assertFalse(Sale.objects.exists())
        self.assert_wrote_nothing_for("Second Buyer")

    # ---- a new sale and a reinstatement ----

    def test_a_new_package_sale_and_the_reinstatement_of_the_old_one_run_one_at_a_time(self):
        old = self.sale_of(self.house, "package", "Old Buyer")()
        services.cancel_sale(old, self.mgr, "buyer withdrew")
        new = self.hold(self.sale_of(self.house, "package", "New Buyer"))
        reinstate = self.run_in_thread(lambda: services.reinstate_sale(Sale.objects.get(pk=old.pk), self.mgr))
        wait_until_blocked(*self.PLOT_SALE_LOCK)                 # reinstate_sale takes the same plot lock, same mode
        new.release()
        reinstate.finish()
        self.assertIsNone(new.error)
        self.assertIsInstance(reinstate.error, services.SaleStateError, reinstate.error)
        self.assertEqual(self.active().count(), 1)
        self.assertEqual(self.active().get().buyer.full_name, "New Buyer")
        self.assertEqual(Sale.objects.get(pk=old.pk).status, "cancelled")

    # ---- many at once ----

    def race(self, works, size=None):
        """Start every callable together (a barrier lines them up) and wait for all of them."""
        barrier = threading.Barrier(len(works))

        def lined_up(work):
            def run():
                barrier.wait(15)
                return work()
            return run

        runners = [self.run_in_thread(lined_up(work)) for work in works]
        for runner in runners:
            runner.finish()
        return runners

    def test_many_simultaneous_sales_of_one_unit_have_exactly_one_winner(self):
        runners = self.race([self.sale_of(self.flat, "unit", f"Buyer {i}") for i in range(6)])
        winners = [r for r in runners if r.error is None]
        self.assertEqual(len(winners), 1, [r.error for r in runners])
        for loser in (r for r in runners if r.error is not None):
            self.assertIsInstance(loser.error, services.UnitOccupied, loser.error)
        self.assertEqual(self.active(unit=self.flat).count(), 1)
        self.assertEqual(Buyer.objects.count(), 1)                  # every loser rolled its buyer back
        self.assertEqual(Payment.objects.count(), 0)

    def test_many_simultaneous_package_sales_of_one_house_have_exactly_one_winner(self):
        runners = self.race([self.sale_of(self.house, "package", f"Buyer {i}") for i in range(6)])
        winners = [r for r in runners if r.error is None]
        self.assertEqual(len(winners), 1, [r.error for r in runners])
        for loser in (r for r in runners if r.error is not None):
            self.assertIsInstance(loser.error, services.UnitOccupied, loser.error)
        self.assertEqual(self.active(unit=self.house, plot=self.house_plot).count(), 1)
        self.assertEqual(Sale.objects.count(), 1)

    def test_a_race_between_every_way_of_selling_a_linked_house_and_its_plot_has_one_winner(self):
        """Packages, the plot as land alone and the house alone, all at once: only the package can ever succeed, the
        others are refused with domain errors, and the database ends with exactly one sale."""
        works = ([self.sale_of(self.house, "package", f"Package {i}") for i in range(3)]
                 + [self.plot_sale_of("H-1", f"Land {i}") for i in range(3)]
                 + [self.sale_of(self.house, "unit", f"Alone {i}") for i in range(3)])
        runners = self.race(works)
        outcomes = [(r.result, r.error) for r in runners]
        self.assertEqual(sum(1 for _, error in outcomes if error is None), 1, outcomes)
        for _, error in outcomes:
            if error is not None:
                self.assertIsInstance(error, (services.UnitOccupied, services.SaleInventoryConflict), error)
        sale = Sale.objects.get()
        self.assertEqual((sale.unit_id, sale.plot_id), (self.house.pk, self.house_plot.pk))
        for prefix in ("Land", "Alone"):
            self.assertFalse(Buyer.objects.filter(full_name__startswith=prefix).exists(), prefix)

    def test_sales_of_different_units_do_not_block_each_other(self):
        first = self.hold(self.sale_of(self.flat, "unit", "Flat Buyer"))
        other = self.run_in_thread(self.sale_of(self.free_house, "unit", "House Buyer"))
        other.finish()                                              # finishes while the first still holds its locks
        self.assertIsNone(other.error)
        first.release()
        self.assertIsNone(first.error)
        self.assertEqual(self.active().count(), 2)

    def test_a_plot_sale_and_a_unit_sale_in_the_same_estate_do_not_block_each_other(self):
        first = self.hold(self.plot_sale_of("A-5", "Land Buyer"))
        other = self.run_in_thread(self.sale_of(self.flat, "unit", "Flat Buyer"))
        other.finish()
        self.assertIsNone(other.error)
        first.release()
        self.assertIsNone(first.error)
        self.assertEqual(self.active().count(), 2)
