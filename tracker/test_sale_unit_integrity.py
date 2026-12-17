"""`check_inventory_integrity` and tracker/inventory_integrity.py for sales, units and the plots they stand on
(Phase 3A, migrations 0022 and 0023).

These checks detect enforcement that was BYPASSED (a restore with triggers off, a constraint dropped or left NOT VALID),
so the tests have to bypass it too. They do so only here, in the isolated test database: each test runs inside the
test transaction, PostgreSQL DDL is transactional, and the rollback at the end of the test restores every constraint,
index and trigger that a test dropped or disabled. `ZLeakCheckTests` runs last and fails if any of it leaked. Nothing
here is ever run against a real database.

Two of the findings need no bypass at all, because no database rule covers them: a house linked to a plot of another
COMPANY (the link trigger checks the estate only), and a plot or unit whose company differs from its estate's.
"""
from datetime import date
from io import StringIO
from unittest import mock, skipUnless

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase

from tracker import inventory_integrity as integrity
from tracker.models import Buyer, Company, Estate, Plot, PropertyUnit, Sale

POSTGRES = connection.vendor == "postgresql"


def ddl(sql):
    """PostgreSQL will not ALTER a table that has deferred foreign-key checks pending, so settle them first. The change
    is undone by the rollback of the test's own transaction."""
    connection.check_constraints()
    with connection.cursor() as cursor:
        cursor.execute(sql)


@skipUnless(POSTGRES, "the sale and unit checks exist only on PostgreSQL")
class SaleIntegrityBase(TestCase):
    def setUp(self):
        self.a = Company.objects.create(name="A")
        self.b = Company.objects.create(name="B")
        self.estate = Estate.objects.create(company=self.a, name="Green Valley")
        self.other = Estate.objects.create(company=self.a, name="Palm Heights")
        self.buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        self.buyer_b = Buyer.objects.create(company=self.b, full_name="Bayo Lawal")

    def plot(self, number, estate=None, company=None):
        return Plot.objects.create(company=company or self.a, estate=estate or self.estate, plot_number=number,
                                   inventory_registered=True)

    def unit(self, identifier, category="apartment", plot=None, estate=None, company=None):
        return PropertyUnit.objects.create(company=company or self.a, estate=estate or self.estate, category=category,
                                           identifier=identifier, underlying_plot=plot)

    def sale(self, *, plot=None, unit=None, company=None, buyer=None, status=Sale.Status.ACTIVE):
        company = company or self.a
        return Sale.objects.create(company=company, plot=plot, unit=unit, buyer=buyer or self.buyer, price=1000,
                                   amount_paid=0, sale_date=date(2026, 1, 5), status=status)

    def kinds(self):
        return sorted({f.kind for f in integrity.inspect().unresolved})

    def run_command(self, *args):
        out = StringIO()
        try:
            call_command("check_inventory_integrity", *args, stdout=out)
            return out.getvalue(), None
        except CommandError as exc:
            return out.getvalue(), exc


class HealthyTests(SaleIntegrityBase):
    def test_plot_package_and_unit_only_sales_are_consistent(self):
        plain = self.plot("P-1")
        stands_on = self.plot("P-2")
        house = self.unit("HSE-1", "detached_house", plot=stands_on)
        flat = self.unit("APT-1")
        self.sale(plot=plain)
        self.sale(plot=stands_on, unit=house)                       # package
        self.sale(unit=flat)                                        # unit only
        self.sale(plot=self.plot("P-3"), status=Sale.Status.CANCELLED)
        report = integrity.inspect()
        self.assertEqual(report.findings, [])
        self.assertEqual(report.sales_checked, 4)
        output, error = self.run_command()
        self.assertIsNone(error)
        self.assertIn("Checked 4 sale(s) against their plots and units.", output)
        self.assertIn("OK: the identifier registry is consistent.", output)
        self.assertIn("OK: sales, units and plots agree", output)

    def test_a_database_migrated_only_as_far_as_0021_skips_the_sale_checks_without_a_problem(self):
        with mock.patch.object(integrity, "_sales_columns_present", return_value=False):
            report = integrity.inspect()
            output, error = self.run_command()
        self.assertTrue(report.sales_skipped)
        self.assertEqual(report.findings, [])
        self.assertIsNone(error)
        self.assertIn("Sale and unit checks skipped: migration 0022 has not been applied", output)
        self.assertNotIn("OK: sales, units and plots agree", output)


