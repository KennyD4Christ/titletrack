"""POST /api/sales-desk/ for units and packages (Phase 3C).

Contract under test (documented for the frontend in the Phase 3C notes):
  - plot sale: exactly as before; `sale_type` may be omitted or "plot";
  - `unit` (a PropertyUnit id) needs `sale_type` "unit" or "package", and `estate`;
  - unit and package creation is a 404 while PROPERTY_UNITS_ENABLED is off (a plot sale is never affected);
  - the answer is the usual sale detail with exactly the keys of a plot sale, for every kind of sale;
  - state conflicts are 409 with a `code`; bad input is 400; another company's unit does not exist (400).
"""
from django.test import override_settings

from api.tests.test_sales_desk import DeskBase
from tracker import document_services as catalogue
from tracker import inventory_services as inv
from tracker import services
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, Estate, Obligation, Payment, Plot, Sale, SaleDocument, SaleEvent

LIST = "sales-desk-list"


class UnitSaleCreateBase(DeskBase):
    def setUp(self):
        super().setUp()
        self.house_plot = inv.register_plot(self.a, self.manager, estate=self.estate, plot_number="H-1")
        self.flat = self.unit("apartment", "APT-1")
        self.house = self.unit("detached_house", "HSE-1", underlying_plot=self.house_plot)       # linked
        self.free_house = self.unit("terraced_house", "HSE-2")                                    # not linked
        enabled = override_settings(PROPERTY_UNITS_ENABLED=True)
        enabled.enable()
        self.addCleanup(enabled.disable)

    def unit(self, category, identifier, estate=None, **kwargs):
        return ui.register_unit(self.a, self.manager, estate=estate or self.estate, category=category,
                                identifier=identifier, **kwargs)

    def payload(self, unit, sale_type, **extra):
        body = {"estate": unit.estate_id, "unit": unit.pk, "sale_type": sale_type, "buyer_name": "Ada Obi",
                "price": "1000", "sale_date": self.today.isoformat()}
        body.update(extra)
        return body

    def create(self, unit, sale_type, user=None, **extra):
        return self.post(user or self.manager, LIST, payload=self.payload(unit, sale_type, **extra))

    def written(self):
        return tuple(m.objects.count() for m in (Buyer, Sale, Payment, SaleEvent, Obligation))


class GateTests(UnitSaleCreateBase):
    @override_settings(PROPERTY_UNITS_ENABLED=False)
    def test_while_the_feature_is_off_unit_and_package_sales_are_404_and_write_nothing(self):
        before = self.written()
        for unit, kind in ((self.flat, "unit"), (self.house, "package")):
            self.assertEqual(self.create(unit, kind).status_code, 404, kind)
        body = self.new_sale_payload(unit=self.flat.pk)                       # a unit with no sale_type is also a unit ask
        self.assertEqual(self.post(self.manager, LIST, payload=body).status_code, 404)
        self.assertEqual(self.written(), before)

    @override_settings(PROPERTY_UNITS_ENABLED=False)
    def test_while_the_feature_is_off_plot_sales_are_unaffected(self):
        inv.register_plot(self.a, self.manager, estate=self.estate, plot_number="P-1")
        for extra in ({}, {"sale_type": "plot"}):
            r = self.post(self.manager, LIST, payload=self.new_sale_payload(plot_number="P-1" if not extra else "N-1",
                                                                            **extra))
            self.assertEqual(r.status_code, 201, r.data)

    @override_settings(PROPERTY_UNITS_ENABLED=False)
    def test_the_gate_never_leaks_to_someone_who_may_not_add_sales(self):
        r = self.create(self.flat, "unit", user=self.viewer)
        self.assertEqual(r.status_code, 403)                                    # the role check comes first, as always

    def test_the_setting_itself_is_still_off_by_default(self):
        from config.settings import base
        self.assertFalse(base.PROPERTY_UNITS_ENABLED)


