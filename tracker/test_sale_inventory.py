"""tracker/sale_inventory.py: how a sale reaches an estate and a label, for plot-only, unit-only and package sales."""
from django.test import TestCase

from importer.tests.helpers import make_company_with_types
from tracker import inventory_services as inv
from tracker import sale_inventory as si
from tracker import services
from tracker import unit_inventory_services as ui
from tracker.models import Obligation, Sale
from tracker.unit_sale_support import make_unit_sale


class SaleInventoryBase(TestCase):
    def setUp(self):
        self.a, self.mgr = make_company_with_types()
        self.e1 = inv.create_estate(self.a, self.mgr, name="Green Valley")
        self.e2 = inv.create_estate(self.a, self.mgr, name="Palm Heights")
        # one of each kind, spread over the two estates
        self.plot_sale = self.sell_plot(self.e1, "P-1")
        self.house_plot = inv.register_plot(self.a, self.mgr, estate=self.e1, plot_number="PK-1")
        self.house = ui.register_unit(self.a, self.mgr, estate=self.e1, category="detached_house", identifier="HSE-1",
                                      underlying_plot=self.house_plot)
        self.package = make_unit_sale(self.a, self.house, plot=self.house_plot, paid=1000)
        self.flat1 = ui.register_unit(self.a, self.mgr, estate=self.e1, category="apartment", identifier="APT-1")
        self.unit_sale_e1 = make_unit_sale(self.a, self.flat1)
        self.flat2 = ui.register_unit(self.a, self.mgr, estate=self.e2, category="shop", identifier="SHOP-9")
        self.unit_sale_e2 = make_unit_sale(self.a, self.flat2, paid=1000)

    def sell_plot(self, estate, number):
        from datetime import date
        from tracker.models import Buyer
        plot = inv.register_plot(self.a, self.mgr, estate=estate, plot_number=number)
        buyer = Buyer.objects.create(company=self.a, full_name="Plot Buyer")
        return services.create_sale(self.a, plot, buyer, 1000, date(2026, 1, 5), 400)

    def ids(self, queryset):
        return sorted(queryset.values_list("pk", flat=True))


class QueryHelperTests(SaleInventoryBase):
    def test_in_estate_keeps_each_sale_once_whichever_way_it_reaches_the_estate(self):
        e1 = Sale.objects.filter(si.in_estate(self.e1.pk))
        self.assertEqual(self.ids(e1), sorted([self.plot_sale.pk, self.package.pk, self.unit_sale_e1.pk]))
        self.assertEqual(e1.count(), len(set(e1.values_list("pk", flat=True))), "no sale is returned twice")
        self.assertEqual(self.ids(Sale.objects.filter(si.in_estate(self.e2.pk))), [self.unit_sale_e2.pk])
        self.assertFalse(Sale.objects.filter(si.in_estate(0)).exists())

    def test_the_estate_annotations_agree_with_the_python_helpers_for_every_kind(self):
        rows = {s.pk: s for s in Sale.objects.annotate(est_id=si.estate_id_expr(), est_name=si.estate_name_expr())
                .select_related(*si.select_related_paths())}
        self.assertEqual(len(rows), 4)
        for sale in rows.values():
            self.assertIsNotNone(sale.est_id)
            self.assertEqual((sale.est_id, sale.est_name), (si.estate_id_of(sale), si.estate_name_of(sale)))
        self.assertEqual(rows[self.unit_sale_e2.pk].est_name, "Palm Heights")
        self.assertEqual(rows[self.package.pk].est_id, self.e1.pk)

    def test_the_text_search_finds_a_sale_by_its_plot_number_or_its_unit_identifier(self):
        find = lambda text: self.ids(Sale.objects.filter(si.matches_inventory_text(text)))        # noqa: E731
        self.assertEqual(find("p-1"), sorted([self.plot_sale.pk]))                              # PK-1 does not contain "p-1"
        self.assertEqual(find("pk-1"), [self.package.pk])
        self.assertEqual(find("hse"), [self.package.pk])                                         # the unit identifier
        self.assertEqual(find("shop"), [self.unit_sale_e2.pk])
        self.assertEqual(find("nothing like this"), [])

    def test_the_prefixed_forms_work_from_an_obligation(self):
        e2 = Obligation.objects.filter(si.in_estate(self.e2.pk, "sale__"))
        self.assertTrue(e2.exists())
        self.assertEqual({o.sale_id for o in e2}, {self.unit_sale_e2.pk})
        self.assertEqual({o.sale_id for o in Obligation.objects.filter(si.matches_inventory_text("apt-1", "sale__"))},
                         {self.unit_sale_e1.pk})
        annotated = Obligation.objects.annotate(est_id=si.estate_id_expr("sale__")).filter(sale=self.unit_sale_e2)
        self.assertEqual({o.est_id for o in annotated}, {self.e2.pk})


class PythonHelperTests(SaleInventoryBase):
    def test_kind_and_plot_number(self):
        self.assertEqual([si.kind_of(s) for s in (self.plot_sale, self.package, self.unit_sale_e1)],
                         ["plot", "package", "unit"])
        self.assertEqual(si.plot_number_of(self.plot_sale), "P-1")
        self.assertEqual(si.plot_number_of(self.package), "PK-1")
        self.assertIsNone(si.plot_number_of(self.unit_sale_e1), "a unit-only sale has no plot number")

    def test_the_estate_of_a_unit_only_sale_comes_from_its_unit_and_costs_no_query_when_selected(self):
        sales = list(Sale.objects.select_related(*si.select_related_paths()).order_by("pk"))
        with self.assertNumQueries(0):
            names = {s.pk: (si.estate_id_of(s), si.estate_name_of(s), si.plot_number_of(s)) for s in sales}
        self.assertEqual(names[self.unit_sale_e2.pk], (self.e2.pk, "Palm Heights", None))
        self.assertEqual(names[self.plot_sale.pk], (self.e1.pk, "Green Valley", "P-1"))
