"""The dashboard's inventory summary (Phase 4C): how many plots and how many units there are, how many are
available and sold. Read-only, derived, never stored.

Plots and units are DIFFERENT inventory and are never added together: there is no combined total anywhere in the
result. A package sale (a house sold with the plot it stands on) is one Sale; it makes one plot sold and one unit
sold, which is exactly what the two boards show, and it is reported once more as `packages_sold`, an informational
count of sales, not a third kind of inventory.

The definitions are the boards' own, so a total here always equals the sum of the estates' boards:
  - the plots (or units) of an estate of the company, owned by that company (the board lists no others);
  - sold means an ACTIVE sale of the same company on that plot (or unit), taken from the boards' own subqueries
    (plot_status.active_sales_of_the_plots_company, unit_status.active_sales_of_the_units_company);
  - fully paid means amount_paid >= price, as on the boards and the Sales desk. Part paid is sold minus fully paid.
Unlike a board, the summary has no row ceiling: every plot is counted.

`include_payment` is False for roles without view_sales: they receive counts of available and sold only, never the
part-paid or fully-paid split, which is sale information. No buyer, price, amount or date appears anywhere.
While PROPERTY_UNITS_ENABLED is off, units are not read at all and `units` is null.
"""
from django.db.models import Count, Exists, F, Q

from . import plot_status, unit_status
from .models import Estate, Plot, PropertyUnit, Sale
from .property_categories import HOUSE_CATEGORIES, PropertyCategory
from .sale_inventory import category_label_of, of_kind


def _plots(company):
    active = plot_status.active_sales_of_the_plots_company()
    return (Plot.objects.filter(company_id=company.id, estate__company_id=company.id)
            .annotate(is_sold=Exists(active), is_fully_paid=Exists(active.filter(amount_paid__gte=F("price")))))


def _units(company):
    active = unit_status.active_sales_of_the_units_company()
    return (PropertyUnit.objects.filter(company_id=company.id, estate__company_id=company.id)
            .annotate(is_sold=Exists(active), is_fully_paid=Exists(active.filter(amount_paid__gte=F("price")))))


COUNTS = dict(
    total=Count("pk"),
    sold=Count("pk", filter=Q(is_sold=True)),
    fully_paid=Count("pk", filter=Q(is_sold=True, is_fully_paid=True)),
)


def _block(row, include_payment):
    out = {"total": row["total"], "available": row["total"] - row["sold"], "sold": row["sold"]}
    if include_payment:
        out["part_paid"] = row["sold"] - row["fully_paid"]
        out["fully_paid"] = row["fully_paid"]
    return out


def _grouped(queryset, key):
    return {row[key]: row for row in queryset.values(key).annotate(**COUNTS).order_by()}


def summary(company, include_payment=False, units_enabled=False):
    plots = _plots(company)
    plot_totals = plots.aggregate(**COUNTS)
    plots_by_estate = _grouped(plots, "estate_id")

    units = units_by_estate = None
    if units_enabled:
        unit_qs = _units(company)
        unit_totals = unit_qs.aggregate(**COUNTS)
        units_by_estate = _grouped(unit_qs, "estate_id")
        by_category = _grouped(unit_qs, "category")
        houses = PropertyUnit.objects.filter(
            company_id=company.id, estate__company_id=company.id, category__in=HOUSE_CATEGORIES,
        ).aggregate(total=Count("pk"), linked=Count("pk", filter=Q(underlying_plot__isnull=False)))
        packages = Sale.objects.filter(company_id=company.id, status=Sale.Status.ACTIVE).filter(of_kind("package")).count()
        units = {
            **_block(unit_totals, include_payment),
            "by_category": [
                {"category": code, "label": category_label_of(code), **_block(by_category[code], include_payment)}
                for code in PropertyCategory.values if code in by_category
            ],
            "houses": {"total": houses["total"], "linked": houses["linked"], "unlinked": houses["total"] - houses["linked"]},
            "packages_sold": packages,
        }

    empty = {"total": 0, "sold": 0, "fully_paid": 0}
    estates = []
    for estate in Estate.objects.filter(company_id=company.id).order_by("name", "pk"):
        row = {"estate_id": estate.pk, "estate": estate.name,
               "plots": _block(plots_by_estate.get(estate.pk, empty), include_payment=False),
               "units": None}
        if units_enabled:
            row["units"] = _block(units_by_estate.get(estate.pk, empty), include_payment=False)
        estates.append(row)

    return {
        "units_enabled": bool(units_enabled),
        "plots": _block(plot_totals, include_payment),
        "units": units,
        "by_estate": estates,
    }