class DataFindingTests(SaleIntegrityBase):
    def test_a_sale_whose_company_differs_from_its_plots_is_reported(self):
        plot = self.plot("P-1")
        ddl("ALTER TABLE tracker_sale DROP CONSTRAINT sale_plot_company_fk")
        sale = self.sale(plot=plot, company=self.b, buyer=self.buyer_b)
        findings = [f for f in integrity.inspect().unresolved if f.kind == integrity.SALE_COMPANY_MISMATCH]
        self.assertEqual([(f.data["sale_id"], f.data["other"], f.data["other_id"]) for f in findings],
                         [(sale.pk, "plot", plot.pk)])
        self.assertIn(integrity.SALE_SCHEMA_MISSING, self.kinds(), "the dropped constraint is reported too")

    def test_a_sale_whose_company_differs_from_its_units_is_reported(self):
        flat = self.unit("APT-1")
        ddl("ALTER TABLE tracker_sale DROP CONSTRAINT sale_unit_land_company_fk")
        sale = self.sale(unit=flat, company=self.b, buyer=self.buyer_b)
        findings = [f for f in integrity.inspect().unresolved if f.kind == integrity.SALE_COMPANY_MISMATCH]
        self.assertEqual([(f.data["sale_id"], f.data["other"], f.data["other_id"]) for f in findings],
                         [(sale.pk, "unit", flat.pk)])

    def test_a_sale_whose_plot_is_not_the_plot_its_unit_is_linked_to_is_reported(self):
        stands_on, elsewhere = self.plot("P-1"), self.plot("P-2")
        house = self.unit("HSE-1", "detached_house", plot=stands_on)
        ddl("ALTER TABLE tracker_sale DROP CONSTRAINT sale_unit_land_company_fk")
        sale = self.sale(plot=elsewhere, unit=house)
        findings = [f for f in integrity.inspect().unresolved if f.kind == integrity.SALE_LAND_MISMATCH]
        self.assertEqual([f.data["sale_id"] for f in findings], [sale.pk])

    def test_a_package_sale_across_two_estates_and_the_link_behind_it_are_reported(self):
        elsewhere = self.plot("P-1", estate=self.other)
        ddl("ALTER TABLE tracker_propertyunit DISABLE TRIGGER tracker_unit_link_guard")
        house = self.unit("HSE-1", "detached_house", plot=elsewhere)               # estate Green Valley, plot in Palm Heights
        sale = self.sale(plot=elsewhere, unit=house)
        report = integrity.inspect()
        kinds = {f.kind for f in report.unresolved}
        self.assertEqual(kinds, {integrity.PACKAGE_ESTATE_MISMATCH, integrity.LINK_MISMATCH,
                                 integrity.SALE_TRIGGER_NOT_ENABLED})
        self.assertEqual([f.data["sale_id"] for f in report.by_kind()[integrity.PACKAGE_ESTATE_MISMATCH]], [sale.pk])
        self.assertIn("estate", report.by_kind()[integrity.LINK_MISMATCH][0].detail)

    def test_a_house_linked_to_a_plot_of_another_company_is_reported_with_nothing_bypassed(self):
        """NOT ENFORCED by the database: the link trigger compares estates only, and a plot's company is not tied to its
        estate's. So this state is reachable without turning anything off, and only this command sees it."""
        theirs = self.plot("X-1", company=self.b)                                   # company B's plot under A's estate
        house = self.unit("HSE-1", "detached_house", plot=theirs)
        self.assertEqual(self.kinds(), [integrity.INVENTORY_COMPANY_MISMATCH, integrity.LINK_MISMATCH])
        link = integrity.inspect().by_kind()[integrity.LINK_MISMATCH][0]
        self.assertEqual((link.data["unit_id"], link.data["plot_id"]), (house.pk, theirs.pk))
        self.assertIn("company", link.detail)

    def test_a_land_only_sale_on_a_plot_with_a_linked_house_is_reported(self):
        plot = self.plot("P-1")
        house = self.unit("HSE-1", "detached_house", plot=plot)
        ddl("ALTER TABLE tracker_sale DISABLE TRIGGER tracker_sale_guard")
        sale = self.sale(plot=plot)
        report = integrity.inspect()
        self.assertEqual({f.kind for f in report.unresolved},
                         {integrity.LAND_ONLY_SALE_ON_LINKED_PLOT, integrity.SALE_TRIGGER_NOT_ENABLED})
        finding = report.by_kind()[integrity.LAND_ONLY_SALE_ON_LINKED_PLOT][0]
        self.assertEqual((finding.data["sale_id"], finding.data["plot_id"], finding.data["unit_id"]),
                         (sale.pk, plot.pk, house.pk))

    def test_a_plot_or_unit_whose_company_differs_from_its_estates_is_reported(self):
        """NOT ENFORCED by the database (these were the Milestone 2 manual checks, now permanent)."""
        self.plot("X-1", company=self.b)
        self.unit("B-SHOP", "shop", company=self.b)
        findings = integrity.inspect().by_kind()[integrity.INVENTORY_COMPANY_MISMATCH]
        self.assertEqual(sorted(f.data["owner"] for f in findings), ["plot", "unit"])
        self.assertEqual(self.kinds(), [integrity.INVENTORY_COMPANY_MISMATCH])

    def test_fix_never_touches_these_findings_and_says_a_person_must_decide(self):
        theirs = self.plot("X-1", company=self.b)
        self.unit("HSE-1", "detached_house", plot=theirs)
        before = (Plot.objects.count(), PropertyUnit.objects.count(), list(PropertyUnit.objects.values_list(
            "underlying_plot_id", flat=True)))
        output, error = self.run_command("--fix")
        self.assertIsNotNone(error)
        self.assertIn("needs a person", output)
        self.assertIn("PROBLEM", output)
        self.assertEqual(before, (Plot.objects.count(), PropertyUnit.objects.count(), list(
            PropertyUnit.objects.values_list("underlying_plot_id", flat=True))))


