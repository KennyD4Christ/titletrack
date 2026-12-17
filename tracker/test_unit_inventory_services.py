"""Unit inventory services, audit events and derived availability (Phase 2C), and what Phase 3A made real: unit
sales in the availability, the any-sales-history link rule, and accurate translation of the database's refusals.

Everything here goes through tracker/unit_inventory_services.py (and the changes to inventory_services.py that make
plots and units share one identifier list), as the API does. Runs on both databases; the checks that need the
PostgreSQL registry triggers are marked and skipped elsewhere.

Unit sales are created here as plain Sale rows (Sale.objects.create): the service that creates them is Phase 3B. The
rows are valid by the database's own rules, so nothing here needs raw SQL or a disabled constraint.
"""
from datetime import date
from decimal import Decimal
from unittest import mock, skipUnless

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings

from tracker import inventory_services as inv
from tracker import services
from tracker import unit_inventory_services as ui
from tracker import plot_status, unit_status
from tracker.models import Buyer, Company, Estate, InventoryEvent, Plot, PropertyUnit, Sale, User

POSTGRES = connection.vendor == "postgresql"


def L(*labels):
    """A bulk request that lists these labels."""
    return [{"labels": list(labels)}]


class Base(TestCase):
    def setUp(self):
        self.a = Company.objects.create(name="A Homes")
        self.b = Company.objects.create(name="B Homes")
        self.md = User.objects.create_user("md_a", password="x", company=self.a, role="md")
        self.md_b = User.objects.create_user("md_b", password="x", company=self.b, role="md")
        self.estate = inv.create_estate(self.a, self.md, name="Green Valley")
        self.other_estate = inv.create_estate(self.a, self.md, name="Palm Heights")
        self.estate_b = inv.create_estate(self.b, self.md_b, name="Elsewhere")

    def unit(self, identifier="APT-1", category="apartment", estate=None, **extra):
        return ui.register_unit(self.a, self.md, estate=estate or self.estate, category=category,
                                identifier=identifier, **extra)

    def plot(self, number="GV-044", estate=None):
        return inv.register_plot(self.a, self.md, estate=estate or self.estate, plot_number=number)

    def house(self, identifier="HSE-1", plot=None, category="detached_house"):
        return self.unit(identifier, category=category, underlying_plot=plot or self.plot(f"P-{identifier}"))

    def events(self, action=None):
        qs = InventoryEvent.objects.filter(company=self.a).order_by("pk")
        return list(qs.filter(action=action) if action else qs)

    def sell(self, plot):
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi", phone="0801", email="a@x.test")
        return services.create_sale(self.a, plot, buyer, 1000, date(2026, 1, 5), 0, actor=self.md)


