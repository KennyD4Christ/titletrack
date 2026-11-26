"""Site plan concurrency and deletion tests that REQUIRE PostgreSQL.

SQLite ignores select_for_update and has a single writer, so nothing here can be shown on it: these tests are
skipped unless the database is PostgreSQL. They use real threads with their own connections, and pause a thread
at a named point inside its transaction (the `_checkpoint` seam in site_plan_services) while it holds its locks.
"Blocked" means: the other thread is still waiting after a short pause and has not reached its next point; it then
finishes once the first thread is released.

Not covered here, because the models do not exist yet: a sale created at the same moment as a region (Phase 5).
"""
import threading
import unittest
from datetime import date
from unittest import mock

from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError, RestrictedError
from django.test import TransactionTestCase, override_settings

from api.permissions import ALL_ROLES
from tracker import inventory_services as inv
from tracker import site_plan_images as images
from tracker import site_plan_services as sps
from tracker import services
from tracker.models import Buyer, Company, Estate, SitePlan, SitePlanEvent, SitePlanImage, User
from tracker.site_plan_samples import make_png

BLOCKED_AFTER = 0.7          # seconds a thread must still be waiting for us to call it blocked
FINISH_WITHIN = 20


class Worker:
    """Runs a callable in a thread with its own database connection; keeps what it returned or raised."""

    def __init__(self, fn, name):
        self.value = self.error = None
        self._thread = threading.Thread(target=self._run, args=(fn,), name=name, daemon=True)

    def _run(self, fn):
        try:
            self.value = fn()
        except BaseException as exc:          # noqa: BLE001 - the test inspects it
            self.error = exc
        finally:
            connection.close()

    def start(self):
        self._thread.start()
        return self

    def still_waiting(self):
        self._thread.join(BLOCKED_AFTER)
        return self._thread.is_alive()

    def finish(self):
        self._thread.join(FINISH_WITHIN)
        assert not self._thread.is_alive(), f"{self._thread.name} did not finish"
        return self


class Gate:
    """Installed in place of site_plan_services._checkpoint. Records every checkpoint passed, and holds ONE named
    thread at ONE named point until released."""

    def __init__(self, point=None, thread=None):
        self.point, self.thread = point, thread
        self.reached, self.release = threading.Event(), threading.Event()
        self.seen = []
        self._mutex = threading.Lock()

    def __call__(self, name):
        me = threading.current_thread().name
        with self._mutex:
            self.seen.append((me, name))
        if name == self.point and me == self.thread:
            self.reached.set()
            if not self.release.wait(FINISH_WITHIN):
                raise AssertionError("gate was never released")

    def passed(self, thread, point):
        with self._mutex:
            return (thread, point) in self.seen


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL: row locks and advisory locks")
class PostgresSitePlanBase(TransactionTestCase):
    """The same two companies as api/tests/inventory_fixtures.InventoryApiBase (which cannot be reused here: it is
    an APITestCase, so everything runs inside one transaction and threads would not see its data)."""

    def setUp(self):
        self.a = Company.objects.create(name="A Homes")
        self.b = Company.objects.create(name="B Homes")
        self.users = {role: User.objects.create_user(f"{role}_a", password="x", company=self.a, role=role)
                      for role in sorted(ALL_ROLES)}
        self.md, self.manager = self.users["md"], self.users["manager"]
        self.user_b = User.objects.create_user("md_b", password="x", company=self.b, role="md")
        self.estate = inv.create_estate(self.a, self.md, name="Green Valley", location="Lekki")
        self.estate_b = inv.create_estate(self.b, self.user_b, name="Palm Heights")
        self.buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi", phone="0801", email="ada@x.test")

    def gate(self, point=None, thread=None):
        gate = Gate(point, thread)
        patcher = mock.patch.object(sps, "_checkpoint", gate)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(gate.release.set)
        return gate

    def upload_a(self, tag, estate=None, **kwargs):
        return sps.upload_site_plan(self.a, self.md, estate=estate or self.estate, data=make_png(tag=tag), **kwargs)

    def worker(self, name, fn):
        return Worker(fn, name)

    def advisory_lock_is_free(self):
        """True if another connection could take the storage-budget advisory lock right now."""
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [sps.STORAGE_BUDGET_LOCK_ID])
            return cursor.fetchone()[0]

    def one_active(self, estate=None):
        active = SitePlan.objects.filter(estate=estate or self.estate, is_active=True)
        self.assertEqual(active.count(), 1)
        return active.get()


