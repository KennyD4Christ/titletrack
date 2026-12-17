"""Phase 4D-1: tracker/sales_reports.py (sales, exposure and estate figures by kind of sale).

Promises tested, against an independent oracle written from the definitions (not from the code under test):
a package is ONE sale and is counted once in every sale-based figure; plot, unit and package sales are disjoint and
add up to the total; cancelled sales are reported separately and never enter `collected` or exposure; exposure keeps
its definition (the total IS services.exposure and the rows are the same sales split by kind); plots and units stay
separate in the inventory blocks of an estate; nothing leaks across companies.
"""
from decimal import Decimal

from . import inventory_services as inv
from . import sales_reports, services
from . import unit_inventory_services as ui
from .models import Buyer, Company, DocumentType, Estate, Sale, SaleDocument
from .sale_inventory import KINDS, kind_of
from .test_cancel_and_reports import Base
from .unit_sale_support import make_unit_sale

D = Decimal


class SalesReportBase(Base):
    def setUp(self):
        super().setUp()
        reg = lambda estate, cat, ident, **kw: ui.register_unit(  # noqa: E731
            self.co, self.manager, estate=estate, category=cat, identifier=ident, **kw)
        # plot sales: one fully paid, one part paid
        self.p_full = self.sale(self.e1, price=1000, paid=1000)
        self.p_part = self.sale(self.e1, price=1000, paid=400)
        # a unit-only sale (part paid) and a package (part paid), both with open obligations
        self.u_part = make_unit_sale(self.co, reg(self.e1, "apartment", "APT-1"), price=2000, paid=500)
        self.house_plot = inv.register_plot(self.co, self.manager, estate=self.e2, plot_number="PK-1")
        house = reg(self.e2, "detached_house", "HSE-1", underlying_plot=self.house_plot)
        self.package = make_unit_sale(self.co, house, plot=self.house_plot, price=3000, paid=1200)
        # cancelled: one of each kind, each with money recorded before it was cancelled
        self.c_plot = self.sale(self.e1, price=1000, paid=300)
        self.c_unit = make_unit_sale(self.co, reg(self.e2, "shop", "SHOP-1"), price=1500, paid=200)
        cp = inv.register_plot(self.co, self.manager, estate=self.e1, plot_number="PK-2")
        self.c_package = make_unit_sale(
            self.co, reg(self.e1, "terraced_house", "TER-1", underlying_plot=cp), plot=cp, price=2500, paid=700)
        for sale in (self.c_plot, self.c_unit, self.c_package):
            services.cancel_sale(sale, self.manager, "Buyer withdrew")
        # another company: must never appear in this company's figures
        other_plot = Estate.objects.create(company=self.other, name="Other Estate")
        self.other_sale = services.create_sale(
            self.other, inv.register_plot(self.other, self.eve, estate=other_plot, plot_number="O-1"),
            Buyer.objects.create(company=self.other, full_name="Other Buyer"), 9999, self.today, 9999, self.today)

    def oracle(self, status):
        """{kind: {"sales", "price", "paid", "fully_paid"}} for this company's sales of one status."""
        out = {k: {"sales": 0, "price": D(0), "paid": D(0), "fully_paid": 0} for k in KINDS}
        for sale in Sale.objects.filter(company=self.co, status=status).select_related("plot", "unit"):
            row = out[kind_of(sale)]
            row["sales"] += 1
            row["price"] += sale.price
            row["paid"] += sale.amount_paid
            row["fully_paid"] += sale.amount_paid >= sale.price
        return out

    def doc(self, sale, state, obligation=None, **extra):
        entry = DocumentType.objects.create(company=sale.company, name=f"Doc {DocumentType.objects.count()}")
        values = dict(company=sale.company, sale=sale, document_type=entry, name_snapshot=entry.name, state=state,
                      obligation=obligation)
        values.update(extra)
        return SaleDocument.objects.create(**values)

    def finish_work(self, sale):
        for obligation in sale.obligations.all():
            services.update_obligation(obligation, self.manager, status="completed")


