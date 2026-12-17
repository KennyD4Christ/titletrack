"""What each CSV export contains (Phase 4D-2): the fixed columns and the rows, as plain Python values.

Nothing here knows about HTTP, permissions or CSV syntax (api/csv_export.py and api/views/exports.py do). Nothing here
writes. Four exports, each with a FIXED header that never changes with the PROPERTY_UNITS_ENABLED gate (a column that
does not apply is an empty cell):

  sales      one row per Sale (a package is ONE row, with both its plot and its unit). Buyer name, price and payments:
             for a role that may see sales only (api/views/exports.py).
  exposure   aggregate only: the company, each kind of sale, each estate. No buyer, no sale row, no identifier.
  inventory  per estate: plots total / available / sold and units total / available / sold. Counts only.
  units      one row per unit: identifier, category, estate, block, floor, status, linked plot. INVENTORY ONLY: no buyer,
             price, payment or sale id, however the unit was sold.

Money is never mixed across cancelled and active sales (see tracker/sales_reports.py): in the sales export a cancelled
sale has an empty `collected`, `balance_due` and `payment_state`, and its recorded money is in its own column,
`payments_on_cancelled_sale`, so a column that is summed can never contain both.
"""
from decimal import Decimal

from django.db.models import Subquery
from django.utils import timezone

from . import inventory_summary, reports, sales_reports, unit_status
from .models import PropertyUnit, Sale
from .sale_inventory import (
    category_label_of, estate_name_of, kind_of, plot_number_of, select_related_paths, unit_identifier_of)
from .property_categories import PropertyCategory

ZERO = Decimal("0")

SALES_COLUMNS = (
    "sale_id", "status", "sale_kind", "estate", "plot_number", "unit_identifier", "unit_category", "unit_block",
    "unit_floor", "buyer_name", "sale_date", "price", "collected", "balance_due", "payment_state", "fully_paid_on",
    "cancelled_on", "payments_on_cancelled_sale",
)
EXPOSURE_COLUMNS = ("level", "name", "amount", "buyers", "sales", "fully_paid_amount")
INVENTORY_COLUMNS = ("estate", "plots_total", "plots_available", "plots_sold", "units_total", "units_available",
                     "units_sold")
UNIT_COLUMNS = ("estate", "unit_identifier", "category", "block", "floor", "status", "linked_plot_number")


def sales_queryset(company):
    """The company's sales, newest first: the Sales desk's own ordering, with the plot, unit and estate loaded."""
    return (Sale.objects.filter(company=company)
            .select_related(*select_related_paths(), "buyer")
            .order_by("-sale_date", "-id"))


def sale_row(sale):
    cancelled = sale.status == Sale.Status.CANCELLED
    unit = sale.unit if sale.unit_id is not None else None
    balance = max(sale.price - sale.amount_paid, ZERO)
    return [
        sale.pk, sale.status, kind_of(sale), estate_name_of(sale), plot_number_of(sale), unit_identifier_of(sale),
        category_label_of(unit.category) if unit else None, unit.block if unit else None,
        unit.floor if unit else None,
        sale.buyer.full_name, sale.sale_date, sale.price,
        None if cancelled else sale.amount_paid,
        None if cancelled else balance,
        None if cancelled else ("fully_paid" if sale.amount_paid >= sale.price else "part_paid"),
        sale.fully_paid_on,
        timezone.localtime(sale.cancelled_at).date() if cancelled and sale.cancelled_at else None,
        sale.amount_paid if cancelled else None,
    ]


def exposure_rows(company):
    """Company total, then each kind of sale, then each estate. Every figure is the existing exposure
    (`services.exposure_sales`) split a different way; the estate rows are the dashboard's own by-estate figures. The
    estate rows have no fully-paid amount (the dashboard does not split it by estate): that cell is empty."""
    exposure = sales_reports.exposure_by_kind(company)
    rows = [["company", "All sales", exposure["amount"], exposure["buyers"], exposure["sales"],
             exposure["fully_paid_amount"]]]
    for kind in exposure["by_kind"]:
        rows.append(["kind", kind["label"], kind["amount"], kind["buyers"], kind["sales"], kind["fully_paid_amount"]])
    for estate in reports.by_estate(company):
        rows.append(["estate", estate["estate"], estate["amount"], estate["buyers"], estate["sales"], None])
    return rows


def inventory_rows(company, units_enabled):
    """One row per estate. The unit columns are empty while the unit feature is off (inventory_summary's own rule)."""
    summary = inventory_summary.summary(company, include_payment=False, units_enabled=units_enabled)
    rows = []
    for estate in summary["by_estate"]:
        plots, units = estate["plots"], estate["units"]
        rows.append([estate["estate"], plots["total"], plots["available"], plots["sold"],
                     *((units["total"], units["available"], units["sold"]) if units else (None, None, None))])
    return rows


def unit_queryset(company, estate_id=None, category=None):
    """The company's units with their derived availability (tracker/unit_status.py), in a stable order. Only the
    inventory's own columns are read: no sale is loaded, only whether an active one exists."""
    queryset = (PropertyUnit.objects.filter(company_id=company.pk, estate__company_id=company.pk)
                .select_related("estate", "underlying_plot")
                .annotate(active_sale_id=Subquery(
                    unit_status.active_sales_of_the_units_company().values("pk")[:1]))
                .order_by("estate__name", "identifier_key", "pk"))
    if estate_id is not None:
        queryset = queryset.filter(estate_id=estate_id)
    if category:
        queryset = queryset.filter(category=category)
    return queryset


def unit_row(unit):
    return [unit.estate.name, unit.identifier, category_label_of(unit.category), unit.block or None, unit.floor,
            unit_status.status_of(unit),
            unit.underlying_plot.plot_number if unit.underlying_plot_id is not None else None]


CATEGORY_CODES = tuple(PropertyCategory.values)
