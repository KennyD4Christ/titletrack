"""The shared identifier registry (Phase 2B): InventoryIdentifier, migration 0020, the four triggers, the integrity
command and the feature-gate check.

What is proved, and where:

* both databases: the model is read-only in Python; the constraint names the triggers and the command rely on;
  the PROPERTY_UNITS_ENABLED gate refuses to switch on anywhere but PostgreSQL; on SQLite the registry is empty
  and the command reports "not applicable";
* PostgreSQL only: every write route (save, bulk_create, QuerySet.update, raw SQL, deletes, estate delete) keeps
  exactly one claim per plot and per unit; a plot-versus-unit clash is refused whichever came first, whatever
  the case or spacing, and leaves nothing behind; renames re-key; deletes free the key;
* PostgreSQL only: the integrity command finds, and repairs or refuses to repair, each kind of damage;
* PostgreSQL only: the real migration sequence 0019 -> 0020 (back-fill, triggers, reverse, a clash that stops it
  safely) and what `sqlmigrate` will show a reviewer;
* PostgreSQL only: two real connections racing for one identifier.

Bypass is simulated with `ALTER TABLE ... DISABLE TRIGGER`, which needs only table ownership (the test user has it)
and rolls back with the test, unlike `session_replication_role`, which needs a superuser.
"""
import threading
from contextlib import contextmanager
from io import StringIO
from unittest import mock, skipIf, skipUnless

from django.core.checks import Error
from django.core.exceptions import FieldDoesNotExist
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings

from tracker import checks
from tracker import inventory_integrity as integrity
from tracker.canonical import canonical_key
from tracker.models import (
    Company, Estate, InventoryIdentifier, Plot, PropertyUnit, ReadOnlyRegistryError)
from tracker.test_sale_plot_locking import Held, Runner, wait_until_blocked

POSTGRES = connection.vendor == "postgresql"
UNIQUE = "inventory_identifier_unique_per_estate"


# ------------------------------------------------------------------------- the model and the gate (both databases)
class RegistryModelTests(TestCase):
    def test_the_model_cannot_be_written_through_the_orm(self):
        company = Company.objects.create(name="A")
        estate = Estate.objects.create(company=company, name="E")
        with self.assertRaises(ReadOnlyRegistryError):
            InventoryIdentifier(company=company, estate=estate, identifier_key="x").save()
        with self.assertRaises(ReadOnlyRegistryError):
            InventoryIdentifier().delete()
        for call in (lambda: InventoryIdentifier.objects.create(company=company, estate=estate, identifier_key="x"),
                     lambda: InventoryIdentifier.objects.bulk_create([]),
                     lambda: InventoryIdentifier.objects.bulk_update([], ["identifier_key"]),
                     lambda: InventoryIdentifier.objects.update_or_create(identifier_key="x"),
                     lambda: InventoryIdentifier.objects.get_or_create(identifier_key="x"),
                     lambda: InventoryIdentifier.objects.all().update(identifier_key="y"),
                     lambda: InventoryIdentifier.objects.all().delete(),
                     lambda: InventoryIdentifier.objects.filter(pk=1).delete()):
            with self.assertRaises(ReadOnlyRegistryError):
                call()

    def test_reading_is_unrestricted(self):
        self.assertEqual(InventoryIdentifier.objects.filter(estate_id=0).count(), 0)

    def test_the_constraints_the_triggers_and_the_command_depend_on_exist_by_name(self):
        names = {c.name for c in InventoryIdentifier._meta.constraints}
        self.assertEqual(names, set(integrity.EXPECTED_CONSTRAINTS))

    def test_the_relations_never_make_the_orm_touch_the_registry(self):
        from django.db.models import DO_NOTHING
        for name in ("company", "estate", "plot", "unit"):
            self.assertIs(InventoryIdentifier._meta.get_field(name).remote_field.on_delete, DO_NOTHING, name)

    def test_a_key_fits_in_the_registry(self):
        registry = InventoryIdentifier._meta.get_field("identifier_key").max_length
        self.assertGreaterEqual(registry, Plot._meta.get_field("plot_key").max_length)
        self.assertGreaterEqual(registry, PropertyUnit._meta.get_field("identifier_key").max_length)

    def test_no_reverse_accessors_leak_onto_company_or_estate(self):
        for model in (Company, Estate):
            with self.assertRaises(FieldDoesNotExist):
                model._meta.get_field("inventoryidentifier")


@skipIf(POSTGRES, "documents the SQLite fallback")
class SqliteFallbackTests(TestCase):
    def test_the_registry_is_empty_and_unmaintained(self):
        company = Company.objects.create(name="A")
        estate = Estate.objects.create(company=company, name="E")
        Plot.objects.create(company=company, estate=estate, plot_number="1", inventory_registered=True)
        self.assertEqual(InventoryIdentifier.objects.count(), 0)

    def test_the_command_reports_not_applicable_and_succeeds(self):
        out = StringIO()
        call_command("check_inventory_integrity", stdout=out)
        self.assertIn("Not applicable", out.getvalue())
        out = StringIO()
        call_command("check_inventory_integrity", "--fix", stdout=out)
        self.assertIn("Not applicable", out.getvalue())


