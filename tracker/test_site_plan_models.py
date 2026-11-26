"""Site plan models: constraints, immutability, audit rows, and what deleting things does. Runs on SQLite and
PostgreSQL. (Constraints and the Python-level deletion rules behave the same on both; row locks do not, and are
tested in test_site_plan_postgres.py.)"""
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError
from django.utils import timezone

from api.tests.inventory_fixtures import InventoryApiBase
from importer import commit
from importer.errors import UndoBlocked
from tracker import inventory_services as inv
from tracker import site_plan_services as sps
from tracker.models import (
    Company, Estate, ImportBatch, InventoryEvent, SitePlan, SitePlanEvent, SitePlanImage, User,
)
from tracker.site_plan_samples import make_png
from tracker.site_plan_storage import store_for


def make_plan(company, estate, version=1, **overrides):
    values = dict(
        company=company, estate=estate, version=version, byte_size=1000, width=400, height=300,
        sha256=f"{version:02d}".ljust(64, "a"), content_type="image/png")
    values.update(overrides)
    return SitePlan.objects.create(**values)


class ConstraintTests(InventoryApiBase):
    def refused(self, **kwargs):
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_plan(self.a, self.estate, **kwargs)

    def test_one_version_number_per_estate(self):
        make_plan(self.a, self.estate, 1)
        self.refused(version=1, sha256="b" * 64)
        make_plan(self.b, self.estate_b, 1)                          # another estate may use the same number

    def test_one_active_plan_per_estate(self):
        now = timezone.now()
        make_plan(self.a, self.estate, 1, is_active=True, activated_at=now)
        self.refused(version=2, sha256="c" * 64, is_active=True, activated_at=now)
        make_plan(self.a, self.estate, 3, sha256="d" * 64)                       # a draft is fine
        make_plan(self.b, self.estate_b, 1, is_active=True, activated_at=now)    # another estate is fine

    def test_the_same_image_cannot_be_added_to_an_estate_twice(self):
        make_plan(self.a, self.estate, 1, sha256="e" * 64)
        self.refused(version=2, sha256="e" * 64)
        make_plan(self.b, self.estate_b, 1, sha256="e" * 64)                     # another estate may have it

    def test_sanity_checks(self):
        self.refused(version=0)
        self.refused(version=2, width=0, sha256="f" * 64)
        self.refused(version=2, height=0, sha256="f" * 64)
        self.refused(version=2, byte_size=0, sha256="f" * 64)
        self.refused(version=2, sha256="f" * 64, is_active=True)                 # active, but never activated

    def test_status_is_derived(self):
        draft = make_plan(self.a, self.estate, 1)
        self.assertEqual(draft.status, SitePlan.DRAFT)
        draft.is_active, draft.activated_at = True, timezone.now()
        self.assertEqual(draft.status, SitePlan.ACTIVE)
        draft.is_active = False
        self.assertEqual(draft.status, SitePlan.RETIRED)


class ImmutabilityTests(InventoryApiBase):
    def setUp(self):
        super().setUp()
        self.plan = make_plan(self.a, self.estate, 1)

    def test_only_the_active_flag_and_activation_details_can_change(self):
        self.plan.is_active, self.plan.activated_at, self.plan.activated_by = True, timezone.now(), self.md
        self.plan.save(update_fields=["is_active", "activated_at", "activated_by"])
        for field, value in (("width", 999), ("height", 999), ("byte_size", 5), ("sha256", "9" * 64),
                             ("version", 7), ("note", "changed"), ("content_type", "image/jpeg")):
            with self.subTest(field=field):
                setattr(self.plan, field, value)
                with self.assertRaises(ValueError):
                    self.plan.save(update_fields=[field])
                self.plan.refresh_from_db()

    def test_a_plain_save_of_an_existing_plan_is_refused(self):
        self.plan.is_active = True
        with self.assertRaises(ValueError):
            self.plan.save()

    def test_the_estate_cannot_be_changed(self):
        self.plan.estate = self.estate_b
        with self.assertRaises(ValueError):
            self.plan.save(update_fields=["estate"])

    def test_nothing_is_deleted_through_the_models(self):
        with self.assertRaises(ValueError):
            self.plan.delete()
        image = SitePlanImage.objects.create(site_plan=self.plan, data=b"abc")
        with self.assertRaises(ValueError):
            image.delete()
        image.data = b"changed"
        with self.assertRaises(ValueError):
            image.save()

    def test_events_are_append_only(self):
        event = SitePlanEvent.objects.create(
            company=self.a, estate=self.estate, site_plan=self.plan, action=SitePlanEvent.Action.PLAN_UPLOADED)
        event.note = "edited"
        with self.assertRaises(ValueError):
            event.save()
        with self.assertRaises(ValueError):
            event.delete()


