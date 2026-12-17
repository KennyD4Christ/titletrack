"""Phase 4D-4 Stage C: an imported plot whose identifier is already a property unit's, in the same estate.

Plots and units share one identifier space per estate (the inventory identifier registry; case-insensitive, whitespace
collapsed). Before this correction the dry run called such a row importable and the commit died with a raw IntegrityError.
Now the dry run reports a conflict, the commit refuses without touching anything, a unit that appears between the
commit's own re-check and the write is turned into StaleDryRun (never reused as a plot), and any OTHER IntegrityError
still propagates.
"""
from datetime import date
from unittest import mock

from django.db import IntegrityError

from importer import commit as importer_commit
from importer.commit import commit_batch
from importer.errors import ImportStateError, StaleDryRun
from importer.mapping import FIELDS, mapping_problems, suggest_mapping
from importer.tests.helpers import make_company_with_types
from importer.tests.test_inventory_integrity import InventoryImportBase
from importer.tests.test_validation_and_commit import row
from importer.validation import norm, validate_import
from tracker.canonical import canonical_key
from tracker import services
from tracker.models import Buyer, Estate, ImportBatch, Plot, PropertyUnit, Sale


class CollisionBase(InventoryImportBase):
    def setUp(self):
        super().setUp()
        self.estate = Estate.objects.create(company=self.co, name="Green Valley")
        self.unit = PropertyUnit.objects.create(company=self.co, estate=self.estate, category="apartment", identifier="A-1")

    def counts(self):
        return (Estate.objects.count(), Plot.objects.count(), PropertyUnit.objects.count(), Sale.objects.count(),
                Buyer.objects.count())


class DryRunTests(CollisionBase):
    def test_an_exact_collision_is_a_conflict_not_an_import(self):
        report = self.dry_run(self.batch([row(plot="A-1")]))
        s = report["summary"]
        self.assertEqual((s["to_import"], s["conflicts"], s["errors"], s["can_commit"]), (0, 1, 0, False))
        (issue,) = self.issues(report)
        self.assertEqual((issue["level"], issue["row"], issue["value"]), ("conflict", 2, "A-1"))
        self.assertIn("property unit", issue["message"])
        self.assertIn("plot cannot share an identifier", issue["message"])
        self.assertIn("rename the plot in the file", issue["message"])        # says what to do

    def test_the_comparison_is_case_and_whitespace_insensitive_like_the_registry(self):
        for plot, estate in (("a-1", "Green Valley"), ("  A-1  ", "Green Valley"), ("a-1", " green   VALLEY "), ("A-1", "GREEN VALLEY")):
            report = self.dry_run(self.batch([row(estate=estate, plot=plot)]))
            self.assertEqual((report["summary"]["to_import"], report["summary"]["conflicts"]), (0, 1), (plot, estate))

    def test_the_conflict_does_not_stop_the_other_rows(self):
        report = self.dry_run(self.batch([row(plot="a-1"), row(plot="A-2", buyer="Bayo Lawal")]))
        s = report["summary"]
        self.assertEqual((s["to_import"], s["conflicts"], s["can_commit"]), (1, 1, True))
        self.assertEqual(self.issues(report, "conflict")[0]["row"], 2)

    def test_the_same_identifier_in_another_estate_is_not_a_collision(self):
        report = self.dry_run(self.batch([row(estate="Royal Gardens", plot="A-1")]))
        self.assertEqual((report["summary"]["to_import"], report["summary"]["conflicts"]), (1, 0))

    def test_another_companys_unit_is_not_a_collision(self):
        other, _ = make_company_with_types(name="Zed Homes")
        theirs = Estate.objects.create(company=other, name="Green Valley")
        PropertyUnit.objects.create(company=other, estate=theirs, category="shop", identifier="Z-9")
        report = self.dry_run(self.batch([row(plot="Z-9")]))
        self.assertEqual((report["summary"]["to_import"], report["summary"]["conflicts"]), (1, 0))

    def test_a_repeated_colliding_row_is_still_a_duplicate_error(self):
        report = self.dry_run(self.batch([row(plot="A-1"), row(plot="a-1", buyer="Someone")]))
        self.assertEqual((report["summary"]["conflicts"], report["summary"]["errors"], report["summary"]["to_import"]), (1, 1, 0))

    def test_existing_sold_plot_conflict_and_unchanged_behaviour_is_preserved(self):
        self.register("Royal Gardens", ["R-1"])
        self.run_import([row(estate="Royal Gardens", plot="R-1", buyer="Ada Obi")])
        report = self.dry_run(self.batch([row(estate="Royal Gardens", plot="R-1", buyer="Somebody Else")]))
        self.assertEqual((report["summary"]["conflicts"], report["summary"]["to_import"]), (1, 0))
        self.assertIn("already sold", self.issues(report, "conflict")[0]["message"])
        same = self.dry_run(self.batch([row(estate="Royal Gardens", plot="R-1", buyer="ada obi")]))
        self.assertEqual((same["summary"]["unchanged"], same["summary"]["conflicts"]), (1, 0))

    def test_the_dry_run_compares_with_the_registrys_own_canonical_key(self):
        for identifier in ("B-2", "  b  -3 ", "Shop 4", "Ünit-ß", "İ-1"):
            unit = PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier=identifier)
            self.assertEqual(unit.identifier_key, norm(identifier), identifier)       # the stored key is what norm computes
            self.assertEqual(unit.identifier_key, canonical_key(identifier), identifier)
            self.assertEqual(self.dry_run(self.batch([row(plot=identifier)]))["summary"]["conflicts"], 1, identifier)
            self.assertEqual(self.dry_run(self.batch([row(plot=identifier.upper())]))["summary"]["conflicts"],
                             1 if norm(identifier.upper()) == unit.identifier_key else 0, identifier)