class GateCheckTests(SimpleTestCase):
    def vendor(self, name):
        return mock.patch.object(connections["default"], "vendor", name)

    def test_the_gate_defaults_to_off(self):
        from django.conf import settings
        self.assertIs(settings.PROPERTY_UNITS_ENABLED, False)

    @override_settings(PROPERTY_UNITS_ENABLED=False)
    def test_nothing_is_checked_while_the_gate_is_off(self):
        for vendor in ("sqlite", "postgresql", "mysql"):
            with self.vendor(vendor):
                self.assertEqual(checks.property_units_require_postgresql(None), [])

    @override_settings(PROPERTY_UNITS_ENABLED=True)
    def test_the_gate_cannot_be_on_without_postgresql(self):
        for vendor in ("sqlite", "mysql"):
            with self.vendor(vendor):
                result = checks.property_units_require_postgresql(None)
                self.assertEqual(len(result), 1)
                self.assertIsInstance(result[0], Error)
                self.assertEqual(result[0].id, "tracker.E001")
                self.assertIn(vendor, result[0].msg)
                self.assertIn("PostgreSQL", result[0].hint)

    @override_settings(PROPERTY_UNITS_ENABLED=True)
    def test_the_gate_may_be_on_with_postgresql(self):
        with self.vendor("postgresql"):
            self.assertEqual(checks.property_units_require_postgresql(None), [])

    @override_settings(PROPERTY_UNITS_ENABLED=True)
    def test_django_refuses_to_run_checks_clean_in_that_state(self):
        from django.core.management.base import SystemCheckError
        with self.vendor("sqlite"), self.assertRaises(SystemCheckError):
            call_command("check", stdout=StringIO(), stderr=StringIO())

    def test_the_check_is_registered(self):
        from django.core.checks.registry import registry
        self.assertIn(checks.property_units_require_postgresql, registry.registered_checks)


# ---------------------------------------------------------------------------------------- PostgreSQL helpers
class RegistryBase(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="A")
        self.estate = Estate.objects.create(company=self.company, name="Green Valley")
        self.other_estate = Estate.objects.create(company=self.company, name="Palm Heights")

    def plot(self, number="GV-044", estate=None):
        return Plot.objects.create(
            company=self.company, estate=estate or self.estate, plot_number=number, inventory_registered=True)

    def unit(self, identifier="APT-1", estate=None, category="apartment"):
        return PropertyUnit.objects.create(
            company=self.company, estate=estate or self.estate, category=category, identifier=identifier)

    def raw_plot(self, number, estate=None, key=None):
        estate = estate or self.estate
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO tracker_plot (company_id, estate_id, plot_number, plot_key, inventory_registered) "
                "VALUES (%s, %s, %s, %s, true) RETURNING id", [self.company.pk, estate.pk, number, key or canonical_key(number)])
            return cursor.fetchone()[0]

    def raw_unit(self, identifier, estate=None, key=None):
        estate = estate or self.estate
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO tracker_propertyunit (company_id, estate_id, category, identifier, identifier_key, block, "
                "details, created_at) VALUES (%s, %s, 'apartment', %s, %s, '', '{}'::jsonb, now()) RETURNING id",
                [self.company.pk, estate.pk, identifier, key or canonical_key(identifier)])
            return cursor.fetchone()[0]

    def claims(self, estate=None):
        qs = InventoryIdentifier.objects.all()
        if estate is not None:
            qs = qs.filter(estate=estate)
        return {c.identifier_key: (c.plot_id, c.unit_id) for c in qs}

    def assertConsistent(self):
        report = integrity.inspect()
        self.assertEqual([f.detail for f in report.unresolved], [])
        self.assertEqual(report.claims, report.plots_checked + report.units_checked)

    @contextmanager
    def trigger_off(self, table, trigger):
        # PostgreSQL will not ALTER a table that has deferred foreign-key checks pending, so settle them first.
        connection.check_constraints()
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")
        try:
            yield
        finally:
            connection.check_constraints()
            with connection.cursor() as cursor:
                cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER {trigger}")