# ------------------------------------------------------------------------------------------------ registering
class RegisterUnitTests(Base):
    def test_register_a_unit_with_everything(self):
        unit = self.unit("APT-B2-04", block="B2", floor=4, bedrooms=2, bathrooms=2, floor_area_sqm="95.5",
                         details={"balcony": True, "view": "  sea "})
        unit = PropertyUnit.objects.get(pk=unit.pk)
        self.assertEqual((unit.company, unit.estate, unit.category, unit.identifier), (self.a, self.estate, "apartment", "APT-B2-04"))
        self.assertEqual((unit.block, unit.floor, unit.bedrooms, unit.bathrooms), ("B2", 4, 2, 2))
        self.assertEqual(unit.floor_area_sqm, Decimal("95.50"))
        self.assertEqual(unit.details, {"balcony": True, "view": "sea"})
        self.assertIsNone(unit.underlying_plot)

    def test_every_category_registers(self):
        for i, category in enumerate(("apartment", "detached_house", "semi_detached_house", "terraced_house", "shop", "office")):
            self.assertEqual(self.unit(f"X-{i}", category=category).category, category)

    def test_the_audit_event(self):
        unit = self.unit("APT-1", floor=2, details={"balcony": True})
        (event,) = self.events(InventoryEvent.Action.UNIT_REGISTERED)
        self.assertEqual((event.company, event.estate, event.unit, event.actor), (self.a, self.estate, unit, self.md))
        self.assertEqual((event.estate_name, event.unit_label, event.plot_label), ("Green Valley", "APT-1", ""))
        self.assertEqual(event.changes["identifier"], [None, "APT-1"])
        self.assertEqual(event.changes["category"], [None, "apartment"])
        self.assertEqual(event.changes["floor"], [None, 2])
        self.assertEqual(event.changes["details"], [None, {"balcony": True}])
        self.assertNotIn("bedrooms", event.changes)             # unset fields are not noise

    def test_an_unknown_category_is_refused(self):
        for bad in ("warehouse", "", None, "Apartment"):
            with self.assertRaises(ValueError):
                self.unit("X", category=bad)

    def test_the_identifier_rules(self):
        for bad in ("", "   ", "x" * 51, "bad\x00id"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.unit(bad)
        self.assertEqual(self.unit("x" * 50).identifier, "x" * 50)
        self.assertEqual(self.unit("  APT 2  ").identifier, "APT 2")

    def test_typed_fields_are_strict(self):
        cases = [dict(floor=True), dict(floor=1.5), dict(floor="x"), dict(floor=40000), dict(bedrooms=-1),
                 dict(bedrooms=100), dict(bedrooms=True), dict(bathrooms=2.0), dict(floor_area_sqm=0),
                 dict(floor_area_sqm=-1), dict(floor_area_sqm="abc"), dict(floor_area_sqm=True),
                 dict(floor_area_sqm="10.123"), dict(floor_area_sqm="1e12"), dict(floor_area_sqm=float("nan")),
                 dict(block="b" * 51)]
        for i, bad in enumerate(cases):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.unit(f"BAD-{i}", **bad)
        self.assertEqual(self.unit("OK-1", floor=-1, bedrooms=0, floor_area_sqm="0.01").floor, -1)
        self.assertEqual(self.unit("OK-2", floor="3").floor, 3)               # a digit string is accepted as a number
        self.assertFalse(PropertyUnit.objects.filter(identifier__startswith="BAD").exists())

    def test_details_are_validated_by_category(self):
        with self.assertRaises(ValueError) as caught:
            self.unit("APT-1", category="apartment", details={"storeys": 2})
        self.assertIn("storeys", str(caught.exception))
        with self.assertRaises(ValueError):
            self.unit("SHP-1", category="shop", details={"frontage_m": "wide"})
        self.assertEqual(self.unit("SHP-2", category="shop", details={"frontage_m": 4.5}).details, {"frontage_m": 4.5})

    def test_a_refusal_leaves_nothing_behind(self):
        with self.assertRaises(ValueError):
            self.unit("APT-1", bedrooms=-1)
        self.assertEqual(PropertyUnit.objects.count(), 0)
        self.assertEqual(self.events(InventoryEvent.Action.UNIT_REGISTERED), [])


class IdentifierSharingTests(Base):
    def test_a_unit_cannot_take_another_units_identifier(self):
        existing = self.unit("APT-1")
        with self.assertRaises(ui.DuplicateIdentifier) as caught:
            self.unit("apt-1", category="shop")
        self.assertEqual((caught.exception.kind, caught.exception.pk, caught.exception.category),
                         ("unit", existing.pk, "apartment"))
        self.assertIn("apartment", str(caught.exception))

    def test_a_unit_cannot_take_a_plots_identifier(self):
        plot = self.plot("GV-044")
        with self.assertRaises(ui.DuplicateIdentifier) as caught:
            self.unit("gv-044")
        self.assertEqual((caught.exception.kind, caught.exception.pk), ("plot", plot.pk))
        self.assertIn("a plot", str(caught.exception))

    def test_a_plot_cannot_take_a_units_identifier(self):
        unit = self.unit("APT-1", category="shop")
        with self.assertRaises(inv.DuplicateIdentifier) as caught:
            self.plot("apt-1")
        self.assertEqual((caught.exception.kind, caught.exception.pk, caught.exception.category), ("unit", unit.pk, "shop"))
        self.assertIn("shop", str(caught.exception))
        self.assertFalse(Plot.objects.filter(plot_number__iexact="apt-1").exists())

    def test_a_plot_cannot_be_renamed_onto_a_units_identifier(self):
        self.unit("APT-1")
        plot = self.plot("GV-044")
        with self.assertRaises(inv.DuplicateIdentifier):
            inv.rename_plot(plot, self.md, plot_number="Apt-1")
        self.assertEqual(Plot.objects.get(pk=plot.pk).plot_number, "GV-044")

    def test_a_unit_cannot_be_renamed_onto_a_plot_or_unit_identifier(self):
        self.plot("GV-044")
        self.unit("APT-1")
        unit = self.unit("APT-2")
        for taken in ("GV-044", "apt-1"):
            with self.assertRaises(ui.DuplicateIdentifier):
                ui.rename_unit(unit, self.md, identifier=taken)
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).identifier, "APT-2")

    def test_the_same_identifier_in_another_estate_is_fine(self):
        self.plot("X-1")
        self.unit("X-1", estate=self.other_estate)
        self.assertEqual(PropertyUnit.objects.filter(identifier="X-1").count(), 1)

    def test_a_writer_that_gets_in_between_the_check_and_the_insert_is_reported_the_same_way(self):
        """The database refuses; the service turns that into the same DuplicateIdentifier. The check is made blind
        once, as if the other writer had not yet committed."""
        existing = self.unit("APT-1")
        real = ui.identifier_holder
        with mock.patch.object(ui, "identifier_holder", side_effect=[None, real(self.estate, "apt-1")]):
            with self.assertRaises(ui.DuplicateIdentifier) as caught:
                self.unit("APT-1")
        self.assertEqual(caught.exception.pk, existing.pk)

    @skipUnless(POSTGRES, "plot-versus-unit is enforced by the registry triggers, which exist only on PostgreSQL")
    def test_the_database_itself_refuses_a_plot_and_a_unit_with_one_identifier(self):
        plot = self.plot("GV-044")
        real = ui.identifier_holder
        with mock.patch.object(ui, "identifier_holder", side_effect=[None, real(self.estate, "gv-044")]):
            with self.assertRaises(ui.DuplicateIdentifier) as caught:
                self.unit("GV-044")
        self.assertEqual((caught.exception.kind, caught.exception.pk), ("plot", plot.pk))
        # and the other way round, through the plot service
        unit = self.unit("APT-9")
        with mock.patch.object(inv, "identifier_holder", side_effect=[None, inv.identifier_holder(self.estate, "apt-9")]):
            with self.assertRaises(inv.DuplicateIdentifier) as caught:
                self.plot("APT-9")
        self.assertEqual((caught.exception.kind, caught.exception.pk), ("unit", unit.pk))


class CapAndOwnershipTests(Base):
    @override_settings(INVENTORY_MAX_UNITS_PER_ESTATE=2)
    def test_the_cap_counts_units_only(self):
        for i in range(5):
            self.plot(f"P-{i}")                                   # plots do not count against the unit cap
        self.unit("U-1"), self.unit("U-2")
        with self.assertRaises(ui.UnitCapExceeded) as caught:
            self.unit("U-3")
        self.assertEqual((caught.exception.limit, caught.exception.existing, caught.exception.requested), (2, 2, 1))
        self.unit("U-3", estate=self.other_estate)                # the cap is per estate

    def test_the_default_cap(self):
        self.assertEqual(ui.max_units_per_estate(), 3000)

    def test_another_companys_estate_or_actor_is_refused(self):
        with self.assertRaises(PermissionDenied):
            ui.register_unit(self.a, self.md, estate=self.estate_b, category="apartment", identifier="X")
        with self.assertRaises(PermissionDenied):
            ui.register_unit(self.a, self.md_b, estate=self.estate, category="apartment", identifier="X")
        self.assertEqual(PropertyUnit.objects.count(), 0)

    def test_another_companys_unit_cannot_be_changed(self):
        unit = self.unit("APT-1")
        for call in (lambda: ui.rename_unit(unit, self.md_b, identifier="Z"),
                     lambda: ui.edit_unit(unit, self.md_b, floor=1),
                     lambda: ui.remove_unit(unit, self.md_b, reason="mistake made"),
                     lambda: ui.clear_underlying_plot(unit, self.md_b, reason="mistake made")):
            with self.assertRaises(PermissionDenied):
                call()
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).identifier, "APT-1")


