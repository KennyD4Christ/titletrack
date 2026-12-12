"""PropertyUnit (Phase 2A): categories, validated details, the model and its constraints, migration 0019, admin.

Nothing here writes through a service, because Phase 2A adds none: a unit exists only when a test creates it.
What it proves:

* the category registry (property_categories.py): coverage, the house list, strict details validation;
* the model: canonical identifier key on every write path, the per-estate uniqueness constraints, the typed
  columns' CHECKs, the optional underlying-plot link (one house per plot, houses only, protected from deletion),
  and clean()'s application-level rules;
* on PostgreSQL only: `land_ref` is a STORED generated column that cannot be written, and
  `unit_id_land_ref_uniq` is a valid target for the composite foreign key that Phase 3A will add to Sale, which
  refuses a wrong (unit, plot) pair, a linked house without its plot, and a plot given to an unlinked unit;
* the migration matches the models, and the admin is read-only and company-scoped.
"""
import dataclasses
from decimal import Decimal
from io import StringIO
from unittest import mock, skipUnless

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError, Value
from django.test import Client, RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from tracker import property_categories as pc
from tracker.canonical import canonical_key
from tracker.models import Company, Estate, Plot, PropertyUnit, User

POSTGRES = connection.vendor == "postgresql"


# --------------------------------------------------------------------------------------------- the registry
class CategoryRegistryTests(SimpleTestCase):
    def test_every_category_has_a_spec_and_no_spec_is_orphaned(self):
        self.assertEqual(set(pc.SPECS), set(pc.PropertyCategory.values))
        for code, spec in pc.SPECS.items():
            self.assertEqual(spec.code, code)

    def test_the_agreed_categories_exist(self):
        self.assertEqual(
            set(pc.PropertyCategory.values),
            {"apartment", "detached_house", "semi_detached_house", "terraced_house", "shop", "office"})

    def test_only_houses_may_have_an_underlying_plot(self):
        self.assertEqual(set(pc.HOUSE_CATEGORIES), {"detached_house", "semi_detached_house", "terraced_house"})
        for code in pc.PropertyCategory.values:
            self.assertEqual(pc.category_allows_underlying_plot(code), code in pc.HOUSE_CATEGORIES, code)
        self.assertFalse(pc.category_allows_underlying_plot("warehouse"))
        self.assertFalse(pc.category_allows_underlying_plot(""))

    def test_groups(self):
        self.assertEqual(pc.SPECS["apartment"].group, pc.Group.RESIDENTIAL)
        self.assertEqual(pc.SPECS["shop"].group, pc.Group.COMMERCIAL)
        self.assertEqual(pc.SPECS["office"].group, pc.Group.COMMERCIAL)

    def test_no_category_requires_a_typed_column_yet(self):
        for spec in pc.SPECS.values():
            self.assertEqual(spec.required_fields, ())
            self.assertTrue(set(spec.required_fields) <= set(pc.TYPED_FIELDS))

    def test_the_category_choices_are_what_the_model_offers(self):
        self.assertEqual([c for c, _ in PropertyUnit._meta.get_field("category").choices], list(pc.PropertyCategory.values))

    def test_the_database_house_list_matches_the_registry(self):
        constraint = next(c for c in PropertyUnit._meta.constraints if c.name == "unit_link_only_for_houses")
        self.assertIn(repr(tuple(pc.HOUSE_CATEGORIES)), repr(constraint.condition))


