"""Plot outline concurrency tests that REQUIRE PostgreSQL (SQLite ignores row locks, so they are skipped there).

Same method as test_site_plan_postgres.py: real threads with their own connections, one of them held at a named point
inside its transaction (the `_checkpoint` seam in site_plan_services) while it holds its locks. "Blocked" means: still
waiting after a short pause and has not reached its next point; it finishes once the first is released."""
import threading
from datetime import date
from unittest import mock

from django.db import DatabaseError, transaction

from tracker import inventory_services as inv
from tracker import services
from tracker import site_plan_region_services as rs
from tracker import site_plan_services as sps
from tracker.models import Estate, Plot, SitePlan, SitePlanRegion
from tracker.test_site_plan_postgres import FINISH_WITHIN, PostgresSitePlanBase, Worker


def square(x=0.1, y=0.1, size=0.2):
    r = lambda v: round(v, 6)                                               # noqa: E731
    return [[r(x), r(y)], [r(x + size), r(y)], [r(x + size), r(y + size)], [r(x), r(y + size)]]


class RegionBase(PostgresSitePlanBase):
    def setUp(self):
        super().setUp()
        self.active = self.upload_a(1).plan
        self.draft = self.upload_a(2).plan
        self.p1, self.p2, self.p3 = (inv.register_plot(self.a, self.md, estate=self.estate, plot_number=n)
                                     for n in ("A1", "A2", "A3"))

    def create(self, plot, plan=None, points=None, actor=None):
        return lambda: rs.create_region(plan or self.active, actor or self.md, plot=plot, points=points or square())

    def lock_is_free(self, queryset):
        """True if another connection could take this row lock right now (NOWAIT: fails at once if it could not)."""
        try:
            with transaction.atomic():
                queryset.get()
            return True
        except DatabaseError:
            return False


class CreateRaceTests(RegionBase):
    def test_two_creates_for_the_same_plot_one_wins_and_the_other_is_told(self):
        gate = self.gate("plot_locked", "first")
        first = Worker(self.create(self.p1), "first").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        second = Worker(self.create(self.p1, points=square(0.5, 0.5)), "second").start()
        self.assertTrue(second.still_waiting())                          # queued on the plan row lock
        self.assertFalse(gate.passed("second", "plot_locked"))
        gate.release.set()
        first.finish(), second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, rs.DuplicateRegion)
        self.assertEqual(second.error.region.pk, first.value.pk)
        self.assertEqual(SitePlanRegion.objects.count(), 1)
        self.assertEqual(SitePlanRegion.objects.get().points, square())

    def test_creates_for_different_plots_on_one_plan_queue_and_both_succeed(self):
        gate = self.gate("plot_locked", "first")
        first = Worker(self.create(self.p1), "first").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        second = Worker(self.create(self.p2), "second").start()
        self.assertTrue(second.still_waiting())                          # one writer at a time on a plan
        gate.release.set()
        first.finish(), second.finish()
        self.assertIsNone(first.error), self.assertIsNone(second.error)
        self.assertEqual(SitePlanRegion.objects.count(), 2)


class EditRaceTests(RegionBase):
    def test_two_edits_from_the_same_revision_one_wins_and_the_other_sees_the_winner(self):
        region = rs.create_region(self.active, self.md, plot=self.p1, points=square())
        gate = self.gate("region_locked", "first")
        first = Worker(lambda: rs.edit_region(region, self.md, points=square(0.3, 0.3), expected_revision=1), "first").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        second = Worker(lambda: rs.edit_region(region, self.manager, points=square(0.5, 0.5), expected_revision=1), "second").start()
        self.assertTrue(second.still_waiting())
        gate.release.set()
        first.finish(), second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, rs.StaleRegion)
        self.assertEqual((second.error.region.revision, second.error.region.points), (2, square(0.3, 0.3)))
        stored = SitePlanRegion.objects.get()
        self.assertEqual((stored.revision, stored.points), (2, square(0.3, 0.3)))     # the loser's outline was not saved

    def test_an_edit_and_a_removal_from_the_same_revision(self):
        region = rs.create_region(self.active, self.md, plot=self.p1, points=square())
        gate = self.gate("region_locked", "remover")
        remover = Worker(lambda: rs.remove_region(region, self.md, expected_revision=1), "remover").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        editor = Worker(lambda: rs.edit_region(region, self.manager, points=square(0.3, 0.3), expected_revision=1), "editor").start()
        self.assertTrue(editor.still_waiting())
        gate.release.set()
        remover.finish(), editor.finish()
        self.assertIsNone(remover.error)
        self.assertIsInstance(editor.error, SitePlanRegion.DoesNotExist)       # it was removed before the edit got its turn
        self.assertEqual(SitePlanRegion.objects.count(), 0)