# ------------------------------------------------------------------------------------------ rename and edit
class RenameEditTests(Base):
    def test_rename_moves_the_identifier_and_the_key_and_writes_an_event(self):
        unit = self.unit("APT-1")
        ui.rename_unit(unit, self.md, identifier=" APT 2 ", reason="typo")
        unit = PropertyUnit.objects.get(pk=unit.pk)
        self.assertEqual((unit.identifier, unit.identifier_key), ("APT 2", "apt 2"))
        (event,) = self.events(InventoryEvent.Action.UNIT_RENAMED)
        self.assertEqual((event.changes, event.note, event.unit_label), ({"identifier": ["APT-1", "APT 2"]}, "typo", "APT 2"))

    def test_a_case_only_rename_is_allowed_and_an_identical_one_is_not(self):
        unit = self.unit("apt-1")
        ui.rename_unit(unit, self.md, identifier="APT-1")
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).identifier, "APT-1")
        with self.assertRaises(ValueError):
            ui.rename_unit(unit, self.md, identifier="APT-1")

    def test_edit_changes_only_what_is_passed_and_records_old_and_new(self):
        unit = self.unit("APT-1", floor=1, bedrooms=2, block="A", details={"balcony": False})
        ui.edit_unit(unit, self.md, bedrooms=3, details={"balcony": True, "parking_spaces": 1}, reason="fixed")
        unit = PropertyUnit.objects.get(pk=unit.pk)
        self.assertEqual((unit.floor, unit.bedrooms, unit.block), (1, 3, "A"))
        self.assertEqual(unit.details, {"balcony": True, "parking_spaces": 1})
        (event,) = self.events(InventoryEvent.Action.UNIT_UPDATED)
        self.assertEqual(event.changes, {"bedrooms": [2, 3], "details": [{"balcony": False}, {"balcony": True, "parking_spaces": 1}]})
        self.assertEqual(event.note, "fixed")

    def test_none_clears_a_typed_field_and_the_block_becomes_empty(self):
        unit = self.unit("APT-1", floor=1, block="A", floor_area_sqm="10")
        ui.edit_unit(unit, self.md, floor=None, block=None, floor_area_sqm=None)
        unit = PropertyUnit.objects.get(pk=unit.pk)
        self.assertEqual((unit.floor, unit.block, unit.floor_area_sqm), (None, "", None))

    def test_details_are_replaced_not_merged_and_empty_clears(self):
        unit = self.unit("APT-1", details={"balcony": True, "view": "sea"})
        ui.edit_unit(unit, self.md, details={"view": "garden"})
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).details, {"view": "garden"})
        ui.edit_unit(unit, self.md, details={})
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).details, {})

    def test_nothing_to_change_and_bad_values_are_refused_without_an_event(self):
        unit = self.unit("APT-1", floor=1)
        for call in (lambda: ui.edit_unit(unit, self.md),
                     lambda: ui.edit_unit(unit, self.md, floor=1),
                     lambda: ui.edit_unit(unit, self.md, details={}),
                     lambda: ui.edit_unit(unit, self.md, bedrooms=-5),
                     lambda: ui.edit_unit(unit, self.md, details={"storeys": 2})):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(self.events(InventoryEvent.Action.UNIT_UPDATED), [])
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).floor, 1)

    def test_the_category_cannot_be_changed_through_edit(self):
        with self.assertRaises(TypeError):
            ui.edit_unit(self.unit("APT-1"), self.md, category="shop")


# ------------------------------------------------------------------------------------------------- remove
class RemoveUnitTests(Base):
    def test_remove_needs_a_reason_and_keeps_the_history(self):
        unit = self.unit("APT-1", category="shop")
        for bad in ("", "  ", "x"):
            with self.assertRaises(ValueError):
                ui.remove_unit(unit, self.md, reason=bad)
        self.assertTrue(PropertyUnit.objects.filter(pk=unit.pk).exists())
        ui.remove_unit(unit, self.md, reason="registered by mistake")
        self.assertFalse(PropertyUnit.objects.filter(pk=unit.pk).exists())
        (event,) = self.events(InventoryEvent.Action.UNIT_REMOVED)
        self.assertEqual((event.unit, event.unit_label, event.estate_name), (None, "APT-1", "Green Valley"))
        self.assertEqual(event.changes["category"], ["shop", None])
        self.assertEqual(event.note, "registered by mistake")
        # the history of its registration survives the removal, with its label
        registered = InventoryEvent.objects.get(action=InventoryEvent.Action.UNIT_REGISTERED)
        self.assertEqual((registered.unit, registered.unit_label), (None, "APT-1"))

    def test_the_identifier_is_free_again_after_removal(self):
        unit = self.unit("APT-1")
        ui.remove_unit(unit, self.md, reason="registered by mistake")
        self.plot("APT-1")                                       # now a plot may have it

    def test_removing_a_house_frees_its_plot(self):
        plot = self.plot("GV-044")
        house = self.house("HSE-1", plot=plot)
        ui.remove_unit(house, self.md, reason="registered by mistake")
        self.assertFalse(hasattr(Plot.objects.get(pk=plot.pk), "built_unit"))
        self.assertEqual(self.events(InventoryEvent.Action.UNIT_REMOVED)[0].changes["underlying_plot"], ["GV-044", None])


