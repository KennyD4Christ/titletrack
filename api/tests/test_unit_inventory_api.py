"""The unit endpoints (Phase 2C): the feature gate, who may do what, company isolation, every write and read, the
unit board and its two-serializer split, and the one change to the plot endpoints (a unit-held identifier is a 409).

While PROPERTY_UNITS_ENABLED is off every unit route is a 404. Tests that exercise the feature switch it on with
override_settings, the way an operator would with the environment variable.
"""
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from api.permissions import ALL_ROLES, MATRIX, MANAGER, MD, can
from api.tests.inventory_fixtures import InventoryApiBase
from api.urls import router
from api.views.units import InventoryUnitViewSet, UnitBoardView, UnitViewSet
from tracker import inventory_services as inv
from tracker import unit_inventory_services as ui
from tracker.models import InventoryEvent, Plot, PropertyUnit

MANAGERS = {MD, MANAGER}


def L(*labels):
    return [{"labels": list(labels)}]


class UnitApiBase(InventoryApiBase):
    def setUp(self):
        super().setUp()
        enabled = override_settings(PROPERTY_UNITS_ENABLED=True)
        enabled.enable()
        self.addCleanup(enabled.disable)
        self.login("md")

    def unit(self, identifier="APT-1", category="apartment", estate=None, **extra):
        return ui.register_unit(self.a, self.md, estate=estate or self.estate, category=category,
                                identifier=identifier, **extra)

    def create(self, **body):
        body.setdefault("estate", self.estate.pk)
        body.setdefault("category", "apartment")
        return self.client.post(reverse("inventory-unit-list"), body, format="json")

    def detail(self, name, unit):
        return reverse(name, args=[unit.pk])


class WiringTests(SimpleTestCase):
    def test_actions_are_declared_and_every_routed_action_is_mapped(self):
        self.assertEqual(UnitBoardView.required_action, "view_plot_board")
        self.assertEqual(UnitViewSet.required_action, "view_reference")
        routed = set()
        for route in router.urls:
            callback = getattr(route, "callback", None)
            if getattr(callback, "cls", None) is InventoryUnitViewSet:
                routed.update(callback.actions.values())
        self.assertEqual(routed, set(InventoryUnitViewSet.required_actions))
        self.assertEqual(set(InventoryUnitViewSet.required_actions.values()), {"manage_inventory"})

    def test_no_new_permission_action_was_needed(self):
        self.assertEqual(MATRIX["manage_inventory"], MANAGERS)
        self.assertEqual(MATRIX["view_plot_board"], ALL_ROLES)
        self.assertEqual(MATRIX["view_reference"], ALL_ROLES)


class GateTests(InventoryApiBase):
    """The default: off. Everything about units answers 404, to everyone, as if the routes did not exist."""

    def routes(self):
        unit_id = 1
        return [("get", reverse("unit-list")), ("get", reverse("unit-board") + f"?estate={self.estate.pk}"),
                ("get", reverse("unit-detail", args=[unit_id])),
                ("post", reverse("inventory-unit-list")), ("patch", reverse("inventory-unit-detail", args=[unit_id])),
                ("post", reverse("inventory-unit-remove", args=[unit_id])),
                ("post", reverse("inventory-unit-link", args=[unit_id])),
                ("post", reverse("inventory-unit-unlink", args=[unit_id])),
                ("post", reverse("inventory-unit-bulk-preview")), ("post", reverse("inventory-unit-bulk-commit"))]

    def test_the_gate_is_off_by_default(self):
        from django.conf import settings
        self.assertFalse(settings.PROPERTY_UNITS_ENABLED)

    def test_everything_is_404_while_the_gate_is_off(self):
        for who in ("md", None):
            if who:
                self.login(who)
            else:
                self.client.force_authenticate(None)
            for method, url in self.routes():
                response = getattr(self.client, method)(url, {}, format="json") if method != "get" else self.client.get(url)
                self.assertEqual(response.status_code, 404, f"{who} {method} {url}")

    def test_nothing_is_written_while_the_gate_is_off(self):
        self.login("md")
        self.client.post(reverse("inventory-unit-list"), {"estate": self.estate.pk, "category": "apartment",
                                                         "identifier": "APT-1"}, format="json")
        self.assertEqual(PropertyUnit.objects.count(), 0)

    @override_settings(PROPERTY_UNITS_ENABLED=True)
    def test_switching_the_gate_on_opens_the_routes(self):
        self.login("md")
        self.assertEqual(self.client.get(reverse("unit-list")).status_code, 200)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(reverse("unit-list")).status_code, (401, 403))     # open, but needs a login

    def test_the_plot_endpoints_do_not_depend_on_the_gate(self):
        self.login("md")
        response = self.client.post(reverse("inventory-plot-list"), {"estate": self.estate.pk, "plot_number": "A-1"},
                                    format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.client.get(reverse("plot-board") + f"?estate={self.estate.pk}").status_code, 200)


