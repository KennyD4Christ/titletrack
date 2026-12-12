"""The API readers for sales that hold a UNIT (Phase 3B): the Sales Desk, the obligations, the sale documents, the
reference sales list and the dashboard report by estate.

Sales of units are built as plain valid rows (tracker/unit_sale_support.py); the service that creates them is a later
milestone. Three promises are tested for every reader:
  1. the response keys are EXACTLY those of a plot sale (the contract tests and the frontend fixtures are unchanged);
  2. a unit-only sale never raises and never silently drops out: its plot fields are null, its estate is its unit's;
  3. the query count does not grow with the number of unit sales (no N+1 from the extra joins)."""
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from api.tests.test_obligations import ObligationApiBase
from api.tests.test_sale_documents_api import ROW_KEYS as DOCUMENT_ROW_KEYS
from tracker import document_services as catalogue
from tracker import inventory_services as inv
from tracker import sale_document_services as docs
from tracker import services
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Obligation, Sale
from tracker.unit_sale_support import make_unit_sale


class UnitSaleApiBase(ObligationApiBase):
    def setUp(self):
        super().setUp()
        buyer = lambda name: Buyer.objects.create(company=self.a, full_name=name)               # noqa: E731
        self.flat = ui.register_unit(self.a, self.manager, estate=self.estate, category="apartment", identifier="APT-1")
        self.us1 = make_unit_sale(self.a, self.flat, buyer=buyer("Dayo Unit"), paid=1000, sold_ago=40)      # fully paid
        self.shop = ui.register_unit(self.a, self.manager, estate=self.estate2, category="shop", identifier="SHOP-1")
        self.us2 = make_unit_sale(self.a, self.shop, buyer=buyer("Efe Shop"), paid=0, sold_ago=5)
        self.house_plot = inv.register_plot(self.a, self.manager, estate=self.estate2, plot_number="PK-1")
        self.house = ui.register_unit(self.a, self.manager, estate=self.estate2, category="detached_house",
                                      identifier="HSE-1", underlying_plot=self.house_plot)
        self.package = make_unit_sale(self.a, self.house, plot=self.house_plot, buyer=buyer("Femi Package"), paid=400)

    def call(self, name, pk=None, params=None, user=None):
        self.client.force_authenticate(user or self.manager)
        return self.client.get(reverse(name, args=[pk] if pk else None), {"page_size": 200, **(params or {})})

    def post(self, name, pk, payload=None, user=None):
        self.client.force_authenticate(user or self.manager)
        return self.client.post(reverse(name, args=[pk]), payload or {}, format="json")

    def rows(self, name, params=None, user=None):
        response = self.call(name, params=params, user=user)
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return {row["id"]: row for row in response.data["results"]}

    def query_count(self, name, params=None):
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.call(name, params=params).status_code, 200)
        return len(queries)

    def more_unit_sales(self, n=3):
        for i in range(n):
            unit = ui.register_unit(self.a, self.manager, estate=self.estate, category="apartment", identifier=f"X-{i}")
            make_unit_sale(self.a, unit, paid=1000 if i % 2 else 0)