# -------------------------------------------------------------------------------------------- linking houses
class LinkTests(Base):
    def test_a_house_can_be_registered_linked_and_the_event_says_so(self):
        plot = self.plot("GV-044")
        house = self.unit("HSE-1", category="detached_house", underlying_plot=plot)
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).underlying_plot, plot)
        self.assertEqual(self.events(InventoryEvent.Action.UNIT_REGISTERED)[0].changes["underlying_plot"], [None, "GV-044"])

    def test_link_and_unlink_a_registered_house(self):
        house, plot = self.unit("HSE-1", category="terraced_house"), self.plot("GV-044")
        ui.set_underlying_plot(house, self.md, plot=plot, reason="built on it")
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).land_ref, plot.pk)
        (linked,) = self.events(InventoryEvent.Action.UNIT_LINKED)
        self.assertEqual((linked.changes, linked.note), ({"underlying_plot": [None, "GV-044"]}, "built on it"))
        ui.clear_underlying_plot(house, self.md, reason="linked to the wrong plot")
        self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot)
        (unlinked,) = self.events(InventoryEvent.Action.UNIT_UNLINKED)
        self.assertEqual((unlinked.changes, unlinked.note), ({"underlying_plot": ["GV-044", None]}, "linked to the wrong plot"))

    def test_only_a_house_can_be_linked(self):
        plot = self.plot("GV-044")
        for category in ("apartment", "shop", "office"):
            with self.assertRaises(ValueError):
                self.unit(f"X-{category}", category=category, underlying_plot=plot)
        flat = self.unit("APT-1")
        with self.assertRaises(ValueError):
            ui.set_underlying_plot(flat, self.md, plot=plot)

    def test_the_plot_must_be_in_the_same_estate(self):
        elsewhere = self.plot("P-1", estate=self.other_estate)
        with self.assertRaises(ValueError):
            self.unit("HSE-1", category="detached_house", underlying_plot=elsewhere)

    def test_the_plot_must_be_registered(self):
        loose = Plot.objects.create(company=self.a, estate=self.estate, plot_number="LOOSE")
        with self.assertRaises(ui.LinkRefused):
            self.unit("HSE-1", category="detached_house", underlying_plot=loose)

    def test_one_house_per_plot(self):
        plot = self.plot("GV-044")
        self.house("HSE-1", plot=plot)
        with self.assertRaises(ui.LinkRefused) as caught:
            self.unit("HSE-2", category="detached_house", underlying_plot=plot)
        self.assertIn("HSE-1", str(caught.exception))
        second = self.unit("HSE-3", category="detached_house")
        with self.assertRaises(ui.LinkRefused):
            ui.set_underlying_plot(second, self.md, plot=plot)

    def test_a_plot_with_any_sale_history_cannot_be_linked_active_or_cancelled(self):
        """The approved rule (it replaces the Phase 2C one, "an active sale blocks, a cancelled one does not"): a plot
        that has EVER had a sale can never carry a linked house. The refusal must say so, not "already has a house"."""
        plot = self.plot("GV-044")
        sale = self.sell(plot)
        house = self.unit("HSE-1", category="detached_house")
        for stage in ("active", "cancelled"):
            if stage == "cancelled":
                Sale.objects.filter(pk=sale.pk).update(status=Sale.Status.CANCELLED)
            with no_write(), self.assertRaises(ui.LinkRefused) as caught:
                ui.set_underlying_plot(house, self.md, plot=plot)
            self.assertIn("sales history", str(caught.exception), stage)
            self.assertNotIn("already has a house", str(caught.exception), stage)
            self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id, stage)
        with no_write(), self.assertRaises(ui.LinkRefused) as caught:      # registering a linked house is the same rule
            self.unit("HSE-2", category="detached_house", underlying_plot=plot)
        self.assertIn("sales history", str(caught.exception))
        self.assertFalse(PropertyUnit.objects.filter(identifier="HSE-2").exists())

    def test_a_plot_that_already_has_a_house_is_refused_as_such_before_the_history_rule(self):
        plot = self.plot("GV-044")
        self.house("HSE-1", plot=plot)
        second = self.unit("HSE-2", category="detached_house")
        with no_write(), self.assertRaises(ui.LinkRefused) as caught:
            ui.set_underlying_plot(second, self.md, plot=plot)
        self.assertIn("already has a house", str(caught.exception))
        self.assertIn("HSE-1", str(caught.exception))

    def test_a_plot_of_another_estate_or_company_cannot_be_linked(self):
        house = self.unit("HSE-1", category="detached_house")
        elsewhere = self.plot("GV-100", estate=self.other_estate)
        with no_write(), self.assertRaises(ValueError) as caught:
            ui.set_underlying_plot(house, self.md, plot=elsewhere)
        self.assertIn("same estate", str(caught.exception))
        theirs = inv.register_plot(self.b, self.md_b, estate=self.estate_b, plot_number="B-1")
        with no_write(), self.assertRaises(PermissionDenied):
            ui.set_underlying_plot(house, self.md, plot=theirs)
        self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id)

    def test_an_already_linked_house_must_be_unlinked_first(self):
        house = self.house("HSE-1")
        other = self.plot("P-OTHER")
        with self.assertRaises(ui.LinkRefused):
            ui.set_underlying_plot(house, self.md, plot=other)
        with self.assertRaises(ValueError):
            ui.set_underlying_plot(house, self.md, plot=house.underlying_plot)         # nothing to change

    def test_unlink_needs_a_reason_and_a_link(self):
        house = self.house("HSE-1")
        with self.assertRaises(ValueError):
            ui.clear_underlying_plot(house, self.md, reason="")
        ui.clear_underlying_plot(house, self.md, reason="wrong plot")
        with self.assertRaises(ValueError):
            ui.clear_underlying_plot(house, self.md, reason="wrong plot")

    def test_another_companys_plot_is_refused(self):
        other_plot = inv.register_plot(self.b, self.md_b, estate=self.estate_b, plot_number="B-1")
        house = self.unit("HSE-1", category="detached_house")
        with self.assertRaises(PermissionDenied):
            ui.set_underlying_plot(house, self.md, plot=other_plot)


class PlotsWithAHouseTests(Base):
    def test_a_plot_with_a_house_cannot_be_removed(self):
        house = self.house("HSE-1")
        plot = house.underlying_plot
        with self.assertRaises(inv.RemovalBlocked) as caught:
            inv.remove_plot(plot, self.md, reason="registered by mistake")
        self.assertIn("HSE-1", str(caught.exception))
        self.assertTrue(Plot.objects.filter(pk=plot.pk).exists())

    def test_renaming_a_plot_with_a_house_needs_a_reason(self):
        plot = self.house("HSE-1").underlying_plot
        with self.assertRaises(ValueError):
            inv.rename_plot(plot, self.md, plot_number="NEW-1")
        inv.rename_plot(plot, self.md, plot_number="NEW-1", reason="renumbered by the surveyor")
        self.assertEqual(Plot.objects.get(pk=plot.pk).plot_number, "NEW-1")

    def test_a_plot_without_a_house_is_unchanged(self):
        plot = self.plot("P-1")
        inv.rename_plot(plot, self.md, plot_number="P-2")                    # no reason needed, as before
        inv.remove_plot(Plot.objects.get(pk=plot.pk), self.md, reason="registered by mistake")