class SalesByKindTests(SalesReportBase):
    def test_the_active_blocks_match_an_independent_oracle(self):
        report = sales_reports.sales_by_kind(self.co)["active"]
        oracle = self.oracle(Sale.Status.ACTIVE)
        for kind in KINDS:
            self.assertEqual(report[kind]["sales"], oracle[kind]["sales"], kind)
            self.assertEqual(report[kind]["contract_value"], oracle[kind]["price"], kind)
            self.assertEqual(report[kind]["collected"], oracle[kind]["paid"], kind)
            self.assertEqual(report[kind]["fully_paid"], oracle[kind]["fully_paid"], kind)
            self.assertEqual(report[kind]["part_paid"], oracle[kind]["sales"] - oracle[kind]["fully_paid"], kind)

    def test_the_numbers_are_the_ones_built_in_setup(self):
        active = sales_reports.sales_by_kind(self.co)["active"]
        self.assertEqual((active["plot"]["sales"], active["plot"]["collected"], active["plot"]["contract_value"]),
                         (2, D("1400"), D("2000")))
        self.assertEqual((active["unit"]["sales"], active["unit"]["collected"]), (1, D("500")))
        self.assertEqual((active["package"]["sales"], active["package"]["collected"],
                          active["package"]["contract_value"]), (1, D("1200"), D("3000")))
        self.assertEqual(active["plot"]["fully_paid"], 1)
        self.assertEqual(active["plot"]["part_paid"], 1)
        # balance due: price not yet paid, per sale, summed
        self.assertEqual(active["plot"]["balance_due"], D("600"))
        self.assertEqual(active["unit"]["balance_due"], D("1500"))
        self.assertEqual(active["package"]["balance_due"], D("1800"))

    def test_a_package_is_one_sale_and_is_in_no_other_row(self):
        report = sales_reports.sales_by_kind(self.co)["active"]
        self.assertEqual(Sale.objects.filter(plot=self.house_plot).count(), 1)         # one Sale row for house AND plot
        self.assertEqual(report["package"]["sales"], 1)
        self.assertEqual(report["plot"]["sales"] + report["unit"]["sales"] + report["package"]["sales"],
                         report["total"]["sales"])
        self.assertEqual(report["total"]["sales"], Sale.objects.filter(company=self.co, status="active").count())
        # the package's money is counted once in the total
        self.assertEqual(report["total"]["collected"], sum(
            (s.amount_paid for s in Sale.objects.filter(company=self.co, status="active")), D(0)))

    def test_buyers_are_distinct_per_row_and_never_summed(self):
        buyer = Buyer.objects.create(company=self.co, full_name="Repeat Buyer")
        make_unit_sale(self.co, ui.register_unit(self.co, self.manager, estate=self.e1, category="office",
                                                 identifier="OFF-1"), buyer=buyer, price=100, paid=0)
        plot = inv.register_plot(self.co, self.manager, estate=self.e1, plot_number="RB-1")
        services.create_sale(self.co, plot, buyer, 100, self.today, 0)
        active = sales_reports.sales_by_kind(self.co)["active"]
        rows = sum(active[k]["buyers"] for k in KINDS)
        self.assertEqual(rows, active["total"]["buyers"] + 1)          # the repeat buyer is in two rows, once in the total
        self.assertEqual(active["total"]["buyers"],
                         Sale.objects.filter(company=self.co, status="active").values("buyer").distinct().count())

    def test_cancelled_sales_are_separate_and_never_part_of_collected(self):
        report = sales_reports.sales_by_kind(self.co)
        cancelled, active = report["cancelled"], report["active"]
        self.assertEqual((cancelled["plot"]["sales"], cancelled["unit"]["sales"], cancelled["package"]["sales"]), (1, 1, 1))
        self.assertEqual((cancelled["plot"]["payments_recorded"], cancelled["unit"]["payments_recorded"],
                          cancelled["package"]["payments_recorded"]), (D("300"), D("200"), D("700")))
        self.assertEqual(cancelled["total"]["payments_recorded"], D("1200"))
        self.assertEqual(cancelled["total"]["sales"], 3)
        self.assertEqual(active["total"]["collected"], D("3100"))       # 1000+400+500+1200, none of the 1200 cancelled
        self.assertFalse(report["refunds_tracked"])
        # a cancelled block has no `collected` or balance at all: there is nothing to mistake for revenue
        self.assertEqual(set(cancelled["plot"]), {"sales", "contract_value", "payments_recorded"})

    def test_cancelling_moves_a_sale_out_of_the_active_figures_and_into_the_cancelled_ones(self):
        before = sales_reports.sales_by_kind(self.co)
        services.cancel_sale(self.package, self.manager, "Changed mind")
        after = sales_reports.sales_by_kind(self.co)
        self.assertEqual(after["active"]["package"]["sales"], before["active"]["package"]["sales"] - 1)
        self.assertEqual(after["active"]["total"]["collected"], before["active"]["total"]["collected"] - D("1200"))
        self.assertEqual(after["cancelled"]["package"]["sales"], before["cancelled"]["package"]["sales"] + 1)
        self.assertEqual(after["cancelled"]["package"]["payments_recorded"],
                         before["cancelled"]["package"]["payments_recorded"] + D("1200"))

    def test_another_companys_sales_never_appear(self):
        mine = sales_reports.sales_by_kind(self.co)
        theirs = sales_reports.sales_by_kind(self.other)
        self.assertEqual(theirs["active"]["total"]["sales"], 1)
        self.assertEqual(theirs["active"]["total"]["collected"], D("9999"))
        self.assertNotEqual(mine["active"]["total"]["collected"], theirs["active"]["total"]["collected"])
        self.assertEqual(mine["active"]["total"]["sales"], 4)

    def test_a_company_with_no_sales_gets_zero_rows_of_every_kind(self):
        empty = sales_reports.sales_by_kind(Company.objects.create(name="Empty"))
        for status in ("active", "cancelled"):
            self.assertEqual(set(empty[status]), set(KINDS) | {"total"})
            self.assertEqual(empty[status]["total"]["sales"], 0)

    def test_the_kinds_are_the_backends_own(self):
        self.assertEqual(KINDS, services.SALE_TYPES)


