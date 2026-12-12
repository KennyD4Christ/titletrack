"""How a sale reaches an estate and a label, in ONE place (Phase 3B).

A sale carries a plot, a unit, or both (a package: a house with the plot it stands on). Its estate is therefore
derived: the plot's estate when there is a plot, otherwise the unit's. (For a package the two are the same estate; the
link trigger guarantees it and `manage.py check_inventory_integrity` reports a sale where they differ.) There is no
stored Sale.estate column, so nothing here can disagree with the inventory.

Everything that used to say `plot__estate`, `sale__plot__estate`, `plot.estate` or `plot.plot_number` for a SALE goes
through this module, so a unit-only sale lands in the right estate, in the right total, behind the right filter, and
never raises or silently drops out. Two forms of every helper:
  - query helpers, for filtering, annotating and grouping; `prefix` is the path from the model being queried to the
    sale ("" for a Sale queryset, "sale__" for an Obligation or SaleDocument queryset);
  - Python helpers, for a sale object a serializer already holds (the querysets select_related the plot, the unit and
    their estates, so these do not query).

Not here, on purpose: the plot board and unit board (tracker/plot_status.py, tracker/unit_status.py) start from the
inventory, not from a sale, and are unchanged.
"""
from django.db.models import F, Q
from django.db.models.functions import Coalesce


# ---------------------------------------------------------------------------------------------------- query helpers
def estate_id_expr(prefix=""):
    """The sale's estate id, for annotate()/values() (a plain Coalesce, so it can be grouped on)."""
    return Coalesce(F(f"{prefix}plot__estate_id"), F(f"{prefix}unit__estate_id"))


def estate_name_expr(prefix=""):
    return Coalesce(F(f"{prefix}plot__estate__name"), F(f"{prefix}unit__estate__name"))


def in_estate(estate_id, prefix=""):
    """A Q that keeps the sales (or rows reaching a sale) in this estate, whichever way they reach it. A sale joins one
    plot and one unit at most, so this cannot return a row twice."""
    return Q(**{f"{prefix}plot__estate_id": estate_id}) | Q(**{f"{prefix}unit__estate_id": estate_id})


def matches_inventory_text(value, prefix=""):
    """A Q for a search box: the plot number or the unit identifier contains the text."""
    return (Q(**{f"{prefix}plot__plot_number__icontains": value})
            | Q(**{f"{prefix}unit__identifier__icontains": value}))


def select_related_paths(prefix=""):
    """The select_related() paths that make the Python helpers below free of queries."""
    return [f"{prefix}plot__estate", f"{prefix}unit__estate"]


# -------------------------------------------------------------------------------------------------- python helpers
def kind_of(sale):
    """"package" (plot and unit), "plot" or "unit"."""
    if sale.plot_id is not None and sale.unit_id is not None:
        return "package"
    return "plot" if sale.plot_id is not None else "unit"


def plot_number_of(sale):
    """The plot's number, or None for a unit-only sale. The API field stays `plot_number` and is null in that case."""
    return sale.plot.plot_number if sale.plot_id is not None else None


def _estate_holder(sale):
    if sale.plot_id is not None:
        return sale.plot
    return sale.unit if sale.unit_id is not None else None


def estate_id_of(sale):
    holder = _estate_holder(sale)
    return holder.estate_id if holder is not None else None


def estate_name_of(sale):
    holder = _estate_holder(sale)
    return holder.estate.name if holder is not None else None