# ------------------------------------------------------------------------------------------------ bulk
class BulkUnitTests(Base):
    def preview(self, entries, category="apartment", estate=None):
        return ui.preview_units_bulk(self.a, self.md, estate=estate or self.estate, category=category, entries=entries)

    def commit(self, entries, preview, category="apartment", estate=None):
        return ui.commit_units_bulk(
            self.a, self.md, estate=estate or self.estate, category=category, entries=entries,
            input_fingerprint_sent=preview["input_fingerprint"], preview_fingerprint_sent=preview["preview_fingerprint"])

    def test_preview_classifies_each_identifier(self):
        self.plot("P-1")
        self.unit("A-2", category="shop")
        preview = self.preview(L("A-1", "A-2", "A-3", "P-1", "bad\x00"))
        outcomes = {item["label"]: (item["outcome"], item["existing_plot"], item["existing_unit"]) for item in preview["items"]}
        self.assertEqual(outcomes["A-1"][0], "new")
        self.assertEqual(outcomes["A-2"][0], "exists")
        self.assertEqual(outcomes["A-2"][2], self.unit_pk("A-2"))
        self.assertEqual(outcomes["A-3"][0], "new")
        self.assertEqual(outcomes["P-1"], ("exists", self.plot_pk("P-1"), None))
        self.assertEqual(preview["summary"]["existing_units"], 1)
        self.assertNotIn("existing_plots", preview["summary"])
        self.assertEqual(preview["category"], "apartment")
        self.assertFalse(preview["can_commit"])                      # an invalid entry blocks the commit

    def unit_pk(self, identifier):
        return PropertyUnit.objects.get(identifier=identifier).pk

    def plot_pk(self, number):
        return Plot.objects.get(plot_number=number).pk

    def test_commit_registers_units_of_the_chosen_category_and_writes_one_event(self):
        entries = [{"prefix": "APT-", "start": 1, "end": 3}]
        result = self.commit(entries, self.preview(entries, "apartment"))
        self.assertEqual(sorted(u.identifier for u in result.created), ["APT-1", "APT-2", "APT-3"])
        self.assertEqual(set(PropertyUnit.objects.values_list("category", flat=True)), {"apartment"})
        (event,) = self.events(InventoryEvent.Action.UNITS_BULK_REGISTERED)
        self.assertEqual((event.changes["count"], event.changes["category"]), (3, "apartment"))
        self.assertEqual(event.changes["labels"], ["APT-1", "APT-2", "APT-3"])

    def test_a_preview_for_one_category_cannot_be_committed_as_another(self):
        entries = L("X-1", "X-2")
        preview = self.preview(entries, "apartment")
        with self.assertRaises(ValueError):
            self.commit(entries, preview, category="shop")
        self.assertEqual(PropertyUnit.objects.count(), 0)

    def test_the_fingerprints_are_required_and_bind_the_input(self):
        preview = self.preview(L("X-1"))
        with self.assertRaises(ValueError):
            ui.commit_units_bulk(self.a, self.md, estate=self.estate, category="apartment", entries=L("X-1"),
                                 input_fingerprint_sent="", preview_fingerprint_sent="")
        with self.assertRaises(ValueError):
            self.commit(L("X-2"), preview)                            # different identifiers from the ones previewed

    def test_a_competing_registration_between_preview_and_commit_makes_the_preview_stale(self):
        entries = L("X-1", "X-2")
        preview = self.preview(entries)
        self.plot("X-2")                                             # someone registers a plot with one of the labels
        with self.assertRaises(inv.StalePreview) as caught:
            self.commit(entries, preview)
        self.assertEqual(caught.exception.preview["summary"]["new"], 1)
        self.assertEqual(PropertyUnit.objects.count(), 0)

    def test_existing_identifiers_are_skipped_and_reported_not_changed(self):
        self.plot("X-1")
        entries = L("X-1", "X-2", "X-3", "X-3")
        result = self.commit(entries, self.preview(entries))
        self.assertEqual(sorted(u.identifier for u in result.created), ["X-2", "X-3"])
        self.assertEqual(result.skipped_existing, ["X-1"])
        self.assertEqual(result.skipped_repeated, ["X-3"])

    def test_nothing_to_register_and_invalid_input_are_refused(self):
        self.unit("X-1")
        entries = L("X-1")
        with self.assertRaises(ValueError):
            self.commit(entries, self.preview(entries))
        with self.assertRaises(ValueError):
            self.preview(L("X-1"), category="warehouse")

    @override_settings(INVENTORY_MAX_UNITS_PER_ESTATE=2)
    def test_the_cap_is_for_units_and_blocks_the_commit(self):
        self.unit("U-1")
        entries = L("N-1", "N-2", "N-3")
        preview = self.preview(entries)
        self.assertTrue(preview["summary"]["cap_exceeded"])
        self.assertFalse(preview["can_commit"])
        with self.assertRaises(ui.UnitCapExceeded):
            self.commit(entries, preview)

    def test_a_race_in_the_insert_rolls_everything_back(self):
        entries = L("X-1", "X-2", "X-3")
        preview = self.preview(entries)
        with mock.patch.object(ui, "_insert_units", side_effect=lambda units: (
                PropertyUnit.objects.create(company=self.a, estate=self.estate, category="shop", identifier="X-2"),
                PropertyUnit.objects.bulk_create(units))):
            with self.assertRaises(inv.RegistrationRace):
                self.commit(entries, preview)
        self.assertEqual(list(PropertyUnit.objects.values_list("identifier", flat=True)), [])

    def test_the_plot_preview_flags_a_label_a_unit_holds_and_its_shape_is_unchanged(self):
        self.unit("APT-1", category="shop")
        preview = inv.preview_bulk(self.a, self.md, estate=self.estate, entries=L("APT-1", "P-1"))
        by_label = {item["label"]: item for item in preview["items"]}
        self.assertEqual(by_label["APT-1"]["outcome"], "exists")
        self.assertIsNone(by_label["APT-1"]["existing_plot"])
        self.assertIn("unit (shop)", by_label["APT-1"]["message"])
        self.assertEqual(by_label["P-1"]["outcome"], "new")
        self.assertEqual(set(by_label["P-1"]), {"index", "label", "key", "outcome", "message", "existing_plot", "warnings"})
        self.assertIn("existing_plots", preview["summary"])
        self.assertEqual(preview["summary"]["existing_plots"], 0)              # units do not count against the plot cap

    def test_the_plot_commit_skips_a_label_a_unit_holds(self):
        self.unit("APT-1")
        entries = L("APT-1", "P-1")
        preview = inv.preview_bulk(self.a, self.md, estate=self.estate, entries=entries)
        result = inv.commit_bulk(self.a, self.md, estate=self.estate, entries=entries,
                                 input_fingerprint_sent=preview["input_fingerprint"],
                                 preview_fingerprint_sent=preview["preview_fingerprint"])
        self.assertEqual([p.plot_number for p in result.created], ["P-1"])
        self.assertEqual(result.skipped_existing, ["APT-1"])


# ----------------------------------------------------------------------------------------- availability
class UnitStatusTests(Base):
    def test_every_unit_is_available_and_ordered_by_key(self):
        for identifier in ("B-2", "A-1", "B-10"):
            self.unit(identifier)
        rows = list(unit_status.units_with_status(self.estate))
        self.assertEqual([u.identifier for u in rows], ["A-1", "B-10", "B-2"])
        for row in rows:
            self.assertEqual((row.active_sale_id, row.fully_paid), (None, False))
            self.assertEqual(unit_status.status_of(row), unit_status.AVAILABLE)
            self.assertIsNone(unit_status.payment_state_of(row))

    def test_the_category_filter_and_the_estate_scope(self):
        self.unit("A-1"), self.unit("S-1", category="shop"), self.unit("O-1", category="shop", estate=self.other_estate)
        self.assertEqual([u.identifier for u in unit_status.units_with_status(self.estate, "shop")], ["S-1"])
        self.assertEqual([u.identifier for u in unit_status.units_with_status(self.estate)], ["A-1", "S-1"])

    def test_a_unit_whose_company_differs_from_its_estates_is_not_listed(self):
        PropertyUnit.objects.create(company=self.b, estate=self.estate, category="shop", identifier="ODD-1")
        self.unit("OK-1")
        self.assertEqual([u.identifier for u in unit_status.units_with_status(self.estate)], ["OK-1"])

    def test_a_fresh_unit_has_no_sales(self):
        self.assertFalse(unit_status.unit_has_sales(self.unit("A-1")))