class SchemaFindingTests(SaleIntegrityBase):
    def names(self, kind):
        return sorted(f.data["name"] for f in integrity.inspect().by_kind().get(kind, []))

    def test_a_missing_trigger_is_reported(self):
        ddl("DROP TRIGGER tracker_sale_guard ON tracker_sale")
        self.assertEqual(self.kinds(), [integrity.SALE_SCHEMA_MISSING])
        self.assertEqual(self.names(integrity.SALE_SCHEMA_MISSING), ["tracker_sale_guard"])

    def test_a_disabled_trigger_is_reported_as_not_enabled_and_not_as_missing(self):
        ddl("ALTER TABLE tracker_propertyunit DISABLE TRIGGER tracker_unit_link_guard")
        self.assertEqual(self.kinds(), [integrity.SALE_TRIGGER_NOT_ENABLED])
        self.assertEqual(self.names(integrity.SALE_TRIGGER_NOT_ENABLED), ["tracker_unit_link_guard"])

    def test_a_check_left_not_valid_is_reported(self):
        ddl("ALTER TABLE tracker_sale DROP CONSTRAINT sale_has_plot_or_unit")
        ddl("ALTER TABLE tracker_sale ADD CONSTRAINT sale_has_plot_or_unit "
            "CHECK (plot_id IS NOT NULL OR unit_id IS NOT NULL) NOT VALID")
        self.assertEqual(self.kinds(), [integrity.SALE_SCHEMA_NOT_VALIDATED])
        self.assertEqual(self.names(integrity.SALE_SCHEMA_NOT_VALIDATED), ["sale_has_plot_or_unit"])

    def test_a_missing_partial_unique_index_is_reported(self):
        ddl("DROP INDEX one_active_sale_per_unit")
        self.assertEqual(self.names(integrity.SALE_SCHEMA_MISSING), ["one_active_sale_per_unit"])

    def test_missing_composite_foreign_keys_and_their_targets_are_reported(self):
        ddl("ALTER TABLE tracker_sale DROP CONSTRAINT sale_plot_company_fk")
        ddl("ALTER TABLE tracker_plot DROP CONSTRAINT plot_id_company_uniq")
        self.assertEqual(self.names(integrity.SALE_SCHEMA_MISSING), ["plot_id_company_uniq", "sale_plot_company_fk"])

    def test_every_expected_object_exists_in_a_healthy_database(self):
        self.assertEqual(integrity.inspect().findings, [])
        self.assertEqual(len(integrity.SALE_CONSTRAINTS), 6)
        self.assertEqual(sorted(integrity.SALE_TRIGGERS), ["tracker_sale_guard", "tracker_unit_link_guard"])


class ZLeakCheckTests(SaleIntegrityBase):
    """Runs after the classes above (the loader orders classes by name). If any test had committed its DDL instead of
    rolling it back, a constraint, index or trigger would be missing here."""

    def test_the_schema_is_intact_after_the_tests_that_dropped_and_disabled_things(self):
        self.assertEqual(integrity.inspect().findings, [])
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_trigger WHERE tgname IN ('tracker_sale_guard', 'tracker_unit_link_guard') "
                           "AND tgenabled = 'O' AND NOT tgisinternal")
            self.assertEqual(cursor.fetchone()[0], 2)