class UnitOnlyCreateTests(UnitSaleCreateBase):
    def test_a_unit_only_sale_is_created_with_the_usual_response(self):
        r = self.create(self.flat, "unit", amount_paid="250")
        self.assertEqual(r.status_code, 201, r.data)
        sale = Sale.objects.get(pk=r.data["id"])
        self.assertEqual((sale.plot_id, sale.unit_id, sale.company_id), (None, self.flat.pk, self.a.pk))
        self.assertEqual((r.data["plot"], r.data["plot_number"]), (None, None))
        self.assertEqual((r.data["estate"], r.data["estate_name"]), (self.estate.pk, "Green Valley"))
        self.assertEqual(r.data["amount_paid"], "250.00")
        self.assertEqual(set(r.data), set(self.detail(self.s1)))                # exactly the keys of a plot sale

    def test_every_category_can_be_sold_alone(self):
        for i, category in enumerate(("apartment", "shop", "office", "detached_house", "semi_detached_house",
                                      "terraced_house")):
            with self.subTest(category):
                unit = self.unit(category, f"CAT-{i}")
                r = self.create(unit, "unit")
                self.assertEqual(r.status_code, 201, r.data)

    def test_the_payment_history_and_obligations_are_visible_through_the_desk(self):
        r = self.create(self.flat, "unit", amount_paid="400")
        self.assertEqual([p["kind"] for p in r.data["payments"]], ["opening"])
        created = [h for h in r.data["history"] if h["action"] == "created"]
        self.assertEqual(len(created), 1)
        fields = {c["field"]: c["to"] for c in created[0]["changes_display"]}
        self.assertEqual((fields["unit"], fields["price"]), ("APT-1", "1000.00"))
        self.assertEqual([o["type_name"] for o in r.data["obligations"]], ["Allocation Letter"])
        self.assertTrue(r.data["can"]["record_payment"])

    def test_it_then_behaves_like_any_sale_pay_cancel_reinstate_list(self):
        r = self.create(self.flat, "unit", amount_paid="100")
        sale = Sale.objects.get(pk=r.data["id"])
        self.assertEqual(self.pay(sale, "900").status_code, 201)
        self.assertEqual(len(self.detail(sale)["obligations"]), 2)              # Allocation Letter and the Deed that waits for full payment
        self.assertIn(sale.pk, self.listing()[0])
        self.assertEqual(self.post(self.manager, "sales-desk-cancel", sale.pk, {"reason": "withdrew"}).status_code, 200)
        self.assertEqual(self.post(self.manager, "sales-desk-reinstate", sale.pk, {}).status_code, 200)
        self.assertIn(sale.pk, set(services.exposure_sales(self.a).values_list("pk", flat=True)))   # counts like any sale


class PackageCreateTests(UnitSaleCreateBase):
    def test_a_package_is_one_sale_with_the_house_and_its_plot(self):
        r = self.create(self.house, "package", amount_paid="100")
        self.assertEqual(r.status_code, 201, r.data)
        sale = Sale.objects.get(pk=r.data["id"])
        self.assertEqual((sale.unit_id, sale.plot_id), (self.house.pk, self.house_plot.pk))
        self.assertEqual((r.data["plot"], r.data["plot_number"]), (self.house_plot.pk, "H-1"))
        self.assertEqual(Sale.objects.filter(unit=self.house).count() + Sale.objects.filter(plot=self.house_plot).count(), 2)
        self.assertEqual(Sale.objects.filter(pk=sale.pk).count(), 1)
        self.assertEqual(set(r.data), set(self.detail(self.s1)))

    def test_the_plot_number_may_be_sent_and_must_match(self):
        self.assertEqual(self.create(self.house, "package", plot_number="h-1").status_code, 201)
        r = self.create(self.unit("detached_house", "HSE-X", underlying_plot=inv.register_plot(
            self.a, self.manager, estate=self.estate, plot_number="X-1")), "package", plot_number="A-1")
        self.assertEqual((r.status_code, r.data["code"]), (409, "package_plot_mismatch"))

    def test_a_package_with_documents_is_created_in_one_go(self):
        entry = catalogue.create_document_type(self.a, self.manager, name="Survey Plan Doc")
        r = self.create(self.house, "package", documents=[{"document_type": entry.pk, "state": "owed"}])
        self.assertEqual(r.status_code, 201, r.data)
        sale = Sale.objects.get(pk=r.data["id"])
        self.assertTrue(sale.documents_managed)
        self.assertEqual(SaleDocument.objects.filter(sale=sale).count(), 1)
        self.assertEqual([o["type_name"] for o in r.data["obligations"]], ["Survey Plan Doc"])