def no_write():
    """The service must give its OWN answer before the database is asked to write, so a database refusal that happens to
    be translated into the same words cannot pass for it: any attempt to save a unit fails the test."""
    return mock.patch.object(PropertyUnit, "save", side_effect=AssertionError("the service must refuse before it writes"))


class UnitSaleBase(Base):
    """Unit sales as plain rows. The service that creates them is Phase 3B; the rows are valid by the database's rules."""

    def sale_of(self, *, unit=None, plot=None, company=None, status=Sale.Status.ACTIVE, price=1000, paid=0):
        company = company or self.a
        buyer = Buyer.objects.create(company=company, full_name="Ada Obi", phone="0801", email="a@x.test")
        return Sale.objects.create(company=company, plot=plot, unit=unit, buyer=buyer, price=price, amount_paid=paid,
                                   sale_date=date(2026, 1, 5), status=status)

    def rows(self, estate=None, category=None):
        return {u.identifier: u for u in unit_status.units_with_status(estate or self.estate, category)}


# ----------------------------------------------------------------------- availability once sales can name a unit
class UnitSalesStatusTests(UnitSaleBase):
    def test_a_unit_only_sale_makes_the_unit_sold_and_a_cancelled_sale_frees_it(self):
        flat, other = self.unit("APT-1"), self.unit("APT-2")
        sale = self.sale_of(unit=flat, paid=400)
        rows = self.rows()
        self.assertEqual(rows["APT-1"].active_sale_id, sale.pk)
        self.assertEqual((unit_status.status_of(rows["APT-1"]), unit_status.payment_state_of(rows["APT-1"])),
                         (unit_status.SOLD, unit_status.PART_PAID))
        self.assertEqual(unit_status.status_of(rows["APT-2"]), unit_status.AVAILABLE)
        Sale.objects.filter(pk=sale.pk).update(status=Sale.Status.CANCELLED)
        rows = self.rows()
        self.assertEqual((rows["APT-1"].active_sale_id, rows["APT-1"].fully_paid), (None, False))
        self.assertEqual(unit_status.status_of(rows["APT-1"]), unit_status.AVAILABLE)
        self.assertTrue(unit_status.unit_has_sales(flat), "a cancelled sale is still history")
        self.assertFalse(unit_status.unit_has_sales(other))

    def test_fully_paid_follows_the_amounts_exactly_as_it_does_for_plots(self):
        flat = self.unit("APT-1")
        sale = self.sale_of(unit=flat, price=1000, paid=1000)
        self.assertEqual(unit_status.payment_state_of(self.rows()["APT-1"]), unit_status.FULLY_PAID)
        Sale.objects.filter(pk=sale.pk).update(amount_paid=999)                      # a reversed payment
        self.assertEqual(unit_status.payment_state_of(self.rows()["APT-1"]), unit_status.PART_PAID)

    def test_a_package_sale_sells_the_house_and_its_plot_under_one_sale(self):
        plot = self.plot("PK-1")
        house = self.house("HSE-1", plot=plot)
        sale = self.sale_of(unit=house, plot=plot, paid=1000)
        unit_row = self.rows()["HSE-1"]
        self.assertEqual((unit_row.active_sale_id, unit_status.status_of(unit_row)), (sale.pk, unit_status.SOLD))
        self.assertEqual(unit_status.payment_state_of(unit_row), unit_status.FULLY_PAID)
        plot_row = {p.plot_number: p for p in plot_status.plots_with_status(self.estate)}["PK-1"]
        self.assertEqual(plot_row.active_sale_id, sale.pk, "the plot board is unchanged: the plot is sold by that sale")

    def test_a_plot_only_sale_never_marks_a_unit(self):
        self.unit("APT-1")
        self.sell(self.plot("P-9"))
        self.assertEqual(unit_status.status_of(self.rows()["APT-1"]), unit_status.AVAILABLE)

    def test_one_units_sale_does_not_touch_another_unit(self):
        a, b = self.unit("APT-1"), self.unit("APT-2")
        self.sale_of(unit=a)
        rows = self.rows()
        self.assertEqual((unit_status.status_of(rows["APT-1"]), unit_status.status_of(rows["APT-2"])),
                         (unit_status.SOLD, unit_status.AVAILABLE))
        self.assertIsNotNone(b)

    def test_a_resale_after_a_cancellation_shows_the_new_sale_and_a_reinstatement_the_old_one(self):
        flat = self.unit("APT-1")
        first = self.sale_of(unit=flat, status=Sale.Status.CANCELLED)
        second = self.sale_of(unit=flat)
        self.assertEqual(self.rows()["APT-1"].active_sale_id, second.pk)
        Sale.objects.filter(pk=second.pk).update(status=Sale.Status.CANCELLED)
        self.assertIsNone(self.rows()["APT-1"].active_sale_id)
        Sale.objects.filter(pk=first.pk).update(status=Sale.Status.ACTIVE)
        self.assertEqual(self.rows()["APT-1"].active_sale_id, first.pk)

    def test_the_category_filter_and_the_estate_scope_still_apply_to_sold_units(self):
        flat, shop = self.unit("A-1"), self.unit("S-1", category="shop")
        elsewhere = self.unit("O-1", category="shop", estate=self.other_estate)
        for unit in (flat, shop, elsewhere):
            self.sale_of(unit=unit)
        self.assertEqual(list(self.rows(category="shop")), ["S-1"])
        self.assertEqual(sorted(self.rows()), ["A-1", "S-1"])

    def test_one_query_however_many_units_and_sales(self):
        for i in range(30):
            unit = self.unit(f"U-{i:02d}")
            if i % 3 == 0:
                self.sale_of(unit=unit, paid=1000 if i % 2 == 0 else 10)
        with self.assertNumQueries(1):
            rows = list(unit_status.units_with_status(self.estate))
            states = {unit_status.status_of(r) for r in rows}
            [unit_status.payment_state_of(r) for r in rows]
        self.assertEqual(states, {unit_status.SOLD, unit_status.AVAILABLE})
        self.assertEqual(len(rows), 30)


