"""The Sales role (Sales role permissions expansion).

Sales runs the day-to-day sales process: it reads the Sales desk, searches and registers buyers, adds sales (price and
opening payment), records later payments and corrects a buyer's name, phone and email. It does NOT reverse payments,
cancel or reinstate sales, manage documents or inventory, see company-wide money, use the dashboard or export CSV.
These tests pin both halves, at the API (the screen hides things only as a convenience).
"""
import json
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from api import permissions
from api.management.commands.export_permissions import DEFAULT_PATH
from api.permissions import ALL_ROLES, MANAGER, MATRIX, MD, SALES, STAFF, VIEWER, can
from api.tests.test_sales_desk import DeskBase
from api.views.dashboard import DashboardViewSet
from api.views.exports import ExportsViewSet
from api.views.inventory import InventoryEstateViewSet, InventoryPlotViewSet
from api.views.reference import SaleViewSet
from api.views.reports import ReportsViewSet
from api.views.sale_documents import SaleDocumentViewSet
from api.views.sales_desk import SalesDeskViewSet
from api.views.units import InventoryUnitViewSet
from tracker import inventory_services
from tracker.models import Buyer, Payment, Sale, SaleEvent

EXPANDED = ("view_sales", "add_sale", "record_payment", "edit_buyer")
MANAGEMENT_ONLY = (
    "reverse_payment", "manage_sales", "manage_inventory", "manage_sale_documents", "issue_document",
    "manage_site_plan", "manage_users", "manage_settings", "manage_document_catalogue", "import_data", "bulk_update",
    "view_sales_financials",
)
MONEY_KEYS = {"contract_value", "collected", "balance_due", "payments_recorded", "fully_paid", "part_paid", "amount",
              "fully_paid_amount", "refunds_tracked"}


def all_keys(node):
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from all_keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from all_keys(item)


class SalesMatrixTests(SimpleTestCase):
    def test_sales_holds_exactly_the_four_agreed_actions_with_md_and_manager(self):
        for action in EXPANDED:
            self.assertEqual(MATRIX[action], {MD, MANAGER, SALES}, action)

    def test_everything_management_level_stays_with_md_and_manager(self):
        for action in MANAGEMENT_ONLY:
            self.assertEqual(MATRIX[action], {MD, MANAGER}, action)
            self.assertNotIn(SALES, MATRIX[action], action)

    def test_dashboard_and_export_do_not_include_sales(self):
        self.assertEqual(MATRIX["view_dashboard"], {MD, MANAGER, VIEWER})
        self.assertEqual(MATRIX["export"], {MD, MANAGER, VIEWER})

    def test_staff_and_viewer_gain_nothing(self):
        for action in EXPANDED:
            self.assertNotIn(STAFF, MATRIX[action], action)
            self.assertNotIn(VIEWER, MATRIX[action], action)

    def test_sales_holds_no_other_action_than_it_always_had_plus_the_four(self):
        held = {action for action, roles in MATRIX.items() if SALES in roles}
        self.assertEqual(held, {
            "view_reference", "view_home", "view_obligations", "view_plot_board", "view_site_plan", "buyer_message",
            *EXPANDED})

    def test_the_react_matrix_is_the_backend_matrix(self):
        data = json.loads(DEFAULT_PATH.read_text())
        self.assertEqual(data["roles"], sorted(ALL_ROLES))
        self.assertEqual(set(data["actions"]), set(MATRIX))
        for action, roles in MATRIX.items():
            self.assertEqual(data["actions"][action], sorted(roles), action)
        for action in EXPANDED:
            self.assertIn("sales", data["actions"][action])
        for action in MANAGEMENT_ONLY + ("view_dashboard", "export"):
            self.assertNotIn("sales", data["actions"][action], action)

    def test_every_action_of_the_endpoints_sales_may_reach_is_mapped(self):
        """A ViewSet action nobody mapped is denied (ActionPermission), so nothing hides behind an unmapped route."""
        for cls in (SalesDeskViewSet, SaleDocumentViewSet, SaleViewSet, ReportsViewSet, DashboardViewSet,
                    InventoryEstateViewSet, InventoryPlotViewSet, InventoryUnitViewSet):
            actions = {extra.__name__ for extra in cls.get_extra_actions()}
            actions |= {name for name in ("list", "retrieve", "create", "update", "partial_update", "destroy")
                        if hasattr(cls, name)}
            for name in actions:
                self.assertIn(name, cls.required_actions, f"{cls.__name__}.{name} has no permission")
                self.assertIn(cls.required_actions[name], MATRIX, f"{cls.__name__}.{name}")
        for name in {extra.__name__ for extra in ExportsViewSet.get_extra_actions()}:
            self.assertIn(name, ExportsViewSet.required_all)
            self.assertIn("export", ExportsViewSet.required_all[name])      # every export needs the export key

    def test_can_still_needs_a_company(self):
        class Nobody:
            is_authenticated, company_id, role = True, None, SALES
        self.assertFalse(can(Nobody(), "view_sales"))
        self.assertFalse(can(None, "view_sales"))