class CommitTests(CollisionBase):
    def test_commit_refuses_a_row_that_collided_after_the_dry_run_and_nothing_changes(self):
        PropertyUnit.objects.filter(pk=self.unit.pk).delete()                # the unit does not exist yet at dry run
        batch = self.batch([row(plot="a-1"), row(estate="Royal Gardens", plot="R-1", buyer="Bayo Lawal")])
        self.assertEqual(self.dry_run(batch)["summary"]["to_import"], 2)
        unit = PropertyUnit.objects.create(company=self.co, estate=self.estate, category="apartment", identifier="A-1")
        before = self.counts()
        with self.assertRaises(StaleDryRun):
            commit_batch(batch, self.manager)
        self.assertEqual(self.counts(), before)                                 # all or nothing: not even the good row
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.VALIDATED)
        unit.refresh_from_db()
        self.assertEqual((unit.identifier, unit.estate_id, unit.underlying_plot_id), ("A-1", self.estate.pk, None))
        self.assertFalse(Plot.objects.filter(estate=self.estate).exists())      # the unit was not turned into a plot
        self.assertFalse(Sale.objects.exists())

    def test_a_unit_that_appears_after_the_commits_own_recheck_becomes_stale_dry_run_not_a_server_error(self):
        PropertyUnit.objects.filter(pk=self.unit.pk).delete()
        batch = self.batch([row(plot="a-1")])
        self.dry_run(batch)
        report, prepared = validate_import(batch)                               # what the commit's re-check saw: no unit yet
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="apartment", identifier="A-1")
        before = self.counts()
        with mock.patch.object(importer_commit, "validate_import", return_value=(report, prepared)):
            with self.assertRaises(StaleDryRun) as caught:
                commit_batch(batch, self.manager)
        message = str(caught.exception)
        self.assertIn("Row 2", message)
        self.assertIn("property unit", message)
        self.assertIn("Green Valley", message)
        self.assertIn("Run the dry run again", message)
        self.assertEqual(self.counts(), before)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.VALIDATED)
        self.assertFalse(Plot.objects.exists())
        self.assertEqual(PropertyUnit.objects.get().identifier, "A-1")

    def test_an_unrelated_integrity_error_still_propagates_and_nothing_is_imported(self):
        batch = self.batch([row(estate="Royal Gardens", plot="R-1")])         # no unit anywhere near this key
        self.dry_run(batch)
        before = self.counts()
        with mock.patch.object(Plot.objects, "create", side_effect=IntegrityError("something else")):
            with self.assertRaises(IntegrityError) as caught:
                commit_batch(batch, self.manager)
        self.assertNotIsInstance(caught.exception, StaleDryRun)
        self.assertEqual(self.counts(), before)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.VALIDATED)

    def test_an_integrity_error_is_not_blamed_on_a_unit_with_a_different_identifier(self):
        batch = self.batch([row(plot="A-2")])                                   # the estate has a unit, but A-1, not A-2
        self.dry_run(batch)
        with mock.patch.object(Plot.objects, "create", side_effect=IntegrityError("something else")):
            with self.assertRaises(IntegrityError):
                commit_batch(batch, self.manager)

    def test_an_error_helper_reports_without_a_row_number_too(self):
        with mock.patch.object(Plot.objects, "create", side_effect=IntegrityError("clash")):
            with self.assertRaises(StaleDryRun) as caught:
                importer_commit._create_or_reuse_plot(self.co, self.estate, "a-1", None)
        self.assertNotIn("Row", str(caught.exception))
        self.assertIn("'a-1'", str(caught.exception))

    def test_existing_plot_only_imports_still_work_with_units_in_the_estate(self):
        batch, counts = self.run_import([row(plot="A-2"), row(plot="A-3", buyer="Bayo Lawal"),
                                         row(estate="Royal Gardens", plot="A-1", buyer="Chi Obi")])
        self.assertEqual((counts["sales_created"], counts["plots_created"], counts["estates_created"]), (3, 3, 1))
        self.assertEqual(sorted(Plot.objects.filter(estate=self.estate).values_list("plot_number", flat=True)), ["A-2", "A-3"])
        self.assertEqual(PropertyUnit.objects.count(), 1)

    def test_a_clean_file_with_one_conflicting_row_imports_the_rest(self):
        batch = self.batch([row(plot="a-1"), row(plot="A-2", buyer="Bayo Lawal")])
        report = self.dry_run(batch)
        self.assertEqual((report["summary"]["to_import"], report["summary"]["conflicts"]), (1, 1))
        counts = commit_batch(batch, self.manager)
        self.assertEqual((counts["sales_created"], counts["plots_created"], counts["rows_skipped"]), (1, 1, 1))
        self.assertEqual([p.plot_number for p in Plot.objects.all()], ["A-2"])
        self.assertEqual(PropertyUnit.objects.get().pk, self.unit.pk)


