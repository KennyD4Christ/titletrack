"""Phase 4C-1: the five flat fields that say WHAT a sale sells, and the Sales desk `sale_kind` filter.

  sale_kind, unit, unit_identifier, unit_category, unit_category_label

Promises tested here, for plot-only, unit-only and package sales, on every reader that describes a sale:
  1. the fields are right (and `plot_number` is exactly what it always was: null for a unit-only sale);
  2. they are always present and not gated: a unit sale stays readable with PROPERTY_UNITS_ENABLED off;
  3. a cancelled sale keeps them;
  4. the filter uses the backend's own kinds, agrees with the serialized `sale_kind`, and changes no other filter.
"""
import json

from django.test import override_settings
from django.urls import reverse

from api.serializers.sale_inventory import SALE_INVENTORY_FIELDS
from api.tests.test_sales_desk_contract import FIXTURES, key_tree
from api.tests.test_unit_sale_api import UnitSaleApiBase
from tracker import document_services as catalogue
from tracker import sale_document_services as docs
from tracker import sale_inventory, services
from tracker.models import Obligation, Sale, SaleDocument

PLOT_ONLY = {"sale_kind": "plot", "unit": None, "unit_identifier": None, "unit_category": None,
             "unit_category_label": None}


class InventoryBase(UnitSaleApiBase):
    def unit_fields(self, unit, kind):
        return {"sale_kind": kind, "unit": unit.pk, "unit_identifier": unit.identifier,
                "unit_category": unit.category, "unit_category_label": {"apartment": "Apartment", "shop": "Shop",
                                                                         "detached_house": "Detached house"}[unit.category]}

    def expected(self):
        """sale -> the five fields it must show."""
        return {
            self.s1: PLOT_ONLY, self.s2: PLOT_ONLY, self.s3: PLOT_ONLY,
            self.us1: self.unit_fields(self.flat, "unit"),
            self.us2: self.unit_fields(self.shop, "unit"),
            self.package: self.unit_fields(self.house, "package"),
        }

    def assert_fields(self, row, want, label=""):
        self.assertEqual({k: row[k] for k in SALE_INVENTORY_FIELDS}, want, label)

    def cancel(self, sale):
        response = self.post("sales-desk-cancel", sale.pk, {"reason": "Buyer defaulted"})
        self.assertEqual(response.status_code, 200, response.data)


class KindHelpersTests(InventoryBase):
    def test_the_kinds_are_the_services_sale_types(self):
        self.assertEqual(sale_inventory.KINDS, services.SALE_TYPES)
        self.assertEqual((sale_inventory.KIND_PLOT, sale_inventory.KIND_UNIT, sale_inventory.KIND_PACKAGE),
                         (services.SALE_PLOT, services.SALE_UNIT, services.SALE_PACKAGE))

    def test_of_kind_agrees_with_kind_of_for_every_sale(self):
        for kind in sale_inventory.KINDS:
            by_query = set(Sale.objects.filter(sale_inventory.of_kind(kind)).values_list("pk", flat=True))
            by_python = {s.pk for s in Sale.objects.all() if sale_inventory.kind_of(s) == kind}
            self.assertEqual(by_query, by_python, kind)
        self.assertEqual(Sale.objects.filter(sale_inventory.of_kind("package")).count(), 1)

    def test_of_kind_rejects_an_unknown_kind(self):
        with self.assertRaises(ValueError):
            sale_inventory.of_kind("land")

    def test_the_category_label_is_the_backends_own_and_unknown_codes_pass_through(self):
        self.assertEqual(sale_inventory.category_label_of("detached_house"), "Detached house")
        self.assertEqual(sale_inventory.category_label_of("semi_detached_house"), "Semi-detached house")
        self.assertEqual(sale_inventory.category_label_of("castle"), "castle")
        self.assertIsNone(sale_inventory.category_label_of(None))