class SalesBase(DeskBase):
    def setUp(self):
        super().setUp()
        inventory_services.register_plot(self.a, self.manager, estate=self.estate, plot_number="N-2")

    def api(self, user, method, name, pk=None, payload=None, params=None, kwargs=None):
        self.client.force_authenticate(user)
        url = reverse(name, kwargs=kwargs) if kwargs else reverse(name, args=[pk] if pk is not None else None)
        if method == "get":
            return self.client.get(url, params or {})
        return getattr(self.client, method)(url, payload if payload is not None else {}, format="json")

    def money_state(self, sale):
        sale = Sale.objects.get(pk=sale.pk)
        return (sale.price, sale.amount_paid, sale.sale_date, sale.status, sale.plot_id, sale.unit_id,
                sale.buyer_id, sale.fully_paid_on, Payment.objects.filter(sale=sale).count())


class SalesDeskReadTests(SalesBase):
    def test_sales_lists_and_opens_sales_with_money_buyer_documents_and_history(self):
        ids, data = self.listing(user=self.sales)
        self.assertEqual(ids, {self.s1.pk, self.s2.pk, self.s3.pk})
        row = next(r for r in data["results"] if r["id"] == self.s2.pk)
        for key in ("buyer_name", "buyer_phone", "estate_name", "plot_number", "price", "amount_paid", "balance_due",
                    "status", "obligations_total", "obligations_open", "sale_kind"):
            self.assertIn(key, row)
        body = self.detail(self.s2, user=self.sales)
        self.assertEqual((body["price"], body["amount_paid"], body["balance_due"]), ("1000.00", "400.00", "600.00"))
        for key in ("buyer_detail", "payments", "history", "obligations"):
            self.assertIn(key, body)
        self.assertTrue(body["payments"])

    def test_the_sale_page_offers_sales_exactly_what_it_may_do(self):
        part_paid = self.detail(self.s2, user=self.sales)["can"]
        self.assertEqual(part_paid, {"record_payment": True, "reverse_payment": False, "edit_buyer": True,
                                     "cancel": False, "reinstate": False})
        fully_paid = self.detail(self.s1, user=self.sales)["can"]
        self.assertFalse(fully_paid["record_payment"])
        self.assertFalse(fully_paid["reverse_payment"])
        self.assertEqual(self.detail(self.s2, user=self.manager)["can"]["reverse_payment"], True)

    def test_sales_searches_buyers_within_its_own_company(self):
        r = self.api(self.sales, "get", "sales-desk-buyer-search", params={"q": "Ada"})
        self.assertEqual([b["full_name"] for b in r.data["results"]], ["Ada Obi"])
        r = self.api(self.sales, "get", "sales-desk-buyer-search", params={"q": "Other"})
        self.assertEqual(r.data["results"], [])                       # company B's buyer does not exist here

    def test_another_companys_sales_are_invisible_to_sales(self):
        ids, _ = self.listing(user=self.sales)
        self.assertNotIn(self.b_sale.pk, ids)
        self.assertEqual(self.api(self.sales, "get", "sales-desk-detail", self.b_sale.pk).status_code, 404)

    def test_staff_viewer_and_outsiders_still_cannot_read_the_desk(self):
        for user in (self.staff_legal, self.viewer, self.outsider):
            self.assertEqual(self.api(user, "get", "sales-desk-list").status_code, 403, user.role)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(reverse("sales-desk-list")).status_code, (401, 403))


