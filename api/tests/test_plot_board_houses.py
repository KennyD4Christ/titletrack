"""Phase 4C-3: the house that stands on a plot, on the plot board.

While PROPERTY_UNITS_ENABLED is on, every board row also carries four fields:
  linked_house, linked_house_identifier, linked_house_category, linked_house_category_label   (all null: no house)
With the gate off the board is served by the unchanged serializers, so its response is exactly what it always was,
even when houses exist. The fields are inventory identity only: no buyer, price, date or sale detail comes with them.
"""
import json

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from api.permissions import ALL_ROLES, can
from api.tests.test_plot_board_api import FORBIDDEN, PUBLIC_KEYS, SALES_KEYS, BoardBase, all_keys
from api.tests.test_sales_desk_contract import FIXTURES, key_tree
from tracker import unit_inventory_services as ui
from tracker.models import Buyer, PropertyUnit
from tracker.unit_sale_support import make_unit_sale

HOUSE_KEYS = {"linked_house", "linked_house_identifier", "linked_house_category", "linked_house_category_label"}


class HouseBoardBase(BoardBase):
    def setUp(self):
        super().setUp()
        self.p = {name: self.plot(name) for name in ("A-1", "A-2", "A-3", "A-4")}
        self.house = ui.register_unit(self.a, self.md, estate=self.estate, category="detached_house",
                                      identifier="HSE-01", underlying_plot=self.p["A-1"])
        self.semi = ui.register_unit(self.a, self.md, estate=self.estate, category="semi_detached_house",
                                     identifier="SEMI-02", underlying_plot=self.p["A-2"])
        self.package = make_unit_sale(self.a, self.house, plot=self.p["A-1"],
                                      buyer=Buyer.objects.create(company=self.a, full_name="Package Buyer"), paid=400)

    def rows(self, role="md", estate=None):
        response = self.get(role, estate)
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return {r["plot_number"]: r for r in response.data["plots"]}


class GateOffTests(HouseBoardBase):
    def test_the_response_is_exactly_the_old_one_even_though_houses_exist(self):
        with override_settings(PROPERTY_UNITS_ENABLED=False):
            for role in sorted(ALL_ROLES):
                expected = SALES_KEYS if can(self.users[role], "view_sales") else PUBLIC_KEYS
                for row in self.rows(role).values():
                    self.assertEqual(set(row), expected, role)

    def test_nothing_that_names_a_house_appears_anywhere_in_the_response(self):
        with override_settings(PROPERTY_UNITS_ENABLED=False):
            response = self.get("md")
            keys = set(all_keys(response.data))
            self.assertFalse(keys & HOUSE_KEYS)
            self.assertNotIn("HSE-01", str(response.data))

    def test_the_gate_off_query_is_the_one_it_always_was(self):
        with override_settings(PROPERTY_UNITS_ENABLED=False), CaptureQueriesContext(connection) as queries:
            self.get("md")
        self.assertFalse([q for q in queries if "tracker_propertyunit" in q["sql"]])


class GateOnTests(HouseBoardBase):
    def test_each_role_gets_its_old_keys_plus_exactly_the_four_house_fields(self):
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            for role in sorted(ALL_ROLES):
                expected = (SALES_KEYS if can(self.users[role], "view_sales") else PUBLIC_KEYS) | HOUSE_KEYS
                for row in self.rows(role).values():
                    self.assertEqual(set(row), expected, role)

    def test_a_plot_with_a_house_names_it_and_a_plot_without_one_has_nulls(self):
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            rows = self.rows("md")
        self.assertEqual({k: rows["A-1"][k] for k in HOUSE_KEYS}, {
            "linked_house": self.house.pk, "linked_house_identifier": "HSE-01",
            "linked_house_category": "detached_house", "linked_house_category_label": "Detached house"})
        self.assertEqual(rows["A-2"]["linked_house_category_label"], "Semi-detached house")
        self.assertEqual({k: rows["A-3"][k] for k in HOUSE_KEYS}, {k: None for k in HOUSE_KEYS})

    def test_the_existing_fields_are_unchanged_by_the_house_fields(self):
        with override_settings(PROPERTY_UNITS_ENABLED=False):
            before = {n: {k: v for k, v in r.items()} for n, r in self.rows("md").items()}
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            after = {n: {k: v for k, v in r.items() if k not in HOUSE_KEYS} for n, r in self.rows("md").items()}
        self.assertEqual(before, after)

    def test_a_package_plot_is_sold_and_still_names_its_house(self):
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            row = self.rows("md")["A-1"]
            self.assertEqual((row["status"], row["payment_state"], row["active_sale_id"]),
                             ("sold", "part_paid", self.package.pk))
            self.assertEqual(row["linked_house_identifier"], "HSE-01")

    def test_unlinking_removes_the_house_from_its_plot(self):
        PropertyUnit.objects.filter(pk=self.semi.pk).update(underlying_plot=None)
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            self.assertIsNone(self.rows("md")["A-2"]["linked_house"])

    def test_no_buyer_price_or_date_comes_with_the_house_fields(self):
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            for role in ("md", "viewer"):
                self.assertFalse(set(all_keys(self.get(role).data)) & FORBIDDEN, role)
            self.assertNotIn("Package Buyer", str(self.get("viewer").data))

    def test_the_viewer_sees_the_house_but_not_the_sale(self):
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            row = self.rows("viewer")["A-1"]
        self.assertEqual(row["linked_house_identifier"], "HSE-01")
        self.assertNotIn("active_sale_id", row)
        self.assertNotIn("payment_state", row)

    def test_the_board_stays_one_query_for_plots_however_many_houses_there_are(self):
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            with CaptureQueriesContext(connection) as before:
                self.get("md")
            for i in range(5):
                plot = self.plot(f"B-{i}")
                ui.register_unit(self.a, self.md, estate=self.estate, category="terraced_house",
                                 identifier=f"TER-{i}", underlying_plot=plot)
            with CaptureQueriesContext(connection) as after:
                self.get("md")
        self.assertEqual(len(after), len(before))

    def test_a_house_of_another_company_is_never_named(self):
        # The database does not forbid a unit of company B pointing at a plot of company A; the board must ignore it.
        PropertyUnit.objects.filter(pk=self.semi.pk).update(company=self.b)
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            row = self.rows("md")["A-2"]
        self.assertEqual({k: row[k] for k in HOUSE_KEYS}, {k: None for k in HOUSE_KEYS})

    def test_another_companys_estate_is_still_a_404(self):
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            self.login("md")
            self.assertEqual(self.client.get(self.url(self.estate_b)).status_code, 404)


class FixtureContractTests(HouseBoardBase):
    """frontend/src/test/fixtures/plot_board_houses_{md,viewer}.json are what the board answers with the gate on."""

    def test_the_gate_on_board_fixtures_have_the_real_fields(self):
        for role, name in (("md", "plot_board_houses_md.json"), ("viewer", "plot_board_houses_viewer.json")):
            path = FIXTURES / name
            if not path.exists():
                self.skipTest("frontend fixtures not present")
            saved = json.loads(path.read_text())
            with override_settings(PROPERTY_UNITS_ENABLED=True):
                real = self.get(role).data
            self.assertEqual(set(saved), set(real), role)
            self.assertEqual(key_tree(real["plots"][0]), key_tree(saved["plots"][0]), role)
            self.assertTrue(any(p["linked_house"] for p in saved["plots"]), "the fixture shows a plot with a house")