class SalesDeskFieldsTests(InventoryBase):
    def test_list_and_detail_show_the_right_fields_for_each_kind(self):
        rows = self.rows("sales-desk-list")
        for sale, want in self.expected().items():
            self.assert_fields(rows[sale.pk], want, f"list {sale.pk}")
            self.assert_fields(self.call("sales-desk-detail", sale.pk).data, want, f"detail {sale.pk}")

    def test_plot_number_is_unchanged_and_a_package_carries_both_references(self):
        rows = self.rows("sales-desk-list")
        self.assertEqual(rows[self.s1.pk]["plot_number"], "A-1")
        self.assertIsNone(rows[self.us1.pk]["plot_number"])
        self.assertEqual(rows[self.package.pk]["plot_number"], "PK-1")
        self.assertEqual(rows[self.package.pk]["plot"], self.house_plot.pk)
        self.assertEqual(rows[self.package.pk]["unit"], self.house.pk)
        self.assertEqual(rows[self.package.pk]["unit_identifier"], "HSE-1")

    def test_the_fields_are_always_present_whatever_the_feature_gate(self):
        for enabled in (False, True):
            with override_settings(PROPERTY_UNITS_ENABLED=enabled):
                rows = self.rows("sales-desk-list")
                for sale, want in self.expected().items():
                    self.assert_fields(rows[sale.pk], want, f"gate {enabled} sale {sale.pk}")

    def test_a_cancelled_sale_keeps_its_fields(self):
        self.cancel(self.us2)
        self.cancel(self.package)
        self.cancel(self.s2)
        rows = self.rows("sales-desk-list")
        for sale in (self.us2, self.package, self.s2):
            self.assertEqual(rows[sale.pk]["status"], "cancelled")
            self.assert_fields(rows[sale.pk], self.expected()[sale], f"cancelled {sale.pk}")
        self.assert_fields(self.call("sales-desk-detail", self.package.pk).data, self.expected()[self.package])

    def test_the_query_count_does_not_grow_with_package_and_unit_sales(self):
        before = self.query_count("sales-desk-list")
        self.more_unit_sales(3)
        self.assertEqual(self.query_count("sales-desk-list"), before)