# --------------------------------------------------------------------------------------- the triggers (PostgreSQL)
@skipUnless(POSTGRES, "the registry triggers exist only on PostgreSQL")
class TriggerTests(RegistryBase):
    def test_every_expected_object_is_installed_and_enabled(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT t.tgname, c.relname, p.proname, t.tgenabled::text FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid WHERE NOT t.tgisinternal "
                "AND c.relname IN ('tracker_plot', 'tracker_propertyunit')")
            present = {name: (table, function, state) for name, table, function, state in cursor.fetchall()}
        self.assertEqual(len(integrity.EXPECTED_TRIGGERS), 4)
        for name, (table, function) in integrity.EXPECTED_TRIGGERS.items():
            self.assertEqual(present.get(name), (table, function, "O"), name)

    # ---- creation, by every route
    def test_a_plot_saved_through_the_orm_gets_its_claim(self):
        plot = self.plot("GV-044")
        claim = InventoryIdentifier.objects.get(plot=plot)
        self.assertEqual((claim.company_id, claim.estate_id, claim.identifier_key, claim.unit_id),
                         (self.company.pk, self.estate.pk, "gv-044", None))
        self.assertEqual(plot.identifier_claim, claim)
        self.assertEqual(claim.owner, plot)

    def test_a_unit_saved_through_the_orm_gets_its_claim(self):
        unit = self.unit("APT-B2-04")
        claim = InventoryIdentifier.objects.get(unit=unit)
        self.assertEqual((claim.estate_id, claim.identifier_key, claim.plot_id), (self.estate.pk, "apt-b2-04", None))
        self.assertEqual(claim.owner, unit)

    def test_bulk_create_claims_every_row(self):
        Plot.objects.bulk_create([Plot(company=self.company, estate=self.estate, plot_number=f"P-{i}",
                                       inventory_registered=True) for i in range(5)])
        PropertyUnit.objects.bulk_create([PropertyUnit(company=self.company, estate=self.estate, category="shop",
                                                       identifier=f"SHP-{i}") for i in range(3)])
        self.assertEqual(InventoryIdentifier.objects.count(), 8)
        self.assertConsistent()

    def test_raw_sql_is_claimed_too(self):
        plot_id, unit_id = self.raw_plot("RAW-1"), self.raw_unit("RAW-2")
        self.assertEqual(self.claims(), {"raw-1": (plot_id, None), "raw-2": (None, unit_id)})

    # ---- the clash, in every direction
    def clash(self, make_first, make_second):
        make_first()
        before = (Plot.objects.count(), PropertyUnit.objects.count(), InventoryIdentifier.objects.count())
        with self.assertRaises(IntegrityError) as caught, transaction.atomic():
            make_second()
        self.assertIn(UNIQUE, str(caught.exception))
        self.assertEqual((Plot.objects.count(), PropertyUnit.objects.count(), InventoryIdentifier.objects.count()), before)

    def test_a_unit_cannot_take_a_plots_identifier(self):
        self.clash(lambda: self.plot("GV-044"), lambda: self.unit("GV-044"))

    def test_a_plot_cannot_take_a_units_identifier(self):
        self.clash(lambda: self.unit("APT-1"), lambda: self.plot("APT-1"))

    def test_case_and_spacing_do_not_get_round_it(self):
        self.clash(lambda: self.plot("GV 044"), lambda: self.unit("gv    044"))
        self.clash(lambda: self.unit("Apt-1"), lambda: self.plot("  APT-1 "))

    def test_every_write_route_is_refused(self):
        self.plot("X-1")
        for attempt in (lambda: self.unit("X-1"),
                        lambda: PropertyUnit.objects.bulk_create([PropertyUnit(
                            company=self.company, estate=self.estate, category="shop", identifier="x-1")]),
                        lambda: self.raw_unit("X-1")):
            with self.assertRaises(IntegrityError) as caught, transaction.atomic():
                attempt()
            self.assertIn(UNIQUE, str(caught.exception))

    def test_the_same_identifier_in_another_estate_is_fine(self):
        self.plot("GV-044")
        self.unit("GV-044", estate=self.other_estate)
        self.assertEqual(InventoryIdentifier.objects.filter(identifier_key="gv-044").count(), 2)

    def test_a_multi_row_insert_with_one_clash_is_all_or_nothing(self):
        self.unit("N-2")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Plot.objects.bulk_create([
                Plot(company=self.company, estate=self.estate, plot_number="N-1", inventory_registered=True),
                Plot(company=self.company, estate=self.estate, plot_number="N-2", inventory_registered=True)])
        self.assertFalse(Plot.objects.filter(plot_number="N-1").exists())
        self.assertEqual(set(self.claims()), {"n-2"})

    # ---- renames
    def test_a_rename_by_save_re_keys_the_claim(self):
        plot = self.plot("GV-044")
        claim_id = InventoryIdentifier.objects.get(plot=plot).pk
        plot.plot_number = "GV 045"
        plot.save()
        claim = InventoryIdentifier.objects.get(plot=plot)
        self.assertEqual((claim.pk, claim.identifier_key), (claim_id, "gv 045"))

    def test_a_rename_by_queryset_update_and_by_raw_sql_re_keys_the_claim(self):
        plot, unit = self.plot("A-1"), self.unit("B-1")
        Plot.objects.filter(pk=plot.pk).update(plot_number="A-2")
        PropertyUnit.objects.filter(pk=unit.pk).update(identifier="B-2")
        self.assertEqual(self.claims(), {"a-2": (plot.pk, None), "b-2": (None, unit.pk)})
        with connection.cursor() as cursor:
            cursor.execute("UPDATE tracker_plot SET plot_key = 'a-3' WHERE id = %s", [plot.pk])
        self.assertEqual(self.claims(), {"a-3": (plot.pk, None), "b-2": (None, unit.pk)})

    def test_a_rename_onto_the_other_kinds_identifier_is_refused_and_changes_nothing(self):
        plot, unit = self.plot("A-1"), self.unit("B-1")
        with self.assertRaises(IntegrityError) as caught, transaction.atomic():
            Plot.objects.filter(pk=plot.pk).update(plot_number="B-1")
        self.assertIn(UNIQUE, str(caught.exception))
        with self.assertRaises(IntegrityError), transaction.atomic():
            unit.identifier = "A-1"
            unit.save()
        self.assertEqual(self.claims(), {"a-1": (plot.pk, None), "b-1": (None, unit.pk)})
        self.assertEqual(Plot.objects.get(pk=plot.pk).plot_number, "A-1")

    def test_a_key_freed_by_a_rename_can_be_taken_by_the_other_kind(self):
        plot = self.plot("A-1")
        Plot.objects.filter(pk=plot.pk).update(plot_number="A-9")
        unit = self.unit("A-1")
        self.assertEqual(self.claims(), {"a-9": (plot.pk, None), "a-1": (None, unit.pk)})

    def test_moving_to_another_estate_moves_the_claim_and_a_clash_there_is_refused(self):
        plot = self.plot("A-1")
        self.unit("A-1", estate=self.other_estate)
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("UPDATE tracker_plot SET estate_id = %s WHERE id = %s", [self.other_estate.pk, plot.pk])
        self.assertEqual(InventoryIdentifier.objects.get(plot=plot).estate_id, self.estate.pk)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE tracker_plot SET plot_number = 'A-2', plot_key = 'a-2', estate_id = %s WHERE id = %s",
                           [self.other_estate.pk, plot.pk])
        self.assertEqual(InventoryIdentifier.objects.get(plot=plot).estate_id, self.other_estate.pk)

    def test_an_update_that_does_not_touch_the_key_leaves_the_claim_alone(self):
        plot = self.plot("A-1")
        before = InventoryIdentifier.objects.values().get(plot=plot)
        Plot.objects.filter(pk=plot.pk).update(inventory_registered=False)
        self.assertEqual(InventoryIdentifier.objects.values().get(plot=plot), before)

    # ---- deletion
    def test_deleting_a_plot_or_unit_by_any_route_removes_the_claim_and_frees_the_key(self):
        a, b, c = self.plot("D-1"), self.plot("D-2"), self.plot("D-3")
        x, y, z = self.unit("U-1"), self.unit("U-2"), self.unit("U-3")
        a.delete()
        Plot.objects.filter(pk=b.pk).delete()
        x.delete()
        PropertyUnit.objects.filter(pk=y.pk).delete()
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM tracker_plot WHERE id = %s", [c.pk])
            cursor.execute("DELETE FROM tracker_propertyunit WHERE id = %s", [z.pk])
        connection.check_constraints()                      # the foreign keys are deferred: force the check now
        self.assertEqual(InventoryIdentifier.objects.count(), 0)
        self.plot("U-1")
        self.unit("D-1")                                     # the keys are free again, across kinds
        self.assertConsistent()

    def test_deleting_an_estate_with_plots_and_units_leaves_no_claims(self):
        for i in range(3):
            self.plot(f"P-{i}", estate=self.other_estate)
            self.unit(f"U-{i}", estate=self.other_estate)
        keep = self.plot("KEEP")
        self.other_estate.delete()
        connection.check_constraints()
        self.assertEqual(self.claims(), {"keep": (keep.pk, None)})

    def test_deleting_a_company_leaves_no_claims(self):
        self.plot("P-1")
        self.unit("U-1")
        self.company.delete()
        connection.check_constraints()
        self.assertEqual(InventoryIdentifier.objects.count(), 0)

    # ---- the safety net inside the trigger itself
    def test_updating_a_key_on_a_row_that_has_no_claim_fails_loudly(self):
        with self.trigger_off("tracker_plot", "tracker_plot_claim_upsert"):
            plot = self.plot("LOOSE")
        self.assertFalse(InventoryIdentifier.objects.filter(plot=plot).exists())
        with self.assertRaises(IntegrityError) as caught, transaction.atomic():
            Plot.objects.filter(pk=plot.pk).update(plot_number="LOOSE-2")
        self.assertIn("has no identifier claim", str(caught.exception))
        self.assertIn("check_inventory_integrity", str(caught.exception))