# ------------------------------------------------------------------------------------- tenant isolation (units)
class UnitSaleIsolationTests(UnitSaleBase):
    """What these prove, and what they cannot. sale_unit_land_company_fk makes a sale of one company on another
    company's unit impossible, so no valid state lets an unscoped query differ from the scoped one: the company filter
    in units_with_status is defence in depth that no test can exercise by itself. What can be tested is (1) that the
    database refuses the row, and (2) that a foreign unit and its legitimate sale never reach this company's board."""

    @skipUnless(POSTGRES, "the composite foreign key exists only on PostgreSQL")
    def test_the_database_refuses_a_sale_whose_company_differs_from_its_units(self):
        flat = self.unit("APT-1")
        foreign_buyer = Buyer.objects.create(company=self.b, full_name="Bayo Lawal", phone="0802", email="b@x.test")
        with self.assertRaises(IntegrityError) as caught, transaction.atomic():
            Sale.objects.create(company=self.b, unit=flat, buyer=foreign_buyer, price=1000, amount_paid=0,
                                sale_date=date(2026, 1, 5))
        self.assertEqual(caught.exception.__cause__.diag.constraint_name, "sale_unit_land_company_fk")
        self.assertFalse(Sale.objects.filter(unit=flat).exists(), "the refused row left nothing behind")
        self.assertEqual(unit_status.status_of(self.rows()["APT-1"]), unit_status.AVAILABLE)

    def test_another_companys_unit_under_this_estate_and_its_own_sale_never_reach_this_board(self):
        """Valid: the database does not tie a unit's company to its estate's. The foreign unit's sale is legitimate
        (same company as its unit). The board is for this company, so neither appears."""
        theirs = PropertyUnit.objects.create(company=self.b, estate=self.estate, category="shop", identifier="B-SHOP")
        foreign_sale = self.sale_of(unit=theirs, company=self.b)
        mine = self.unit("MINE-1")
        rows = self.rows()
        self.assertEqual(list(rows), ["MINE-1"])
        self.assertNotIn(foreign_sale.pk, {r.active_sale_id for r in rows.values()})
        self.assertEqual(unit_status.status_of(rows["MINE-1"]), unit_status.AVAILABLE)
        self.assertIsNotNone(mine)


# --------------------------------------------------------------------------- the rules that depend on unit sales
class UnitSalesHistoryRulesTests(UnitSaleBase):
    def test_renaming_or_editing_a_unit_that_ever_had_a_sale_needs_a_reason_cancelled_included(self):
        flat = self.unit("APT-1")
        self.sale_of(unit=flat, status=Sale.Status.CANCELLED)
        with self.assertRaises(ValueError):
            ui.rename_unit(flat, self.md, identifier="APT-9")
        with self.assertRaises(ValueError):
            ui.edit_unit(flat, self.md, floor=2)
        self.assertEqual(PropertyUnit.objects.get(pk=flat.pk).identifier, "APT-1")
        renamed = ui.rename_unit(flat, self.md, identifier="APT-9", reason="renumbered after survey")
        ui.edit_unit(renamed, self.md, floor=2, reason="corrected after survey")
        self.assertEqual(PropertyUnit.objects.get(pk=flat.pk).floor, 2)

    def test_a_unit_that_ever_had_a_sale_cannot_be_removed(self):
        flat = self.unit("APT-1")
        self.sale_of(unit=flat, status=Sale.Status.CANCELLED)
        with self.assertRaises(inv.RemovalBlocked) as caught:
            ui.remove_unit(flat, self.md, reason="registered by mistake")
        self.assertIn("sales history", str(caught.exception))
        self.assertTrue(PropertyUnit.objects.filter(pk=flat.pk).exists())

    def test_a_house_with_a_unit_only_sale_cannot_be_linked(self):
        house = self.unit("HSE-1", category="detached_house")
        self.sale_of(unit=house)
        with no_write(), self.assertRaises(ui.LinkRefused) as caught:
            ui.set_underlying_plot(house, self.md, plot=self.plot("P-1"))
        self.assertIn("can no longer change", str(caught.exception))
        self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id)

    def test_a_house_sold_in_a_package_cannot_be_unlinked(self):
        plot = self.plot("PK-1")
        house = self.house("HSE-1", plot=plot)
        self.sale_of(unit=house, plot=plot, status=Sale.Status.CANCELLED)
        with no_write(), self.assertRaises(ui.LinkRefused) as caught:
            ui.clear_underlying_plot(house, self.md, reason="entered against the wrong plot")
        self.assertIn("can no longer change", str(caught.exception))
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id, plot.pk)


# ----------------------------------------------- the database's refusals, named accurately (writers that bypass us)
class FakeDbCause(Exception):
    """Stands in for the driver's error, to give _db_error and the translator a SQLSTATE and a constraint name."""

    def __init__(self, sqlstate, constraint=None):
        super().__init__("fake")
        self.sqlstate = sqlstate
        self.diag = mock.Mock(constraint_name=constraint)


def integrity_error(sqlstate, constraint=None, message="fake"):
    error = IntegrityError(message)
    error.__cause__ = FakeDbCause(sqlstate, constraint)
    return error


class DbErrorTests(SimpleTestCase):
    def test_sqlstate_and_constraint_name_are_read_from_the_cause_not_from_the_message(self):
        self.assertEqual(ui._db_error(integrity_error("23514", "some_check", message="nothing useful")),
                         ("23514", "some_check"))
        self.assertEqual(ui._db_error(integrity_error("23514")), ("23514", None))

    def test_a_driver_without_a_sqlstate_or_a_cause_gives_nothing(self):
        self.assertEqual(ui._db_error(IntegrityError("x")), (None, None))