class SalesCreatesSalesTests(SalesBase):
    def test_sales_adds_a_sale_with_price_and_an_opening_payment_and_is_recorded_as_the_actor(self):
        payload = self.new_sale_payload(amount_paid="300", paid_on=self.today.isoformat())
        r = self.api(self.sales, "post", "sales-desk-list", payload=payload)
        self.assertEqual(r.status_code, 201, r.data)
        sale = Sale.objects.get(pk=r.data["id"])
        self.assertEqual((sale.company_id, str(sale.price), str(sale.amount_paid)), (self.a.pk, "1000.00", "300.00"))
        opening = Payment.objects.get(sale=sale)
        self.assertEqual((opening.kind, opening.recorded_by_id, str(opening.amount)), ("opening", self.sales.pk, "300.00"))
        self.assertIsNotNone(opening.created_at)
        created = SaleEvent.objects.get(sale=sale, action="created")
        self.assertEqual(created.actor_id, self.sales.pk)
        self.assertIsNotNone(created.created_at)
        self.assertEqual(created.changes["price"], [None, "1000.00"])
        self.assertEqual(r.data["buyer_name"], "Ada Obi")

    def test_the_automatic_documents_are_still_created_for_a_sale_added_by_sales(self):
        r = self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload())
        self.assertEqual(r.status_code, 201, r.data)
        sale = Sale.objects.get(pk=r.data["id"])
        self.assertFalse(sale.documents_managed)
        self.assertEqual([o.obligation_type.name for o in sale.obligations.all()], ["Allocation Letter"])

    def test_sales_registers_a_new_buyer_and_may_reuse_an_existing_one(self):
        buyers = Buyer.objects.filter(company=self.a).count()
        r = self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload(
            buyer_name="Ngozi Eze", phone="0803", email="ngozi@x.test"))
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(Buyer.objects.filter(company=self.a).count(), buyers + 1)
        ada = Buyer.objects.get(company=self.a, full_name="Ada Obi")
        payload = self.new_sale_payload(plot_number="N-2")
        payload.pop("buyer_name")
        payload["buyer"] = ada.pk
        r = self.api(self.sales, "post", "sales-desk-list", payload=payload)
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(Sale.objects.get(pk=r.data["id"]).buyer_id, ada.pk)
        self.assertEqual(Buyer.objects.filter(company=self.a).count(), buyers + 1)       # nobody new

    def test_the_existing_rules_still_apply_to_sales(self):
        before = self.counts()
        self.assertEqual(self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload(price="0")).status_code, 400)
        self.assertEqual(self.api(self.sales, "post", "sales-desk-list",
                                  payload=self.new_sale_payload(amount_paid="2000")).status_code, 400)
        self.assertEqual(self.counts(), before)
        first = self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload())
        self.assertEqual(first.status_code, 201)
        again = self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload(buyer_name="Someone Else"))
        self.assertEqual(again.status_code, 409)                                         # the plot is taken

    def test_another_companys_records_cannot_be_named(self):
        b_buyer = Buyer.objects.filter(company=self.b).first()
        before = self.counts()
        payload = self.new_sale_payload()
        payload.pop("buyer_name")
        payload["buyer"] = b_buyer.pk
        self.assertEqual(self.api(self.sales, "post", "sales-desk-list", payload=payload).status_code, 400)
        b_estate = self.b_sale.plot.estate
        self.assertEqual(self.api(self.sales, "post", "sales-desk-list",
                                  payload=self.new_sale_payload(estate=b_estate.pk)).status_code, 400)
        self.assertEqual(self.counts(), before)

    def test_sales_cannot_choose_documents_and_cannot_get_around_it(self):
        before = self.counts()
        chosen = [{"document_type": 1, "state": "owed"}]
        issued = [{"document_type": 1, "state": "issued", "issued_on": self.today.isoformat()}]
        for documents in (chosen, issued, "anything", [{}]):
            r = self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload(documents=documents))
            self.assertEqual(r.status_code, 403, documents)
        for documents in (None, {}, False, 0):                    # falsy and malformed: refused by validation, nothing made
            r = self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload(documents=documents))
            self.assertEqual(r.status_code, 400, documents)
        self.assertEqual(self.counts(), before)

    def test_an_empty_document_list_is_the_default_automatic_behaviour(self):
        r = self.api(self.sales, "post", "sales-desk-list", payload=self.new_sale_payload(documents=[]))
        self.assertEqual(r.status_code, 201, r.data)
        self.assertFalse(Sale.objects.get(pk=r.data["id"]).documents_managed)

    def test_staff_and_viewer_still_cannot_add_a_sale(self):
        before = self.counts()
        for user in (self.staff_legal, self.viewer, self.outsider):
            self.assertEqual(self.api(user, "post", "sales-desk-list", payload=self.new_sale_payload()).status_code, 403)
        self.assertEqual(self.counts(), before)