class ValidationTests(UnitSaleCreateBase):
    def test_a_unit_needs_a_sale_type(self):
        body = self.payload(self.flat, "unit")
        del body["sale_type"]
        before = self.written()
        r = self.post(self.manager, LIST, payload=body)
        self.assertEqual(r.status_code, 400)
        self.assertIn("sale_type", r.data)
        self.assertEqual(self.written(), before)

    def test_an_unknown_sale_type_is_refused(self):
        r = self.create(self.flat, "land")
        self.assertEqual(r.status_code, 400)
        self.assertIn("sale_type", r.data)

    def test_a_plot_sale_cannot_carry_a_unit(self):
        r = self.post(self.manager, LIST, payload=self.new_sale_payload(unit=self.flat.pk, sale_type="plot"))
        self.assertEqual(r.status_code, 400)
        self.assertIn("unit", r.data)

    def test_a_unit_sale_needs_the_unit_and_the_estate(self):
        body = self.payload(self.flat, "unit")
        del body["unit"]
        r = self.post(self.manager, LIST, payload=body)
        self.assertEqual(r.status_code, 400)
        self.assertIn("unit", r.data)
        body = self.payload(self.flat, "unit")
        del body["estate"]
        r = self.post(self.manager, LIST, payload=body)
        self.assertEqual(r.status_code, 400)
        self.assertIn("estate", r.data)

    def test_a_unit_sold_alone_takes_no_plot_number(self):
        r = self.create(self.flat, "unit", plot_number="A-1")
        self.assertEqual(r.status_code, 400)
        self.assertIn("plot_number", r.data)

    def test_a_missing_plot_number_on_a_plot_sale_is_reported_as_before_together_with_other_problems(self):
        body = self.new_sale_payload(price="", sale_date="not a date")
        del body["plot_number"]
        r = self.post(self.manager, LIST, payload=body)
        self.assertEqual(r.status_code, 400)
        self.assertEqual({"plot_number", "price", "sale_date"} <= set(r.data), True)
        self.assertEqual(str(r.data["plot_number"][0]), "This field is required.")

    def test_another_companys_unit_does_not_exist(self):
        b_estate = Estate.objects.create(company=self.b, name="B Estate 2")
        theirs = ui.register_unit(self.b, self.b_manager, estate=b_estate, category="apartment", identifier="B-1")
        before = self.written()
        r = self.post(self.manager, LIST, payload=self.payload(theirs, "unit", estate=self.estate.pk))
        self.assertEqual(r.status_code, 400)
        self.assertIn("unit", r.data)
        self.assertEqual(self.written(), before)

    def test_a_unit_from_another_estate_than_the_selected_one_is_refused(self):
        r = self.create(self.flat, "unit", estate=self.estate2.pk)
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("not in Royal Gardens", r.data["detail"])

    def test_a_package_of_a_non_house_is_refused(self):
        r = self.create(self.flat, "package")
        self.assertEqual(r.status_code, 400)
        self.assertIn("is not a house", r.data["detail"])

    def test_money_rules_are_the_same_as_for_a_plot_sale(self):
        for extra, message in ((dict(price="0"), "Price must be greater than zero."),
                               (dict(amount_paid="2000"), "Amount paid cannot be more than the price.")):
            r = self.create(self.flat, "unit", **extra)
            self.assertEqual((r.status_code, r.data["detail"]), (400, message))