class SaleKindFilterTests(InventoryBase):
    def ids(self, **params):
        return set(self.rows("sales-desk-list", params))

    def test_each_kind_returns_exactly_its_sales(self):
        self.assertEqual(self.ids(sale_kind="plot"), {self.s1.pk, self.s2.pk, self.s3.pk})
        self.assertEqual(self.ids(sale_kind="unit"), {self.us1.pk, self.us2.pk})
        self.assertEqual(self.ids(sale_kind="package"), {self.package.pk})

    def test_the_filter_agrees_with_the_serialized_sale_kind(self):
        for kind in sale_inventory.KINDS:
            rows = self.rows("sales-desk-list", {"sale_kind": kind})
            self.assertTrue(rows)
            self.assertEqual({r["sale_kind"] for r in rows.values()}, {kind})

    def test_no_filter_still_returns_every_sale_and_the_other_filters_still_work_with_it(self):
        self.assertEqual(self.ids(), {s.pk for s in Sale.objects.filter(company=self.a)})
        self.assertEqual(self.ids(sale_kind="unit", estate=self.estate.pk), {self.us1.pk})
        self.assertEqual(self.ids(sale_kind="unit", estate=self.estate2.pk), {self.us2.pk})
        self.assertEqual(self.ids(sale_kind="plot", estate=self.estate2.pk), {self.s3.pk})
        self.assertEqual(self.ids(sale_kind="unit", fully_paid="true"), {self.us1.pk})
        self.assertEqual(self.ids(sale_kind="package", q="Femi"), {self.package.pk})
        self.assertEqual(self.ids(sale_kind="package", q="Bayo"), set())

    def test_a_cancelled_sale_is_still_found_by_its_kind_and_status_filters_it(self):
        self.cancel(self.package)
        self.assertEqual(self.ids(sale_kind="package"), {self.package.pk})
        self.assertEqual(self.ids(sale_kind="package", status="active"), set())
        self.assertEqual(self.ids(sale_kind="package", status="cancelled"), {self.package.pk})

    def test_an_invented_value_is_a_400_and_nothing_else_changes(self):
        self.client.force_authenticate(self.manager)
        response = self.client.get(reverse("sales-desk-list"), {"sale_kind": "land"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("sale_kind", response.data)

    def test_the_filter_is_not_gated_and_only_roles_that_can_read_the_sales_desk_may_use_it(self):
        with override_settings(PROPERTY_UNITS_ENABLED=False):
            self.assertEqual(self.ids(sale_kind="unit"), {self.us1.pk, self.us2.pk})
        for user in (self.viewer, self.staff_legal):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(reverse("sales-desk-list"), {"sale_kind": "plot"}).status_code, 403,
                             user.role)


class ObligationFieldsTests(InventoryBase):
    def of(self, sale):
        return Obligation.objects.filter(sale=sale)

    def test_list_and_detail_rows_carry_their_sales_fields(self):
        rows = self.rows("obligation-list")
        for sale, want in self.expected().items():
            obligations = self.of(sale)
            self.assertTrue(obligations)
            for obligation in obligations:
                self.assertIn(obligation.pk, rows, sale.pk)
                self.assert_fields(rows[obligation.pk], want, f"list {sale.pk}")
            detail = self.call("obligation-detail", obligations.first().pk)
            self.assertEqual(detail.status_code, 200, detail.data)
            self.assert_fields(detail.data, want, f"detail {sale.pk}")

    def test_my_queue_and_the_dashboards_oldest_cases_carry_them_too(self):
        mine = [self.of(self.us1).first(), self.of(self.package).first(), self.of(self.s2).first()]
        Obligation.objects.filter(pk__in=[o.pk for o in mine]).update(owner=self.manager)
        queue = self.call("my-queue").data
        listed = {r["id"]: r for key, group in queue.items() if key != "counts" for r in group}
        oldest = {r["id"]: r for r in self.call("dashboard-oldest", params={"limit": 50}).data}
        for obligation in mine:
            for source in (listed, oldest):
                self.assertIn(obligation.pk, source)
        for obligation in mine:
            sale = obligation.sale
            self.assert_fields(listed[obligation.pk], self.expected()[sale])
            self.assert_fields(oldest[obligation.pk], self.expected()[sale])

    def test_visible_to_every_role_that_can_read_obligations_and_not_gated(self):
        want = self.expected()[self.package]
        for user in (self.manager, self.md, self.viewer):
            for enabled in (False, True):
                with override_settings(PROPERTY_UNITS_ENABLED=enabled):
                    rows = self.rows("obligation-list", user=user)
                    obligation = self.of(self.package).first()
                    self.assert_fields(rows[obligation.pk], want, f"{user.role} gate {enabled}")

    def test_the_query_count_does_not_grow(self):
        before = self.query_count("obligation-list")
        self.more_unit_sales(3)
        self.assertEqual(self.query_count("obligation-list"), before)


class SaleDocumentFieldsTests(InventoryBase):
    def test_a_document_row_carries_its_sales_fields(self):
        entry = catalogue.create_document_type(self.a, self.manager, name="Survey Plan")
        added = {sale: docs.add_document(sale, self.manager, entry, "owed")
                 for sale in (self.s1, self.us1, self.package)}
        rows = self.rows("sale-document-list")
        for sale, document in added.items():
            self.assert_fields(rows[document.pk], self.expected()[sale], f"sale {sale.pk}")


# ------------------------------------------------------------------------------- financial correctness (4C)
class PackageFinancialRegressionTests(InventoryBase):
    """A package is ONE sale holding a house and its plot. Nothing that counts or adds money may see it twice, and
    the exposure definition (money collected on ACTIVE sales with an open obligation or an owed document) is exactly
    what it was. The oracle below is written from that definition, not from the code under test."""

    def oracle(self):
        open_ids = set(Obligation.objects.filter(
            sale__company=self.a, sale__status="active", status__in=Obligation.OPEN_STATUSES
        ).values_list("sale_id", flat=True))
        owed_ids = set(SaleDocument.objects.filter(company=self.a, state="owed").values_list("sale_id", flat=True))
        sales = list(Sale.objects.filter(company=self.a, status="active", pk__in=open_ids | owed_ids))
        return {"ids": {s.pk for s in sales}, "amount": sum(s.amount_paid for s in sales), "sales": len(sales),
                "buyers": len({s.buyer_id for s in sales})}

    def estate_rows(self):
        self.client.force_authenticate(self.manager)
        response = self.client.get(reverse("dashboard-by-estate"))
        self.assertEqual(response.status_code, 200)
        return {r["estate"]: r for r in response.data}

    def exposure_payload(self):
        self.client.force_authenticate(self.manager)
        response = self.client.get(reverse("dashboard-exposure"))
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_a_package_is_one_sale_in_the_list_the_count_and_the_estate_report(self):
        data = self.call("sales-desk-list").data
        self.assertEqual(len([r for r in data["results"] if r["sale_kind"] == "package"]), 1)
        self.assertEqual(data["count"], Sale.objects.filter(company=self.a).count())
        self.assertEqual(self.estate_rows()["Royal Gardens"]["sales"], 3)    # a plot sale, a unit sale, the package

    def test_exposure_equals_the_independent_oracle_and_counts_the_package_once(self):
        want = self.oracle()
        self.assertIn(self.package.pk, want["ids"])
        self.assertIn(self.us1.pk, want["ids"])
        listed = [s.pk for s in services.exposure_sales(self.a)]
        self.assertEqual(sorted(listed), sorted(want["ids"]))
        self.assertEqual(listed.count(self.package.pk), 1)
        figures = services.exposure(self.a)
        self.assertEqual((figures["amount"], figures["sales"], figures["buyers"]),
                         (want["amount"], want["sales"], want["buyers"]))
        payload = self.exposure_payload()
        self.assertEqual((payload["amount"], payload["sales"]), (f"{want['amount']:.2f}", want["sales"]))

    def test_the_estate_rows_add_up_to_the_exposure_total_so_nothing_is_counted_twice(self):
        rows = self.estate_rows().values()
        payload = self.exposure_payload()
        self.assertEqual(sum(r["sales"] for r in rows), payload["sales"])
        self.assertEqual(f"{sum(float(r['amount']) for r in rows):.2f}", payload["amount"])
        royal = self.estate_rows()["Royal Gardens"]
        self.assertEqual(float(royal["amount"]), float(self.s3.amount_paid + self.us2.amount_paid
                                                       + self.package.amount_paid))

    def test_unit_only_and_package_sales_are_in_the_estate_and_obligation_views(self):
        in_royal = set(self.rows("obligation-list", {"estate": self.estate2.pk}))
        for sale in (self.us2, self.package, self.s3):
            self.assertTrue({o.pk for o in Obligation.objects.filter(sale=sale)} <= in_royal, sale.pk)
        self.assertFalse({o.pk for o in Obligation.objects.filter(sale=self.us1)} & in_royal)
        self.assertEqual(set(self.rows("sales-desk-list", {"estate": self.estate2.pk})),
                         {self.s3.pk, self.us2.pk, self.package.pk})

    def test_cancelled_sales_leave_exposure_and_open_obligations_but_stay_in_the_sales_list(self):
        before_ids = {s.pk for s in services.exposure_sales(self.a)}
        before_open = {o.pk for o in services.open_obligations(self.a)}
        before_amount = services.exposure(self.a)["amount"]
        self.cancel(self.package)
        self.cancel(self.us2)
        after_ids = {s.pk for s in services.exposure_sales(self.a)}
        self.assertEqual(before_ids - after_ids, {self.package.pk, self.us2.pk} & before_ids)
        self.assertNotIn(self.package.pk, after_ids)
        self.assertFalse({o.sale_id for o in services.open_obligations(self.a)} & {self.package.pk, self.us2.pk})
        self.assertTrue({o.pk for o in services.open_obligations(self.a)} < before_open)
        self.assertEqual(before_amount - services.exposure(self.a)["amount"],
                         self.package.amount_paid + self.us2.amount_paid)
        rows = self.rows("sales-desk-list")
        self.assertEqual((rows[self.package.pk]["status"], rows[self.us2.pk]["status"]), ("cancelled", "cancelled"))
        self.assertEqual(self.estate_rows()["Royal Gardens"]["sales"], 1)       # only the plot sale is left

    def test_plot_only_exposure_is_unchanged_whatever_unit_or_package_sales_exist(self):
        plot_ids = {self.s1.pk, self.s2.pk, self.s3.pk}
        with_units = sum(s.amount_paid for s in services.exposure_sales(self.a) if s.pk in plot_ids)
        Sale.objects.filter(pk__in=[self.us1.pk, self.us2.pk, self.package.pk]).update(status="cancelled")
        plot_only = services.exposure(self.a)
        self.assertEqual(plot_only["amount"], with_units)
        self.assertEqual({s.pk for s in services.exposure_sales(self.a)}, plot_ids & self.oracle()["ids"])

    def test_an_owed_document_alone_keeps_a_package_in_exposure_exactly_once(self):
        entry = catalogue.create_document_type(self.a, self.manager, name="Deed of Assignment")
        docs.add_document(self.package, self.manager, entry, "owed")
        Obligation.objects.filter(sale=self.package, status__in=Obligation.OPEN_STATUSES).update(
            status="completed", completed_on=self.today)
        self.assertFalse(services.open_obligations(self.a).filter(sale=self.package).exists())
        exposed = [s.pk for s in services.exposure_sales(self.a)]
        self.assertEqual(exposed.count(self.package.pk), 1)
        self.assertEqual(sorted(exposed), sorted(self.oracle()["ids"]))

    def test_a_cancelled_package_with_an_owed_document_is_not_exposure(self):
        """The owed-document half of the exposure rule must also respect the sale's status."""
        entry = catalogue.create_document_type(self.a, self.manager, name="Survey Plan")
        document = docs.add_document(self.package, self.manager, entry, "owed")
        self.assertIn(self.package.pk, {s.pk for s in services.exposure_sales(self.a)})
        self.cancel(self.package)
        SaleDocument.objects.filter(pk=document.pk).update(state="owed")        # still owed on the cancelled sale
        self.assertTrue(SaleDocument.objects.filter(sale=self.package, state="owed").exists())
        self.assertNotIn(self.package.pk, {s.pk for s in services.exposure_sales(self.a)})
        self.assertNotIn(self.package.pk, self.oracle()["ids"])
        self.assertEqual(services.exposure(self.a)["sales"], self.oracle()["sales"])


# ------------------------------------------------------------------------------ frontend fixture contract (4C)
class InventoryKindFixtureContractTests(InventoryBase):
    """The React tests of unit-only and package sales run on saved responses (frontend/src/test/fixtures/*_kinds.json,
    sale_detail_unit.json, sale_detail_package.json). Each saved row must have exactly the fields of the real API's
    row of the SAME kind, so a plot-only, a unit-only and a package example can never drift from the backend."""

    def fixture(self, name):
        path = FIXTURES / name
        if not path.exists():
            self.skipTest("frontend fixtures not present")
        return json.loads(path.read_text())

    def by_kind(self, rows):
        return {r["sale_kind"]: r for r in rows}

    def test_the_sales_list_examples_match_the_real_rows_of_each_kind(self):
        saved = self.by_kind(self.fixture("sales_list_kinds.json")["results"])
        real = self.by_kind(self.rows("sales-desk-list").values())
        self.assertEqual(set(saved), {"plot", "unit", "package"})
        for kind in saved:
            self.assertEqual(key_tree(saved[kind]), key_tree(real[kind]), kind)
        self.assertIsNone(saved["unit"]["plot_number"])
        self.assertTrue(saved["package"]["plot_number"] and saved["package"]["unit_identifier"])

    def test_the_obligation_examples_match_the_real_rows_of_each_kind(self):
        saved = self.by_kind(self.fixture("obligations_list_kinds.json")["results"])
        real = self.by_kind(self.rows("obligation-list").values())
        self.assertEqual(set(saved), {"plot", "unit", "package"})
        for kind in saved:
            self.assertEqual(key_tree(saved[kind]), key_tree(real[kind]), kind)

    def test_the_sale_detail_examples_match_the_real_detail_of_each_kind(self):
        for name, sale in (("sale_detail_unit.json", self.us1), ("sale_detail_package.json", self.package)):
            saved, real = self.fixture(name), self.call("sales-desk-detail", sale.pk).data
            self.assertEqual(saved["sale_kind"], real["sale_kind"], name)
            self.assertEqual({k: key_tree(v) for k, v in saved.items() if k in SALE_INVENTORY_FIELDS + ["plot_number"]},
                             {k: key_tree(v) for k, v in real.items() if k in SALE_INVENTORY_FIELDS + ["plot_number"]})
            self.assertEqual(set(saved), set(real), name)