class ExposureByKindTests(SalesReportBase):
    def test_the_total_is_services_exposure_and_the_rows_add_up_to_it(self):
        report = sales_reports.exposure_by_kind(self.co)
        exposure, paid = services.exposure(self.co), services.exposure(self.co, fully_paid_only=True)
        self.assertEqual((report["amount"], report["buyers"], report["sales"]),
                         (exposure["amount"], exposure["buyers"], exposure["sales"]))
        self.assertEqual((report["fully_paid_amount"], report["fully_paid_buyers"]), (paid["amount"], paid["buyers"]))
        self.assertEqual([r["kind"] for r in report["by_kind"]], list(KINDS))
        self.assertEqual(sum(r["amount"] for r in report["by_kind"]), report["amount"])
        self.assertEqual(sum(r["sales"] for r in report["by_kind"]), report["sales"])
        self.assertEqual(sum(r["fully_paid_amount"] for r in report["by_kind"]), report["fully_paid_amount"])

    def test_exposure_is_money_collected_on_active_sales_with_outstanding_work_and_nothing_else(self):
        report = sales_reports.exposure_by_kind(self.co)
        # every active sale of setup still has open obligations: 1000+400+500+1200 collected, NOT the 6,000 contract value
        self.assertEqual(report["amount"], D("3100"))
        self.assertNotEqual(report["amount"], sales_reports.sales_by_kind(self.co)["active"]["total"]["balance_due"])
        rows = {r["kind"]: r for r in report["by_kind"]}
        self.assertEqual((rows["plot"]["amount"], rows["unit"]["amount"], rows["package"]["amount"]),
                         (D("1400"), D("500"), D("1200")))

    def test_a_package_counts_once_in_exposure(self):
        report = sales_reports.exposure_by_kind(self.co)
        rows = {r["kind"]: r for r in report["by_kind"]}
        self.assertEqual(rows["package"]["sales"], 1)
        self.assertEqual(report["sales"], 4)
        self.assertEqual(services.exposure_sales(self.co).filter(pk=self.package.pk).count(), 1)

    def test_cancelled_sales_never_count_even_with_an_owed_document_or_open_work(self):
        self.doc(self.c_package, SaleDocument.State.OWED, self.c_package.obligations.first())
        self.doc(self.c_unit, SaleDocument.State.OWED, self.c_unit.obligations.first())
        report = sales_reports.exposure_by_kind(self.co)
        self.assertEqual(report["amount"], D("3100"))
        self.assertEqual(report["sales"], 4)

    def test_an_owed_document_keeps_a_finished_package_in_exposure_and_an_issued_one_does_not(self):
        self.finish_work(self.package)
        self.assertEqual({r["kind"]: r["sales"] for r in sales_reports.exposure_by_kind(self.co)["by_kind"]}["package"], 0)
        self.doc(self.package, SaleDocument.State.OWED, self.package.obligations.first())
        rows = {r["kind"]: r for r in sales_reports.exposure_by_kind(self.co)["by_kind"]}
        self.assertEqual((rows["package"]["sales"], rows["package"]["amount"]), (1, D("1200")))
        SaleDocument.objects.filter(sale=self.package).update(state=SaleDocument.State.ISSUED, issued_on=self.today)
        rows = {r["kind"]: r for r in sales_reports.exposure_by_kind(self.co)["by_kind"]}
        self.assertEqual(rows["package"]["sales"], 0)

    def test_plot_only_exposure_does_not_depend_on_unit_and_package_sales(self):
        with_units = {r["kind"]: r for r in sales_reports.exposure_by_kind(self.co)["by_kind"]}["plot"]["amount"]
        plot_only = sum((s.amount_paid for s in services.exposure_sales(self.co).filter(unit__isnull=True)), D(0))
        self.assertEqual(with_units, plot_only)

    def test_fully_paid_sales_with_no_outstanding_work_are_not_exposure(self):
        self.finish_work(self.p_full)
        rows = {r["kind"]: r for r in sales_reports.exposure_by_kind(self.co)["by_kind"]}
        self.assertEqual(rows["plot"]["amount"], D("400"))

    def test_the_figures_are_the_same_with_the_feature_gate_on_or_off(self):
        from django.test import override_settings
        with override_settings(PROPERTY_UNITS_ENABLED=True):
            on = sales_reports.exposure_by_kind(self.co)
        with override_settings(PROPERTY_UNITS_ENABLED=False):
            off = sales_reports.exposure_by_kind(self.co)
        self.assertEqual(on, off)