class SalesPaymentTests(SalesBase):
    def test_sales_records_a_payment_and_is_recorded_as_the_actor_with_a_timestamp(self):
        r = self.pay(self.s2, "100", key="k-sales", user=self.sales, reference="TRF-9", note="Part two")
        self.assertEqual(r.status_code, 201, r.data)
        payment = Payment.objects.get(pk=r.data["payment"]["id"])
        self.assertEqual((payment.kind, payment.recorded_by_id, str(payment.amount), payment.reference),
                         ("payment", self.sales.pk, "100.00", "TRF-9"))
        self.assertIsNotNone(payment.created_at)
        self.assertEqual(str(Sale.objects.get(pk=self.s2.pk).amount_paid), "500.00")
        event = SaleEvent.objects.filter(sale=self.s2, action="payment").latest("id")
        self.assertEqual((event.actor_id, event.changes["amount_paid"]), (self.sales.pk, ["400.00", "500.00"]))
        self.assertIsNotNone(event.created_at)
        self.assertEqual(r.data["payments"][-1]["recorded_by_name"], "Sola")

    def test_the_same_request_key_records_the_payment_once(self):
        first = self.pay(self.s2, "100", key="once", user=self.sales)
        second = self.pay(self.s2, "100", key="once", user=self.sales)
        self.assertEqual((first.status_code, second.status_code, second.data["duplicate"]), (201, 200, True))
        self.assertEqual(Payment.objects.filter(sale=self.s2, idempotency_key="once").count(), 1)
        self.assertEqual(str(Sale.objects.get(pk=self.s2.pk).amount_paid), "500.00")

    def test_validation_and_state_rules_still_apply(self):
        before = self.money_state(self.s2)
        self.assertEqual(self.pay(self.s2, "700", key="over", user=self.sales).status_code, 400)      # more than the price
        self.assertEqual(self.pay(self.s2, "0", key="zero", user=self.sales).status_code, 400)
        self.assertEqual(self.pay(self.s2, "-5", key="neg", user=self.sales).status_code, 400)
        self.assertEqual(self.money_state(self.s2), before)
        self.assertEqual(self.post(self.manager, "sale-cancel", self.s2.pk, {"reason": "defaulted"}).status_code, 200)
        self.assertEqual(self.pay(self.s2, "10", key="late", user=self.sales).status_code, 409)       # cancelled

    def test_another_companys_sale_is_a_404(self):
        before = self.money_state(self.b_sale)
        self.assertEqual(self.pay(self.b_sale, "10", key="x", user=self.sales).status_code, 404)
        self.assertEqual(self.money_state(self.b_sale), before)

    def test_staff_and_viewer_still_cannot_record_a_payment(self):
        before = self.money_state(self.s2)
        for user in (self.staff_legal, self.viewer, self.outsider):
            self.assertEqual(self.pay(self.s2, "10", key=f"k-{user.pk}", user=user).status_code, 403, user.role)
        self.assertEqual(self.money_state(self.s2), before)


