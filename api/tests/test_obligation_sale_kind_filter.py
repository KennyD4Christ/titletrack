"""Phase 4D-1: GET /api/obligations/?sale_kind=plot|unit|package, the drill-down for the reports by kind of sale.

The filter is additive: without it the list is exactly what it was; with it the obligations of the sales of that kind
appear, each once; it combines with every other filter; an invented value is a 400.
"""
from django.urls import reverse

from api.tests.test_unit_sale_api import UnitSaleApiBase
from tracker import services
from tracker.models import Obligation


class SaleKindFilterTests(UnitSaleApiBase):
    def listed(self, user=None, **params):
        self.client.force_authenticate(user or self.manager)
        response = self.client.get(reverse("obligation-list"), {"page_size": 200, **params})
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return [row["id"] for row in response.data["results"]], response.data["results"]

    def of(self, *sales):
        return set(Obligation.objects.filter(sale__in=sales).values_list("id", flat=True))

    def test_each_kind_returns_the_obligations_of_its_own_sales_only(self):
        self.assertEqual(set(self.listed(sale_kind="plot")[0]), self.of(self.s1, self.s2, self.s3))
        self.assertEqual(set(self.listed(sale_kind="unit")[0]), self.of(self.us1, self.us2))
        self.assertEqual(set(self.listed(sale_kind="package")[0]), self.of(self.package))

    def test_every_obligation_appears_once(self):
        for kind in ("plot", "unit", "package"):
            ids, _ = self.listed(sale_kind=kind)
            self.assertEqual(len(ids), len(set(ids)), kind)
        self.assertGreater(self.us1.obligations.count(), 1)              # a sale with several obligations: one row each

    def test_the_three_kinds_partition_the_list(self):
        everything = set(self.listed()[0])
        parts = [set(self.listed(sale_kind=k)[0]) for k in ("plot", "unit", "package")]
        self.assertEqual(set().union(*parts), everything)
        self.assertEqual(sum(len(p) for p in parts), len(everything))

    def test_without_the_filter_the_list_is_unchanged(self):
        ids, rows = self.listed()
        self.assertEqual(set(ids), self.of(self.s1, self.s2, self.s3, self.us1, self.us2, self.package))
        self.assertEqual(self.listed(sale_kind="")[0], ids)

    def test_it_combines_with_the_other_filters(self):
        self.assertEqual(set(self.listed(sale_kind="unit", estate=self.estate.pk)[0]), self.of(self.us1))
        self.assertEqual(set(self.listed(sale_kind="package", estate=self.estate.pk)[0]), set())
        self.assertEqual(set(self.listed(sale_kind="package", estate=self.estate2.pk)[0]), self.of(self.package))
        by_type = self.listed(sale_kind="plot", type=self.deed.pk)[0]
        self.assertEqual(set(by_type), set(Obligation.objects.filter(
            sale__in=[self.s1, self.s2, self.s3], obligation_type=self.deed).values_list("id", flat=True)))
        self.assertEqual(set(self.listed(sale_kind="package", q="HSE-1")[0]), self.of(self.package))

    def test_an_invented_value_is_a_400(self):
        self.client.force_authenticate(self.manager)
        for bad in ("house", "PLOT", "both"):
            self.assertEqual(self.client.get(reverse("obligation-list"), {"sale_kind": bad}).status_code, 400, bad)

    def test_a_cancelled_sale_stays_off_the_work_list_unless_cancelled_ones_are_asked_for(self):
        services.cancel_sale(self.package, self.manager, "Changed mind")
        self.assertEqual(self.listed(sale_kind="package")[0], [])
        self.assertEqual(set(self.listed(sale_kind="package", include_cancelled="1")[0]), self.of(self.package))

    def test_every_role_that_may_read_obligations_may_use_it_and_sees_only_its_own_company(self):
        expected = self.of(self.us1, self.us2)
        for user in (self.md, self.viewer, self.sales, self.staff_legal):
            self.assertEqual(set(self.listed(user, sale_kind="unit")[0]), expected, user.role)
        self.assertEqual(self.listed(self.b_manager, sale_kind="unit")[0], [])
        self.assertEqual(set(self.listed(self.b_manager, sale_kind="plot")[0]), self.of(self.b_sale))

    def test_the_row_keys_are_unchanged(self):
        _, rows = self.listed(sale_kind="unit")
        self.assertTrue(all(row["sale_kind"] == "unit" for row in rows))
        _, plain = self.listed()
        self.assertEqual({frozenset(r) for r in rows}, {frozenset(plain[0])})
