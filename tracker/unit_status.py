"""What state is each unit in? Derived, never stored. The unit counterpart of tracker/plot_status.py.

Exactly as for plots, a unit's state comes only from its Sale rows, by the rule the database itself enforces (the
partial unique index one_active_sale_per_unit):
  - no active sale on the unit  -> available
  - an active sale              -> sold, and the sale is part paid or fully paid
A cancelled sale frees the unit, so it counts for nothing here (it still counts as history: see unit_has_sales).
There is no status column on PropertyUnit, no cache and no manual flag.

TWO KINDS OF SALE REFERENCE A UNIT, and both are read the same way, through Sale.unit:
  - a unit-only sale (no plot): an apartment, a shop, an office, or a house that is not linked to a plot;
  - a package sale (plot and unit): a house sold together with the plot it stands on. The sale also holds the plot,
    so the plot board shows the plot as sold with the same sale id (tracker/plot_status.py is unchanged).

Company isolation is part of the query, as in plot_status: a unit is listed only under an estate of its own company,
and a sale counts only if it belongs to the same company as the unit. The database already guarantees the second
(sale_unit_land_company_fk); the filter is kept so the query stays correct on its own.

Fully paid means amount_paid >= price, exactly as for plots. One query for a whole estate, however many units it has.
"""
from django.db.models import Exists, F, OuterRef, Subquery

from .models import PropertyUnit, Sale
from .plot_status import AVAILABLE, FULLY_PAID, PART_PAID, SOLD, board_max_plots  # noqa: F401  (re-exported)


def unit_has_sales(unit):
    """True if the unit has EVER had a sale: active or cancelled. Deliberately not limited to the unit's company or to
    active sales: history is history, and the answer decides whether the unit may be removed, whether its plot link
    may change, and whether renaming or editing it needs a reason."""
    return Sale.objects.filter(unit_id=unit.pk).exists()


def active_sales_of_the_units_company():
    """The active sales that count for a unit (to be used inside a PropertyUnit query): same unit, same company."""
    return Sale.objects.filter(unit=OuterRef("pk"), company_id=OuterRef("company_id"), status=Sale.Status.ACTIVE)


def units_with_status(estate, category=None):
    """The estate's units (optionally of one category), each annotated with `active_sale_id` (None when available)
    and `fully_paid`, in a stable order (canonical key, then id). Only units of the estate's own company are listed."""
    active = active_sales_of_the_units_company()
    queryset = PropertyUnit.objects.filter(estate=estate, company_id=estate.company_id)
    if category:
        queryset = queryset.filter(category=category)
    return (queryset
            .annotate(active_sale_id=Subquery(active.values("pk")[:1]),
                      fully_paid=Exists(active.filter(amount_paid__gte=F("price"))))
            .order_by("identifier_key", "pk"))


def status_of(unit):
    """AVAILABLE or SOLD, for a unit from units_with_status."""
    return SOLD if unit.active_sale_id is not None else AVAILABLE


def payment_state_of(unit):
    """PART_PAID or FULLY_PAID for a sold unit; None for an available one."""
    if unit.active_sale_id is None:
        return None
    return FULLY_PAID if unit.fully_paid else PART_PAID