class DetailsValidationTests(SimpleTestCase):
    def test_an_empty_or_missing_object_is_valid_for_every_category(self):
        for code in pc.PropertyCategory.values:
            self.assertEqual(pc.validate_details(code, {}), {})
            self.assertEqual(pc.validate_details(code, None), {})

    def test_valid_details_for_each_family(self):
        self.assertEqual(
            pc.validate_details("apartment", {"balcony": True, "parking_spaces": 1, "view": "  sea "}),
            {"balcony": True, "parking_spaces": 1, "view": "sea"})
        self.assertEqual(
            pc.validate_details("detached_house", {"storeys": 2, "boys_quarters": True, "garage_spaces": 2}),
            {"storeys": 2, "boys_quarters": True, "garage_spaces": 2})
        self.assertEqual(pc.validate_details("terraced_house", {"storeys": 2, "shared_wall": True}),
                         {"storeys": 2, "shared_wall": True})
        self.assertEqual(
            pc.validate_details("shop", {"frontage_m": 4.5, "ceiling_height_m": 3, "power_supply": "three-phase"}),
            {"frontage_m": 4.5, "ceiling_height_m": 3, "power_supply": "three-phase"})
        self.assertEqual(pc.validate_details("office", {"open_plan": True, "meeting_rooms": 2, "lift_access": False}),
                         {"open_plan": True, "meeting_rooms": 2, "lift_access": False})

    def refused(self, category, details):
        with self.assertRaises(pc.DetailsValidationError) as caught:
            pc.validate_details(category, details)
        return caught.exception.errors

    def test_a_key_the_category_does_not_define_is_refused(self):
        errors = self.refused("apartment", {"storeys": 2})
        self.assertIn("storeys", errors)
        self.assertIn("allowed:", errors["storeys"])
        self.assertIn("storeys", self.refused("shop", {"storeys": 2}))
        self.assertIn("boys_quarters", self.refused("office", {"boys_quarters": True}))

    def test_types_are_strict(self):
        self.assertIn("balcony", self.refused("apartment", {"balcony": "yes"}))
        self.assertIn("balcony", self.refused("apartment", {"balcony": 1}))
        self.assertIn("parking_spaces", self.refused("apartment", {"parking_spaces": True}))
        self.assertIn("parking_spaces", self.refused("apartment", {"parking_spaces": 1.0}))
        self.assertIn("parking_spaces", self.refused("apartment", {"parking_spaces": "1"}))
        self.assertIn("frontage_m", self.refused("shop", {"frontage_m": "4.5"}))
        self.assertIn("frontage_m", self.refused("shop", {"frontage_m": True}))
        self.assertIn("frontage_m", self.refused("shop", {"frontage_m": float("nan")}))
        self.assertIn("frontage_m", self.refused("shop", {"frontage_m": float("inf")}))
        self.assertIn("view", self.refused("apartment", {"view": 5}))

    def test_ranges_are_inclusive(self):
        self.assertEqual(pc.validate_details("detached_house", {"storeys": 1}), {"storeys": 1})
        self.assertEqual(pc.validate_details("detached_house", {"storeys": 10}), {"storeys": 10})
        self.assertIn("storeys", self.refused("detached_house", {"storeys": 0}))
        self.assertIn("storeys", self.refused("detached_house", {"storeys": 11}))
        self.assertIn("frontage_m", self.refused("shop", {"frontage_m": -0.1}))
        self.assertIn("frontage_m", self.refused("shop", {"frontage_m": 200.1}))

    def test_text_is_trimmed_not_empty_and_length_limited(self):
        self.assertEqual(pc.validate_details("apartment", {"view": "  sea  "}), {"view": "sea"})
        self.assertIn("view", self.refused("apartment", {"view": "   "}))
        self.assertEqual(pc.validate_details("apartment", {"view": "x" * 50}), {"view": "x" * 50})
        self.assertIn("view", self.refused("apartment", {"view": "x" * 51}))

    def test_a_choice_must_be_one_of_the_options(self):
        self.assertIn("power_supply", self.refused("shop", {"power_supply": "dc"}))
        self.assertIn("power_supply", self.refused("shop", {"power_supply": None}))

    def test_every_problem_is_reported_not_only_the_first(self):
        errors = self.refused("apartment", {"balcony": "yes", "parking_spaces": -1, "nonsense": 1})
        self.assertEqual(set(errors), {"balcony", "parking_spaces", "nonsense"})

    def test_details_must_be_an_object(self):
        for bad in ([], [("balcony", True)], "balcony", 5, True):
            self.assertIn("__all__", self.refused("apartment", bad), bad)

    def test_a_non_string_key_is_refused(self):
        self.assertTrue(self.refused("apartment", {1: True}))

    def test_too_many_keys_are_refused(self):
        spec = dataclasses.replace(
            pc.SPECS["apartment"], details={f"k{i}": pc.DetailSpec("bool", f"K{i}") for i in range(pc.MAX_DETAIL_KEYS + 1)})
        with mock.patch.dict(pc.SPECS, {"apartment": spec}):
            self.assertIn("__all__", self.refused("apartment", {f"k{i}": True for i in range(pc.MAX_DETAIL_KEYS + 1)}))
            self.assertEqual(len(pc.validate_details("apartment", {f"k{i}": True for i in range(pc.MAX_DETAIL_KEYS)})),
                             pc.MAX_DETAIL_KEYS)

    def test_an_oversized_object_is_refused(self):
        spec = dataclasses.replace(pc.SPECS["apartment"], details={
            f"t{i}": pc.DetailSpec("text", f"T{i}", max_length=500) for i in range(6)})
        with mock.patch.dict(pc.SPECS, {"apartment": spec}):
            errors = self.refused("apartment", {f"t{i}": "x" * 400 for i in range(6)})     # about 2.4 KB
            self.assertIn("__all__", errors)
            self.assertIn("bytes", errors["__all__"])

    def test_an_unknown_category_is_refused(self):
        self.assertIn("category", self.refused("warehouse", {}))
        self.assertIn("category", self.refused("", {}))

    def test_the_input_is_not_mutated(self):
        original = {"view": "  sea  "}
        pc.validate_details("apartment", original)
        self.assertEqual(original, {"view": "  sea  "})

    def test_required_typed_fields_are_checked_through_the_registry(self):
        spec = dataclasses.replace(pc.SPECS["apartment"], required_fields=("floor", "bedrooms"))
        with mock.patch.dict(pc.SPECS, {"apartment": spec}):
            self.assertEqual(pc.missing_required_fields("apartment", {"floor": 0, "bedrooms": None}), ["bedrooms"])
            self.assertEqual(pc.missing_required_fields("apartment", {"floor": 0, "bedrooms": 2}), [])
            self.assertEqual(pc.missing_required_fields("apartment", {}), ["floor", "bedrooms"])
        self.assertEqual(pc.missing_required_fields("apartment", {}), [])