# ------------------------------------------------------------------------------ the integrity command (PostgreSQL)
@skipUnless(POSTGRES, "the integrity command checks PostgreSQL objects")
class IntegrityCommandTests(RegistryBase):
    def run_command(self, *args):
        out = StringIO()
        try:
            call_command("check_inventory_integrity", *args, stdout=out)
            return out.getvalue(), None
        except CommandError as exc:
            return out.getvalue(), exc

    def kinds(self):
        return sorted({f.kind for f in integrity.inspect().unresolved})

    def test_a_healthy_registry_reports_ok(self):
        self.plot("P-1"), self.plot("P-2"), self.unit("U-1")
        output, error = self.run_command()
        self.assertIsNone(error)
        self.assertIn("Checked 2 plot(s), 1 unit(s), 3 claim(s).", output)
        self.assertIn("OK: the identifier registry is consistent.", output)
        self.assertEqual(integrity.inspect().findings, [])

    def test_an_empty_database_is_healthy(self):
        output, error = self.run_command()
        self.assertIsNone(error)
        self.assertIn("Checked 0 plot(s), 0 unit(s), 0 claim(s).", output)

    def test_a_missing_claim_is_found_and_repaired(self):
        with self.trigger_off("tracker_plot", "tracker_plot_claim_upsert"), \
                self.trigger_off("tracker_propertyunit", "tracker_unit_claim_upsert"):
            plot, unit = self.plot("LOOSE-P"), self.unit("LOOSE-U")
        self.assertEqual(self.kinds(), [integrity.MISSING_CLAIM])
        output, error = self.run_command()                                  # read-only: reports, changes nothing
        self.assertIsNotNone(error)
        self.assertIn("2 plots or units without an identifier claim", output)
        self.assertEqual(InventoryIdentifier.objects.count(), 0)
        output, error = self.run_command("--fix")
        self.assertIsNone(error, output)
        self.assertIn("Repaired 2 finding(s).", output)
        self.assertEqual(self.claims(), {"loose-p": (plot.pk, None), "loose-u": (None, unit.pk)})
        self.assertConsistent()
        self.assertEqual(self.run_command("--fix")[1], None)                # idempotent

    def test_a_stale_claim_is_corrected_from_its_owner(self):
        plot = self.plot("OLD-NAME")
        with self.trigger_off("tracker_plot", "tracker_plot_claim_upsert"), connection.cursor() as cursor:
            cursor.execute("UPDATE tracker_plot SET plot_number = 'NEW', plot_key = 'new', estate_id = %s WHERE id = %s",
                           [self.other_estate.pk, plot.pk])
        self.assertEqual(self.kinds(), [integrity.STALE_CLAIM])
        self.assertEqual(self.run_command()[1].__class__, CommandError)
        output, error = self.run_command("--fix")
        self.assertIsNone(error, output)
        claim = InventoryIdentifier.objects.get(plot=plot)
        self.assertEqual((claim.identifier_key, claim.estate_id), ("new", self.other_estate.pk))
        self.assertConsistent()

    def test_an_orphan_claim_is_deleted(self):
        plot = self.plot("GONE")
        connection.check_constraints()
        with connection.cursor() as cursor:
            # trigger left disabled on purpose: the deleted plot's claim keeps a deferred FK event pending, and
            # PostgreSQL will not re-enable a trigger until that is settled. The test's rollback restores it.
            cursor.execute("ALTER TABLE tracker_plot DISABLE TRIGGER tracker_plot_claim_delete")
            cursor.execute("DELETE FROM tracker_plot WHERE id = %s", [plot.pk])
        report = integrity.inspect()
        self.assertIn(integrity.ORPHAN_CLAIM, {f.kind for f in report.findings})
        output, error = self.run_command("--fix")
        self.assertIn("claims whose plot or unit no longer exists (1 repaired, 0 remaining)", output)
        self.assertEqual(InventoryIdentifier.objects.count(), 0)
        connection.check_constraints()                       # no orphan is left for the deferred foreign key to refuse

    def test_a_real_duplicate_needs_a_person_and_is_not_resolved(self):
        unit = self.unit("CLASH")
        with self.trigger_off("tracker_plot", "tracker_plot_claim_upsert"):
            plot = self.plot("CLASH")                                              # a duplicate made while enforcement was off
        output, error = self.run_command("--fix")
        self.assertIsNotNone(error)
        self.assertIn("1 problem(s) need attention", str(error))
        self.assertIn("already held by unit %d" % unit.pk, output)
        self.assertIn("one of the two must be renamed", output)
        self.assertFalse(InventoryIdentifier.objects.filter(plot=plot).exists())
        self.assertEqual(InventoryIdentifier.objects.get(unit=unit).identifier_key, "clash")     # nothing was disturbed

    def test_a_disabled_trigger_is_reported_and_never_repaired(self):
        with self.trigger_off("tracker_propertyunit", "tracker_unit_claim_delete"):
            self.assertEqual(self.kinds(), [integrity.TRIGGER_NOT_ENABLED])
            output, error = self.run_command("--fix")
            self.assertIsNotNone(error)
            self.assertIn("tracker_unit_claim_delete", output)
            self.assertIn("disabled", output)
            self.assertIn("needs a person", output)
            self.assertEqual(self.kinds(), [integrity.TRIGGER_NOT_ENABLED])

    def test_a_missing_trigger_is_reported(self):
        with connection.cursor() as cursor:
            cursor.execute("DROP TRIGGER tracker_plot_claim_upsert ON tracker_plot")
        self.assertEqual(self.kinds(), [integrity.TRIGGER_MISSING])
        self.assertIn("tracker_plot_claim_upsert", self.run_command()[0])

    def test_a_missing_or_unvalidated_constraint_is_reported(self):
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE tracker_inventoryidentifier DROP CONSTRAINT inventory_identifier_unique_per_estate")
            cursor.execute("ALTER TABLE tracker_inventoryidentifier DROP CONSTRAINT inventory_identifier_key_not_blank")
            cursor.execute("ALTER TABLE tracker_inventoryidentifier ADD CONSTRAINT inventory_identifier_key_not_blank "
                           "CHECK (identifier_key <> '') NOT VALID")
        found = {(f.kind, f.data["name"]) for f in integrity.inspect().findings}
        self.assertIn((integrity.CONSTRAINT_MISSING, "inventory_identifier_unique_per_estate"), found)
        self.assertIn((integrity.CONSTRAINT_NOT_VALIDATED, "inventory_identifier_key_not_blank"), found)

    def test_the_limit_shortens_the_listing_but_not_the_counts(self):
        with self.trigger_off("tracker_plot", "tracker_plot_claim_upsert"):
            for i in range(3):
                self.plot(f"L-{i}")
        output, _ = self.run_command("--limit", "1")
        self.assertIn("3 plots or units without an identifier claim", output)
        self.assertIn("... and 2 more", output)

    def test_findings_are_reported_per_kind_with_repaired_and_remaining_counts(self):
        unit = self.unit("CLASH")
        with self.trigger_off("tracker_plot", "tracker_plot_claim_upsert"):
            self.plot("CLASH")
            self.plot("FIXABLE")
        output, _ = self.run_command("--fix")
        self.assertIn("(1 repaired, 1 remaining)", output)
        self.assertIsNotNone(unit)

    def test_a_missing_table_is_reported_by_inspect(self):
        with mock.patch.object(integrity, "TABLE", "tracker_no_such_table"):
            report = integrity.inspect()
        self.assertEqual([f.kind for f in report.findings], [integrity.TABLE_MISSING])


