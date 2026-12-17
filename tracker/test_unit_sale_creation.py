"""Creating sales of units and of house-and-plot packages (Phase 3C): the service layer.

Three kinds of sale share ONE creation path (services.add_sale -> services.create_sale):
  plot     land alone: unchanged since the first release (regression tests below);
  unit     an apartment, shop, office or a house that is not linked to a plot: Sale.unit, no plot;
  package  a house together with the plot it stands on: ONE sale holding Sale.unit and Sale.plot.

The tests build real inventory through the inventory services and sell it through the real sale services, so every
database rule of Phases 2A-3A (composite foreign keys, the CHECK, the triggers, the partial unique indexes) is in
force. The concurrency tests are in tracker/test_unit_sale_creation_concurrency.py.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from importer.tests.helpers import make_company_with_types
from tracker import document_services as catalogue
from tracker import inventory_services as inv
from tracker import sale_document_services as docs
from tracker import services
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Obligation, Payment, Plot, PropertyUnit, Sale, SaleDocument, SaleEvent
from tracker.plot_status import SOLD, plots_with_status
from tracker.plot_status import status_of as plot_status_of
from tracker.property_categories import PropertyCategory
from tracker.sale_inventory import estate_id_of, estate_name_of, kind_of, plot_number_of
from tracker.unit_status import unit_has_sales, units_with_status

HOUSES = ("detached_house", "semi_detached_house", "terraced_house")
NON_HOUSES = ("apartment", "shop", "office")


class UnitSaleBase(TestCase):
    def setUp(self):
        self.a, self.mgr = make_company_with_types()
        self.b, self.mgr_b = make_company_with_types("B Homes")
        self.estate = inv.create_estate(self.a, self.mgr, name="Green Valley")
        self.estate2 = inv.create_estate(self.a, self.mgr, name="Royal Gardens")
        self.b_estate = inv.create_estate(self.b, self.mgr_b, name="B Estate")
        self.today = timezone.localdate()
        self.plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="A-5")
        self.house_plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="H-1")
        self.flat = self.unit("apartment", "APT-1")
        self.house = self.unit("detached_house", "HSE-1", underlying_plot=self.house_plot)     # linked
        self.free_house = self.unit("terraced_house", "HSE-2")                                  # not linked

    def unit(self, category, identifier, estate=None, company=None, actor=None, **kwargs):
        return ui.register_unit(company or self.a, actor or self.mgr, estate=estate or self.estate,
                                category=category, identifier=identifier, **kwargs)

    def sell(self, *, unit=None, sale_type=None, plot_number=None, estate=None, **kwargs):
        """One sale through the real entry point, with sensible defaults. A unit sale needs an estate."""
        values = dict(price="1000", sale_date=self.today, buyer_name="Ada Obi")
        values.update(kwargs)
        if estate is None and (unit is not None or plot_number is not None):
            estate = unit.estate if unit is not None else self.estate
        return services.add_sale(self.a, self.mgr, plot_number=plot_number, unit=unit, sale_type=sale_type,
                                 estate=estate, require_registered_plot=True, **values)

    def snapshot(self):
        models = (Buyer, Sale, Payment, SaleEvent, Obligation, SaleDocument)
        return tuple(m.objects.count() for m in models)

    def assert_nothing_written(self, before):
        self.assertEqual(self.snapshot(), before)


# ---------------------------------------------------------------------------------------------------------- plot
class PlotSaleRegressionTests(UnitSaleBase):
    """The land-only sale is exactly what it was: nothing about it changed for the callers that exist today."""

    def test_a_plot_sale_has_a_plot_no_unit_and_the_same_history_as_ever(self):
        sale = self.sell(plot_number="A-5", amount_paid="400")
        self.assertEqual((sale.plot_id, sale.unit_id), (self.plot.pk, None))
        self.assertEqual(kind_of(sale), "plot")
        event = SaleEvent.objects.get(sale=sale)
        self.assertEqual(event.action, SaleEvent.Action.CREATED)
        self.assertEqual(event.changes, {"price": [None, "1000.00"], "amount_paid": [None, "400.00"]})

    def test_the_sale_type_plot_is_accepted_and_means_the_same(self):
        sale = self.sell(plot_number="A-5", sale_type="plot")
        self.assertEqual((sale.plot_id, sale.unit_id), (self.plot.pk, None))

    def test_a_plot_sale_still_needs_a_plot_number(self):
        before = self.snapshot()
        with self.assertRaisesMessage(ValueError, "Plot number is required."):
            self.sell(plot_number="", estate=self.estate)
        self.assert_nothing_written(before)

    def test_an_occupied_plot_is_still_plot_occupied(self):
        self.sell(plot_number="A-5")
        with self.assertRaises(services.PlotOccupied):
            self.sell(plot_number="A-5", buyer_name="Someone Else")

    def test_a_direct_create_sale_of_a_plot_keeps_its_old_signature_and_result(self):
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        sale = services.create_sale(self.a, self.plot, buyer, 1000, self.today, 1000, self.today, actor=self.mgr)
        self.assertEqual((sale.plot_id, sale.unit_id), (self.plot.pk, None))
        self.assertEqual(sale.fully_paid_on, self.today)

    def test_a_plot_sale_cannot_name_a_unit(self):
        with self.assertRaisesMessage(ValueError, "A plot sale cannot name a unit"):
            self.sell(plot_number="A-5", unit=self.flat, sale_type="plot")


# ---------------------------------------------------------------------------------------------------- unit only
class UnitOnlySaleTests(UnitSaleBase):
    def test_every_category_that_can_be_sold_alone_makes_a_unit_only_sale(self):
        categories = {"apartment": "APT-9", "shop": "SHP-9", "office": "OFF-9", "detached_house": "D-9",
                      "semi_detached_house": "S-9", "terraced_house": "T-9"}
        self.assertEqual(set(categories), set(PropertyCategory.values))        # nothing is left out
        for category, identifier in categories.items():
            with self.subTest(category):
                unit = self.unit(category, identifier)                         # a house here is NOT linked
                sale = self.sell(unit=unit, sale_type="unit")
                self.assertEqual((sale.plot_id, sale.unit_id), (None, unit.pk))
                self.assertEqual(kind_of(sale), "unit")
                self.assertEqual(sale.company_id, self.a.pk)

    def test_the_sale_reads_like_any_sale_estate_label_and_status(self):
        sale = self.sell(unit=self.flat, sale_type="unit", amount_paid="250")
        sale = Sale.objects.select_related("plot__estate", "unit__estate").get(pk=sale.pk)
        self.assertEqual((plot_number_of(sale), estate_id_of(sale), estate_name_of(sale)),
                         (None, self.estate.pk, "Green Valley"))
        row = units_with_status(self.estate).get(pk=self.flat.pk)
        self.assertEqual(row.active_sale_id, sale.pk)
        self.assertFalse(row.fully_paid)
        self.assertEqual(sale.status, Sale.Status.ACTIVE)

    def test_the_opening_payment_and_the_history_event_are_written_like_for_a_plot(self):
        sale = self.sell(unit=self.flat, sale_type="unit", amount_paid="250", paid_on=self.today)
        payment = Payment.objects.get(sale=sale)
        self.assertEqual((payment.kind, payment.amount, payment.paid_on, payment.recorded_by_id),
                         (Payment.Kind.OPENING, Decimal("250.00"), self.today, self.mgr.pk))
        self.assertEqual(services.ledger_total(sale), sale.amount_paid)
        event = SaleEvent.objects.get(sale=sale)
        self.assertEqual((event.action, event.actor_id, event.company_id),
                         (SaleEvent.Action.CREATED, self.mgr.pk, self.a.pk))
        self.assertEqual(event.changes, {"price": [None, "1000.00"], "amount_paid": [None, "250.00"],
                                         "unit": [None, "APT-1"]})

    def test_no_payment_row_for_a_sale_with_nothing_paid(self):
        sale = self.sell(unit=self.flat, sale_type="unit")
        self.assertFalse(Payment.objects.filter(sale=sale).exists())
        self.assertIsNone(sale.fully_paid_on)

    def test_obligations_follow_the_same_rules_as_a_plot_sale(self):
        part = self.sell(unit=self.flat, sale_type="unit", amount_paid="100")
        self.assertEqual(sorted(part.obligations.values_list("obligation_type__name", flat=True)),
                         ["Allocation Letter"])
        full = self.sell(unit=self.unit("shop", "SHP-1"), sale_type="unit", amount_paid="1000")
        self.assertEqual(sorted(full.obligations.values_list("obligation_type__name", flat=True)),
                         ["Allocation Letter", "Deed of Assignment", "Survey Plan"])
        self.assertEqual(full.fully_paid_on, self.today)
        started = {o.started_on for o in part.obligations.all()}
        self.assertEqual(started, {part.sale_date})

    def test_the_unit_sale_counts_in_exposure_like_any_other_sale(self):
        self.sell(unit=self.flat, sale_type="unit", amount_paid="300")
        figures = services.exposure(self.a)
        self.assertEqual((figures["amount"], figures["sales"]), (Decimal("300.00"), 1))

    def test_a_payment_can_be_recorded_and_reversed_on_a_unit_sale(self):
        sale = self.sell(unit=self.flat, sale_type="unit", amount_paid="100")
        result = services.record_payment(sale, self.mgr, "900", idempotency_key="k1")
        self.assertEqual(result.sale.amount_paid, Decimal("1000.00"))
        self.assertEqual(len(result.obligations_created), 2)               # the two that wait for full payment
        services.reverse_payment(result.payment, self.mgr, "entered by mistake")
        self.assertEqual(services.ledger_total(sale), Sale.objects.get(pk=sale.pk).amount_paid)

    def test_a_house_that_is_not_linked_can_be_sold_alone(self):
        sale = self.sell(unit=self.free_house, sale_type="unit")
        self.assertEqual((sale.plot_id, sale.unit_id), (None, self.free_house.pk))

    def test_a_buyer_can_be_reused(self):
        buyer = Buyer.objects.create(company=self.a, full_name="Existing Buyer")
        sale = self.sell(unit=self.flat, sale_type="unit", buyer=buyer, buyer_name="")
        self.assertEqual(sale.buyer_id, buyer.pk)
        self.assertEqual(Buyer.objects.filter(company=self.a).count(), 1)

    def test_amounts_and_dates_are_checked_exactly_as_for_a_plot(self):
        before = self.snapshot()
        for label, extra, message in (
                ("zero price", dict(price="0"), "Price must be greater than zero."),
                ("overpaid", dict(amount_paid="1001"), "Amount paid cannot be more than the price."),
                ("future date", dict(sale_date=self.today + timedelta(days=30)), "implausible"),
                ("pay before sale", dict(amount_paid="10", sale_date=self.today - timedelta(days=2),
                                         paid_on=self.today - timedelta(days=5)),
                 "Payment date cannot be before the sale date.")):
            with self.subTest(label), self.assertRaisesMessage(ValueError, message):
                self.sell(unit=self.flat, sale_type="unit", **extra)
        self.assert_nothing_written(before)


# -------------------------------------------------------------------------------------------------------- package
class PackageSaleTests(UnitSaleBase):
    def test_a_package_is_ONE_sale_holding_the_house_and_its_plot(self):
        sale = self.sell(unit=self.house, sale_type="package", amount_paid="200")
        self.assertEqual((sale.unit_id, sale.plot_id), (self.house.pk, self.house_plot.pk))
        self.assertEqual(Sale.objects.count(), 1)
        self.assertEqual(kind_of(sale), "package")
        self.assertEqual(sale.land_ref, self.house_plot.pk)

    def test_the_plot_number_is_optional_and_checked_when_given(self):
        ok = self.sell(unit=self.house, sale_type="package", plot_number="  h-1 ")       # same plot, other spelling
        self.assertEqual(ok.plot_id, self.house_plot.pk)

    def test_the_history_names_the_house_and_the_plot(self):
        sale = self.sell(unit=self.house, sale_type="package")
        changes = SaleEvent.objects.get(sale=sale).changes
        self.assertEqual((changes["unit"], changes["plot"]), ([None, "HSE-1"], [None, "H-1"]))

    def test_every_house_category_makes_a_package(self):
        for category, identifier, number in zip(HOUSES, ("PD-1", "PS-1", "PT-1"), ("P-D", "P-S", "P-T")):
            with self.subTest(category):
                plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number=number)
                house = self.unit(category, identifier, underlying_plot=plot)
                sale = self.sell(unit=house, sale_type="package")
                self.assertEqual((sale.unit_id, sale.plot_id), (house.pk, plot.pk))

    def test_both_the_plot_and_the_house_are_sold_afterwards(self):
        sale = self.sell(unit=self.house, sale_type="package")
        unit_row = units_with_status(self.estate).get(pk=self.house.pk)
        plot_row = plots_with_status(self.estate).get(pk=self.house_plot.pk)
        self.assertEqual((unit_row.active_sale_id, plot_row.active_sale_id), (sale.pk, sale.pk))
        self.assertEqual(plot_status_of(plot_row), SOLD)

    def test_payment_obligations_and_exposure_work_for_a_package(self):
        sale = self.sell(unit=self.house, sale_type="package", amount_paid="1000")
        self.assertEqual(services.ledger_total(sale), Decimal("1000.00"))
        self.assertEqual(sale.obligations.count(), 3)
        self.assertEqual(services.exposure(self.a)["sales"], 1)

    def test_a_package_can_be_cancelled_resold_and_reinstated_under_the_same_rules(self):
        first = self.sell(unit=self.house, sale_type="package", buyer_name="First")
        services.cancel_sale(first, self.mgr, "buyer withdrew")
        second = self.sell(unit=self.house, sale_type="package", buyer_name="Second")
        self.assertNotEqual(first.pk, second.pk)
        with self.assertRaises(services.SaleStateError):                      # sold again: cannot be reinstated
            services.reinstate_sale(Sale.objects.get(pk=first.pk), self.mgr)

    def test_documents_can_be_chosen_with_a_package_and_a_unit_sale(self):
        survey = catalogue.create_document_type(self.a, self.mgr, name="Survey Plan Doc")
        for unit, kind in ((self.house, "package"), (self.flat, "unit")):
            with self.subTest(kind):
                sale = docs.add_sale_with_documents(
                    self.a, self.mgr, [{"document_type": survey, "state": "owed"}], unit=unit, sale_type=kind,
                    estate=self.estate, price="1000", sale_date=self.today, buyer_name=f"Doc {kind}")
                sale.refresh_from_db()
                self.assertTrue(sale.documents_managed)
                self.assertEqual(set(sale.documents.values_list("name_snapshot", "state")),
                                 {("Survey Plan Doc", "owed")})
                # Document-managed: only the owed document has work, no automatic Allocation Letter.
                self.assertEqual(set(sale.obligations.values_list("obligation_type__name", flat=True)),
                                 {"Survey Plan Doc"})
                self.assertEqual(sale.obligations.get().started_on, sale.sale_date)


# ------------------------------------------------------------------------------------------------ bad requests
class InvalidSaleRequestTests(UnitSaleBase):
    def refused(self, exception, message, **kwargs):
        before = self.snapshot()
        with self.assertRaises(exception) as caught:
            self.sell(**kwargs)
        self.assertIn(message, str(caught.exception))
        self.assert_nothing_written(before)
        return caught.exception

    def test_a_unit_needs_a_sale_type(self):
        self.refused(ValueError, "Say what is being sold", unit=self.flat)

    def test_an_unknown_sale_type_is_refused(self):
        self.refused(ValueError, "Sale type must be one of", unit=self.flat, sale_type="land")

    def test_a_unit_sale_needs_an_existing_estate(self):
        before = self.snapshot()
        with self.assertRaisesMessage(ValueError, "Select an existing estate."):
            services.add_sale(self.a, self.mgr, unit=self.flat, sale_type="unit", price="1", sale_date=self.today,
                              buyer_name="X")
        self.assert_nothing_written(before)

    def test_a_unit_sale_needs_a_unit(self):
        self.refused(ValueError, "Choose the unit to sell.", sale_type="unit", estate=self.estate)

    def test_a_unit_sold_on_its_own_takes_no_plot_number(self):
        self.refused(ValueError, "does not take a plot number", unit=self.flat, sale_type="unit", plot_number="A-5")

    def test_a_package_of_something_that_is_not_a_house_is_refused(self):
        for category in NON_HOUSES:
            with self.subTest(category):
                unit = self.unit(category, f"NH-{category}")
                self.refused(ValueError, "is not a house", unit=unit, sale_type="package")

    def test_a_package_of_a_house_with_no_plot_is_refused_and_does_not_become_a_unit_sale(self):
        error = self.refused(services.SaleInventoryConflict, "not linked to a plot", unit=self.free_house,
                             sale_type="package")
        self.assertEqual(error.code, "house_not_linked")
        self.assertEqual(Sale.objects.count(), 0)

    def test_a_package_with_another_plots_number_is_refused(self):
        error = self.refused(services.SaleInventoryConflict, "stands on plot 'H-1', not plot 'A-5'",
                             unit=self.house, sale_type="package", plot_number="A-5")
        self.assertEqual(error.code, "package_plot_mismatch")

    def test_a_linked_house_cannot_be_sold_without_its_plot(self):
        error = self.refused(services.SaleInventoryConflict, "can only be sold together with that plot",
                             unit=self.house, sale_type="unit")
        self.assertEqual(error.code, "house_requires_plot")
        self.assertIn("'H-1'", str(error))
        self.assertFalse(Sale.objects.exists())

    def test_a_plot_with_a_linked_house_cannot_be_sold_as_land_alone(self):
        error = self.refused(services.SaleInventoryConflict, "cannot be sold as land alone", plot_number="H-1",
                             estate=self.estate)
        self.assertEqual(error.code, "plot_has_linked_house")
        self.assertIn("'HSE-1'", str(error))

    def test_a_direct_create_sale_of_a_linked_plot_alone_is_refused_the_same_way(self):
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        with self.assertRaises(services.SaleInventoryConflict) as caught:
            services.create_sale(self.a, self.house_plot, buyer, 1000, self.today, actor=self.mgr)
        self.assertEqual(caught.exception.code, "plot_has_linked_house")
        self.assertFalse(Sale.objects.exists())

    def test_a_direct_create_sale_of_a_package_with_the_wrong_plot_is_refused(self):
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        with self.assertRaises(services.SaleInventoryConflict) as caught:
            services.create_sale(self.a, self.plot, buyer, 1000, self.today, actor=self.mgr, unit=self.house)
        self.assertEqual(caught.exception.code, "package_plot_mismatch")
        with self.assertRaises(ValueError):
            services.create_sale(self.a, None, buyer, 1000, self.today, actor=self.mgr)       # sells nothing
        self.assertFalse(Sale.objects.exists())

    def test_a_non_house_with_a_plot_is_refused_by_create_sale_too(self):
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        with self.assertRaisesMessage(ValueError, "is not a house"):
            services.create_sale(self.a, self.plot, buyer, 1000, self.today, actor=self.mgr, unit=self.flat)

    def test_an_unsaved_unit_is_refused(self):
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        with self.assertRaisesMessage(ValueError, "must be saved"):
            services.create_sale(self.a, None, buyer, 1000, self.today, actor=self.mgr,
                                 unit=PropertyUnit(company=self.a, estate=self.estate, identifier="NEW"))


# ----------------------------------------------------------------------------------------- company and estate
class CompanyAndEstateTests(UnitSaleBase):
    def test_another_companys_unit_is_refused_before_anything_is_written(self):
        theirs = self.unit("apartment", "B-APT-1", estate=self.b_estate, company=self.b, actor=self.mgr_b)
        before = self.snapshot()
        with self.assertRaisesMessage(PermissionDenied, "Unit belongs to another company."):
            self.sell(unit=theirs, sale_type="unit", estate=self.estate)
        with self.assertRaises(PermissionDenied):                                # even with their own estate
            services.add_sale(self.a, self.mgr, unit=theirs, sale_type="unit", estate=self.b_estate, price="1",
                              sale_date=self.today, buyer_name="X")
        self.assert_nothing_written(before)

    def test_another_companys_unit_cannot_be_reached_through_create_sale_either(self):
        theirs = self.unit("apartment", "B-APT-2", estate=self.b_estate, company=self.b, actor=self.mgr_b)
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        with self.assertRaises(PermissionDenied):
            services.create_sale(self.a, None, buyer, 1000, self.today, actor=self.mgr, unit=theirs)
        self.assertFalse(Sale.objects.exists())

    def test_another_companys_estate_buyer_and_actor_are_refused(self):
        with self.assertRaises(PermissionDenied):
            self.sell(unit=self.flat, sale_type="unit", estate=self.b_estate)
        foreign_buyer = Buyer.objects.create(company=self.b, full_name="Other")
        with self.assertRaises(PermissionDenied):
            self.sell(unit=self.flat, sale_type="unit", buyer=foreign_buyer, buyer_name="")
        with self.assertRaises(PermissionDenied):
            services.add_sale(self.a, self.mgr_b, unit=self.flat, sale_type="unit", estate=self.estate, price="1",
                              sale_date=self.today, buyer_name="X")
        self.assertFalse(Sale.objects.exists())

    def test_a_unit_that_is_not_in_the_selected_estate_is_refused(self):
        before = self.snapshot()
        with self.assertRaisesMessage(ValueError, "is not in Royal Gardens"):
            self.sell(unit=self.flat, sale_type="unit", estate=self.estate2)
        with self.assertRaisesMessage(ValueError, "is not in Royal Gardens"):
            self.sell(unit=self.house, sale_type="package", estate=self.estate2)
        self.assert_nothing_written(before)

    def test_a_package_in_the_right_estate_works_and_lands_there(self):
        sale = self.sell(unit=self.house, sale_type="package", estate=self.estate)
        sale = Sale.objects.select_related("plot__estate", "unit__estate").get(pk=sale.pk)
        self.assertEqual(estate_id_of(sale), self.estate.pk)


# ------------------------------------------------------------------------------------- availability and history
class AvailabilityTests(UnitSaleBase):
    def test_a_unit_with_an_active_sale_cannot_be_sold_again(self):
        first = self.sell(unit=self.flat, sale_type="unit", buyer_name="First Buyer")
        before = self.snapshot()
        with self.assertRaises(services.UnitOccupied) as caught:
            self.sell(unit=self.flat, sale_type="unit", buyer_name="Second Buyer")
        self.assertEqual(caught.exception.sale.pk, first.pk)
        self.assertEqual(caught.exception.code, "unit_occupied")
        self.assertIn("First Buyer", str(caught.exception))
        self.assertIn("APT-1", str(caught.exception))
        self.assert_nothing_written(before)                                      # not even the second buyer

    def test_a_sold_package_cannot_be_sold_again_as_a_package(self):
        self.sell(unit=self.house, sale_type="package")
        with self.assertRaises(services.UnitOccupied):
            self.sell(unit=self.house, sale_type="package", buyer_name="Second Buyer")
        self.assertEqual(Sale.objects.filter(status="active").count(), 1)

    def test_a_cancelled_sale_frees_the_unit(self):
        first = self.sell(unit=self.flat, sale_type="unit")
        services.cancel_sale(first, self.mgr, "changed mind")
        second = self.sell(unit=self.flat, sale_type="unit", buyer_name="Second")
        self.assertEqual(Sale.objects.filter(unit=self.flat).count(), 2)
        self.assertEqual(Sale.objects.filter(unit=self.flat, status="active").get().pk, second.pk)

    def test_a_sold_plot_cannot_be_sold_again_as_land(self):
        self.sell(plot_number="A-5")
        with self.assertRaises(services.PlotOccupied):
            self.sell(plot_number="A-5", buyer_name="Second")

    def test_the_database_has_the_last_word_for_a_writer_that_skips_the_locks(self):
        """Two active sales of one unit: refused by the partial unique index even if no service is involved."""
        self.sell(unit=self.flat, sale_type="unit")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Sale.objects.create(company=self.a, unit=self.flat, buyer=Buyer.objects.create(company=self.a, full_name="Z"),
                                price=1, sale_date=self.today)


class HistoryRuleTests(UnitSaleBase):
    """Any sale history, cancelled included, keeps a house from being linked to a plot; the new sales respect it."""

    def test_a_cancelled_plot_sale_still_stops_a_house_being_linked_to_the_plot(self):
        sale = self.sell(plot_number="A-5")
        services.cancel_sale(sale, self.mgr, "cancelled")
        with self.assertRaises(ui.LinkRefused) as caught:
            ui.set_underlying_plot(self.free_house, self.mgr, plot=self.plot)
        self.assertIn("sales history", str(caught.exception))

    def test_a_unit_sale_stops_the_house_changing_its_link_even_after_it_is_cancelled(self):
        sale = self.sell(unit=self.free_house, sale_type="unit")
        with self.assertRaises(ui.LinkRefused):
            ui.set_underlying_plot(self.free_house, self.mgr, plot=self.plot)
        services.cancel_sale(sale, self.mgr, "cancelled")
        self.assertTrue(unit_has_sales(self.free_house))
        with self.assertRaises(ui.LinkRefused):
            ui.set_underlying_plot(self.free_house, self.mgr, plot=self.plot)

    def test_a_package_stops_the_link_being_cleared_even_after_it_is_cancelled(self):
        sale = self.sell(unit=self.house, sale_type="package")
        services.cancel_sale(sale, self.mgr, "cancelled")
        with self.assertRaises(ui.LinkRefused):
            ui.clear_underlying_plot(self.house, self.mgr, reason="try")
        self.assertEqual(PropertyUnit.objects.get(pk=self.house.pk).underlying_plot_id, self.house_plot.pk)

    def test_a_unit_that_has_had_a_sale_cannot_be_removed(self):
        sale = self.sell(unit=self.flat, sale_type="unit")
        services.cancel_sale(sale, self.mgr, "cancelled")
        with self.assertRaises(inv.RemovalBlocked):
            ui.remove_unit(self.flat, self.mgr, reason="mistake")


# ------------------------------------------------------------------------------------------------- atomicity
class AtomicityTests(UnitSaleBase):
    def test_a_failure_after_the_sale_is_written_rolls_back_everything(self):
        before = self.snapshot()
        with mock.patch.object(services, "generate_obligations", side_effect=RuntimeError("boom")), \
                self.assertRaises(RuntimeError):
            self.sell(unit=self.flat, sale_type="unit", amount_paid="100")
        self.assert_nothing_written(before)

    def test_a_refused_document_rolls_back_the_unit_sale_and_its_buyer(self):
        good = catalogue.create_document_type(self.a, self.mgr, name="Survey Plan Doc")
        bad = catalogue.create_document_type(self.a, self.mgr, name="Receipt Doc")
        catalogue.set_document_type_active(bad, self.mgr, False)
        for unit, kind in ((self.flat, "unit"), (self.house, "package")):
            with self.subTest(kind):
                before = self.snapshot()
                with self.assertRaises(docs.SaleDocumentsError) as caught:
                    docs.add_sale_with_documents(
                        self.a, self.mgr, [{"document_type": good, "state": "owed"},
                                           {"document_type": bad, "state": "owed"}],
                        unit=unit, sale_type=kind, estate=self.estate, amount_paid="100", price="1000",
                        sale_date=self.today, buyer_name="Doc Buyer")
                self.assertEqual(caught.exception.index, 1)
                self.assert_nothing_written(before)                       # no sale, buyer, payment, event, document

    def test_an_occupied_unit_stops_a_sale_with_documents_too(self):
        self.sell(unit=self.flat, sale_type="unit")
        survey = catalogue.create_document_type(self.a, self.mgr, name="Survey Plan Doc")
        before = self.snapshot()
        with self.assertRaises(services.UnitOccupied):
            docs.add_sale_with_documents(
                self.a, self.mgr, [{"document_type": survey, "state": "owed"}], unit=self.flat, sale_type="unit",
                estate=self.estate, price="1000", sale_date=self.today, buyer_name="Second")
        self.assert_nothing_written(before)

    def test_an_unexplained_integrity_error_is_raised_unchanged(self):
        error = IntegrityError("boom")
        before = self.snapshot()
        with mock.patch.object(Sale, "save", side_effect=error), self.assertRaises(IntegrityError) as caught:
            self.sell(unit=self.flat, sale_type="unit")
        self.assertIs(caught.exception, error)
        self.assert_nothing_written(before)


# ------------------------------------------------------------------- database refusals become domain errors
class IntegrityTranslationTests(UnitSaleBase):
    """The locks and checks make these refusals unreachable through the services, so each is produced the hard way: by
    a real write that skips them, and the real IntegrityError is handed to the translator, OUTSIDE the failed block,
    exactly as create_sale does. Everything the translator cannot explain stays an IntegrityError (see above)."""

    def failing_insert(self, **fields):
        buyer = Buyer.objects.create(company=self.a, full_name="Direct Writer")
        values = dict(company=self.a, buyer=buyer, price=1, sale_date=self.today)
        values.update(fields)
        with self.assertRaises(IntegrityError) as caught, transaction.atomic():
            Sale.objects.create(**values)
        return caught.exception

    def test_a_second_active_sale_of_a_unit_becomes_unit_occupied(self):
        first = self.sell(unit=self.flat, sale_type="unit")
        exc = self.failing_insert(unit=self.flat)
        translated = services._translate_sale_integrity_error(exc, plot=None, unit=self.flat)
        self.assertIsInstance(translated, services.UnitOccupied)
        self.assertEqual(translated.sale.pk, first.pk)

    def test_a_second_active_sale_of_a_package_names_the_unit(self):
        first = self.sell(unit=self.house, sale_type="package")
        exc = self.failing_insert(unit=self.house, plot=self.house_plot)
        translated = services._translate_sale_integrity_error(exc, plot=self.house_plot, unit=self.house)
        self.assertIsInstance(translated, services.UnitOccupied)
        self.assertEqual(translated.sale.pk, first.pk)

    def test_a_linked_house_sold_without_its_plot_becomes_unit_changed(self):
        exc = self.failing_insert(unit=self.house)                                 # composite foreign key
        translated = services._translate_sale_integrity_error(exc, plot=None, unit=self.house)
        self.assertIsInstance(translated, services.UnitChanged)
        self.assertFalse(translated.removed)

    def test_a_plot_sold_alone_under_a_linked_house_becomes_a_linked_house_conflict(self):
        exc = self.failing_insert(plot=self.house_plot)                            # trigger tracker_sale_guard
        translated = services._translate_sale_integrity_error(exc, plot=self.house_plot, unit=None)
        self.assertIsInstance(translated, services.SaleInventoryConflict)
        self.assertEqual(translated.code, "plot_has_linked_house")

    def test_an_occupied_plot_alone_is_not_translated_here(self):
        self.sell(plot_number="A-5")
        exc = self.failing_insert(plot=self.plot)
        self.assertIsNone(services._translate_sale_integrity_error(exc, plot=self.plot, unit=None))

    def test_something_the_translator_cannot_explain_is_not_relabelled(self):
        exc = self.failing_insert(unit=self.flat, amount_paid=-5)                  # a named CHECK, nothing to do with units
        self.assertIsNone(services._translate_sale_integrity_error(exc, plot=None, unit=self.flat))

    def test_create_sale_turns_a_skipped_check_into_the_domain_error(self):
        """Wiring: if the locked checks let something through, the INSERT's refusal still ends as a domain error."""
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        cases = (
            ("linked house without its plot", (None, self.house), services.UnitChanged),
            ("linked plot alone", (self.house_plot, None), services.SaleInventoryConflict),
        )
        for label, (plot, unit), expected in cases:
            with self.subTest(label), mock.patch.object(services, "_lock_inventory_for_sale", return_value=(plot, unit)):
                with self.assertRaises(expected):
                    services.create_sale(self.a, plot, buyer, 1000, self.today, actor=self.mgr, unit=unit)
        self.assertFalse(Sale.objects.exists())
        taken = self.sell(unit=self.flat, sale_type="unit")
        with mock.patch.object(services, "_lock_inventory_for_sale", return_value=(None, self.flat)):
            with self.assertRaises(services.UnitOccupied) as caught:
                services.create_sale(self.a, None, buyer, 1000, self.today, actor=self.mgr, unit=self.flat)
        self.assertEqual(caught.exception.sale.pk, taken.pk)