class EstateSummaryTests(SalesReportBase):
    def rows(self, **kw):
        report = sales_reports.estate_summary(self.co, **kw)
        return report, {r["estate"]: r for r in report["by_estate"]}

    def test_sales_are_split_by_kind_per_estate_and_a_package_is_one_sale(self):
        _, rows = self.rows(units_enabled=True)
        green, royal = rows["Green Valley"]["sales"], rows["Royal Gardens"]["sales"]
        self.assertEqual((green["plot"], green["unit"], green["package"], green["total"], green["cancelled"]),
                         (2, 1, 0, 3, 2))               # cancelled: the plot sale and the cancelled package (TER-1 / PK-2)
        self.assertEqual((royal["plot"], royal["unit"], royal["package"], royal["total"], royal["cancelled"]),
                         (0, 0, 1, 1, 1))

    def test_a_packages_plot_and_unit_are_separate_in_the_inventory_blocks(self):
        _, rows = self.rows(units_enabled=True)
        royal = rows["Royal Gardens"]
        self.assertEqual(royal["sales"]["package"], 1)
        self.assertEqual(royal["plots"]["sold"], 1)            # PK-1, sold by the package
        self.assertEqual(royal["units"]["sold"], 1)            # HSE-1, sold by the same package
        self.assertEqual(royal["sales"]["total"], 1)           # ...yet only ONE sale

    def test_the_estate_rows_add_up_to_the_totals(self):
        report, rows = self.rows(include_payment=True, units_enabled=True)
        for key in ("plot", "unit", "package", "total", "cancelled", "collected", "contract_value"):
            self.assertEqual(sum(r["sales"][key] for r in rows.values()), report["sales"][key], key)
        active = sales_reports.sales_by_kind(self.co)["active"]["total"]
        self.assertEqual((report["sales"]["total"], report["sales"]["collected"], report["sales"]["contract_value"]),
                         (active["sales"], active["collected"], active["contract_value"]))

    def test_the_inventory_blocks_are_inventory_summarys_own(self):
        from . import inventory_summary
        report, rows = self.rows(units_enabled=True)
        for estate in inventory_summary.summary(self.co, units_enabled=True)["by_estate"]:
            self.assertEqual(rows[estate["estate"]]["plots"], estate["plots"])
            self.assertEqual(rows[estate["estate"]]["units"], estate["units"])

    def test_units_are_null_while_the_gate_is_off_but_the_sales_are_still_counted(self):
        report, rows = self.rows(units_enabled=False)
        self.assertFalse(report["units_enabled"])
        self.assertTrue(all(r["units"] is None for r in rows.values()))
        self.assertEqual(rows["Green Valley"]["sales"]["unit"], 1)       # a unit sale stays reported
        self.assertEqual(rows["Royal Gardens"]["sales"]["package"], 1)

    def test_money_appears_only_when_asked_for(self):
        report, rows = self.rows(include_payment=False, units_enabled=True)
        self.assertNotIn("collected", report["sales"])
        self.assertNotIn("contract_value", report["sales"])
        self.assertTrue(all("collected" not in r["sales"] for r in rows.values()))
        report, rows = self.rows(include_payment=True, units_enabled=True)
        self.assertEqual(rows["Royal Gardens"]["sales"]["collected"], D("1200"))      # active only: not the cancelled 200

    def test_an_estate_with_no_sales_is_listed_with_zeros(self):
        Estate.objects.create(company=self.co, name="Empty Estate")
        _, rows = self.rows(units_enabled=True)
        self.assertEqual(rows["Empty Estate"]["sales"], {"plot": 0, "unit": 0, "package": 0, "total": 0, "cancelled": 0})