# ------------------------------------------------------------------------- the real migration sequence (PostgreSQL)
BEFORE = ("tracker", "0019_propertyunit")
AFTER = ("tracker", "0020_inventory_identifier")


def migrate_to(target):
    MigrationExecutor(connection).migrate([target])
    return MigrationExecutor(connection).loader.project_state([target]).apps


def scalar(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)             # params=None: psycopg then leaves a LIKE 'x_%y%' pattern alone
        return cursor.fetchone()[0]


@skipUnless(POSTGRES, "the back-fill and triggers are PostgreSQL only")
class MigrationSequenceTests(TransactionTestCase):
    """TransactionTestCase because schema changes cannot run inside the transaction an ordinary TestCase wraps."""

    def setUp(self):
        self.old = migrate_to(BEFORE)                        # the schema before the registry existed
        Company, Estate = self.old.get_model("tracker", "Company"), self.old.get_model("tracker", "Estate")
        self.company = Company.objects.create(name="Demo Homes")
        self.estate = Estate.objects.create(company=self.company, name="Green Valley", name_key="green valley")
        self.other = Estate.objects.create(company=self.company, name="Palm Heights", name_key="palm heights")

    def tearDown(self):
        with connection.cursor() as cursor:
            for table in ("tracker_propertyunit", "tracker_plot", "tracker_estate", "tracker_company"):
                cursor.execute(f"DELETE FROM {table}")
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def add_plot(self, number, estate=None):
        Plot = self.old.get_model("tracker", "Plot")
        return Plot.objects.create(company=self.company, estate=estate or self.estate, plot_number=number,
                                   plot_key=canonical_key(number), inventory_registered=True)

    def add_unit(self, identifier, estate=None):
        Unit = self.old.get_model("tracker", "PropertyUnit")
        return Unit.objects.create(company=self.company, estate=estate or self.estate, category="apartment",
                                   identifier=identifier, identifier_key=canonical_key(identifier))

    def triggers_enabled(self):
        return scalar("SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgenabled = 'O' "
                      "AND tgname = ANY(%s)", [list(integrity.EXPECTED_TRIGGERS)])

    def test_the_migration_back_fills_every_existing_plot_and_unit_and_changes_nothing_else(self):
        plots = [self.add_plot(n) for n in ("A-1", " B 2 ", "Straße")] + [self.add_plot("A-1", estate=self.other)]
        unit = self.add_unit("APT-1")
        before = scalar("SELECT json_agg(t ORDER BY id) FROM tracker_plot t")
        self.assertEqual(scalar("SELECT to_regclass('tracker_inventoryidentifier') IS NULL"), True)
        migrate_to(AFTER)
        self.assertEqual(scalar("SELECT count(*) FROM tracker_inventoryidentifier"), 5)
        self.assertEqual(
            {(e, k, p, u) for e, k, p, u in scalar_rows("SELECT estate_id, identifier_key, plot_id, unit_id FROM tracker_inventoryidentifier")},
            {(self.estate.pk, "a-1", plots[0].pk, None), (self.estate.pk, "b 2", plots[1].pk, None),
             (self.estate.pk, canonical_key("Straße"), plots[2].pk, None), (self.other.pk, "a-1", plots[3].pk, None),
             (self.estate.pk, "apt-1", None, unit.pk)})
        self.assertEqual(scalar("SELECT json_agg(t ORDER BY id) FROM tracker_plot t"), before)     # no plot row changed
        self.assertEqual(self.triggers_enabled(), 4)
        self.assertEqual(integrity.inspect().unresolved, [])

    def test_a_plot_written_after_the_migration_is_claimed_without_any_application_code(self):
        migrate_to(AFTER)
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO tracker_plot (company_id, estate_id, plot_number, plot_key, inventory_registered) "
                           "VALUES (%s, %s, 'NEW', 'new', true) RETURNING id", [self.company.pk, self.estate.pk])
            plot_id = cursor.fetchone()[0]
        self.assertEqual(scalar("SELECT identifier_key FROM tracker_inventoryidentifier WHERE plot_id = %s", [plot_id]), "new")

    def test_reversing_removes_the_triggers_functions_and_table_and_keeps_every_plot(self):
        for n in ("A-1", "A-2"):
            self.add_plot(n)
        migrate_to(AFTER)
        before = scalar("SELECT json_agg(t ORDER BY id) FROM tracker_plot t")
        migrate_to(BEFORE)
        self.assertEqual(scalar("SELECT to_regclass('tracker_inventoryidentifier') IS NULL"), True)
        self.assertEqual(scalar("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'tracker_%claim%'"), 0)
        self.assertEqual(scalar("SELECT count(*) FROM pg_proc WHERE proname LIKE 'tracker_claim_%'"), 0)
        self.assertEqual(scalar("SELECT json_agg(t ORDER BY id) FROM tracker_plot t"), before)
        migrate_to(AFTER)                                                   # and it applies again
        self.assertEqual(scalar("SELECT count(*) FROM tracker_inventoryidentifier"), 2)
        self.assertEqual(self.triggers_enabled(), 4)

    def test_an_existing_clash_stops_the_migration_with_nothing_half_applied(self):
        self.add_plot("DUPE")
        self.add_unit("dupe")                                               # a plot and a unit already share a key
        with self.assertRaises(IntegrityError):
            migrate_to(AFTER)
        self.assertEqual(scalar("SELECT to_regclass('tracker_inventoryidentifier') IS NULL"), True)
        self.assertEqual(scalar("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'tracker_%claim%'"), 0)
        self.assertEqual(scalar("SELECT count(*) FROM pg_proc WHERE proname LIKE 'tracker_claim_%'"), 0)
        self.assertIn("0019_propertyunit", {n for a, n in MigrationExecutor(connection).loader.applied_migrations if a == "tracker"})
        self.assertNotIn("0020_inventory_identifier", {n for a, n in MigrationExecutor(connection).loader.applied_migrations})
        self.assertEqual(scalar("SELECT count(*) FROM tracker_plot"), 1)    # the data is untouched
        self.assertEqual(scalar("SELECT count(*) FROM tracker_propertyunit"), 1)

    def test_sqlmigrate_shows_the_locking_strategy_and_every_trigger_to_a_reviewer(self):
        out = StringIO()
        call_command("sqlmigrate", "tracker", "0020", stdout=out)
        sql = out.getvalue()
        self.assertTrue(sql.lstrip().startswith("BEGIN;"))
        self.assertTrue(sql.rstrip().endswith("COMMIT;"))
        self.assertLess(sql.index("SET LOCAL lock_timeout"), sql.index("LOCK TABLE tracker_plot, tracker_propertyunit IN SHARE ROW EXCLUSIVE MODE"))
        self.assertLess(sql.index("LOCK TABLE"), sql.index('CREATE TABLE "tracker_inventoryidentifier"'))
        self.assertLess(sql.index('CREATE TABLE "tracker_inventoryidentifier"'), sql.index("INSERT INTO tracker_inventoryidentifier"))
        self.assertLess(sql.index("INSERT INTO tracker_inventoryidentifier"), sql.index("CREATE TRIGGER"))
        self.assertEqual(sql.count("CREATE TRIGGER"), 4)
        self.assertEqual(sql.count("CREATE FUNCTION"), 2)
        self.assertIn("statement_timeout", sql)


