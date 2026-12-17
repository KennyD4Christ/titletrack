"""Linking a house and selling its plot share one row-lock protocol (Phase 3A, Milestone 3).

set_underlying_plot locks the plot FOR UPDATE; create_sale locks it FOR NO KEY UPDATE. The two conflict, and the
triggers of migration 0022 take the same locks themselves, so whichever transaction gets the plot first decides: a
link that commits first makes the sale impossible (a linked plot is never sold as land alone), and a sale that commits
first makes the link impossible (a plot with any sale history can never carry a house).

The order is established for real, with separate connections and no mocking: one transaction holds the plot open, the
test waits until pg_stat_activity shows the second one blocked on a row lock in a statement against that plot, and
only then lets the first commit. Same helpers as tracker/test_sale_plot_locking.py.

What is asserted about the SALE side is deliberately only that it did not succeed and wrote nothing: translating that
refusal into a domain error is Phase 3B, and these tests must not pin the type it has today.
"""
from datetime import date
from unittest import skipUnless

from django.db import connection
from django.test import TransactionTestCase

from importer.tests.helpers import make_company_with_types
from tracker import inventory_services as inv
from tracker import services
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Plot, PropertyUnit, Sale
from tracker.test_sale_plot_locking import Held, Runner, wait_until_blocked


@skipUnless(connection.vendor == "postgresql", "needs row-level locks, triggers and separate connections")
class LinkVersusSaleConcurrencyTests(TransactionTestCase):
    SALE_LOCK = ("tracker_plot", "FOR NO KEY UPDATE")          # create_sale waiting for the plot
    LINK_LOCK = ("tracker_plot", "FOR UPDATE")                 # set_underlying_plot waiting for the plot

    def setUp(self):
        self.a, self.mgr = make_company_with_types()
        self.estate = inv.create_estate(self.a, self.mgr, name="Green Valley")
        self.plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="A-5")
        self.house = ui.register_unit(self.a, self.mgr, estate=self.estate, category="detached_house", identifier="HSE-1")
        self.other_house = ui.register_unit(self.a, self.mgr, estate=self.estate, category="detached_house",
                                            identifier="HSE-2")
        self.buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        self._held, self._running = [], []
        self.addCleanup(self._tidy)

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

    def link(self, house=None):
        return lambda: ui.set_underlying_plot(house or self.house, self.mgr, plot=self.plot)

    def sell(self):
        return lambda: services.create_sale(self.a, self.plot, self.buyer, 1000, date(2026, 1, 5), actor=self.mgr)

    def linked_to(self, house):
        return PropertyUnit.objects.get(pk=house.pk).underlying_plot_id

    def test_a_link_that_commits_first_makes_the_sale_impossible(self):
        link = self.hold(self.link())
        sale = self.run_in_thread(self.sell())
        wait_until_blocked(*self.SALE_LOCK)                   # the sale reached the plot and waits behind the link
        self.assertTrue(sale.is_alive())
        link.release()
        sale.finish()
        self.assertIsNone(link.error)
        self.assertIsNotNone(sale.error, "a linked plot cannot be sold as land alone")
        self.assertEqual(self.linked_to(self.house), self.plot.pk)
        self.assertEqual(Sale.objects.count(), 0)

    def test_a_sale_that_commits_first_makes_the_link_impossible_and_says_why(self):
        sale = self.hold(self.sell())
        link = self.run_in_thread(self.link())
        wait_until_blocked(*self.LINK_LOCK)                   # the link reached the plot and waits behind the sale
        self.assertTrue(link.is_alive())
        sale.release()
        link.finish()
        self.assertIsNone(sale.error)
        self.assertIsInstance(link.error, ui.LinkRefused, link.error)
        self.assertIn("sales history", str(link.error))
        self.assertNotIn("already has a house", str(link.error))
        self.assertIsNone(self.linked_to(self.house))
        self.assertEqual(Sale.objects.count(), 1)

    def test_a_cancelled_sale_that_committed_first_still_blocks_the_link(self):
        sale = services.create_sale(self.a, self.plot, self.buyer, 1000, date(2026, 1, 5), actor=self.mgr)
        services.cancel_sale(sale, self.mgr, "buyer withdrew")
        link = self.run_in_thread(self.link())
        link.finish()
        self.assertIsInstance(link.error, ui.LinkRefused, link.error)
        self.assertIn("sales history", str(link.error))
        self.assertIsNone(self.linked_to(self.house))

    def test_two_houses_racing_for_one_plot_one_wins_and_the_other_is_told_so(self):
        first = self.hold(self.link(self.house))
        second = self.run_in_thread(self.link(self.other_house))
        wait_until_blocked(*self.LINK_LOCK)
        self.assertTrue(second.is_alive())
        first.release()
        second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, ui.LinkRefused, second.error)
        self.assertIn("already has a house", str(second.error))
        self.assertIn("HSE-1", str(second.error))
        self.assertEqual((self.linked_to(self.house), self.linked_to(self.other_house)), (self.plot.pk, None))
        self.assertEqual(Plot.objects.filter(built_unit__isnull=False).count(), 1)