# ------------------------------------------------------------------------------------------------ the model
class Base(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="A")
        self.other_company = Company.objects.create(name="B")
        self.estate = Estate.objects.create(company=self.company, name="Green Valley")
        self.other_estate = Estate.objects.create(company=self.company, name="Palm Heights")
        self.plot = Plot.objects.create(company=self.company, estate=self.estate, plot_number="GV-044",
                                        inventory_registered=True)

    def unit(self, identifier="APT-B2-04", category="apartment", estate=None, **extra):
        return PropertyUnit.objects.create(
            company=self.company, estate=estate or self.estate, category=category, identifier=identifier, **extra)


class PropertyUnitIdentityTests(Base):
    def test_a_unit_gets_its_canonical_key_on_create(self):
        unit = self.unit("  APT-B2-04 ")
        self.assertEqual(unit.identifier_key, canonical_key("  APT-B2-04 "))
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).identifier_key, "apt-b2-04")

    def test_defaults(self):
        unit = self.unit()
        self.assertEqual(unit.details, {})
        self.assertEqual(unit.block, "")
        for name in ("floor", "bedrooms", "bathrooms", "floor_area_sqm", "underlying_plot"):
            self.assertIsNone(getattr(unit, name), name)
        self.assertIsNotNone(unit.created_at)
        self.assertEqual(unit.label, "APT-B2-04")
        self.assertEqual(str(unit), "Green Valley / APT-B2-04")

    def test_the_same_identifier_twice_in_one_estate_is_refused(self):
        self.unit("APT-1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.unit("APT-1")

    def test_case_and_spacing_variants_are_refused_whichever_path_wrote_them(self):
        self.unit("APT B2 04")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.unit("apt  b2   04")
        with self.assertRaises(IntegrityError), transaction.atomic():
            PropertyUnit.objects.bulk_create([PropertyUnit(
                company=self.company, estate=self.estate, category="apartment", identifier="APT\tB2 04")])

    def test_the_same_identifier_in_another_estate_is_fine(self):
        self.unit("APT-1")
        self.unit("APT-1", estate=self.other_estate)
        self.assertEqual(PropertyUnit.objects.filter(identifier="APT-1").count(), 2)

    def test_a_blank_key_is_refused_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PropertyUnit._base_manager.bulk_create([PropertyUnit(
                company=self.company, estate=self.estate, category="apartment", identifier="X", identifier_key="")])

    def test_bulk_create_sets_the_keys(self):
        PropertyUnit.objects.bulk_create([PropertyUnit(
            company=self.company, estate=self.estate, category="shop", identifier=f"SHP-0{i}") for i in range(3)])
        self.assertEqual(sorted(PropertyUnit.objects.values_list("identifier_key", flat=True)),
                         ["shp-00", "shp-01", "shp-02"])

    def test_a_rename_by_save_or_update_moves_the_key_and_the_key_cannot_be_written_alone(self):
        unit = self.unit("OFF-1", category="office")
        unit.identifier = "OFF 2"
        unit.save()
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).identifier_key, "off 2")
        PropertyUnit.objects.filter(pk=unit.pk).update(identifier="OFF-3")
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).identifier_key, "off-3")
        with self.assertRaises(ValueError):
            PropertyUnit.objects.filter(pk=unit.pk).update(identifier_key="forged")
        with self.assertRaises(TypeError):
            PropertyUnit.objects.filter(pk=unit.pk).update(identifier=Value("X"))

    def test_the_company_and_estate_relations(self):
        unit = self.unit()
        self.assertEqual(list(self.company.property_units.all()), [unit])
        self.assertEqual(list(self.estate.property_units.all()), [unit])
        self.assertEqual(self.other_estate.property_units.count(), 0)