class DeletionTests(InventoryApiBase):
    """What deleting estates, plots and whole companies does now that site plans exist. The relationships are
    RESTRICT (an estate with a plan cannot be deleted on its own) but a company that owns the plans can be
    deleted, unless it has sales (Sale.plot is PROTECT, as it always was)."""

    def plan_for(self, company, estate, actor):
        return sps.upload_site_plan(company, actor, estate=estate, data=make_png(tag=7)).plan

    def test_an_estate_with_a_site_plan_cannot_be_deleted(self):
        plan = self.plan_for(self.a, self.estate, self.md)
        with self.assertRaises(RestrictedError):
            self.estate.delete()
        with self.assertRaises(RestrictedError):
            Estate.objects.filter(pk=self.estate.pk).delete()
        self.assertTrue(Estate.objects.filter(pk=self.estate.pk).exists())
        self.assertTrue(SitePlan.objects.filter(pk=plan.pk).exists())

    def test_an_estate_without_a_plan_still_deletes_and_its_history_survives(self):
        plot = self.plot("A1")
        inv.remove_plot(plot, self.md, reason="registered by mistake")
        event = SitePlanEvent.objects.create(
            company=self.a, estate=self.estate, estate_name="Green Valley", plot_label="A1",
            action=SitePlanEvent.Action.PLAN_UPLOADED)
        self.estate.delete()
        event.refresh_from_db()
        self.assertIsNone(event.estate)
        self.assertEqual(event.estate_name, "Green Valley")

    def test_site_plan_history_does_not_stop_a_plot_being_removed(self):
        plot = self.plot("A1")
        event = SitePlanEvent.objects.create(
            company=self.a, estate=self.estate, plot=plot, plot_label="A1",
            action=SitePlanEvent.Action.PLAN_UPLOADED)
        inv.remove_plot(plot, self.md, reason="registered by mistake")
        event.refresh_from_db()
        self.assertIsNone(event.plot)
        self.assertEqual(event.plot_label, "A1")

    def test_a_company_with_site_plans_and_no_sales_can_be_deleted(self):
        plan = self.plan_for(self.b, self.estate_b, self.user_b)
        self.assertTrue(SitePlanImage.objects.filter(site_plan=plan).exists())
        self.b.delete()
        self.assertFalse(Company.objects.filter(pk=self.b.pk).exists())
        self.assertFalse(SitePlan.objects.filter(company_id=self.b.pk).exists())
        self.assertFalse(SitePlanImage.objects.filter(site_plan_id=plan.pk).exists())
        self.assertFalse(SitePlanEvent.objects.filter(company_id=self.b.pk).exists())
        self.assertTrue(Estate.objects.filter(pk=self.estate.pk).exists())          # company A is untouched

    def test_a_company_with_sales_cannot_be_deleted(self):
        self.sell(self.plot("A1"))
        with self.assertRaises(ProtectedError):
            self.a.delete()
        self.plan_for(self.a, self.estate, self.md)
        with self.assertRaises((ProtectedError, RestrictedError)):          # still refused, now with a plan too
            self.a.delete()
        self.assertTrue(Company.objects.filter(pk=self.a.pk).exists())


class ImportUndoTests(InventoryApiBase):
    def imported_estate(self):
        batch = ImportBatch.objects.create(company=self.a, filename="x.xlsx", status=ImportBatch.Status.COMMITTED,
                                           committed_at=timezone.now())
        estate = Estate.objects.create(company=self.a, name="Imported Estate", import_batch=batch)
        return batch, estate

    def test_a_site_plan_on_an_imported_estate_blocks_undo(self):
        batch, estate = self.imported_estate()
        self.assertEqual(commit._inventory_blockers(batch), [])
        sps.upload_site_plan(self.a, self.md, estate=estate, data=make_png())
        reasons = commit._inventory_blockers(batch)
        self.assertEqual(len(reasons), 1)
        self.assertIn("site plans refer to estates this import created", reasons[0])
        with self.assertRaises(UndoBlocked):
            commit.undo_batch(batch, self.md)
        self.assertTrue(Estate.objects.filter(pk=estate.pk).exists())

    def test_site_plan_history_alone_does_not_block_undo(self):
        batch, estate = self.imported_estate()
        SitePlanEvent.objects.create(company=self.a, estate=estate, action=SitePlanEvent.Action.PLAN_UPLOADED)
        self.assertEqual(commit._inventory_blockers(batch), [])

    def test_the_reference_scan_sees_restrict_relations(self):
        batch, estate = self.imported_estate()
        sps.upload_site_plan(self.a, self.md, estate=estate, data=make_png())
        found = commit._protected_references(Estate, [estate.pk], ignore=set())
        self.assertIn(("site plans", 1), found)


class StoreTests(InventoryApiBase):
    def test_the_database_store_round_trips_the_cleaned_bytes(self):
        plan = sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_png()).plan
        data = store_for("database").read(plan)
        self.assertEqual(len(data), plan.byte_size)
        import hashlib
        self.assertEqual(hashlib.sha256(data).hexdigest(), plan.sha256)

    def test_an_unknown_backend_is_refused(self):
        with self.assertRaises(ValueError):
            store_for("floppy-disk")


class InventoryHistoryIsUntouchedTests(InventoryApiBase):
    def test_site_plan_events_do_not_appear_in_inventory_history(self):
        before = InventoryEvent.objects.count()
        sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_png())
        self.assertEqual(InventoryEvent.objects.count(), before)


class AdminTests(InventoryApiBase):
    """The site plan admin pages are read-only, and the image bytes are not in the admin at all."""

    def test_registration_and_read_only(self):
        from django.contrib import admin
        from django.test import RequestFactory

        request = RequestFactory().get("/")
        request.user = User.objects.create_superuser("root", password="x")
        for model in (SitePlan, SitePlanEvent):
            with self.subTest(model=model.__name__):
                model_admin = admin.site._registry[model]
                self.assertFalse(model_admin.has_add_permission(request))
                self.assertFalse(model_admin.has_change_permission(request))
                self.assertFalse(model_admin.has_delete_permission(request))
        self.assertNotIn(SitePlanImage, admin.site._registry)