# --------------------------------------------------------------------------------------------------- locking
class LockedChecksTests(UnitSaleBase):
    """The exact checks under the locks, driven deterministically with a stale instance."""

    def test_a_removed_unit_is_unit_changed_not_an_integrity_error(self):
        stale = PropertyUnit.objects.get(pk=self.flat.pk)
        PropertyUnit.objects.filter(pk=self.flat.pk).delete()
        before = self.snapshot()
        with self.assertRaises(services.UnitChanged) as caught:
            self.sell(unit=stale, sale_type="unit", estate=self.estate)
        self.assertTrue(caught.exception.removed)
        self.assertEqual(caught.exception.code, "unit_changed")
        self.assert_nothing_written(before)

    def test_a_house_linked_since_it_was_read_is_refused_with_the_clear_answer(self):
        stale = PropertyUnit.objects.get(pk=self.free_house.pk)          # read while NOT linked
        plot = inv.register_plot(self.a, self.mgr, estate=self.estate, plot_number="L-1")
        ui.set_underlying_plot(self.free_house, self.mgr, plot=plot)
        with self.assertRaises(services.SaleInventoryConflict) as caught:
            self.sell(unit=stale, sale_type="unit", estate=self.estate)
        self.assertEqual(caught.exception.code, "house_requires_plot")

    def test_the_plot_of_a_package_is_the_one_read_now_not_the_stale_instance(self):
        stale = PropertyUnit.objects.get(pk=self.house.pk)
        sale = self.sell(unit=stale, sale_type="package", estate=self.estate)
        self.assertEqual(sale.plot_id, self.house_plot.pk)

    def test_a_plot_renamed_while_a_package_was_prepared_is_plot_changed(self):
        stale_plot = Plot.objects.get(pk=self.house_plot.pk)
        inv.rename_plot(self.house_plot, self.mgr, plot_number="H-1-NEW", reason="renumbered")
        buyer = Buyer.objects.create(company=self.a, full_name="Ada Obi")
        with self.assertRaises(services.PlotChanged):
            services.create_sale(self.a, stale_plot, buyer, 1000, self.today, actor=self.mgr,
                                 unit=PropertyUnit.objects.get(pk=self.house.pk))
        self.assertFalse(Sale.objects.exists())

    def test_the_unit_row_is_locked_before_the_sale_is_written(self):
        """A plot-less sale locks the unit only; a package locks the plot and then the unit (never the reverse)."""
        order = []
        real_plot, real_unit = services._lock_plot_for_sale, PropertyUnit.objects.select_for_update

        def plot_spy(*args, **kwargs):
            order.append("plot")
            return real_plot(*args, **kwargs)

        def unit_spy(*args, **kwargs):
            order.append("unit")
            return real_unit(*args, **kwargs)

        with mock.patch.object(services, "_lock_plot_for_sale", side_effect=plot_spy), \
                mock.patch.object(PropertyUnit.objects, "select_for_update", side_effect=unit_spy):
            self.sell(unit=self.house, sale_type="package")
            self.sell(unit=self.flat, sale_type="unit")
        self.assertEqual(order, ["plot", "unit", "unit"])