class RoleTests(UnitApiBase):
    def test_only_md_and_manager_may_write(self):
        for role in sorted(ALL_ROLES):
            self.login(role)
            response = self.create(identifier=f"U-{role}")
            self.assertEqual(response.status_code, 201 if role in MANAGERS else 403, role)
        self.assertEqual(set(PropertyUnit.objects.values_list("identifier", flat=True)), {f"U-{r}" for r in MANAGERS})

    def test_every_other_write_route_is_refused_to_other_roles(self):
        unit = self.unit("APT-1")
        for role in sorted(ALL_ROLES - MANAGERS):
            self.login(role)
            for name, body in (("inventory-unit-remove", {"reason": "registered by mistake"}),
                               ("inventory-unit-unlink", {"reason": "wrong plot"}),
                               ("inventory-unit-link", {"plot": 1})):
                self.assertEqual(self.client.post(self.detail(name, unit), body, format="json").status_code, 403, (role, name))
            self.assertEqual(self.client.patch(self.detail("inventory-unit-detail", unit), {"floor": 1}, format="json").status_code, 403)
            for name in ("inventory-unit-bulk-preview", "inventory-unit-bulk-commit"):
                self.assertEqual(self.client.post(reverse(name), {}, format="json").status_code, 403, (role, name))
        self.assertTrue(PropertyUnit.objects.filter(pk=unit.pk).exists())

    def test_every_role_may_read_the_board_and_the_list(self):
        self.unit("APT-1")
        for role in sorted(ALL_ROLES):
            self.login(role)
            self.assertEqual(self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").status_code, 200, role)
            self.assertEqual(self.client.get(reverse("unit-list")).status_code, 200, role)

    def test_unauthenticated_callers_are_refused(self):
        self.client.force_authenticate(None)
        self.assertIn(self.create(identifier="X").status_code, (401, 403))
        self.assertIn(self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").status_code, (401, 403))


class IsolationTests(UnitApiBase):
    def test_another_companys_estate_cannot_be_used(self):
        self.assertEqual(self.create(estate=self.estate_b.pk, identifier="X").status_code, 400)
        self.assertEqual(PropertyUnit.objects.count(), 0)

    def test_another_companys_unit_does_not_exist_for_the_caller(self):
        theirs = ui.register_unit(self.b, self.user_b, estate=self.estate_b, category="apartment", identifier="B-1")
        for response in (
                self.client.patch(self.detail("inventory-unit-detail", theirs), {"floor": 1}, format="json"),
                self.client.post(self.detail("inventory-unit-remove", theirs), {"reason": "registered by mistake"}, format="json"),
                self.client.post(self.detail("inventory-unit-unlink", theirs), {"reason": "wrong plot"}, format="json"),
                self.client.get(self.detail("unit-detail", theirs))):
            self.assertEqual(response.status_code, 404)
        self.assertEqual(PropertyUnit.objects.get(pk=theirs.pk).floor, None)

    def test_another_companys_plot_cannot_be_linked(self):
        theirs = inv.register_plot(self.b, self.user_b, estate=self.estate_b, plot_number="B-1")
        house = self.unit("HSE-1", category="detached_house")
        response = self.client.post(self.detail("inventory-unit-link", house), {"plot": theirs.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(PropertyUnit.objects.get(pk=house.pk).underlying_plot)

    def test_the_list_and_the_board_show_only_the_callers_company(self):
        mine = self.unit("A-1")
        ui.register_unit(self.b, self.user_b, estate=self.estate_b, category="shop", identifier="B-1")
        listed = self.client.get(reverse("unit-list")).data
        self.assertEqual([u["identifier"] for u in (listed["results"] if isinstance(listed, dict) else listed)], ["A-1"])
        self.assertEqual(self.client.get(reverse("unit-board") + f"?estate={self.estate_b.pk}").status_code, 404)
        self.assertEqual([u["id"] for u in self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").data["units"]], [mine.pk])

    def test_the_same_identifier_in_another_company_is_unrelated(self):
        ui.register_unit(self.b, self.user_b, estate=self.estate_b, category="apartment", identifier="APT-1")
        self.assertEqual(self.create(identifier="APT-1").status_code, 201)


class CreateTests(UnitApiBase):
    def test_create_returns_the_unit_and_writes_an_audit_event(self):
        response = self.create(identifier="APT-B2-04", block="B2", floor=4, bedrooms=2, bathrooms=2,
                               floor_area_sqm="95.5", details={"balcony": True})
        self.assertEqual(response.status_code, 201, response.data)
        body = response.data
        self.assertEqual((body["identifier"], body["category"], body["estate"], body["estate_name"]),
                         ("APT-B2-04", "apartment", self.estate.pk, "Green Valley"))
        self.assertEqual((body["block"], body["floor"], body["bedrooms"], body["bathrooms"]), ("B2", 4, 2, 2))
        self.assertEqual(body["floor_area_sqm"], "95.50")
        self.assertEqual(body["details"], {"balcony": True})
        self.assertIsNone(body["underlying_plot"])
        event = InventoryEvent.objects.get(action=InventoryEvent.Action.UNIT_REGISTERED)
        self.assertEqual((event.unit_id, event.unit_label, event.actor), (body["id"], "APT-B2-04", self.md))

    def test_create_a_house_linked_to_its_plot(self):
        plot = self.plot("GV-044")
        response = self.create(identifier="HSE-1", category="detached_house", underlying_plot=plot.pk)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data["underlying_plot"], response.data["underlying_plot_number"]), (plot.pk, "GV-044"))

    def test_bad_input_is_a_400_and_writes_nothing(self):
        through_the_helper = [
            dict(identifier=""), dict(identifier="X", category="warehouse"), dict(identifier="X", floor=True),
            dict(identifier="X", bedrooms=-1), dict(identifier="X", floor_area_sqm="abc"),
            dict(identifier="X", details={"storeys": 2}), dict(identifier="X", details="nope"),
            dict(identifier="X", details={"balcony": "yes"})]
        for body in through_the_helper:
            self.assertEqual(self.create(**body).status_code, 400, body)
        sent_as_is = [{"estate": self.estate.pk, "category": "apartment"},          # no identifier
                      {"identifier": "X", "category": "apartment"},                 # no estate
                      {"estate": self.estate.pk, "identifier": "X"}]                # no category
        for body in sent_as_is:
            self.assertEqual(self.client.post(reverse("inventory-unit-list"), body, format="json").status_code, 400, body)
        self.assertEqual(PropertyUnit.objects.count(), 0)
        self.assertEqual(InventoryEvent.objects.filter(action=InventoryEvent.Action.UNIT_REGISTERED).count(), 0)

    def test_a_non_house_cannot_be_linked_and_a_foreign_estate_plot_is_refused(self):
        plot = self.plot("GV-044")
        self.assertEqual(self.create(identifier="APT-1", underlying_plot=plot.pk).status_code, 400)
        elsewhere = self.plot("P-1", estate=inv.create_estate(self.a, self.md, name="Other"))
        self.assertEqual(self.create(identifier="HSE-1", category="detached_house", underlying_plot=elsewhere.pk).status_code, 400)

    def test_duplicates_are_409_and_say_what_is_in_the_way(self):
        unit = self.unit("APT-1", category="shop")
        plot = self.plot("GV-044")
        response = self.create(identifier="apt  1".replace("  ", "-"))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["existing"], {"kind": "unit", "id": unit.pk, "identifier": "APT-1", "category": "shop"})
        response = self.create(identifier="gv-044")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["existing"], {"kind": "plot", "id": plot.pk, "identifier": "GV-044", "category": None})
        self.assertIn("detail", response.data)

    @override_settings(INVENTORY_MAX_UNITS_PER_ESTATE=1)
    def test_the_cap_is_a_409_with_the_numbers(self):
        self.unit("U-1")
        response = self.create(identifier="U-2")
        self.assertEqual(response.status_code, 409)
        self.assertEqual((response.data["limit"], response.data["existing"], response.data["requested"]), (1, 1, 1))

    def test_a_plot_with_a_house_is_a_409_for_a_second_house(self):
        plot = self.plot("GV-044")
        self.create(identifier="HSE-1", category="detached_house", underlying_plot=plot.pk)
        response = self.create(identifier="HSE-2", category="detached_house", underlying_plot=plot.pk)
        self.assertEqual(response.status_code, 409)
        self.assertIn("HSE-1", response.data["detail"])

    def test_the_plot_endpoint_now_refuses_a_unit_held_identifier_with_a_409(self):
        unit = self.unit("APT-1", category="office")
        response = self.client.post(reverse("inventory-plot-list"), {"estate": self.estate.pk, "plot_number": "apt-1"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["existing"], {"kind": "unit", "id": unit.pk, "identifier": "APT-1", "category": "office"})
        self.assertFalse(Plot.objects.filter(plot_number__iexact="apt-1").exists())


class UpdateRemoveLinkTests(UnitApiBase):
    def test_rename_and_change_attributes_in_one_request(self):
        unit = self.unit("APT-1", floor=1)
        response = self.client.patch(self.detail("inventory-unit-detail", unit),
                                     {"identifier": "APT-2", "floor": 2, "details": {"balcony": True}, "reason": "fix"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data["identifier"], response.data["floor"], response.data["details"]),
                         ("APT-2", 2, {"balcony": True}))
        self.assertEqual(InventoryEvent.objects.filter(action=InventoryEvent.Action.UNIT_RENAMED).count(), 1)
        self.assertEqual(InventoryEvent.objects.filter(action=InventoryEvent.Action.UNIT_UPDATED).count(), 1)

    def test_an_update_that_fails_half_way_changes_nothing(self):
        unit = self.unit("APT-1", floor=1)
        response = self.client.patch(self.detail("inventory-unit-detail", unit),
                                     {"identifier": "APT-9", "details": {"storeys": 9}}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).identifier, "APT-1")
        self.assertEqual(InventoryEvent.objects.filter(action=InventoryEvent.Action.UNIT_RENAMED).count(), 0)

    def test_nothing_to_change_is_a_400_and_a_clash_is_a_409(self):
        unit = self.unit("APT-1")
        self.unit("APT-2")
        self.plot("GV-044")
        self.assertEqual(self.client.patch(self.detail("inventory-unit-detail", unit), {}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(self.detail("inventory-unit-detail", unit), {"floor": None}, format="json").status_code, 400)
        for taken in ("APT-2", "gv-044"):
            response = self.client.patch(self.detail("inventory-unit-detail", unit), {"identifier": taken}, format="json")
            self.assertEqual(response.status_code, 409, taken)

    def test_the_category_cannot_be_changed(self):
        unit = self.unit("APT-1")
        self.client.patch(self.detail("inventory-unit-detail", unit), {"floor": 3, "category": "shop"}, format="json")
        self.assertEqual(PropertyUnit.objects.get(pk=unit.pk).category, "apartment")

    def test_remove_needs_a_reason(self):
        unit = self.unit("APT-1")
        self.assertEqual(self.client.post(self.detail("inventory-unit-remove", unit), {"reason": "x"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.detail("inventory-unit-remove", unit), {}, format="json").status_code, 400)
        response = self.client.post(self.detail("inventory-unit-remove", unit), {"reason": "registered by mistake"}, format="json")
        self.assertEqual((response.status_code, response.data), (200, {"id": unit.pk, "identifier": "APT-1", "removed": True}))
        self.assertFalse(PropertyUnit.objects.filter(pk=unit.pk).exists())
        self.assertEqual(self.client.post(self.detail("inventory-unit-remove", unit), {"reason": "registered by mistake"}, format="json").status_code, 404)

    def test_link_and_unlink(self):
        plot, house = self.plot("GV-044"), self.unit("HSE-1", category="semi_detached_house")
        response = self.client.post(self.detail("inventory-unit-link", house), {"plot": plot.pk, "reason": "built on it"}, format="json")
        self.assertEqual((response.status_code, response.data["underlying_plot"]), (200, plot.pk))
        self.assertEqual(self.client.post(self.detail("inventory-unit-link", house), {"plot": plot.pk}, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.detail("inventory-unit-unlink", house), {}, format="json").status_code, 400)
        response = self.client.post(self.detail("inventory-unit-unlink", house), {"reason": "wrong plot"}, format="json")
        self.assertEqual((response.status_code, response.data["underlying_plot"]), (200, None))
        self.assertEqual(self.client.post(self.detail("inventory-unit-unlink", house), {"reason": "wrong plot"}, format="json").status_code, 400)

    def test_linking_a_taken_plot_or_a_non_house_is_refused(self):
        plot = self.plot("GV-044")
        self.unit("HSE-1", category="detached_house", underlying_plot=plot)
        second, flat = self.unit("HSE-2", category="detached_house"), self.unit("APT-1")
        self.assertEqual(self.client.post(self.detail("inventory-unit-link", second), {"plot": plot.pk}, format="json").status_code, 409)
        self.assertEqual(self.client.post(self.detail("inventory-unit-link", flat), {"plot": plot.pk}, format="json").status_code, 400)

    def test_removing_a_plot_with_a_house_is_a_409_through_the_plot_endpoint(self):
        plot = self.plot("GV-044")
        self.unit("HSE-1", category="detached_house", underlying_plot=plot)
        response = self.client.post(reverse("inventory-plot-remove", args=[plot.pk]), {"reason": "registered by mistake"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertIn("HSE-1", response.data["detail"])


class BulkTests(UnitApiBase):
    def test_preview_then_commit(self):
        self.plot("P-1")
        body = {"estate": self.estate.pk, "category": "shop", "entries": [{"prefix": "SHP-", "start": 1, "end": 3}, {"labels": ["P-1"]}]}
        preview = self.client.post(reverse("inventory-unit-bulk-preview"), body, format="json")
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual((preview.data["category"], preview.data["summary"]["new"], preview.data["summary"]["exists"]), ("shop", 3, 1))
        self.assertTrue(preview.data["can_commit"])
        committed = self.client.post(reverse("inventory-unit-bulk-commit"), dict(
            body, input_fingerprint=preview.data["input_fingerprint"], preview_fingerprint=preview.data["preview_fingerprint"]), format="json")
        self.assertEqual(committed.status_code, 201, committed.data)
        self.assertEqual((committed.data["created"], committed.data["skipped_existing"]), (3, ["P-1"]))
        self.assertEqual([u["identifier"] for u in committed.data["units"]], ["SHP-1", "SHP-2", "SHP-3"])
        self.assertEqual(set(PropertyUnit.objects.values_list("category", flat=True)), {"shop"})

    def test_a_stale_preview_is_a_409_carrying_the_fresh_one(self):
        body = {"estate": self.estate.pk, "category": "apartment", "entries": L("A-1", "A-2")}
        preview = self.client.post(reverse("inventory-unit-bulk-preview"), body, format="json").data
        self.plot("A-2")
        response = self.client.post(reverse("inventory-unit-bulk-commit"), dict(
            body, input_fingerprint=preview["input_fingerprint"], preview_fingerprint=preview["preview_fingerprint"]), format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["preview"]["summary"]["new"], 1)
        self.assertEqual(PropertyUnit.objects.count(), 0)

    def test_missing_fingerprints_or_a_changed_category_are_a_400(self):
        body = {"estate": self.estate.pk, "category": "apartment", "entries": L("A-1")}
        preview = self.client.post(reverse("inventory-unit-bulk-preview"), body, format="json").data
        self.assertEqual(self.client.post(reverse("inventory-unit-bulk-commit"), body, format="json").status_code, 400)
        changed = dict(body, category="office", input_fingerprint=preview["input_fingerprint"], preview_fingerprint=preview["preview_fingerprint"])
        self.assertEqual(self.client.post(reverse("inventory-unit-bulk-commit"), changed, format="json").status_code, 400)
        self.assertEqual(PropertyUnit.objects.count(), 0)

    def test_invalid_requests(self):
        for body in ({"estate": self.estate.pk, "category": "warehouse", "entries": L("A")},
                     {"estate": self.estate.pk, "category": "apartment", "entries": []},
                     {"estate": self.estate_b.pk, "category": "apartment", "entries": L("A")},
                     {"category": "apartment", "entries": L("A")}):
            self.assertEqual(self.client.post(reverse("inventory-unit-bulk-preview"), body, format="json").status_code, 400, body)


class ListAndBoardTests(UnitApiBase):
    def results(self, response):
        return response.data["results"] if isinstance(response.data, dict) and "results" in response.data else response.data

    def test_the_list_filters_by_estate_and_category(self):
        self.unit("A-1"), self.unit("S-1", category="shop"), self.unit("O-1", category="office", estate=inv.create_estate(self.a, self.md, name="Other"))
        self.assertEqual({u["identifier"] for u in self.results(self.client.get(reverse("unit-list")))}, {"A-1", "S-1", "O-1"})
        self.assertEqual({u["identifier"] for u in self.results(self.client.get(reverse("unit-list"), {"estate": self.estate.pk}))}, {"A-1", "S-1"})
        self.assertEqual({u["identifier"] for u in self.results(self.client.get(reverse("unit-list"), {"category": "shop"}))}, {"S-1"})

    def test_the_list_item_shape(self):
        plot = self.plot("GV-044")
        house = self.unit("HSE-1", category="detached_house", underlying_plot=plot, bedrooms=3)
        item = self.client.get(self.detail("unit-detail", house)).data
        self.assertEqual(set(item), {"id", "estate", "estate_name", "category", "identifier", "block", "floor", "bedrooms",
                                     "bathrooms", "floor_area_sqm", "details", "underlying_plot", "underlying_plot_number"})

    def test_the_board_lists_units_with_their_state(self):
        self.unit("B-2"), self.unit("A-1", bedrooms=2), self.unit("S-1", category="shop")
        data = self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").data
        self.assertEqual((data["estate"], data["category"], data["truncated"]), ({"id": self.estate.pk, "name": "Green Valley"}, None, False))
        self.assertEqual([u["identifier"] for u in data["units"]], ["A-1", "B-2", "S-1"])
        self.assertEqual({u["status"] for u in data["units"]}, {"available"})
        shops = self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}&category=shop").data
        self.assertEqual(([u["identifier"] for u in shops["units"]], shops["category"]), (["S-1"], "shop"))

    def test_the_board_serializers_are_split_by_view_sales(self):
        self.unit("A-1")
        public_roles = [r for r in sorted(ALL_ROLES) if not can(self.users[r], "view_sales")]
        self.assertTrue(public_roles)
        self.login("md")
        full = self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").data["units"][0]
        self.assertTrue({"payment_state", "active_sale_id"} <= set(full))
        for role in public_roles:
            self.login(role)
            narrow = self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").data["units"][0]
            self.assertFalse({"payment_state", "active_sale_id"} & set(narrow), role)
            self.assertEqual(set(narrow), set(full) - {"payment_state", "active_sale_id"})

    def test_the_board_validates_its_parameters(self):
        board = reverse("unit-board")
        self.assertEqual(self.client.get(board).status_code, 400)
        self.assertEqual(self.client.get(board + "?estate=abc").status_code, 400)
        self.assertEqual(self.client.get(board + f"?estate={'9' * 19}").status_code, 400)
        self.assertEqual(self.client.get(board + "?estate=999999").status_code, 404)
        self.assertEqual(self.client.get(board + f"?estate={self.estate.pk}&category=warehouse").status_code, 400)

    @override_settings(INVENTORY_BOARD_MAX_PLOTS=2)
    def test_the_board_is_capped_and_says_so(self):
        for i in range(3):
            self.unit(f"U-{i}")
        data = self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").data
        self.assertEqual((len(data["units"]), data["truncated"], data["limit"]), (2, True, 2))

    def board_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(self.client.get(reverse("unit-board") + f"?estate={self.estate.pk}").status_code, 200)
        return len(captured)

    def test_the_boards_query_count_does_not_grow_with_the_number_of_units(self):
        self.unit("U-0")
        few = self.board_queries()
        for i in range(1, 20):
            self.unit(f"U-{i}")
        self.assertEqual(self.board_queries(), few)