def scalar_rows(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# --------------------------------------------------------------------------------- real concurrency (PostgreSQL)
class HeldThenRolledBack(Held):
    """Like Held, but when released the transaction ROLLS BACK instead of committing."""

    class _Abort(Exception):
        pass

    def _run(self):
        try:
            with transaction.atomic():
                self.result = self.work()
                self._ready.set()
                self._release.wait(30)
                raise self._Abort()
        except self._Abort:
            pass
        except Exception as exc:
            self.error = exc
        finally:
            self._ready.set()
            connection.close()


@skipUnless(POSTGRES, "needs separate connections and unique-index waits")
class RegistryConcurrencyTests(TransactionTestCase):
    """The unique index is what decides a race, with no application lock. Each test starts a transaction that holds an
    identifier uncommitted, then a second one for the same identifier, and proves from PostgreSQL's own activity view
    that the second is genuinely queued behind the first before the first finishes."""

    def setUp(self):
        self.company = Company.objects.create(name="A")
        self.estate = Estate.objects.create(company=self.company, name="Green Valley")
        self._held, self._running = [], []
        self.addCleanup(self._tidy)

    def _tidy(self):
        for held in self._held:
            held.release()
        for runner in self._running:
            runner.join(30)

    def hold(self, work, cls=Held):
        held = cls(work)
        self._held.append(held)
        return held.start()

    def run_in_thread(self, work):
        runner = Runner(work)
        self._running.append(runner)
        runner.start()
        return runner

    def make_plot(self, number="RACE"):
        return lambda: Plot.objects.create(company=self.company, estate=self.estate, plot_number=number, inventory_registered=True)

    def make_unit(self, identifier="RACE"):
        return lambda: PropertyUnit.objects.create(
            company=self.company, estate=self.estate, category="apartment", identifier=identifier)

    def owners(self, key="race"):
        return (list(Plot.objects.filter(plot_key=key).values_list("pk", flat=True)),
                list(PropertyUnit.objects.filter(identifier_key=key).values_list("pk", flat=True)),
                InventoryIdentifier.objects.filter(identifier_key=key).count())

    def test_a_unit_racing_a_plot_for_one_identifier_waits_and_then_loses(self):
        first = self.hold(self.make_plot("RACE"))
        second = self.run_in_thread(self.make_unit("race"))
        wait_until_blocked("tracker_propertyunit")           # B is queued behind A, which has not committed
        self.assertTrue(second.is_alive())
        first.release()
        second.finish()
        self.assertIsNone(first.error)
        self.assertIsInstance(second.error, IntegrityError, second.error)
        self.assertIn(UNIQUE, str(second.error))
        plots, units, claims = self.owners()
        self.assertEqual((len(plots), units, claims), (1, [], 1))

    def test_a_plot_racing_a_unit_waits_and_then_loses(self):
        first = self.hold(self.make_unit("RACE"))
        second = self.run_in_thread(self.make_plot("race"))
        wait_until_blocked("tracker_plot")
        first.release()
        second.finish()
        self.assertIsInstance(second.error, IntegrityError, second.error)
        plots, units, claims = self.owners()
        self.assertEqual((plots, len(units), claims), ([], 1, 1))

    def test_if_the_first_transaction_rolls_back_the_second_succeeds(self):
        first = self.hold(self.make_plot("RACE"), cls=HeldThenRolledBack)
        second = self.run_in_thread(self.make_unit("race"))
        wait_until_blocked("tracker_propertyunit")
        first.release()
        second.finish()
        self.assertIsNone(second.error, second.error)
        plots, units, claims = self.owners()
        self.assertEqual((plots, len(units), claims), ([], 1, 1))

    def test_a_rename_racing_a_creation_for_the_same_key_leaves_one_owner(self):
        plot = self.make_plot("OLD")()
        rename = self.hold(lambda: Plot.objects.filter(pk=plot.pk).update(plot_number="RACE"))
        second = self.run_in_thread(self.make_unit("race"))
        wait_until_blocked("tracker_propertyunit")
        rename.release()
        second.finish()
        self.assertIsInstance(second.error, IntegrityError, second.error)
        plots, units, claims = self.owners()
        self.assertEqual((plots, units, claims), ([plot.pk], [], 1))