class PropertyUnitColumnTests(Base):
    def test_typed_columns_round_trip(self):
        unit = self.unit(category="apartment", block="B2", floor=-1, bedrooms=2, bathrooms=2,
                         floor_area_sqm=Decimal("95.50"), details={"balcony": True})
        unit = PropertyUnit.objects.get(pk=unit.pk)
        self.assertEqual((unit.block, unit.floor, unit.bedrooms, unit.bathrooms), ("B2", -1, 2, 2))
        self.assertEqual(unit.floor_area_sqm, Decimal("95.50"))
        self.assertEqual(unit.details, {"balcony": True})

    def test_floor_area_must_be_positive(self):
        for bad in (Decimal("0"), Decimal("-1.00")):
            with self.assertRaises(IntegrityError), transaction.atomic():
                self.unit("APT-X", floor_area_sqm=bad)
        self.unit("APT-OK", floor_area_sqm=Decimal("0.01"))

    def test_bedrooms_and_bathrooms_cannot_be_negative(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.unit("APT-X", bedrooms=-1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.unit("APT-Y", bathrooms=-1)

    def test_details_hold_nested_json_values_as_given(self):
        unit = self.unit(category="shop", details={"frontage_m": 4.5})
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).details, {"frontage_m": 4.5})


class UnderlyingPlotTests(Base):
    def house(self, identifier="HSE-012", category="detached_house", plot=None, **extra):
        return self.unit(identifier, category=category, underlying_plot=plot or self.plot, **extra)

    def test_land_ref_is_zero_without_a_link_and_the_plot_id_with_one(self):
        flat = self.unit("APT-1")
        house = self.house()
        self.assertEqual(PropertyUnit.objects.get(pk=flat.pk).land_ref, 0)
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).land_ref, self.plot.pk)
        house.refresh_from_db()
        self.assertEqual(house.land_ref, self.plot.pk)

    def test_land_ref_follows_a_link_change_and_cannot_be_assigned_through_the_orm(self):
        house = self.house()
        second = Plot.objects.create(company=self.company, estate=self.estate, plot_number="GV-045",
                                     inventory_registered=True)
        PropertyUnit.objects.filter(pk=house.pk).update(underlying_plot=second)
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).land_ref, second.pk)
        PropertyUnit.objects.filter(pk=house.pk).update(underlying_plot=None)
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).land_ref, 0)
        # The ORM silently drops writes to a generated column (no SQL is sent): it cannot be assigned through it.
        # Raw SQL is refused by PostgreSQL itself (test_raw_sql_cannot_write_land_ref).
        PropertyUnit.objects.filter(pk=house.pk).update(land_ref=5)
        house = PropertyUnit.objects.get(pk=house.pk)
        house.land_ref = 77
        house.save()
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).land_ref, 0)

    def test_every_house_category_may_be_linked(self):
        for i, category in enumerate(pc.HOUSE_CATEGORIES):
            plot = Plot.objects.create(company=self.company, estate=self.estate, plot_number=f"P-{i}",
                                       inventory_registered=True)
            self.assertEqual(self.house(f"H-{i}", category=category, plot=plot).underlying_plot_id, plot.pk)

    def test_the_database_refuses_a_link_on_anything_but_a_house(self):
        for category in ("apartment", "shop", "office"):
            with self.assertRaises(IntegrityError), transaction.atomic():
                self.unit(f"X-{category}", category=category, underlying_plot=self.plot)

    def test_a_plot_can_have_only_one_house(self):
        self.house("HSE-1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.house("HSE-2")

    def test_the_plot_knows_its_house(self):
        house = self.house()
        self.assertEqual(self.plot.built_unit, house)
        self.assertFalse(hasattr(Plot.objects.create(company=self.company, estate=self.estate, plot_number="Z"), "built_unit"))

    def test_a_linked_plot_cannot_be_deleted(self):
        self.house()
        with self.assertRaises(ProtectedError):
            self.plot.delete()
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("DELETE FROM tracker_plot WHERE id = %s", [self.plot.pk])     # past the ORM's own check
            connection.check_constraints()                                               # the FK is deferred: check now

    def test_deleting_a_unit_frees_its_plot(self):
        house = self.house()
        house.delete()
        self.plot.delete()
        self.assertFalse(Plot.objects.filter(pk=self.plot.pk).exists())

    def test_plots_without_a_house_are_untouched(self):
        self.assertFalse(PropertyUnit.objects.filter(underlying_plot=self.plot).exists())
        self.plot.plot_number = "GV-044B"
        self.plot.save()
        self.assertEqual(Plot.objects.get(pk=self.plot.pk).plot_key, "gv-044b")


class CleanTests(Base):
    def build(self, **extra):
        fields = dict(company=self.company, estate=self.estate, category="apartment", identifier="APT-1")
        fields.update(extra)
        return PropertyUnit(**fields)

    def test_a_valid_unit_passes_and_its_details_are_cleaned(self):
        unit = self.build(details={"view": "  sea "})
        unit.clean()
        self.assertEqual(unit.details, {"view": "sea"})

    def test_bad_details_are_reported_against_the_details_field(self):
        with self.assertRaises(ValidationError) as caught:
            self.build(details={"storeys": 2, "balcony": "yes"}).clean()
        messages = " ".join(caught.exception.message_dict["details"])
        self.assertIn("storeys", messages)
        self.assertIn("balcony", messages)

    def test_a_link_is_for_houses_only(self):
        with self.assertRaises(ValidationError) as caught:
            self.build(underlying_plot=self.plot).clean()
        self.assertIn("underlying_plot", caught.exception.message_dict)

    def test_the_plot_must_be_in_the_same_estate(self):
        elsewhere = Plot.objects.create(company=self.company, estate=self.other_estate, plot_number="P",
                                        inventory_registered=True)
        with self.assertRaises(ValidationError) as caught:
            self.build(category="detached_house", underlying_plot=elsewhere).clean()
        self.assertIn("same estate", caught.exception.message_dict["underlying_plot"][0])

    def test_the_plot_must_be_in_the_same_company(self):
        foreign_estate = Estate.objects.create(company=self.other_company, name="Elsewhere")
        foreign_plot = Plot.objects.create(company=self.other_company, estate=foreign_estate, plot_number="P",
                                           inventory_registered=True)
        with self.assertRaises(ValidationError) as caught:
            self.build(category="detached_house", estate=foreign_estate, underlying_plot=foreign_plot).clean()
        self.assertIn("same estate and company", caught.exception.message_dict["underlying_plot"][0])

    def test_the_plot_must_be_registered(self):
        loose = Plot.objects.create(company=self.company, estate=self.estate, plot_number="LOOSE")
        with self.assertRaises(ValidationError) as caught:
            self.build(category="detached_house", underlying_plot=loose).clean()
        self.assertIn("registered", caught.exception.message_dict["underlying_plot"][0])

    def test_a_valid_house_link_passes(self):
        self.build(category="detached_house", underlying_plot=self.plot, details={"storeys": 2}).clean()

    def test_a_required_typed_field_is_enforced_when_a_category_requires_it(self):
        spec = dataclasses.replace(pc.SPECS["apartment"], required_fields=("bedrooms",))
        with mock.patch.dict(pc.SPECS, {"apartment": spec}):
            with self.assertRaises(ValidationError) as caught:
                self.build().clean()
            self.assertIn("bedrooms", caught.exception.message_dict)
            self.build(bedrooms=1).clean()


# ---------------------------------------------------------------------------------- PostgreSQL-only proofs
@skipUnless(POSTGRES, "generated columns and composite foreign keys are verified on PostgreSQL only")
class PostgresStructureTests(Base):
    def test_land_ref_is_a_stored_generated_column(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT is_generated, generation_expression FROM information_schema.columns "
                "WHERE table_name = 'tracker_propertyunit' AND column_name = 'land_ref'")
            is_generated, expression = cursor.fetchone()
            cursor.execute(
                "SELECT attgenerated FROM pg_attribute WHERE attrelid = 'tracker_propertyunit'::regclass "
                "AND attname = 'land_ref'")
            stored = cursor.fetchone()[0]
        self.assertEqual(is_generated, "ALWAYS")
        self.assertIn("COALESCE", expression.upper())
        self.assertEqual(stored, "s")          # 's' = STORED. 'v' (virtual, PostgreSQL 18's default) could not be unique.

    def test_raw_sql_cannot_write_land_ref(self):
        unit = self.unit()
        with self.assertRaises(Exception), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("UPDATE tracker_propertyunit SET land_ref = 99 WHERE id = %s", [unit.pk])

    def test_the_named_constraints_exist(self):
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(cursor, "tracker_propertyunit")
        for name in ("uniq_unit_per_estate", "uniq_unit_key_per_estate", "unit_key_not_blank",
                     "unit_id_land_ref_uniq", "unit_link_only_for_houses", "unit_floor_area_positive"):
            self.assertIn(name, constraints, name)
        self.assertTrue(constraints["unit_id_land_ref_uniq"]["unique"])
        self.assertEqual(constraints["unit_id_land_ref_uniq"]["columns"], ["id", "land_ref"])

    def test_a_composite_foreign_key_can_target_id_and_land_ref(self):
        """Phase 3A will put `FOREIGN KEY (unit_id, land_ref) REFERENCES tracker_propertyunit (id, land_ref)` on Sale,
        with land_ref generated there as COALESCE(plot_id, 0). This proves, on the real table and with a throwaway
        probe table (a real table, because PostgreSQL forbids a temporary table referencing a permanent one;
        it is created inside the test transaction and rolled back with it), that the target is valid and that the
        pair rules hold. Nothing here touches Sale."""
        flat = self.unit("APT-1")
        other_plot = Plot.objects.create(company=self.company, estate=self.estate, plot_number="GV-099",
                                         inventory_registered=True)
        house = self.unit("HSE-1", category="detached_house", underlying_plot=self.plot)
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE _pkg_probe ("
                " id serial PRIMARY KEY, plot_id bigint, unit_id bigint,"
                " land_ref bigint GENERATED ALWAYS AS (COALESCE(plot_id, 0)) STORED,"
                " FOREIGN KEY (unit_id, land_ref) REFERENCES tracker_propertyunit (id, land_ref))")

            def attempt(plot_id, unit_id):
                try:
                    with transaction.atomic():
                        cursor.execute("INSERT INTO _pkg_probe (plot_id, unit_id) VALUES (%s, %s)", [plot_id, unit_id])
                    return True
                except IntegrityError:
                    return False

            self.assertTrue(attempt(self.plot.pk, house.pk), "a house with its own plot")
            self.assertFalse(attempt(other_plot.pk, house.pk), "a house with the wrong plot")
            self.assertFalse(attempt(None, house.pk), "a linked house without its plot")
            self.assertTrue(attempt(None, flat.pk), "an unlinked unit alone")
            self.assertFalse(attempt(other_plot.pk, flat.pk), "an unlinked unit given a plot")
            self.assertTrue(attempt(other_plot.pk, None), "a land-only row is not checked")

    def test_a_link_cannot_change_while_a_referencing_row_exists(self):
        """The 'permanent once used' rule: the referenced key (id, land_ref) cannot move under a referencing row."""
        house = self.unit("HSE-1", category="detached_house", underlying_plot=self.plot)
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE _pin_probe ("
                " id serial PRIMARY KEY, plot_id bigint, unit_id bigint,"
                " land_ref bigint GENERATED ALWAYS AS (COALESCE(plot_id, 0)) STORED,"
                " FOREIGN KEY (unit_id, land_ref) REFERENCES tracker_propertyunit (id, land_ref))")
            cursor.execute("INSERT INTO _pin_probe (plot_id, unit_id) VALUES (%s, %s)", [self.plot.pk, house.pk])
            with self.assertRaises(IntegrityError), transaction.atomic():
                PropertyUnit.objects.filter(pk=house.pk).update(underlying_plot=None)
            cursor.execute("DELETE FROM _pin_probe")
        PropertyUnit.objects.filter(pk=house.pk).update(underlying_plot=None)        # free again once nothing refers to it
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).land_ref, 0)


