"""Site plan services: upload, activation and the plan lock. Runs on SQLite and PostgreSQL; none of these tests
proves any row-lock behaviour (SQLite ignores select_for_update). The lock and concurrency tests are in
test_site_plan_postgres.py."""
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import ProtectedError, RestrictedError
from django.test import override_settings

from api.tests.inventory_fixtures import InventoryApiBase
from tracker import inventory_services as inv
from tracker import site_plan_images as images
from tracker import site_plan_services as sps
from tracker.models import Plot, SitePlan, SitePlanEvent, SitePlanImage
from tracker.site_plan_samples import make_png
from tracker.site_plan_storage import DatabaseImageStore, store_for


class SitePlanBase(InventoryApiBase):
    def upload(self, tag=1, *, estate=None, actor=None, company=None, **kwargs):
        return sps.upload_site_plan(company or self.a, actor or self.md, estate=estate or self.estate,
                                    data=make_png(tag=tag), **kwargs)

    def assertOneActive(self, estate=None):
        active = SitePlan.objects.filter(estate=estate or self.estate, is_active=True)
        self.assertEqual(active.count(), 1)
        return active.get()

    def size_of(self, tag):
        return images.process_upload(make_png(tag=tag)).byte_size


class UploadTests(SitePlanBase):
    def test_the_first_upload_becomes_active(self):
        result = self.upload(note="  Survey   of 2026 ", filename="C:\\plans\\layout.png")
        plan = result.plan
        self.assertTrue(result.activated)
        self.assertEqual((plan.version, plan.is_active, plan.status), (1, True, SitePlan.ACTIVE))
        self.assertEqual((plan.company_id, plan.estate_id), (self.a.pk, self.estate.pk))
        self.assertEqual((plan.uploaded_by, plan.activated_by), (self.md, self.md))
        self.assertIsNotNone(plan.activated_at)
        self.assertEqual((plan.note, plan.original_filename, plan.storage_backend, plan.content_type),
                         ("Survey of 2026", "layout.png", "database", "image/png"))
        self.assertEqual((plan.width, plan.height), (400, 300))
        self.assertEqual(len(store_for("database").read(plan)), plan.byte_size)
        event = SitePlanEvent.objects.get()
        self.assertEqual((event.action, event.company_id, event.site_plan_id, event.estate_id),
                         ("plan_uploaded", self.a.pk, plan.pk, self.estate.pk))
        self.assertEqual((event.estate_name, event.plan_version, event.actor, event.actor_username),
                         ("Green Valley", 1, self.md, "md_a"))
        self.assertTrue(event.changes["activated"])
        self.assertEqual(event.changes["sha256"], plan.sha256)
        self.assertEqual(event.note, "Survey of 2026")

    def test_later_uploads_are_drafts_and_change_nothing_anyone_sees(self):
        first = self.upload(1).plan
        result = self.upload(2)
        draft = result.plan
        self.assertFalse(result.activated)
        self.assertEqual((draft.version, draft.is_active, draft.status, draft.activated_at, draft.activated_by),
                         (2, False, SitePlan.DRAFT, None, None))
        self.assertEqual(self.assertOneActive().pk, first.pk)
        self.assertFalse(SitePlanEvent.objects.get(site_plan=draft).changes["activated"])
        self.assertEqual(self.upload(3).plan.version, 3)

    def test_estates_number_their_versions_independently(self):
        self.upload(1)
        result = self.upload(1, estate=self.estate_b, actor=self.user_b, company=self.b)    # same bytes, other estate
        self.assertEqual((result.plan.version, result.activated), (1, True))

    @override_settings(SITE_PLAN_MAX_VERSIONS_PER_ESTATE=3)
    def test_version_cap(self):
        for tag in (1, 2, 3):
            self.upload(tag)
        events = SitePlanEvent.objects.count()
        with self.assertRaises(sps.VersionCapReached) as caught:
            self.upload(4)
        self.assertIn("3", str(caught.exception))
        self.assertIn("SITE_PLAN_MAX_VERSIONS_PER_ESTATE", str(caught.exception))
        self.assertEqual((SitePlan.objects.count(), SitePlanEvent.objects.count()), (3, events))
        self.upload(1, estate=self.estate_b, actor=self.user_b, company=self.b)             # other estates unaffected

    def test_the_same_image_twice_is_refused_and_names_the_existing_version(self):
        first = self.upload(1).plan
        with self.assertRaises(sps.DuplicateImage) as caught:
            self.upload(1)
        self.assertEqual(caught.exception.plan.pk, first.pk)
        self.assertEqual(SitePlan.objects.count(), 1)

    def test_storage_budget_is_a_hard_ceiling_across_estates_and_companies(self):
        s1, s2 = self.size_of(1), self.size_of(2)
        with override_settings(SITE_PLAN_MAX_TOTAL_BYTES=s1 + s2):
            self.upload(1)
            self.upload(2, estate=self.estate_b, actor=self.user_b, company=self.b)        # exactly at the ceiling
            with self.assertRaises(sps.StorageBudgetReached) as caught:
                self.upload(3)
        self.assertEqual((caught.exception.limit, caught.exception.used), (s1 + s2, s1 + s2))
        self.assertEqual(SitePlan.objects.count(), 2)

    def test_one_byte_over_the_budget_is_refused(self):
        s1, s2 = self.size_of(1), self.size_of(2)
        with override_settings(SITE_PLAN_MAX_TOTAL_BYTES=s1 + s2 - 1):
            self.upload(1)
            with self.assertRaises(sps.StorageBudgetReached):
                self.upload(2, estate=self.estate_b, actor=self.user_b, company=self.b)
        self.assertEqual(SitePlan.objects.count(), 1)

    def test_drafts_count_towards_the_budget(self):
        s1, s2 = self.size_of(1), self.size_of(2)
        with override_settings(SITE_PLAN_MAX_TOTAL_BYTES=s1 + s2 - 1):
            self.upload(1)
            with self.assertRaises(sps.StorageBudgetReached):
                self.upload(2)                                       # a draft in the SAME estate

    def test_another_companys_estate_is_refused_before_any_image_work(self):
        with mock.patch.object(images, "process_upload") as process:
            with self.assertRaises(PermissionDenied):
                sps.upload_site_plan(self.b, self.user_b, estate=self.estate, data=make_png())
            with self.assertRaises(PermissionDenied):
                sps.upload_site_plan(self.b, self.md, estate=self.estate_b, data=make_png())   # actor not in company
            with self.assertRaises(PermissionDenied):
                sps.upload_site_plan(self.a, self.no_company, estate=self.estate, data=make_png())
        process.assert_not_called()
        self.assertEqual((SitePlan.objects.count(), SitePlanEvent.objects.count()), (0, 0))

    def test_an_unusable_image_writes_nothing(self):
        with self.assertRaises(images.ImageRejected):
            sps.upload_site_plan(self.a, self.md, estate=self.estate, data=b"not an image")
        self.assertEqual((SitePlan.objects.count(), SitePlanEvent.objects.count()), (0, 0))

    def test_a_failure_while_storing_the_bytes_leaves_no_plan_behind(self):
        with mock.patch.object(DatabaseImageStore, "save", side_effect=RuntimeError("disk")):
            with self.assertRaises(RuntimeError):
                self.upload(1)
        self.assertEqual((SitePlan.objects.count(), SitePlanImage.objects.count(), SitePlanEvent.objects.count()),
                         (0, 0, 0))

    def test_filename_and_note_are_cleaned(self):
        self.assertEqual(sps.clean_filename("../../etc/passwd"), "passwd")
        self.assertEqual(sps.clean_filename("final\u200b  v2\n.png"), "final v2.png")      # control characters are dropped
        self.assertEqual(len(sps.clean_filename("x" * 500)), sps.FILENAME_MAX)
        self.assertEqual(sps.clean_note("  a   b "), "a b")
        with self.assertRaises(ValueError):
            sps.clean_note("x" * (sps.NOTE_MAX + 1))
        with self.assertRaises(ValueError):
            sps.clean_note("bad\u200bnote")

    def test_the_locks_are_taken_in_order_and_the_image_work_is_done_before_them(self):
        seen = []
        real = images.process_upload

        def process(data):
            seen.append("processed")
            return real(data)

        with mock.patch.object(images, "process_upload", side_effect=process), \
                mock.patch.object(sps, "_checkpoint", side_effect=seen.append):
            self.upload(1)
        self.assertEqual(seen, ["processed", "estate_locked", "storage_locked", "budget_checked"])


