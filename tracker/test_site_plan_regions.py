"""Plot outlines: create, edit, remove, reassign; the lifecycle rules; the audit trail; what the inventory services do
about a mapped plot; deletion; import undo. Runs on SQLite and PostgreSQL. The row-lock behaviour is tested, on
PostgreSQL only, in test_site_plan_regions_postgres.py."""
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import RestrictedError
from django.utils import timezone

from api.tests.inventory_fixtures import InventoryApiBase
from importer import commit
from importer.errors import UndoBlocked
from tracker import inventory_services as inv
from tracker import site_plan_geometry as geometry
from tracker import site_plan_region_services as rs
from tracker import site_plan_services as sps
from tracker.models import Estate, ImportBatch, Plot, SitePlan, SitePlanEvent, SitePlanRegion
from tracker.site_plan_samples import make_png


def square(x=0.1, y=0.1, size=0.2):
    """A square already in the form the service stores (6 decimals), so tests can compare it exactly."""
    r = lambda v: round(v, 6)                                               # noqa: E731
    return [[r(x), r(y)], [r(x + size), r(y)], [r(x + size), r(y + size)], [r(x), r(y + size)]]


class RegionBase(InventoryApiBase):
    def setUp(self):
        super().setUp()
        self.active = sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_png(tag=1)).plan
        self.draft = sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_png(tag=2)).plan
        self.p1, self.p2, self.p3 = self.plot("A1"), self.plot("A2"), self.plot("A3")

    def make(self, plot=None, plan=None, points=None, actor=None):
        return rs.create_region(plan or self.active, actor or self.md, plot=plot or self.p1, points=points or square())

    def retire_active(self):
        """Make the draft active, so the first plan is retired (read-only)."""
        sps.activate_site_plan(self.draft, self.md, expected_active_id=self.active.pk)

    def counts(self):
        return SitePlanRegion.objects.count(), SitePlanEvent.objects.count()


class CreateTests(RegionBase):
    def test_a_plot_is_mapped_and_the_outline_is_stored_cleaned(self):
        region = self.make(points=[[0.1234564, 0.1], [0.5, 0.1], [0.5, 0.5]])
        self.assertEqual((region.revision, region.points), (1, [[0.123456, 0.1], [0.5, 0.1], [0.5, 0.5]]))
        self.assertEqual((region.company_id, region.site_plan_id, region.plot_id),
                         (self.a.pk, self.active.pk, self.p1.pk))
        self.assertEqual(SitePlanRegion.objects.get().points, region.points)

    def test_the_audit_event_names_the_plot_and_keeps_the_outline(self):
        region = self.make()
        event = SitePlanEvent.objects.get(action="region_created")
        self.assertEqual((event.plot, event.plot_label, event.plan_version, event.estate_name, event.actor_username),
                         (self.p1, "A1", 1, "Green Valley", "md_a"))
        self.assertEqual((event.site_plan_id, event.company_id), (self.active.pk, self.a.pk))
        self.assertEqual(event.changes, {"region_id": region.pk, "points": [None, square()], "revision": [None, 1]})

    def test_active_and_draft_plans_can_be_mapped_and_the_same_plot_can_be_on_both(self):
        self.make(plan=self.active)
        self.make(plan=self.draft)
        self.assertEqual(SitePlanRegion.objects.filter(plot=self.p1).count(), 2)

    def test_a_replaced_plan_is_read_only(self):
        self.retire_active()
        before = self.counts()
        with self.assertRaises(sps.PlanFrozen):
            self.make(plan=self.active)
        self.assertEqual(self.counts(), before)

    def test_it_is_open_again_once_the_plan_is_activated_again(self):
        self.retire_active()
        sps.activate_site_plan(self.active, self.md, expected_active_id=self.draft.pk)
        self.assertEqual(self.make(plan=self.active).revision, 1)

    def test_a_bad_outline_writes_nothing(self):
        for points in ([[0.1, 0.1], [0.5, 0.1]], "nope", [[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]]):
            with self.subTest(points=points), self.assertRaises(geometry.InvalidGeometry):
                self.make(points=points)
        self.assertEqual(self.counts(), (0, 2))                   # only the two plan uploads are in the history

    def test_a_plot_can_only_be_mapped_once_per_plan(self):
        first = self.make()
        with self.assertRaises(rs.DuplicateRegion) as caught:
            self.make(points=square(0.5, 0.5))
        self.assertEqual(caught.exception.region.pk, first.pk)
        self.assertIn("'A1'", str(caught.exception))
        self.assertEqual(SitePlanRegion.objects.count(), 1)

    def test_a_plot_of_another_estate_is_refused(self):
        other = inv.create_estate(self.a, self.md, name="Second Estate")
        stray = self.plot("B1", estate=other)
        with self.assertRaises(ValueError) as caught:
            self.make(plot=stray)
        self.assertIn("not in the estate of this site plan", str(caught.exception))
        self.assertEqual(SitePlanRegion.objects.count(), 0)

    def test_another_companys_plot_or_actor_is_refused(self):
        foreign_plot = inv.register_plot(self.b, self.user_b, estate=self.estate_b, plot_number="X1")
        with self.assertRaises(PermissionDenied):
            self.make(plot=foreign_plot)
        with self.assertRaises(PermissionDenied):
            self.make(actor=self.user_b)
        self.assertEqual(SitePlanRegion.objects.count(), 0)

    def test_a_plot_that_is_gone_is_not_found(self):
        ghost = Plot(pk=987654)
        with self.assertRaises(Plot.DoesNotExist):
            self.make(plot=ghost)

    def test_it_runs_the_geometry_check_before_taking_any_lock(self):
        seen = []
        with mock.patch.object(sps, "_checkpoint", side_effect=seen.append):
            with self.assertRaises(geometry.InvalidGeometry):
                self.make(points=[[0.1, 0.1]])
        self.assertEqual(seen, [])                                # no checkpoint inside any lock was reached

    def test_the_plan_lock_comes_first_then_the_plot_and_never_the_estate(self):
        seen = []
        with mock.patch.object(sps, "_checkpoint", side_effect=seen.append), \
                mock.patch.object(sps, "_lock_estate", side_effect=AssertionError("estate lock")):
            self.make()
        self.assertEqual(seen, ["plan_locked", "plot_locked"])