class FirstUploadRaceTests(PostgresSitePlanBase):
    def test_two_uploads_to_one_estate_are_serialised_and_only_the_first_is_active(self):
        gate = self.gate("estate_locked", "first")
        first = self.worker("first", lambda: self.upload_a(1)).start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        second = self.worker("second", lambda: self.upload_a(2)).start()
        self.assertTrue(second.still_waiting())                    # blocked on the estate row lock
        self.assertFalse(gate.passed("second", "estate_locked"))
        gate.release.set()
        first.finish(), second.finish()
        self.assertIsNone(first.error), self.assertIsNone(second.error)
        self.assertEqual((first.value.plan.version, first.value.activated), (1, True))
        self.assertEqual((second.value.plan.version, second.value.activated), (2, False))
        self.assertEqual(self.one_active().pk, first.value.plan.pk)
        self.assertEqual(SitePlan.objects.filter(estate=self.estate).count(), 2)

    def test_uploads_to_different_estates_do_not_wait_for_each_other_at_the_estate_lock(self):
        gate = self.gate("estate_locked", "first")
        first = self.worker("first", lambda: self.upload_a(1)).start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        other = self.worker("other", lambda: sps.upload_site_plan(
            self.b, self.user_b, estate=self.estate_b, data=make_png(tag=2))).start()
        other.finish()                                              # completes while "first" still holds its estate
        self.assertIsNone(other.error)
        self.assertTrue(other.value.activated)
        gate.release.set()
        first.finish()
        self.assertIsNone(first.error)


class StorageBudgetRaceTests(PostgresSitePlanBase):
    def sizes(self):
        return images.process_upload(make_png(tag=1)).byte_size, images.process_upload(make_png(tag=2)).byte_size

    def upload_b(self, tag):
        return sps.upload_site_plan(self.b, self.user_b, estate=self.estate_b, data=make_png(tag=tag))

    def test_simultaneous_uploads_to_different_estates_cannot_exceed_the_budget(self):
        s1, s2 = self.sizes()
        limit = s1 + s2 - 1                                         # room for one of them, not both
        with override_settings(SITE_PLAN_MAX_TOTAL_BYTES=limit):
            gate = self.gate("budget_checked", "first")
            first = self.worker("first", lambda: self.upload_a(1)).start()
            self.assertTrue(gate.reached.wait(FINISH_WITHIN))       # first has read the total and holds the lock
            self.assertFalse(self.advisory_lock_is_free())
            second = self.worker("second", lambda: self.upload_b(2)).start()
            self.assertTrue(second.still_waiting())                 # blocked on the storage lock, not the estate
            self.assertTrue(gate.passed("second", "estate_locked"))
            self.assertFalse(gate.passed("second", "storage_locked"))
            gate.release.set()
            first.finish(), second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, sps.StorageBudgetReached)       # it read the total AFTER first committed
        self.assertEqual(SitePlan.objects.count(), 1)
        self.assertLessEqual(sum(SitePlan.objects.values_list("byte_size", flat=True)), limit)
        self.assertTrue(self.advisory_lock_is_free())                       # released with the transaction

    def test_negative_control_without_the_advisory_lock_the_budget_is_exceeded(self):
        """The same scenario with the lock removed overshoots. It shows the test above can fail, and that the
        advisory lock (not luck, and not the estate lock) is what holds the ceiling."""
        s1, s2 = self.sizes()
        limit = s1 + s2 - 1
        with override_settings(SITE_PLAN_MAX_TOTAL_BYTES=limit), \
                mock.patch.object(sps, "_lock_storage_budget", lambda: None):
            gate = self.gate("budget_checked", "first")
            first = self.worker("first", lambda: self.upload_a(1)).start()
            self.assertTrue(gate.reached.wait(FINISH_WITHIN))
            second = self.worker("second", lambda: self.upload_b(2)).start()
            second.finish()                                         # nothing stops it: it reads a total of zero
            gate.release.set()
            first.finish()
        self.assertIsNone(first.error), self.assertIsNone(second.error)
        self.assertEqual(SitePlan.objects.count(), 2)
        self.assertGreater(sum(SitePlan.objects.values_list("byte_size", flat=True)), limit)

    def test_the_lock_can_only_be_taken_inside_a_transaction(self):
        with self.assertRaises(RuntimeError):
            sps._lock_storage_budget()                              # autocommit: the lock would vanish at once