class ReassignRaceTests(RegionBase):
    def test_a_move_and_a_create_for_the_same_target_plot(self):
        region = rs.create_region(self.active, self.md, plot=self.p1, points=square())
        gate = self.gate("region_locked", "mover")
        mover = Worker(lambda: rs.reassign_region(region, self.md, plot=self.p3, expected_revision=1), "mover").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        creator = Worker(self.create(self.p3, points=square(0.5, 0.5)), "creator").start()
        self.assertTrue(creator.still_waiting())
        gate.release.set()
        mover.finish(), creator.finish()
        self.assertIsNone(mover.error)
        self.assertIsInstance(creator.error, rs.DuplicateRegion)
        self.assertEqual(list(SitePlanRegion.objects.values_list("plot_id", flat=True)), [self.p3.pk])


class ActivationVersusEditTests(RegionBase):
    def test_an_edit_that_is_running_finishes_before_activation_retires_its_plan(self):
        region = rs.create_region(self.active, self.md, plot=self.p1, points=square())
        gate = self.gate("region_locked", "editor")
        editor = Worker(lambda: rs.edit_region(region, self.md, points=square(0.3, 0.3), expected_revision=1), "editor").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        activation = Worker(lambda: sps.activate_site_plan(self.draft, self.manager, expected_active_id=self.active.pk), "activation").start()
        self.assertTrue(activation.still_waiting())
        self.assertFalse(gate.passed("activation", "plans_locked"))
        gate.release.set()
        editor.finish(), activation.finish()
        self.assertIsNone(editor.error), self.assertIsNone(activation.error)
        self.assertEqual(SitePlanRegion.objects.get().revision, 2)              # the edit landed, on the then-active plan
        self.assertEqual(SitePlan.objects.get(pk=self.active.pk).status, SitePlan.RETIRED)

    def test_an_edit_that_starts_during_activation_finds_its_plan_replaced(self):
        region = rs.create_region(self.active, self.md, plot=self.p1, points=square())
        gate = self.gate("plans_locked", "activation")
        activation = Worker(lambda: sps.activate_site_plan(self.draft, self.manager, expected_active_id=self.active.pk), "activation").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        editor = Worker(lambda: rs.edit_region(region, self.md, points=square(0.3, 0.3), expected_revision=1), "editor").start()
        self.assertTrue(editor.still_waiting())
        gate.release.set()
        activation.finish(), editor.finish()
        self.assertIsNone(activation.error)
        self.assertIsInstance(editor.error, sps.PlanFrozen)
        self.assertEqual(SitePlanRegion.objects.get().revision, 1)              # nothing was written to the retired plan


class SalesAndPlotLocksTests(RegionBase):
    def hold_a_region_write(self):
        gate = self.gate("plot_locked", "writer")
        writer = Worker(self.create(self.p1), "writer").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        return gate, writer

    def test_a_region_write_and_a_sale_on_the_same_plot_wait_for_each_other(self):
        gate, writer = self.hold_a_region_write()
        self.assertFalse(self.lock_is_free(Plot.objects.select_for_update(no_key=True, nowait=True).filter(pk=self.p1.pk)))
        sale = Worker(lambda: services.create_sale(self.a, self.p1, self.buyer, 1000, date(2026, 1, 5), 0, actor=self.md), "sale").start()
        self.assertTrue(sale.still_waiting())                             # the sale takes the same plot lock
        gate.release.set()
        writer.finish(), sale.finish()
        self.assertIsNone(writer.error), self.assertIsNone(sale.error)
        self.assertEqual(SitePlanRegion.objects.count(), 1)               # and both happened
        self.assertTrue(self.lock_is_free(Plot.objects.select_for_update(no_key=True, nowait=True).filter(pk=self.p1.pk)))

    def test_a_region_write_does_not_hold_the_estate_row_or_block_an_upload(self):
        gate, writer = self.hold_a_region_write()
        self.assertTrue(self.lock_is_free(Estate.objects.select_for_update(nowait=True).filter(pk=self.estate.pk)))
        upload = Worker(lambda: self.upload_a(7), "upload").start().finish()
        self.assertIsNone(upload.error)
        gate.release.set()
        writer.finish()
        self.assertIsNone(writer.error)

    def test_a_region_write_leaves_other_plots_alone(self):
        gate, writer = self.hold_a_region_write()
        self.assertTrue(self.lock_is_free(Plot.objects.select_for_update(nowait=True).filter(pk=self.p2.pk)))
        gate.release.set()
        writer.finish()

    def test_remove_plot_waits_for_a_region_write_and_is_then_refused_with_its_own_message(self):
        gate, writer = self.hold_a_region_write()
        remover = Worker(lambda: inv.remove_plot(self.p1, self.md, reason="registered by mistake"), "remover").start()
        self.assertTrue(remover.still_waiting())                          # FOR UPDATE conflicts with the writer's lock
        gate.release.set()
        writer.finish(), remover.finish()
        self.assertIsNone(writer.error)
        self.assertIsInstance(remover.error, inv.RemovalBlocked)
        self.assertIn("is mapped on the site plan", str(remover.error))
        self.assertTrue(Plot.objects.filter(pk=self.p1.pk).exists())

    def test_a_region_write_that_comes_after_a_removal_finds_the_plot_gone(self):
        paused, release = threading.Event(), threading.Event()
        real = inv.plot_regions

        def pause_while_holding_the_plot_lock(plot):
            if threading.current_thread().name == "remover":
                paused.set()
                assert release.wait(FINISH_WITHIN)
            return real(plot)

        self.addCleanup(release.set)
        with mock.patch.object(inv, "plot_regions", pause_while_holding_the_plot_lock):
            remover = Worker(lambda: inv.remove_plot(self.p3, self.md, reason="registered by mistake"), "remover").start()
            self.assertTrue(paused.wait(FINISH_WITHIN))
            writer = Worker(self.create(self.p3), "writer").start()
            self.assertTrue(writer.still_waiting())
            release.set()
            remover.finish(), writer.finish()
        self.assertIsNone(remover.error)
        self.assertIsInstance(writer.error, Plot.DoesNotExist)
        self.assertEqual(SitePlanRegion.objects.count(), 0)