class SalesCannotTouchHistoryTests(SalesBase):
    def test_sales_cannot_reverse_a_payment(self):
        payment = Payment.objects.filter(sale=self.s2).first()
        before = (self.money_state(self.s2), SaleEvent.objects.count())
        r = self.api(self.sales, "post", "sales-desk-reverse-payment", payload={"reason": "mistake"},
                     kwargs={"pk": self.s2.pk, "payment_id": payment.pk})
        self.assertEqual(r.status_code, 403)
        self.assertEqual((self.money_state(self.s2), SaleEvent.objects.count()), before)
        # Management still can, and the reversal is attributed to them.
        r = self.api(self.manager, "post", "sales-desk-reverse-payment", payload={"reason": "mistake"},
                     kwargs={"pk": self.s2.pk, "payment_id": payment.pk})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(SaleEvent.objects.filter(sale=self.s2, action="payment_reversed").latest("id").actor_id,
                         self.manager.pk)

    def test_sales_cannot_cancel_or_reinstate_on_either_route(self):
        before = self.money_state(self.s2)
        self.assertEqual(self.api(self.sales, "post", "sales-desk-cancel", self.s2.pk, {"reason": "x y z"}).status_code, 403)
        self.assertEqual(self.api(self.sales, "post", "sale-cancel", self.s2.pk, {"reason": "x y z"}).status_code, 403)
        self.assertEqual(self.money_state(self.s2), before)
        self.assertEqual(self.api(self.manager, "post", "sales-desk-cancel", self.s2.pk, {"reason": "defaulted"}).status_code, 200)
        self.assertEqual(self.api(self.sales, "post", "sales-desk-reinstate", self.s2.pk).status_code, 403)
        self.assertEqual(self.api(self.sales, "post", "sale-reinstate", self.s2.pk).status_code, 403)
        self.assertEqual(Sale.objects.get(pk=self.s2.pk).status, "cancelled")

    def test_there_is_no_way_to_edit_or_delete_a_sale_or_a_payment(self):
        before = self.money_state(self.s2)
        for name in ("sales-desk-detail", "sale-detail"):
            for method in ("put", "patch", "delete", "post"):
                r = self.api(self.sales, method, name, self.s2.pk, {"price": "1", "amount_paid": "1"})
                self.assertIn(r.status_code, (403, 405), f"{name} {method}")
        for path in ("/api/payments/", f"/api/payments/{Payment.objects.first().pk}/",
                     f"/api/sales-desk/{self.s2.pk}/payments/{Payment.objects.first().pk}/"):
            self.client.force_authenticate(self.sales)
            for method in ("put", "patch", "delete"):
                self.assertIn(getattr(self.client, method)(path, {"amount": "1"}, format="json").status_code, (404, 405), path)
        self.assertEqual(self.money_state(self.s2), before)
        self.assertEqual(Payment.objects.get(pk=Payment.objects.filter(sale=self.s2).first().pk).amount, 400)

    def test_edit_buyer_changes_contact_fields_only_even_if_more_is_sent(self):
        before = self.money_state(self.s2)
        r = self.api(self.sales, "post", "sales-desk-edit-buyer", self.s2.pk, {
            "full_name": "Bayo L. Lawal", "price": "1", "amount_paid": "999", "sale_date": "2000-01-01",
            "status": "cancelled", "plot": 1, "unit": 1, "fully_paid_on": "2000-01-01", "buyer": self.s1.buyer_id})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self.money_state(self.s2), before)
        self.assertEqual(Buyer.objects.get(pk=self.s2.buyer_id).full_name, "Bayo L. Lawal")
        self.assertEqual(Sale.objects.get(pk=self.s2.pk).buyer_id, before[6])        # still the same buyer

    def test_the_two_sale_views_cannot_be_used_for_a_write_by_sales(self):
        before = self.money_state(self.s2)
        r = self.api(self.sales, "post", "sale-list", payload={"price": "1"})
        self.assertEqual(r.status_code, 405)
        self.assertEqual(self.money_state(self.s2), before)