class ActivationVersusLayoutWriteTests(PostgresSitePlanBase):
    """plan_layout_lock is the lock every region write takes. Both it and activation lock plan rows FOR NO KEY
    UPDATE, so they cannot overlap, and the writer re-reads the plan after it has the lock."""

    def setUp(self):
        super().setUp()
        self.p1, self.p2, self.p3 = (self.upload_a(tag).plan for tag in (1, 2, 3))

    def layout_write(self, plan):
        def run():
            with transaction.atomic(), sps.plan_layout_lock(plan, self.md) as locked:
                return locked.status
        return run

    def activate(self, plan, expected):
        return lambda: sps.activate_site_plan(plan, self.manager, expected_active_id=expected.pk)

    def test_activation_waits_for_a_layout_writer_that_is_already_running(self):
        gate = self.gate("plan_locked", "writer")
        writer = self.worker("writer", self.layout_write(self.p1)).start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        activation = self.worker("activation", self.activate(self.p2, self.p1)).start()
        self.assertTrue(activation.still_waiting())
        self.assertFalse(gate.passed("activation", "plans_locked"))
        self.assertEqual(self.one_active().pk, self.p1.pk)                  # nothing changed while the writer ran
        gate.release.set()
        writer.finish(), activation.finish()
        self.assertIsNone(writer.error), self.assertIsNone(activation.error)
        self.assertEqual(writer.value, SitePlan.ACTIVE)                     # the writer saw the plan as it was
        self.assertEqual(self.one_active().pk, self.p2.pk)

    def test_a_layout_writer_that_starts_during_activation_sees_the_old_plan_retired(self):
        gate = self.gate("plans_locked", "activation")
        activation = self.worker("activation", self.activate(self.p2, self.p1)).start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        writer = self.worker("writer", self.layout_write(self.p1)).start()
        self.assertTrue(writer.still_waiting())
        self.assertFalse(gate.passed("writer", "plan_locked"))
        gate.release.set()
        activation.finish(), writer.finish()
        self.assertIsNone(activation.error)
        self.assertIsInstance(writer.error, sps.PlanFrozen)                 # re-read after the lock: now retired
        self.assertEqual(writer.error.plan.pk, self.p1.pk)

    def test_a_layout_writer_on_the_plan_being_activated_proceeds_once_it_is_active(self):
        gate = self.gate("plans_locked", "activation")
        activation = self.worker("activation", self.activate(self.p2, self.p1)).start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        writer = self.worker("writer", self.layout_write(self.p2)).start()      # p2 was a draft a moment ago
        self.assertTrue(writer.still_waiting())
        gate.release.set()
        activation.finish(), writer.finish()
        self.assertIsNone(writer.error)
        self.assertEqual(writer.value, SitePlan.ACTIVE)                     # draft and active are both editable

    def test_a_layout_writer_never_waits_for_an_upload_to_the_same_estate(self):
        gate = self.gate("plan_locked", "writer")
        writer = self.worker("writer", self.layout_write(self.p1)).start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        upload = self.worker("upload", lambda: self.upload_a(4)).start()
        upload.finish()                                             # needs the estate lock; the writer holds none
        self.assertIsNone(upload.error)
        gate.release.set()
        writer.finish()
        self.assertIsNone(writer.error)

    def test_two_activations_of_different_drafts_one_wins_and_the_other_is_told(self):
        gate = self.gate("plans_locked", "first")
        first = self.worker("first", self.activate(self.p2, self.p1)).start()
        self.assertTrue(gate.reached.wait(FINISH_WITHIN))
        second = self.worker("second", self.activate(self.p3, self.p1)).start()
        self.assertTrue(second.still_waiting())
        gate.release.set()
        first.finish(), second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, sps.ActiveChanged)
        self.assertEqual(second.error.current.pk, self.p2.pk)
        self.assertEqual(self.one_active().pk, self.p2.pk)

    def test_activation_is_blocked_by_nothing_when_there_is_no_layout_writer(self):
        result = self.worker("activation", self.activate(self.p2, self.p1)).start().finish()
        self.assertIsNone(result.error)
        self.assertEqual(self.one_active().pk, self.p2.pk)


class DeletionOnPostgresTests(PostgresSitePlanBase):
    def test_an_estate_with_a_plan_cannot_be_deleted_by_django_or_by_raw_sql(self):
        plan = self.upload_a(1).plan
        with self.assertRaises(RestrictedError):
            self.estate.delete()
        with self.assertRaises(IntegrityError):                    # the database refuses too (checked at commit)
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("DELETE FROM tracker_estate WHERE id = %s", [self.estate.pk])
        self.assertTrue(Estate.objects.filter(pk=self.estate.pk).exists())
        self.assertTrue(SitePlan.objects.filter(pk=plan.pk).exists())

    def test_a_company_with_plans_and_no_sales_can_be_deleted(self):
        plan = sps.upload_site_plan(self.b, self.user_b, estate=self.estate_b, data=make_png(tag=9)).plan
        self.b.delete()
        self.assertFalse(Company.objects.filter(pk=self.b.pk).exists())
        self.assertFalse(SitePlan.objects.filter(pk=plan.pk).exists())
        self.assertFalse(SitePlanImage.objects.filter(site_plan_id=plan.pk).exists())
        self.assertFalse(SitePlanEvent.objects.filter(company_id=self.b.pk).exists())
        self.assertTrue(Estate.objects.filter(pk=self.estate.pk).exists())

    def test_a_company_with_sales_cannot_be_deleted_with_or_without_plans(self):
        plot = inv.register_plot(self.a, self.md, estate=self.estate, plot_number="A1")
        services.create_sale(self.a, plot, self.buyer, 1000, date(2026, 1, 5), 0, actor=self.md)
        with self.assertRaises(ProtectedError):
            self.a.delete()
        self.upload_a(1)
        with self.assertRaises((ProtectedError, RestrictedError)):
            self.a.delete()
        self.assertTrue(Company.objects.filter(pk=self.a.pk).exists())