# --------------------------------------------------------------------------------------------------- Sales Desk
class SalesDeskUnitSaleTests(UnitSaleApiBase):
    def test_a_unit_only_a_package_and_a_plot_sale_have_exactly_the_same_keys(self):
        rows = self.rows("sales-desk-list")
        keys = set(rows[self.s1.pk])
        for sale in (self.us1, self.us2, self.package):
            self.assertEqual(set(rows[sale.pk]), keys, sale.pk)
        detail = {pk: set(self.call("sales-desk-detail", pk).data) for pk in (self.s1.pk, self.us1.pk, self.package.pk)}
        self.assertEqual(len({frozenset(v) for v in detail.values()}), 1)

    def test_the_plot_fields_are_null_for_a_unit_only_sale_and_the_estate_comes_from_its_unit(self):
        rows = self.rows("sales-desk-list")
        unit_row, package_row, plot_row = rows[self.us1.pk], rows[self.package.pk], rows[self.s1.pk]
        self.assertEqual((unit_row["plot"], unit_row["plot_number"]), (None, None))
        self.assertEqual((unit_row["estate"], unit_row["estate_name"]), (self.estate.pk, "Green Valley"))
        self.assertEqual((rows[self.us2.pk]["estate"], rows[self.us2.pk]["estate_name"]), (self.estate2.pk, "Royal Gardens"))
        self.assertEqual((package_row["plot"], package_row["plot_number"]), (self.house_plot.pk, "PK-1"))
        self.assertEqual((package_row["estate"], package_row["estate_name"]), (self.estate2.pk, "Royal Gardens"))
        self.assertEqual((plot_row["plot_number"], plot_row["estate_name"]), ("A-1", "Green Valley"))
        self.assertEqual(unit_row["buyer_name"], "Dayo Unit")

    def test_the_estate_filter_keeps_unit_only_sales_of_that_estate_once_each(self):
        green = self.rows("sales-desk-list", {"estate": self.estate.pk})
        royal = self.rows("sales-desk-list", {"estate": self.estate2.pk})
        self.assertEqual(set(green), {self.s1.pk, self.s2.pk, self.us1.pk})
        self.assertEqual(set(royal), {self.s3.pk, self.us2.pk, self.package.pk})
        self.assertEqual(len(self.call("sales-desk-list", params={"estate": self.estate2.pk}).data["results"]), 3)

    def test_search_finds_a_sale_by_its_unit_identifier_as_well_as_its_plot_number_and_buyer(self):
        found = lambda q: set(self.rows("sales-desk-list", {"q": q}))                          # noqa: E731
        self.assertEqual(found("apt-1"), {self.us1.pk})
        self.assertEqual(found("SHOP"), {self.us2.pk})
        self.assertEqual(found("hse-1"), {self.package.pk})
        self.assertEqual(found("PK-1"), {self.package.pk})
        self.assertEqual(found("A-1"), {self.s1.pk})
        self.assertEqual(found("Bayo"), {self.s2.pk})

    def test_the_query_count_does_not_grow_with_the_number_of_unit_sales(self):
        before = self.query_count("sales-desk-list")
        self.more_unit_sales(4)
        self.assertEqual(self.query_count("sales-desk-list"), before)

    def test_the_detail_of_a_unit_only_sale_lists_its_obligations(self):
        data = self.call("sales-desk-detail", self.us1.pk).data
        self.assertEqual(data["plot_number"], None)
        self.assertEqual(data["estate_name"], "Green Valley")
        self.assertGreaterEqual(len(data["obligations"]), 1)

    # ---- reinstatement as the API offers it
    def cancel(self, sale):
        response = self.post("sales-desk-cancel", sale.pk, {"reason": "Buyer defaulted"})
        self.assertEqual(response.status_code, 200, response.data)

    def can_reinstate(self, sale):
        return self.call("sales-desk-detail", sale.pk).data["can"]["reinstate"]

    def test_a_cancelled_unit_only_sale_can_be_reinstated_even_while_other_unit_sales_are_active(self):
        """The old check asked for active sales on `plot IS NULL`, so any other active unit-only sale blocked it."""
        self.cancel(self.us2)
        self.assertEqual(Sale.objects.filter(status="active", plot__isnull=True).count(), 1, "us1 is active")
        self.assertTrue(self.can_reinstate(self.us2))
        response = self.post("sales-desk-reinstate", self.us2.pk, {"note": "mistake"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Sale.objects.get(pk=self.us2.pk).status, "active")

    def test_reinstatement_is_not_offered_and_is_refused_once_the_unit_was_sold_again(self):
        self.cancel(self.us2)
        again = make_unit_sale(self.a, self.shop, obligations=False)
        self.assertFalse(self.can_reinstate(self.us2))
        response = self.post("sales-desk-reinstate", self.us2.pk, {})
        self.assertEqual(response.status_code, 409)
        self.assertIn("unit has been sold again", response.data["detail"])
        self.assertEqual(Sale.objects.get(pk=self.us2.pk).status, "cancelled")
        self.cancel(again)
        self.assertTrue(self.can_reinstate(self.us2))
        self.assertEqual(self.post("sales-desk-reinstate", self.us2.pk, {}).status_code, 200)

    def test_the_plot_sale_flag_and_message_are_unchanged(self):
        self.cancel(self.s2)
        self.assertTrue(self.can_reinstate(self.s2))
        buyer = Buyer.objects.create(company=self.a, full_name="Second Buyer")
        second = services.create_sale(self.a, self.s2.plot, buyer, 1000, self.today, 0)
        self.assertFalse(self.can_reinstate(self.s2))
        response = self.post("sales-desk-reinstate", self.s2.pk, {})
        self.assertEqual(response.status_code, 409)
        self.assertIn("plot has been sold again", response.data["detail"])
        self.assertIsNotNone(second)


# -------------------------------------------------------------------------------------------------- obligations
class ObligationsUnitSaleTests(UnitSaleApiBase):
    def of(self, sale):
        return Obligation.objects.filter(sale=sale)

    def test_obligations_of_a_unit_only_sale_have_the_same_keys_and_null_plot_fields(self):
        rows = self.rows("obligation-list")
        keys = set(rows[self.deed1.pk])
        unit_ids = set(self.of(self.us1).values_list("pk", flat=True)) | set(self.of(self.us2).values_list("pk", flat=True))
        self.assertTrue(unit_ids and unit_ids <= set(rows), "none of them drops out of the list")
        for pk in unit_ids:
            self.assertEqual(set(rows[pk]), keys)
            self.assertIsNone(rows[pk]["plot_number"])
        one = rows[self.of(self.us1).first().pk]
        self.assertEqual((one["estate"], one["estate_name"]), (self.estate.pk, "Green Valley"))
        package = rows[self.of(self.package).first().pk]
        self.assertEqual((package["plot_number"], package["estate_name"]), ("PK-1", "Royal Gardens"))

    def test_the_estate_filter_and_the_search_reach_unit_only_sales(self):
        in_royal = self.ids({"estate": self.estate2.pk})
        self.assertTrue(set(self.of(self.us2).values_list("pk", flat=True)) <= in_royal)
        self.assertFalse(set(self.of(self.us1).values_list("pk", flat=True)) & in_royal)
        by_identifier = self.ids({"q": "apt-1"})
        self.assertEqual(by_identifier, set(self.of(self.us1).values_list("pk", flat=True)))
        self.assertEqual(self.ids({"q": "PK-1"}), set(self.of(self.package).values_list("pk", flat=True)))

    def test_the_detail_of_a_unit_sales_obligation_works(self):
        obligation = self.of(self.us1).first()
        response = self.call("obligation-detail", obligation.pk)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data["plot_number"])
        self.assertEqual(response.data["estate_name"], "Green Valley")

    def test_the_query_count_does_not_grow_with_the_number_of_unit_sales(self):
        before = self.query_count("obligation-list")
        self.more_unit_sales(4)
        self.assertEqual(self.query_count("obligation-list"), before)

    def test_my_queue_reads_a_unit_sales_obligations_too(self):
        obligation = self.of(self.us1).first()
        Obligation.objects.filter(pk=obligation.pk).update(owner=self.manager)
        response = self.call("my-queue")
        self.assertEqual(response.status_code, 200, response.data)
        listed = {r["id"]: r for key, group in response.data.items() if key != "counts" for r in group}
        self.assertIn(obligation.pk, listed)
        self.assertEqual((listed[obligation.pk]["plot_number"], listed[obligation.pk]["estate_name"]),
                         (None, "Green Valley"))