class RemovePlotLockScopeTests(RegionBase):
    """remove_plot used to lock the estate row as well (a join under FOR UPDATE). That could close a deadlock with an
    activation and a region write; its lock is now the plot row alone."""

    def pause_remove_plot_holding_the_plot_lock(self, plot):
        paused, release = threading.Event(), threading.Event()
        real = inv.plot_regions

        def pause(p):
            if threading.current_thread().name == "remover":
                paused.set()
                assert release.wait(FINISH_WITHIN)
            return real(p)

        patcher = mock.patch.object(inv, "plot_regions", pause)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        remover = Worker(lambda: inv.remove_plot(plot, self.md, reason="registered by mistake"), "remover").start()
        self.assertTrue(paused.wait(FINISH_WITHIN))
        return remover, release

    def test_remove_plot_does_not_hold_the_estate_row(self):
        remover, release = self.pause_remove_plot_holding_the_plot_lock(self.p3)
        self.assertFalse(self.lock_is_free(Plot.objects.select_for_update(nowait=True).filter(pk=self.p3.pk)))   # it does hold the plot
        self.assertTrue(self.lock_is_free(Estate.objects.select_for_update(nowait=True).filter(pk=self.estate.pk)))
        release.set()
        remover.finish()
        self.assertIsNone(remover.error)

    def test_no_deadlock_between_remove_plot_an_activation_and_a_region_write(self):
        """writer holds the plan row and wants the plot; the activation holds the estate and wants the plan row; a
        removal of that plot, if it also needed the estate, would complete the cycle."""
        gate = self.gate("plan_locked", "writer")
        writer = Worker(self.create(self.p3), "writer").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))                 # the writer holds the plan row
        activation = Worker(lambda: sps.activate_site_plan(self.draft, self.manager, expected_active_id=self.active.pk), "activation").start()
        self.assertTrue(activation.still_waiting())                       # it holds the estate row, waits for the plan row
        remover = Worker(lambda: inv.remove_plot(self.p3, self.md, reason="registered by mistake"), "remover").start()
        self.assertFalse(remover.still_waiting(), "remove_plot is waiting: it must not need the estate row")
        gate.release.set()
        writer.finish(), activation.finish(), remover.finish()
        for worker in (writer, activation, remover):
            self.assertNotIsInstance(worker.error, DatabaseError)         # no "deadlock detected"
        self.assertIsNone(remover.error)
        self.assertIsInstance(writer.error, Plot.DoesNotExist)            # the plot was removed before it got its lock
        self.assertIsNone(activation.error)


class RenameVersusRegionTests(RegionBase):
    def test_a_rename_waits_for_a_region_write_and_then_needs_a_reason(self):
        gate = self.gate("plot_locked", "writer")
        writer = Worker(self.create(self.p1), "writer").start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        renamer = Worker(lambda: inv.rename_plot(self.p1, self.md, plot_number="A1-NEW"), "renamer").start()
        self.assertTrue(renamer.still_waiting())
        gate.release.set()
        writer.finish(), renamer.finish()
        self.assertIsNone(writer.error)
        self.assertIsInstance(renamer.error, ValueError)                  # it now sees the outline, so it wants a reason
        self.assertIn("reason", str(renamer.error))
        self.assertEqual(Plot.objects.get(pk=self.p1.pk).plot_number, "A1")