class SalesBuyerEditAuditTests(SalesBase):
    def test_a_buyer_edit_by_sales_is_in_history_with_the_actor_time_and_fields_changed(self):
        buyer = self.s2.buyer
        events_before = SaleEvent.objects.filter(sale=self.s2).count()
        r = self.api(self.sales, "post", "sales-desk-edit-buyer", self.s2.pk,
                     {"full_name": "Bayo Lawal-Smith", "phone": "0801 000 1111", "email": "bayo@x.test"})
        self.assertEqual(r.status_code, 200, r.data)
        event = SaleEvent.objects.filter(sale=self.s2, action="buyer_edited").latest("id")
        self.assertEqual(event.actor_id, self.sales.pk)
        self.assertIsNotNone(event.created_at)
        self.assertEqual(event.changes, {"full_name": ["Bayo Lawal", "Bayo Lawal-Smith"], "phone": ["", "0801 000 1111"],
                                         "email": ["", "bayo@x.test"]})
        self.assertEqual(SaleEvent.objects.filter(sale=self.s2).count(), events_before + 1)
        buyer.refresh_from_db()
        self.assertEqual((buyer.full_name, buyer.phone, buyer.email), ("Bayo Lawal-Smith", "0801 000 1111", "bayo@x.test"))
        history = self.detail(self.s2, user=self.sales)["history"][-1]
        self.assertEqual((history["action"], history["actor_name"]), ("buyer_edited", "Sola"))
        self.assertEqual({c["field"] for c in history["changes_display"]}, {"full_name", "phone", "email"})

    def test_the_change_is_recorded_on_every_sale_of_that_buyer(self):
        payload = self.new_sale_payload(plot_number="N-2")
        payload.pop("buyer_name")
        payload["buyer"] = self.s2.buyer_id
        second = self.api(self.sales, "post", "sales-desk-list", payload=payload)
        self.assertEqual(second.status_code, 201, second.data)
        self.api(self.sales, "post", "sales-desk-edit-buyer", self.s2.pk, {"phone": "0802"})
        for sale_id in (self.s2.pk, second.data["id"]):
            event = SaleEvent.objects.filter(sale_id=sale_id, action="buyer_edited").get()
            self.assertEqual((event.actor_id, event.changes), (self.sales.pk, {"phone": ["", "0802"]}))

    def test_nothing_to_change_a_bad_email_and_another_companys_sale_are_refused(self):
        before = SaleEvent.objects.count()
        self.assertEqual(self.api(self.sales, "post", "sales-desk-edit-buyer", self.s2.pk, {"full_name": "Bayo Lawal"}).status_code, 400)
        self.assertEqual(self.api(self.sales, "post", "sales-desk-edit-buyer", self.s2.pk, {"email": "nope"}).status_code, 400)
        self.assertEqual(self.api(self.sales, "post", "sales-desk-edit-buyer", self.s2.pk, {"full_name": " "}).status_code, 400)
        self.assertEqual(self.api(self.sales, "post", "sales-desk-edit-buyer", self.b_sale.pk, {"phone": "1"}).status_code, 404)
        self.assertEqual(SaleEvent.objects.count(), before)
        self.assertEqual(Buyer.objects.get(pk=self.b_sale.buyer_id).phone, "")

    def test_staff_and_viewer_still_cannot_edit_a_buyer(self):
        for user in (self.staff_legal, self.viewer, self.outsider):
            self.assertEqual(self.api(user, "post", "sales-desk-edit-buyer", self.s2.pk, {"phone": "1"}).status_code, 403)
        self.assertEqual(Buyer.objects.get(pk=self.s2.buyer_id).phone, "")