# --------------------------------------------------------------------------------------------- sale documents
class SaleDocumentsUnitSaleTests(UnitSaleApiBase):
    def add(self, sale, name="Survey Plan"):
        entry = catalogue.create_document_type(self.a, self.manager, name=name)
        return docs.add_document(sale, self.manager, entry, "owed")

    def test_a_unit_sales_document_has_the_same_keys_and_a_null_plot_number(self):
        unit_doc = self.add(self.us1)
        package_doc = self.add(self.package, "Deed of Assignment")
        rows = self.rows("sale-document-list")
        self.assertEqual(set(rows[unit_doc.pk]), DOCUMENT_ROW_KEYS)
        self.assertEqual(set(rows[package_doc.pk]), DOCUMENT_ROW_KEYS)
        self.assertEqual((rows[unit_doc.pk]["plot_number"], rows[unit_doc.pk]["estate_name"]), (None, "Green Valley"))
        self.assertEqual((rows[package_doc.pk]["plot_number"], rows[package_doc.pk]["estate_name"]),
                         ("PK-1", "Royal Gardens"))

    def test_the_detail_works_and_the_query_count_does_not_grow(self):
        doc = self.add(self.us1)
        self.assertEqual(self.call("sale-document-detail", doc.pk).status_code, 200)
        before = self.query_count("sale-document-list")
        for i in range(3):
            unit = ui.register_unit(self.a, self.manager, estate=self.estate, category="shop", identifier=f"D-{i}")
            self.add(make_unit_sale(self.a, unit, obligations=False), f"Doc {i}")
        self.assertEqual(self.query_count("sale-document-list"), before)


# ------------------------------------------------------------------------------- reference sales and dashboard
class ReferenceAndDashboardUnitSaleTests(UnitSaleApiBase):
    def test_the_reference_sales_list_keeps_its_plot_estate_parameter_and_includes_unit_sales(self):
        rows = self.rows("sale-list", {"plot__estate": self.estate2.pk})
        self.assertEqual(set(rows), {self.s3.pk, self.us2.pk, self.package.pk})
        self.assertIsNone(rows[self.us2.pk]["plot"])
        self.assertEqual(set(rows[self.us2.pk]), set(rows[self.s3.pk]))
        self.assertEqual(set(self.rows("sale-list", {"status": "active"})), set(Sale.objects.filter(company=self.a, status="active").values_list("pk", flat=True)))

    def test_the_dashboard_report_by_estate_counts_unit_sales_in_their_own_estate(self):
        self.client.force_authenticate(self.manager)
        response = self.client.get(reverse("dashboard-by-estate"))
        self.assertEqual(response.status_code, 200, response.data)
        rows = response.data["results"] if isinstance(response.data, dict) and "results" in response.data else response.data
        by_name = {r["estate"]: r for r in rows}
        self.assertEqual(set(by_name), {"Green Valley", "Royal Gardens"})
        self.assertNotIn(None, {r["estate_id"] for r in rows})
        self.assertEqual(by_name["Green Valley"]["sales"], 3)       # two plot sales and one unit-only sale
        self.assertEqual(by_name["Royal Gardens"]["sales"], 3)      # a plot sale, a unit-only sale and a package