# --------------------------------------------------------------------------- migration drift and the admin
class MigrationTests(TestCase):
    def test_the_migrations_match_the_models(self):
        call_command("makemigrations", "--check", "--dry-run", stdout=StringIO(), stderr=StringIO())


class PropertyUnitAdminTests(TestCase):
    def setUp(self):
        self.a = Company.objects.create(name="A")
        self.b = Company.objects.create(name="B")
        self.root = User.objects.create_superuser("root", password="x")
        self.staff_a = User.objects.create_user("staff_a", password="x", company=self.a, is_staff=True)
        for codename in ("view", "add", "change", "delete"):
            self.staff_a.user_permissions.add(Permission.objects.get(codename=f"{codename}_propertyunit"))
        estate_a = Estate.objects.create(company=self.a, name="Green Valley")
        estate_b = Estate.objects.create(company=self.b, name="Palm Heights")
        self.unit_a = PropertyUnit.objects.create(company=self.a, estate=estate_a, category="apartment", identifier="APT-1")
        self.unit_b = PropertyUnit.objects.create(company=self.b, estate=estate_b, category="shop", identifier="SHP-1")

    def request(self, user):
        request = RequestFactory().get("/admin/")
        request.user = user
        return request

    def test_it_is_registered(self):
        self.assertIn(PropertyUnit, admin.site._registry)

    def test_nobody_can_add_change_or_delete_through_the_admin(self):
        model_admin = admin.site._registry[PropertyUnit]
        for user in (self.root, self.staff_a):
            request = self.request(user)
            self.assertFalse(model_admin.has_add_permission(request), user.username)
            self.assertFalse(model_admin.has_change_permission(request), user.username)
            self.assertFalse(model_admin.has_delete_permission(request), user.username)

    def test_the_writing_pages_are_closed_even_to_a_superuser(self):
        client = Client()
        client.force_login(self.root)
        before = PropertyUnit.objects.count()
        self.assertEqual(client.get(reverse("admin:tracker_propertyunit_add")).status_code, 403)
        self.assertEqual(client.post(reverse("admin:tracker_propertyunit_delete", args=[self.unit_a.pk]),
                                     {"post": "yes"}).status_code, 403)
        client.post(reverse("admin:tracker_propertyunit_change", args=[self.unit_a.pk]), {"identifier": "Hacked"})
        self.assertEqual(PropertyUnit.objects.count(), before)
        self.assertEqual(PropertyUnit.objects.get(pk=self.unit_a.pk).identifier, "APT-1")

    def test_the_list_opens_for_a_superuser_and_shows_every_company(self):
        client = Client()
        client.force_login(self.root)
        response = client.get(reverse("admin:tracker_propertyunit_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "APT-1")
        self.assertContains(response, "SHP-1")

    def test_staff_see_only_their_own_company(self):
        model_admin = admin.site._registry[PropertyUnit]
        queryset = model_admin.get_queryset(self.request(self.staff_a))
        self.assertEqual(list(queryset), [self.unit_a])
        self.assertEqual(model_admin.get_queryset(self.request(self.root)).count(), 2)