class SalesInventoryTests(SalesBase):
    def test_sales_reads_the_plot_board_with_payment_state_and_the_sale_to_open(self):
        r = self.api(self.sales, "get", "plot-board", params={"estate": self.estate.pk})
        self.assertEqual(r.status_code, 200)
        keys = {"id", "plot_number", "status", "inventory_registered", "payment_state", "active_sale_id"}
        for row in r.data["plots"]:
            self.assertEqual(set(row) - {"linked_house", "linked_house_identifier", "linked_house_category",
                                         "linked_house_category_label"}, keys)
        sold = next(row for row in r.data["plots"] if row["active_sale_id"] == self.s2.pk)
        self.assertEqual(sold["payment_state"], "part_paid")

    @override_settings(PROPERTY_UNITS_ENABLED=True)
    def test_sales_reads_units_and_the_unit_board_but_changes_nothing(self):
        r = self.api(self.sales, "get", "unit-board", params={"estate": self.estate.pk})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.api(self.sales, "get", "unit-list").status_code, 200)
        before = self.counts()
        for name, payload in (("inventory-estate-list", {"name": "New"}),
                              ("inventory-plot-list", {"estate": self.estate.pk, "plot_number": "Z-1"}),
                              ("inventory-unit-list", {"estate": self.estate.pk, "category": "apartment",
                                                       "identifier": "APT-9"})):
            self.assertEqual(self.api(self.sales, "post", name, payload=payload).status_code, 403, name)
        self.assertEqual(self.counts(), before)

    def test_sales_cannot_edit_remove_or_bulk_change_inventory_or_manage_site_plans(self):
        plot = self.s2.plot
        for name, method, pk, payload in (
                ("inventory-plot-detail", "patch", plot.pk, {"plot_number": "X"}),
                ("inventory-plot-remove", "post", plot.pk, {"reason": "mistake"}),
                ("inventory-plot-bulk-preview", "post", None, {"estate": self.estate.pk, "entries": ["Q-1"]}),
                ("inventory-estate-detail", "patch", self.estate.pk, {"name": "Renamed"}),
                ("site-plan-list", "post", None, {"estate": self.estate.pk})):
            self.assertEqual(self.api(self.sales, method, name, pk, payload).status_code, 403, name)
        plot.refresh_from_db()
        self.assertEqual(plot.plot_number, "A-2")


class SalesReportsAndDashboardTests(SalesBase):
    def test_sales_by_kind_for_sales_is_counts_only_and_built_without_any_money(self):
        r = self.api(self.sales, "get", "reports-sales-by-kind")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(set(r.data), {"as_of", "units_enabled", "active", "cancelled"})
        self.assertEqual(set(r.data["active"]), {"plot", "unit", "package", "total"})
        for block in r.data["active"].values():
            self.assertEqual(set(block), {"sales", "buyers"})
        for block in r.data["cancelled"].values():
            self.assertEqual(set(block), {"sales"})
        self.assertFalse(MONEY_KEYS & set(all_keys(r.data)))
        text = r.content.decode()
        for fragment in ("contract_value", "collected", "balance_due", "payments_recorded", "1000.00", "400.00", "2400"):
            self.assertNotIn(fragment, text, fragment)
        self.assertEqual(r.headers["Cache-Control"], "private, no-cache")

    def test_the_counts_sales_sees_are_the_real_ones_and_match_what_management_sees(self):
        self.post(self.manager, "sale-cancel", self.s2.pk, {"reason": "defaulted"})
        mine = self.api(self.sales, "get", "reports-sales-by-kind").data
        full = self.api(self.manager, "get", "reports-sales-by-kind").data
        for kind in ("plot", "unit", "package", "total"):
            self.assertEqual(mine["active"][kind], {k: full["active"][kind][k] for k in ("sales", "buyers")}, kind)
            self.assertEqual(mine["cancelled"][kind], {"sales": full["cancelled"][kind]["sales"]}, kind)
        self.assertEqual(mine["active"]["total"]["sales"], Sale.objects.filter(company=self.a, status="active").count())
        self.assertEqual(mine["cancelled"]["total"]["sales"], 1)
        self.assertEqual(mine["active"]["plot"]["sales"] + mine["active"]["unit"]["sales"]
                         + mine["active"]["package"]["sales"], mine["active"]["total"]["sales"])

    def test_the_money_is_decided_by_view_sales_financials_on_the_server(self):
        full = self.api(self.manager, "get", "reports-sales-by-kind").data
        self.assertEqual(full["active"]["total"]["contract_value"], "3000.00")
        self.assertEqual(full["active"]["total"]["collected"], "2400.00")
        self.assertIn("refunds_tracked", full)
        with mock.patch.dict(MATRIX, {"view_sales_financials": {MD}}):                  # narrowed: Manager loses it
            self.assertNotIn("contract_value", self.api(self.manager, "get", "reports-sales-by-kind").data["active"]["total"])
            self.assertIn("contract_value", self.api(self.md, "get", "reports-sales-by-kind").data["active"]["total"])
        with mock.patch.dict(MATRIX, {"view_sales_financials": {MD, MANAGER, SALES}}):  # widened on purpose: it follows
            self.assertIn("contract_value", self.api(self.sales, "get", "reports-sales-by-kind").data["active"]["total"])

    def test_the_other_reports_and_every_dashboard_block_stay_closed_to_sales(self):
        for name in ("reports-exposure-by-kind", "reports-estate-summary", "dashboard-attention", "dashboard-exposure",
                     "dashboard-ageing", "dashboard-by-estate", "dashboard-by-type", "dashboard-delay-reasons",
                     "dashboard-oldest", "dashboard-workload", "dashboard-inventory", "my-queue"):
            self.assertEqual(self.api(self.sales, "get", name).status_code, 403, name)
        self.assertEqual(set(self.api(self.sales, "get", "dashboard-home").data), {"role", "as_of"})

    def test_staff_viewer_and_outsiders_still_cannot_read_sales_by_kind(self):
        for user in (self.staff_legal, self.viewer, self.outsider):
            self.assertEqual(self.api(user, "get", "reports-sales-by-kind").status_code, 403, user.role)

    def test_management_and_viewer_keep_what_they_had(self):
        for user in (self.md, self.manager):
            data = self.api(user, "get", "reports-sales-by-kind").data
            self.assertIn("collected", data["active"]["total"], user.role)
            self.assertIn("payments_recorded", data["cancelled"]["total"], user.role)
        for user in (self.md, self.manager, self.viewer):
            self.assertEqual(self.api(user, "get", "dashboard-exposure").status_code, 200, user.role)

    def test_a_companys_report_never_counts_another_companys_sales(self):
        mine = self.api(self.sales, "get", "reports-sales-by-kind").data
        self.assertEqual(mine["active"]["total"]["sales"], 3)                           # not 4: B's sale is not here