class LinkErrorTranslationTests(UnitSaleBase):
    """The service's own checks are switched off (mock `_check_link`, or for the foreign key the first
    `unit_has_sales`) so the database is the one that refuses, as it would be for a writer that bypassed the
    service. The diagnosis then runs after the failed savepoint is rolled back, so the queries are safe, and an
    error that is not recognised is raised unchanged."""

    def no_precheck(self):
        return mock.patch.object(ui, "_check_link")

    def test_a_taken_plot_is_reported_as_an_already_linked_house(self):
        plot = self.plot("GV-044")
        self.house("HSE-1", plot=plot)
        second = self.unit("HSE-2", category="detached_house")
        with self.no_precheck(), self.assertRaises(ui.LinkRefused) as caught:
            ui.set_underlying_plot(second, self.md, plot=plot)
        self.assertIn("already has a house", str(caught.exception))
        self.assertIn("HSE-1", str(caught.exception))
        self.assertEqual(PropertyUnit.objects.filter(underlying_plot=plot).count(), 1)

    @skipUnless(POSTGRES, "the link trigger exists only on PostgreSQL")
    def test_the_triggers_sales_history_refusal_is_reported_as_sales_history(self):
        plot = self.plot("GV-044")
        sale = self.sell(plot)
        Sale.objects.filter(pk=sale.pk).update(status=Sale.Status.CANCELLED)
        house = self.unit("HSE-1", category="detached_house")
        with self.no_precheck(), self.assertRaises(ui.LinkRefused) as caught:
            ui.set_underlying_plot(house, self.md, plot=plot)
        self.assertIn("sales history", str(caught.exception))
        self.assertNotIn("already has a house", str(caught.exception))
        self.assertEqual(PropertyUnit.objects.count(), 1, "the transaction is still usable after the refusal")
        self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id)

    @skipUnless(POSTGRES, "the link trigger exists only on PostgreSQL")
    def test_the_triggers_estate_refusal_is_reported_as_an_estate_error(self):
        house = self.unit("HSE-1", category="detached_house")
        elsewhere = self.plot("GV-100", estate=self.other_estate)
        with self.no_precheck(), self.assertRaises(ValueError) as caught:
            ui.set_underlying_plot(house, self.md, plot=elsewhere)
        self.assertIn("same estate", str(caught.exception))
        self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id)

    @skipUnless(POSTGRES, "the link trigger exists only on PostgreSQL")
    def test_registering_a_house_on_a_plot_with_history_through_the_trigger_is_reported_too(self):
        plot = self.plot("GV-044")
        self.sell(plot)
        with self.no_precheck(), self.assertRaises(ui.LinkRefused) as caught:
            self.unit("HSE-1", category="detached_house", underlying_plot=plot)
        self.assertIn("sales history", str(caught.exception))
        self.assertFalse(PropertyUnit.objects.filter(identifier="HSE-1").exists())

    @skipUnless(POSTGRES, "the composite foreign key exists only on PostgreSQL")
    def test_the_foreign_keys_refusal_to_link_a_sold_unit_is_reported_as_sales_history(self):
        house = self.unit("HSE-1", category="detached_house")
        self.sale_of(unit=house)
        plot = self.plot("P-1")
        # the first unit_has_sales is the service's own pre-check (switched off); the second is the diagnosis (real)
        with self.no_precheck(), mock.patch.object(ui, "unit_has_sales", side_effect=[False, True]), \
                self.assertRaises(ui.LinkRefused) as caught:
            ui.set_underlying_plot(house, self.md, plot=plot)
        self.assertIn("can no longer change", str(caught.exception))
        self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id)

    @skipUnless(POSTGRES, "the composite foreign key exists only on PostgreSQL")
    def test_the_foreign_keys_refusal_to_unlink_a_sold_house_is_reported_as_sales_history(self):
        plot = self.plot("PK-1")
        house = self.house("HSE-1", plot=plot)
        self.sale_of(unit=house, plot=plot)
        with mock.patch.object(ui, "unit_has_sales", side_effect=[False, True]), \
                self.assertRaises(ui.LinkRefused) as caught:
            ui.clear_underlying_plot(house, self.md, reason="entered against the wrong plot")
        self.assertIn("can no longer change", str(caught.exception))
        self.assertEqual(PropertyUnit.objects.get(pk=house.pk).underlying_plot_id, plot.pk)

    @skipUnless(POSTGRES, "the composite foreign key exists only on PostgreSQL")
    def test_a_foreign_key_refusal_is_not_called_sales_history_unless_a_sale_references_the_unit(self):
        house = self.unit("HSE-1", category="detached_house")
        error = integrity_error("23503", ui.UNIT_SALE_FK)
        with mock.patch.object(PropertyUnit, "save", side_effect=error), self.assertRaises(IntegrityError) as caught:
            ui.set_underlying_plot(house, self.md, plot=self.plot("P-1"))
        self.assertIs(caught.exception, error)

    def test_an_error_that_is_not_recognised_is_raised_unchanged(self):
        house = self.unit("HSE-1", category="detached_house")
        plot = self.plot("P-1")
        for error in (IntegrityError("boom"), integrity_error("23514", "some_other_check"), integrity_error("40001")):
            with mock.patch.object(PropertyUnit, "save", side_effect=error), \
                    self.assertRaises(IntegrityError) as caught:
                ui.set_underlying_plot(house, self.md, plot=plot)
            self.assertIs(caught.exception, error)
            self.assertNotIsInstance(caught.exception, ui.LinkRefused)

    def test_the_house_only_check_is_reported_by_its_name(self):
        house = self.unit("HSE-1", category="detached_house")
        plot = self.plot("P-1")
        error = integrity_error("23514", ui.HOUSE_ONLY_CHECK)
        with mock.patch.object(PropertyUnit, "save", side_effect=error), self.assertRaises(ValueError) as caught:
            ui.set_underlying_plot(house, self.md, plot=plot)
        self.assertIn("Only a house", str(caught.exception))


# ----------------------------------------------------------------------------------- migration 0021 (additive)
BEFORE, AFTER = ("tracker", "0020_inventory_identifier"), ("tracker", "0021_inventoryevent_unit")


class InventoryEventMigrationTests(TransactionTestCase):
    def tearDown(self):
        with connection.cursor() as cursor:
            for table in ("tracker_inventoryevent", "tracker_estate", "tracker_company"):
                cursor.execute(f"DELETE FROM {table}")
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_events_survive_and_gain_empty_unit_fields_and_it_reverses(self):
        MigrationExecutor(connection).migrate([BEFORE])
        old = MigrationExecutor(connection).loader.project_state([BEFORE]).apps
        company = old.get_model("tracker", "Company").objects.create(name="Demo")
        old.get_model("tracker", "InventoryEvent").objects.create(
            company=company, action="plot_registered", estate_name="Green Valley", plot_label="GV-1", changes={"a": [None, 1]})
        MigrationExecutor(connection).migrate([AFTER])
        new = MigrationExecutor(connection).loader.project_state([AFTER]).apps
        event = new.get_model("tracker", "InventoryEvent").objects.get()
        self.assertEqual((event.action, event.plot_label, event.changes, event.unit_id, event.unit_label),
                         ("plot_registered", "GV-1", {"a": [None, 1]}, None, ""))
        MigrationExecutor(connection).migrate([BEFORE])
        again = MigrationExecutor(connection).loader.project_state([BEFORE]).apps
        self.assertEqual(again.get_model("tracker", "InventoryEvent").objects.get().plot_label, "GV-1")