class EditTests(RegionBase):
    def setUp(self):
        super().setUp()
        self.region = self.make()

    def test_an_edit_changes_the_points_and_counts_one_revision(self):
        edited = rs.edit_region(self.region, self.manager, points=square(0.3, 0.3), expected_revision=1)
        self.assertEqual((edited.revision, edited.points), (2, square(0.3, 0.3)))
        stored = SitePlanRegion.objects.get()
        self.assertEqual((stored.revision, stored.points), (2, square(0.3, 0.3)))
        event = SitePlanEvent.objects.get(action="region_edited")
        self.assertEqual(event.changes, {"region_id": stored.pk, "points": [square(), square(0.3, 0.3)],
                                         "revision": [1, 2]})
        self.assertEqual((event.plot, event.plot_label, event.actor_username), (self.p1, "A1", "manager_a"))

    def test_each_successful_edit_adds_exactly_one_revision(self):
        revision = 1
        for i in range(4):
            edited = rs.edit_region(self.region, self.md, points=square(0.1 + (i + 1) * 0.1, 0.1), expected_revision=revision)
            revision += 1
            self.assertEqual(edited.revision, revision)

    def test_a_stale_revision_is_refused_and_shows_the_current_outline(self):
        rs.edit_region(self.region, self.md, points=square(0.3, 0.3), expected_revision=1)
        before = self.counts()
        with self.assertRaises(rs.StaleRegion) as caught:
            rs.edit_region(self.region, self.manager, points=square(0.5, 0.5), expected_revision=1)
        self.assertEqual((caught.exception.region.revision, caught.exception.region.points, caught.exception.region.plot.plot_number),
                         (2, square(0.3, 0.3), "A1"))
        self.assertEqual(self.counts(), before)
        self.assertEqual(SitePlanRegion.objects.get().points, square(0.3, 0.3))

    def test_a_revision_from_the_future_is_stale_too(self):
        with self.assertRaises(rs.StaleRegion):
            rs.edit_region(self.region, self.md, points=square(0.3, 0.3), expected_revision=5)

    def test_saving_the_same_outline_is_refused_and_changes_nothing(self):
        with self.assertRaises(ValueError) as caught:
            rs.edit_region(self.region, self.md, points=square(), expected_revision=1)
        self.assertEqual(str(caught.exception), "Nothing to change.")
        self.assertEqual(SitePlanRegion.objects.get().revision, 1)

    def test_a_bad_outline_changes_nothing(self):
        before = self.counts()
        with self.assertRaises(geometry.InvalidGeometry):
            rs.edit_region(self.region, self.md, points=[[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]], expected_revision=1)
        self.assertEqual((SitePlanRegion.objects.get().revision, self.counts()), (1, before))

    def test_the_revision_given_must_be_a_whole_number_of_one_or_more(self):
        for bad in (True, False, 0, -1, "1", 1.0, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rs.edit_region(self.region, self.md, points=square(0.3, 0.3), expected_revision=bad)

    def test_a_replaced_plan_cannot_be_edited_until_it_is_active_again(self):
        self.retire_active()
        with self.assertRaises(sps.PlanFrozen):
            rs.edit_region(self.region, self.md, points=square(0.3, 0.3), expected_revision=1)
        self.assertEqual(SitePlanRegion.objects.get().revision, 1)
        sps.activate_site_plan(self.active, self.md, expected_active_id=self.draft.pk)
        self.assertEqual(rs.edit_region(self.region, self.md, points=square(0.3, 0.3), expected_revision=1).revision, 2)

    def test_it_gives_the_layout_back_as_it_was_when_a_plan_is_activated_again(self):
        """Roll back: what was mapped when the plan was replaced is what comes back."""
        self.retire_active()
        sps.activate_site_plan(self.active, self.md, expected_active_id=self.draft.pk)
        self.assertEqual((SitePlanRegion.objects.get().points, SitePlanRegion.objects.get().revision), (square(), 1))

    def test_another_company_is_refused_and_a_missing_outline_is_not_found(self):
        with self.assertRaises(PermissionDenied):
            rs.edit_region(self.region, self.user_b, points=square(0.3, 0.3), expected_revision=1)
        with self.assertRaises(SitePlanRegion.DoesNotExist):
            rs.edit_region(SitePlanRegion(pk=987654), self.md, points=square(), expected_revision=1)

    def test_the_plot_and_plan_of_an_outline_cannot_be_changed_directly(self):
        self.region.plot = self.p2
        with self.assertRaises(ValueError):
            self.region.save(update_fields=["plot"])
        with self.assertRaises(ValueError):
            self.region.save()
        self.region.refresh_from_db()
        self.assertEqual(self.region.plot_id, self.p1.pk)

    def test_updated_at_moves_but_is_not_the_concurrency_token(self):
        before = SitePlanRegion.objects.get().updated_at
        rs.edit_region(self.region, self.md, points=square(0.3, 0.3), expected_revision=1)
        self.assertGreater(SitePlanRegion.objects.get().updated_at, before)


class RemoveTests(RegionBase):
    def setUp(self):
        super().setUp()
        self.region = self.make()

    def test_a_plot_is_taken_off_the_plan_and_the_history_keeps_its_outline(self):
        removed = rs.remove_region(self.region, self.md, expected_revision=1)
        self.assertEqual((removed.plot_number, removed.revision, removed.plot_id), ("A1", 1, self.p1.pk))
        self.assertFalse(SitePlanRegion.objects.exists())
        event = SitePlanEvent.objects.get(action="region_removed")
        self.assertEqual(event.changes, {"region_id": removed.id, "points": [square(), None], "revision": [1, None]})
        self.assertEqual((event.plot, event.plot_label, event.plan_version), (self.p1, "A1", 1))

    def test_a_stale_revision_is_refused(self):
        rs.edit_region(self.region, self.md, points=square(0.3, 0.3), expected_revision=1)
        with self.assertRaises(rs.StaleRegion):
            rs.remove_region(self.region, self.md, expected_revision=1)
        self.assertEqual(SitePlanRegion.objects.count(), 1)

    def test_a_replaced_plan_is_read_only(self):
        self.retire_active()
        with self.assertRaises(sps.PlanFrozen):
            rs.remove_region(self.region, self.md, expected_revision=1)
        self.assertEqual(SitePlanRegion.objects.count(), 1)

    def test_removing_twice_finds_nothing(self):
        rs.remove_region(self.region, self.md, expected_revision=1)
        with self.assertRaises(SitePlanRegion.DoesNotExist):
            rs.remove_region(self.region, self.md, expected_revision=1)

    def test_the_plot_can_be_mapped_again_afterwards_as_a_new_outline(self):
        rs.remove_region(self.region, self.md, expected_revision=1)
        again = self.make()
        self.assertEqual((again.revision, again.pk == self.region.pk), (1, False))

    def test_another_company_is_refused(self):
        with self.assertRaises(PermissionDenied):
            rs.remove_region(self.region, self.user_b, expected_revision=1)
        self.assertEqual(SitePlanRegion.objects.count(), 1)


class ReassignTests(RegionBase):
    def setUp(self):
        super().setUp()
        self.region = self.make(plot=self.p1)

    def test_the_outline_moves_to_the_other_plot_as_delete_and_create_in_one_step(self):
        new = rs.reassign_region(self.region, self.md, plot=self.p2, expected_revision=1)
        self.assertEqual((new.plot_id, new.points, new.revision, new.site_plan_id), (self.p2.pk, square(), 1, self.active.pk))
        self.assertNotEqual(new.pk, self.region.pk)
        self.assertEqual(list(SitePlanRegion.objects.values_list("plot_id", flat=True)), [self.p2.pk])
        removed, created = SitePlanEvent.objects.filter(action__in=["region_removed", "region_created"]).order_by("-id")[:2][::-1]
        self.assertEqual((removed.action, created.action), ("region_removed", "region_created"))
        self.assertEqual((removed.plot_label, created.plot_label), ("A1", "A2"))
        self.assertEqual(removed.changes["operation"], created.changes["operation"])
        self.assertEqual(len(created.changes["operation"]), 32)
        self.assertEqual((removed.changes["reassigned_to"], created.changes["reassigned_from"]), ("A2", "A1"))
        self.assertEqual((removed.changes["points"], created.changes["points"]), ([square(), None], [None, square()]))

    def test_each_move_has_its_own_operation_token(self):
        first = rs.reassign_region(self.region, self.md, plot=self.p2, expected_revision=1)
        rs.reassign_region(first, self.md, plot=self.p3, expected_revision=1)
        tokens = {e.changes["operation"] for e in SitePlanEvent.objects.filter(changes__has_key="operation")}
        self.assertEqual(len(tokens), 2)

    def test_if_the_target_is_already_mapped_nothing_happens_and_the_old_outline_stays(self):
        self.make(plot=self.p2, points=square(0.5, 0.5))
        before = self.counts()
        with self.assertRaises(rs.DuplicateRegion) as caught:
            rs.reassign_region(self.region, self.md, plot=self.p2, expected_revision=1)
        self.assertEqual(caught.exception.region.plot_id, self.p2.pk)
        self.assertEqual(self.counts(), before)
        self.assertTrue(SitePlanRegion.objects.filter(pk=self.region.pk, plot=self.p1).exists())

    def test_it_is_all_or_nothing_even_when_the_second_half_fails(self):
        before = self.counts()
        with mock.patch.object(rs, "_insert", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                rs.reassign_region(self.region, self.md, plot=self.p2, expected_revision=1)
        self.assertEqual(self.counts(), before)                    # neither the delete nor its audit event survived
        self.assertTrue(SitePlanRegion.objects.filter(pk=self.region.pk, plot=self.p1).exists())

    def test_the_same_plot_a_stale_revision_and_a_plot_of_another_estate_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            rs.reassign_region(self.region, self.md, plot=self.p1, expected_revision=1)
        self.assertIn("already on that plot", str(caught.exception))
        with self.assertRaises(rs.StaleRegion):
            rs.reassign_region(self.region, self.md, plot=self.p2, expected_revision=9)
        stray = self.plot("B1", estate=inv.create_estate(self.a, self.md, name="Second Estate"))
        with self.assertRaises(ValueError):
            rs.reassign_region(self.region, self.md, plot=stray, expected_revision=1)
        self.assertTrue(SitePlanRegion.objects.filter(pk=self.region.pk).exists())

    def test_a_replaced_plan_is_read_only(self):
        self.retire_active()
        with self.assertRaises(sps.PlanFrozen):
            rs.reassign_region(self.region, self.md, plot=self.p2, expected_revision=1)

    def test_the_locks_are_plan_then_new_plot_then_the_outline(self):
        seen = []
        with mock.patch.object(sps, "_checkpoint", side_effect=seen.append):
            rs.reassign_region(self.region, self.md, plot=self.p2, expected_revision=1)
        self.assertEqual(seen, ["plan_locked", "plot_locked", "region_locked"])


class MappedPlotsInTheInventoryTests(RegionBase):
    def test_a_mapped_plot_cannot_be_removed_and_the_message_says_where_it_is_mapped(self):
        self.make(plot=self.p1, plan=self.active)
        self.make(plot=self.p1, plan=self.draft)
        with self.assertRaises(inv.RemovalBlocked) as caught:
            inv.remove_plot(self.p1, self.md, reason="registered by mistake")
        message = str(caught.exception)
        self.assertIn("'A1' is mapped on the site plan", message)
        self.assertIn("version 1 (active), version 2 (draft)", message)
        self.assertIn("Take it off the site plan first", message)
        self.assertNotIn("read-only", message)
        self.assertTrue(Plot.objects.filter(pk=self.p1.pk).exists())

    def test_the_message_explains_a_replaced_version(self):
        self.make(plot=self.p1, plan=self.active)
        self.retire_active()
        with self.assertRaises(inv.RemovalBlocked) as caught:
            inv.remove_plot(self.p1, self.md, reason="registered by mistake")
        self.assertIn("version 1 (replaced)", str(caught.exception))
        self.assertIn("make that version the active plan again", str(caught.exception))

    def test_once_it_is_off_every_plan_the_plot_can_be_removed_and_the_history_survives(self):
        region = self.make(plot=self.p1)
        rs.remove_region(region, self.md, expected_revision=1)
        inv.remove_plot(self.p1, self.md, reason="registered by mistake")
        self.assertFalse(Plot.objects.filter(pk=self.p1.pk).exists())
        event = SitePlanEvent.objects.get(action="region_created")
        event.refresh_from_db()
        self.assertIsNone(event.plot)
        self.assertEqual(event.plot_label, "A1")                  # the history still says which plot it was

    def test_sales_history_is_still_reported_first(self):
        self.make(plot=self.p1)
        self.sell(self.p1)
        with self.assertRaises(inv.RemovalBlocked) as caught:
            inv.remove_plot(self.p1, self.md, reason="registered by mistake")
        self.assertIn("sales history", str(caught.exception))

    def test_an_unmapped_plot_is_removed_exactly_as_before(self):
        inv.remove_plot(self.p3, self.md, reason="registered by mistake")
        self.assertFalse(Plot.objects.filter(pk=self.p3.pk).exists())

    def test_renaming_a_mapped_plot_needs_a_reason_and_the_outline_stays_attached(self):
        region = self.make(plot=self.p1)
        with self.assertRaises(ValueError) as caught:
            inv.rename_plot(self.p1, self.md, plot_number="A1-NEW")
        self.assertIn("reason", str(caught.exception))
        renamed = inv.rename_plot(self.p1, self.md, plot_number="A1-NEW", reason="Surveyor's numbering")
        self.assertEqual(renamed.plot_number, "A1-NEW")
        self.assertEqual(SitePlanRegion.objects.get(pk=region.pk).plot.plot_number, "A1-NEW")

    def test_renaming_an_unmapped_plot_still_needs_no_reason(self):
        self.assertEqual(inv.rename_plot(self.p3, self.md, plot_number="A3-NEW").plot_number, "A3-NEW")

    def test_the_helpers(self):
        self.assertFalse(inv.plot_is_mapped(self.p1))
        self.make(plot=self.p1)
        self.assertTrue(inv.plot_is_mapped(self.p1))
        self.assertEqual([r.site_plan.version for r in inv.plot_regions(self.p1)], [1])


class DeletionTests(RegionBase):
    def test_a_mapped_plot_cannot_be_deleted_on_its_own(self):
        self.make(plot=self.p1)
        with self.assertRaises(RestrictedError):
            self.p1.delete()
        with self.assertRaises(RestrictedError):
            Plot.objects.filter(pk=self.p1.pk).delete()
        with self.assertRaises(RestrictedError):                  # nor through its estate
            Estate.objects.filter(pk=self.estate.pk).delete()
        self.assertTrue(Plot.objects.filter(pk=self.p1.pk).exists())

    def test_a_company_with_plans_and_outlines_and_no_sales_can_be_deleted(self):
        plan = sps.upload_site_plan(self.b, self.user_b, estate=self.estate_b, data=make_png(tag=9)).plan
        plot = inv.register_plot(self.b, self.user_b, estate=self.estate_b, plot_number="X1")
        rs.create_region(plan, self.user_b, plot=plot, points=square())
        self.b.delete()
        self.assertFalse(SitePlanRegion.objects.filter(company_id=self.b.pk).exists())
        self.assertFalse(SitePlan.objects.filter(company_id=self.b.pk).exists())
        self.assertFalse(Plot.objects.filter(pk=plot.pk).exists())
        self.assertTrue(Estate.objects.filter(pk=self.estate.pk).exists())

    def test_a_company_with_sales_still_cannot_be_deleted(self):
        self.make(plot=self.p1)
        self.sell(self.p2)
        with self.assertRaises(Exception) as caught:
            self.a.delete()
        self.assertIn(type(caught.exception).__name__, ("ProtectedError", "RestrictedError"))


class ImportUndoTests(RegionBase):
    def imported_plot(self):
        batch = ImportBatch.objects.create(company=self.a, filename="x.xlsx", status=ImportBatch.Status.COMMITTED,
                                           committed_at=timezone.now())
        plot = Plot.objects.create(company=self.a, estate=self.estate, plot_number="IMP-1", import_batch=batch)
        return batch, plot

    def test_an_outline_on_a_plot_the_import_created_blocks_undo(self):
        batch, plot = self.imported_plot()
        self.assertEqual(commit._inventory_blockers(batch), [])
        region = rs.create_region(self.active, self.md, plot=plot, points=square())
        reasons = commit._inventory_blockers(batch)
        self.assertEqual(len(reasons), 1)
        self.assertIn("site plan regions refer to plots this import created", reasons[0])
        with self.assertRaises(UndoBlocked):
            commit.undo_batch(batch, self.md)
        self.assertTrue(Plot.objects.filter(pk=plot.pk).exists())
        rs.remove_region(region, self.md, expected_revision=1)               # off the plan: undo is clear again
        self.assertEqual(commit._inventory_blockers(batch), [])

    def test_the_audit_history_of_an_outline_does_not_block_undo(self):
        batch, plot = self.imported_plot()
        region = rs.create_region(self.active, self.md, plot=plot, points=square())
        rs.remove_region(region, self.md, expected_revision=1)
        self.assertTrue(SitePlanEvent.objects.filter(plot=plot).exists())
        self.assertEqual(commit._inventory_blockers(batch), [])


class LockHygieneTests(RegionBase):
    def test_remove_plot_locks_the_plot_row_alone(self):
        """On PostgreSQL a plain select_for_update with a join locks the joined row too. The query must say 'of self'."""
        captured = []
        original = Plot.objects.select_for_update

        def spy(**kwargs):
            captured.append(kwargs)
            return original(**kwargs)

        with mock.patch.object(type(Plot.objects), "select_for_update", side_effect=spy):
            inv.remove_plot(self.p3, self.md, reason="registered by mistake")
        self.assertEqual(captured, [{"of": ("self",)}])

    @mock.patch.object(connection, "in_atomic_block", True)
    def test_the_region_locks_name_their_own_row_only(self):
        statements = []
        with transaction.atomic():
            region = self.make()
            from django.test.utils import CaptureQueriesContext
            with CaptureQueriesContext(connection) as queries:
                rs.edit_region(region, self.md, points=square(0.3, 0.3), expected_revision=1)
            statements = [q["sql"] for q in queries.captured_queries]
        if connection.vendor == "postgresql":
            locking = [s for s in statements if "FOR NO KEY UPDATE" in s or "FOR UPDATE" in s]
            self.assertTrue(locking)
            self.assertTrue(all(" OF " in s for s in locking if "tracker_siteplanregion" in s and "JOIN" in s), locking)