class SalesCannotExportTests(SalesBase):
    def test_every_csv_export_is_refused_to_sales(self):
        for name in ("exports-sales", "exports-exposure", "exports-inventory"):
            self.assertEqual(self.api(self.sales, "get", name).status_code, 403, name)
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            self.assertEqual(self.api(self.sales, "get", "exports-units").status_code, 403)

    def test_it_is_the_export_key_that_refuses_them_so_widening_view_sales_cannot_open_an_export(self):
        self.assertEqual(self.api(self.manager, "get", "exports-sales").status_code, 200)
        with mock.patch.dict(MATRIX, {"export": {MD, MANAGER}}):
            self.assertEqual(self.api(self.sales, "get", "exports-sales").status_code, 403)
        with mock.patch.dict(MATRIX, {"export": set(ALL_ROLES)}):                       # even export alone: needs the data key
            self.assertEqual(self.api(self.viewer, "get", "exports-sales").status_code, 403)

    def test_the_other_roles_keep_their_exports(self):
        for user, status in ((self.md, 200), (self.manager, 200), (self.viewer, 403), (self.staff_legal, 403)):
            self.assertEqual(self.api(user, "get", "exports-sales").status_code, status, user.role)
        for user in (self.md, self.manager, self.viewer):
            self.assertEqual(self.api(user, "get", "exports-exposure").status_code, 200, user.role)


class SalesOtherManagementEndpointsTests(SalesBase):
    def test_users_roles_settings_imports_and_the_document_catalogue_stay_closed(self):
        for name, method in (("staff-list", "get"), ("staff-list", "post"), ("document-type-list", "post"),
                             ("import-list", "get"), ("import-list", "post")):
            self.assertEqual(self.api(self.sales, method, name).status_code, 403, f"{method} {name}")

    def test_sales_cannot_edit_obligations_or_bulk_update_them(self):
        ob = self.s2.obligations.first()
        before = ob.status
        self.assertEqual(self.api(self.sales, "patch", "obligation-detail", ob.pk, {"status": "completed"}).status_code, 403)
        self.assertEqual(self.api(self.sales, "post", "obligation-bulk-update", payload={"ids": [ob.pk], "status": "completed"}).status_code, 403)
        ob.refresh_from_db()
        self.assertEqual(ob.status, before)