class ActivationTests(SitePlanBase):
    def setUp(self):
        super().setUp()
        self.p1, self.p2, self.p3 = (self.upload(tag).plan for tag in (1, 2, 3))

    def test_activation_replaces_the_active_plan(self):
        result = sps.activate_site_plan(self.p2, self.manager, expected_active_id=self.p1.pk)
        self.assertTrue(result.changed)
        self.assertEqual(result.previous.pk, self.p1.pk)
        self.assertEqual(self.assertOneActive().pk, self.p2.pk)
        self.p1.refresh_from_db()
        self.p2.refresh_from_db()
        self.assertEqual((self.p1.status, self.p2.status), (SitePlan.RETIRED, SitePlan.ACTIVE))
        self.assertEqual((self.p2.activated_by, self.p1.is_active), (self.manager, False))
        event = SitePlanEvent.objects.filter(action="plan_activated").get()
        self.assertEqual((event.plan_version, event.actor_username, event.site_plan_id),
                         (2, "manager_a", self.p2.pk))
        self.assertEqual(event.changes["version"], [1, 2])
        self.assertEqual((event.changes["previous_active_id"], event.changes["expected_active_id"]),
                         (self.p1.pk, self.p1.pk))
        self.assertFalse(event.changes["was_retired"])

    def test_activating_the_active_plan_does_nothing(self):
        events = SitePlanEvent.objects.count()
        for expected in (self.p1.pk, None, 999999):              # even a stale expectation: the end state is already true
            result = sps.activate_site_plan(self.p1, self.md, expected_active_id=expected)
            self.assertFalse(result.changed)
        self.assertEqual(SitePlanEvent.objects.count(), events)

    def test_a_stale_expectation_is_refused_and_says_what_is_active(self):
        with self.assertRaises(sps.ActiveChanged) as caught:
            sps.activate_site_plan(self.p2, self.md, expected_active_id=None)
        self.assertEqual(caught.exception.current.pk, self.p1.pk)
        sps.activate_site_plan(self.p2, self.md, expected_active_id=self.p1.pk)
        with self.assertRaises(sps.ActiveChanged) as caught:                  # someone else activated p2 meanwhile
            sps.activate_site_plan(self.p3, self.md, expected_active_id=self.p1.pk)
        self.assertEqual(caught.exception.current.pk, self.p2.pk)
        self.assertEqual(self.assertOneActive().pk, self.p2.pk)

    def test_a_retired_version_can_be_activated_again(self):
        sps.activate_site_plan(self.p2, self.md, expected_active_id=self.p1.pk)
        result = sps.activate_site_plan(self.p1, self.md, expected_active_id=self.p2.pk)
        self.assertTrue(result.changed)
        self.assertEqual(self.assertOneActive().pk, self.p1.pk)
        self.assertTrue(SitePlanEvent.objects.filter(action="plan_activated").latest("id").changes["was_retired"])

    def test_an_estate_with_no_active_plan_can_be_repaired(self):
        SitePlan.objects.filter(pk=self.p1.pk).update(is_active=False)       # a broken state, set up directly
        sps.activate_site_plan(self.p2, self.md, expected_active_id=None)
        self.assertEqual(self.assertOneActive().pk, self.p2.pk)

    def test_the_expected_id_must_be_an_id_or_null(self):
        for bad in ("1", True, 1.5, [1]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sps.activate_site_plan(self.p2, self.md, expected_active_id=bad)

    def test_another_company_cannot_activate(self):
        with self.assertRaises(PermissionDenied):
            sps.activate_site_plan(self.p2, self.user_b, expected_active_id=self.p1.pk)
        self.assertEqual(self.assertOneActive().pk, self.p1.pk)

    def test_the_plan_locks_are_taken_after_the_estate_lock(self):
        seen = []
        with mock.patch.object(sps, "_checkpoint", side_effect=seen.append):
            sps.activate_site_plan(self.p2, self.md, expected_active_id=self.p1.pk)
        self.assertEqual(seen, ["plans_locked"])


class PlanLayoutLockTests(SitePlanBase):
    """plan_layout_lock is what every region write takes (Phase 5). Its lifecycle and ordering rules are tested
    here; that it really excludes activation needs PostgreSQL (test_site_plan_postgres.py)."""

    def setUp(self):
        super().setUp()
        self.p1, self.p2 = self.upload(1).plan, self.upload(2).plan

    def test_active_and_draft_plans_can_be_edited(self):
        for plan, status in ((self.p1, SitePlan.ACTIVE), (self.p2, SitePlan.DRAFT)):
            with self.subTest(status=status), transaction.atomic(), sps.plan_layout_lock(plan, self.md) as locked:
                self.assertEqual((locked.pk, locked.status), (plan.pk, status))

    def test_a_retired_plan_is_frozen_until_it_is_activated_again(self):
        sps.activate_site_plan(self.p2, self.md, expected_active_id=self.p1.pk)
        with self.assertRaises(sps.PlanFrozen) as caught, transaction.atomic(), \
                sps.plan_layout_lock(self.p1, self.md):
            pass
        self.assertEqual(caught.exception.plan.pk, self.p1.pk)
        sps.activate_site_plan(self.p1, self.md, expected_active_id=self.p2.pk)
        with transaction.atomic(), sps.plan_layout_lock(self.p1, self.md) as locked:
            self.assertEqual(locked.status, SitePlan.ACTIVE)

    def test_the_state_is_read_again_after_the_lock_not_taken_from_the_caller(self):
        stale = self.p2                                    # loaded while it was a draft
        sps.activate_site_plan(self.p2, self.md, expected_active_id=self.p1.pk)
        sps.activate_site_plan(self.p1, self.md, expected_active_id=self.p2.pk)     # p2 is retired now
        self.assertEqual(stale.status, SitePlan.DRAFT)                              # the caller's copy still says draft
        with self.assertRaises(sps.PlanFrozen), transaction.atomic(), sps.plan_layout_lock(stale, self.md):
            pass

    def test_another_company_is_refused(self):
        with self.assertRaises(PermissionDenied), transaction.atomic(), sps.plan_layout_lock(self.p1, self.user_b):
            pass

    def test_it_must_run_inside_a_transaction(self):
        with mock.patch.object(connection, "in_atomic_block", False):
            with self.assertRaises(RuntimeError), sps.plan_layout_lock(self.p1, self.md):
                pass

    def test_a_layout_writer_can_never_take_the_estate_or_storage_lock(self):
        with transaction.atomic(), sps.plan_layout_lock(self.p1, self.md):
            with self.assertRaises(sps.LockOrderViolation):
                sps._lock_estate(self.estate.pk, self.a.pk)
            with self.assertRaises(sps.LockOrderViolation):
                sps._lock_storage_budget()
        with transaction.atomic():                                       # outside the body they work again
            sps._lock_estate(self.estate.pk, self.a.pk)
            sps._lock_storage_budget()

    def test_the_marker_is_cleared_even_when_the_body_fails(self):
        with self.assertRaises(KeyError), transaction.atomic(), sps.plan_layout_lock(self.p1, self.md):
            raise KeyError("boom")
        with transaction.atomic():
            sps._lock_estate(self.estate.pk, self.a.pk)


class RemovePlotRestrictedTests(SitePlanBase):
    """remove_plot must turn a RESTRICT refusal into its own clear answer, as it already does for PROTECT."""

    def test_a_restricted_plot_is_reported_as_a_blocked_removal(self):
        plot = self.plot("A1")
        with mock.patch.object(Plot, "delete", side_effect=RestrictedError("blocked", set())):
            with self.assertRaises(inv.RemovalBlocked) as caught:
                inv.remove_plot(plot, self.md, reason="registered by mistake")
        self.assertIn("site plan region", str(caught.exception))
        self.assertIn("'A1'", str(caught.exception))

    def test_the_sales_history_message_is_unchanged(self):
        plot = self.plot("A2")
        with mock.patch.object(Plot, "delete", side_effect=ProtectedError("blocked", set())):
            with self.assertRaises(inv.RemovalBlocked) as caught:
                inv.remove_plot(plot, self.md, reason="registered by mistake")
        self.assertIn("sales history", str(caught.exception))