class MappingWordingTests(CollisionBase):
    def test_the_field_is_called_plot_number_and_never_offers_units(self):
        labels = dict((k, label) for k, label, _ in FIELDS)
        self.assertEqual(labels["plot_number"], "Plot number")
        self.assertNotIn("unit", labels["plot_number"].lower())
        problems = mapping_problems({}, ["A", "B"], set())
        self.assertTrue(any("'Plot number' must be mapped" in p for p in problems), problems)
        self.assertFalse(any("unit" in p.lower() for p in problems))

    def test_every_header_name_that_mapped_before_still_maps_to_the_plot_column(self):
        for header in ("Plot", "Plot No", "Plot Number", "Plot ID", "Unit", "Unit No", "Unit Number", "Property"):
            mapping = suggest_mapping(["Estate", header, "Buyer Name", "Price", "Amount Paid"], [])
            self.assertEqual(mapping.get("plot_number"), header, header)


GENERIC = "Nothing can be imported yet: fix the mapping or map every status value."
PARTIAL = "The data changed since the dry run. Run the dry run again."


class AllRowsStoppedBeingImportableTests(CollisionBase):
    """A dry run found rows to import, the mapping is fine, and by the commit none can be imported because the data
    changed: that is StaleDryRun (HTTP 409), exactly as when only some rows are affected, never the generic 400."""

    def refused_commit(self, batch, exception=StaleDryRun):
        before = self.counts()
        with self.assertRaises(exception) as caught:
            commit_batch(batch, self.manager)
        self.assertEqual(self.counts(), before)                               # nothing written
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.VALIDATED)          # never marked committed
        return str(caught.exception)

    def test_every_row_colliding_with_a_unit_after_the_dry_run_is_stale_dry_run(self):
        batch = self.batch([row(plot="B-1"), row(plot="B-2", buyer="Bayo Lawal")])
        self.assertEqual(self.dry_run(batch)["summary"]["to_import"], 2)
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier="b-1")
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier=" B-2 ")
        message = self.refused_commit(batch)
        self.assertIn("none of the 2 row(s) that could be imported can be imported now", message)
        self.assertIn("2 now conflict with existing records", message)
        self.assertIn("property unit with the same identifier", message)
        self.assertIn("Run the dry run again to see why.", message)
        self.assertNotIn("mapping", message)
        self.assertEqual(sorted(PropertyUnit.objects.values_list("identifier_key", flat=True)), ["a-1", "b-1", "b-2"])
        self.assertFalse(Plot.objects.filter(estate=self.estate).exists())    # no unit was turned into a plot

    def test_one_row_that_collides_is_enough_when_it_was_the_only_row(self):
        batch = self.batch([row(plot="B-1")])
        self.dry_run(batch)
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier="B-1")
        self.assertIn("none of the 1 row(s)", self.refused_commit(batch))

    def test_every_row_sold_after_the_dry_run_is_stale_dry_run_too(self):
        r1 = Plot.objects.create(company=self.co, estate=self.estate, plot_number="R-1")
        r2 = Plot.objects.create(company=self.co, estate=self.estate, plot_number="R-2")
        batch = self.batch([row(plot="R-1"), row(plot="R-2", buyer="Bayo Lawal")])
        self.assertEqual(self.dry_run(batch)["summary"]["to_import"], 2)
        for plot in (r1, r2):
            services.create_sale(self.co, plot, Buyer.objects.create(company=self.co, full_name="Late"), 5, date(2026, 1, 1))
        message = self.refused_commit(batch)
        self.assertIn("none of the 2 row(s)", message)
        self.assertIn("2 now conflict with existing records", message)
        self.assertIn("a plot that has since been sold", message)

    def test_a_mix_of_unit_collisions_and_sold_plots_is_counted_together(self):
        r1 = Plot.objects.create(company=self.co, estate=self.estate, plot_number="R-1")
        batch = self.batch([row(plot="R-1"), row(plot="B-1", buyer="Bayo Lawal")])
        self.dry_run(batch)
        services.create_sale(self.co, r1, Buyer.objects.create(company=self.co, full_name="Late"), 5, date(2026, 1, 1))
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier="B-1")
        self.assertIn("2 now conflict", self.refused_commit(batch))

    def test_a_partial_collision_keeps_its_existing_message_and_behaviour(self):
        batch = self.batch([row(plot="B-1"), row(plot="B-2", buyer="Bayo Lawal")])
        self.dry_run(batch)
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier="B-1")
        self.assertEqual(self.refused_commit(batch), PARTIAL)

    def test_a_batch_that_was_already_unimportable_at_the_dry_run_keeps_the_generic_400(self):
        batch = self.batch([row(plot="D-1", price="TBC")])
        self.assertEqual(self.dry_run(batch)["summary"]["to_import"], 0)
        self.assertEqual(self.refused_commit(batch, ImportStateError), GENERIC)

    def test_an_unmapped_status_keeps_the_generic_400_even_if_rows_were_importable(self):
        batch = self.batch([row(plot="E-1", deed="Weird status")])
        report = self.dry_run(batch)
        self.assertEqual((report["summary"]["to_import"], report["summary"]["can_commit"]), (1, False))
        self.assertTrue(report["unmapped_statuses"])
        self.assertEqual(self.refused_commit(batch, ImportStateError), GENERIC)

    def test_an_unmapped_status_keeps_the_generic_400_even_when_every_row_now_collides_too(self):
        batch = self.batch([row(plot="E-1", deed="Weird status")])
        report = self.dry_run(batch)
        self.assertTrue(report["unmapped_statuses"])
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier="E-1")
        revalidated, _ = validate_import(batch)
        self.assertEqual(revalidated["summary"]["to_import"], 0)               # nothing is importable now...
        self.assertTrue(revalidated["unmapped_statuses"])                       # ...but the status problem is still there
        self.assertEqual(self.refused_commit(batch, ImportStateError), GENERIC)

    def test_a_mapping_problem_keeps_the_generic_400_even_with_a_collision_present(self):
        batch = self.batch([row(plot="B-1")])
        self.assertEqual(self.dry_run(batch)["summary"]["to_import"], 1)
        PropertyUnit.objects.create(company=self.co, estate=self.estate, category="shop", identifier="B-1")
        batch.mapping = {k: v for k, v in batch.mapping.items() if k != "plot_number"}      # mapping broke after the dry run
        batch.save()
        self.assertEqual(self.refused_commit(batch, ImportStateError), GENERIC)

    def test_an_unrelated_integrity_error_is_still_not_classified_as_a_unit_collision(self):
        batch = self.batch([row(estate="Royal Gardens", plot="R-1")])
        self.dry_run(batch)
        before = self.counts()
        with mock.patch.object(Plot.objects, "create", side_effect=IntegrityError("something else")):
            with self.assertRaises(IntegrityError):
                commit_batch(batch, self.manager)
        self.assertEqual(self.counts(), before)

    def test_importable_rows_still_commit_normally_after_these_changes(self):
        batch = self.batch([row(plot="B-1"), row(plot="B-2", buyer="Bayo Lawal")])
        self.dry_run(batch)
        counts = commit_batch(batch, self.manager)
        self.assertEqual((counts["sales_created"], counts["plots_created"]), (2, 2))
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.COMMITTED)