class ConflictTests(UnitSaleCreateBase):
    def test_an_occupied_unit_is_409_with_the_existing_sale(self):
        first = self.create(self.flat, "unit", buyer_name="First Buyer")
        before = self.written()
        r = self.create(self.flat, "unit", buyer_name="Second Buyer")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.data["code"], "unit_occupied")
        self.assertEqual(r.data["existing_sale"]["id"], first.data["id"])
        self.assertEqual(r.data["existing_sale"]["buyer_name"], "First Buyer")
        self.assertIn("APT-1", r.data["detail"])
        self.assertEqual(self.written(), before)

    def test_an_occupied_package_is_409(self):
        self.create(self.house, "package")
        r = self.create(self.house, "package", buyer_name="Second")
        self.assertEqual((r.status_code, r.data["code"]), (409, "unit_occupied"))

    def test_a_linked_house_cannot_be_sold_without_its_plot(self):
        r = self.create(self.house, "unit")
        self.assertEqual((r.status_code, r.data["code"]), (409, "house_requires_plot"))
        self.assertIn("'H-1'", r.data["detail"])

    def test_a_linked_plot_cannot_be_sold_as_land(self):
        before = self.written()
        r = self.post(self.manager, LIST, payload=self.new_sale_payload(plot_number="H-1"))
        self.assertEqual((r.status_code, r.data["code"]), (409, "plot_has_linked_house"))
        self.assertIn("HSE-1", r.data["detail"])
        self.assertEqual(self.written(), before)

    def test_a_linked_plot_cannot_be_sold_as_land_even_while_the_unit_feature_is_off(self):
        with override_settings(PROPERTY_UNITS_ENABLED=False):
            r = self.post(self.manager, LIST, payload=self.new_sale_payload(plot_number="H-1"))
        self.assertEqual((r.status_code, r.data["code"]), (409, "plot_has_linked_house"))

    def test_a_package_of_an_unlinked_house_is_409_and_never_a_unit_sale(self):
        r = self.create(self.free_house, "package")
        self.assertEqual((r.status_code, r.data["code"]), (409, "house_not_linked"))
        self.assertFalse(Sale.objects.filter(unit=self.free_house).exists())

    def test_the_plot_sale_conflict_is_unchanged(self):
        Plot.objects.filter(pk=self.s1.plot_id).update(inventory_registered=True)
        r = self.post(self.manager, LIST, payload=self.new_sale_payload(plot_number="A-1"))
        self.assertEqual(r.status_code, 409)
        self.assertNotIn("code", r.data)                                          # exactly the old answer
        self.assertEqual(set(r.data), {"detail", "existing_sale"})

    def test_a_cancelled_sale_frees_the_unit_for_a_new_sale(self):
        first = self.create(self.flat, "unit")
        self.post(self.manager, "sales-desk-cancel", first.data["id"], {"reason": "withdrew"})
        self.assertEqual(self.create(self.flat, "unit", buyer_name="Second").status_code, 201)

    def test_a_unit_removed_before_the_sale_is_a_validation_error_not_a_crash(self):
        gone = self.unit("shop", "GONE-1")
        pk = gone.pk
        ui.remove_unit(gone, self.manager, reason="mistake")
        body = self.payload(self.flat, "unit")
        body["unit"] = pk
        self.assertEqual(self.post(self.manager, LIST, payload=body).status_code, 400)


class PermissionTests(UnitSaleCreateBase):
    def test_only_md_manager_and_sales_may_add_a_unit_sale(self):
        for user in (self.staff_legal, self.viewer):
            before = self.written()
            self.assertEqual(self.create(self.flat, "unit", user=user).status_code, 403, user.username)
            self.assertEqual(self.written(), before, user.username)
        self.assertEqual(self.create(self.flat, "unit", user=self.md).status_code, 201)
        self.assertEqual(self.create(self.free_house, "unit", user=self.manager).status_code, 201)
        self.assertEqual(self.create(self.house, "package", user=self.sales).status_code, 201)

    def test_another_companys_manager_cannot_sell_this_companys_unit(self):
        before = self.written()
        r = self.create(self.flat, "unit", user=self.b_manager)
        self.assertEqual(r.status_code, 400)                      # the unit is not one of their choices
        self.assertEqual(self.written(), before)
        self.assertFalse(Sale.objects.filter(unit=self.flat).exists())

    def test_documents_need_their_own_permission_exactly_as_for_a_plot_sale(self):
        entry = catalogue.create_document_type(self.a, self.manager, name="Survey Plan Doc")
        owed = [{"document_type": entry.pk, "state": "owed"}]
        before = self.written()
        r = self.create(self.flat, "unit", user=self.manager, documents=owed)
        plot = self.post(self.manager, LIST, payload=self.new_sale_payload(documents=owed))
        self.assertEqual(r.status_code, plot.status_code)         # the same rule for both kinds of sale
        if r.status_code == 403:
            self.assertEqual(self.written(), before)

    def test_unauthenticated_requests_are_refused(self):
        self.client.force_authenticate(None)
        r = self.client.post("/api/sales-desk/", self.payload(self.flat, "unit"), format="json")
        self.assertIn(r.status_code, (401, 403))
        self.assertFalse(Sale.objects.filter(unit=self.flat).exists())
