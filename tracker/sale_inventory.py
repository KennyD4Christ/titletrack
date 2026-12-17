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

from .property_categories import PropertyCategory

# The three kinds of sale, as kind_of() reports them and as the Sales desk's `sale_kind` filter accepts them. They are
# the same strings as tracker.services.SALE_PLOT / SALE_UNIT / SALE_PACKAGE (a test pins the two together); they are
# repeated here because services imports this module.
KIND_PLOT, KIND_UNIT, KIND_PACKAGE = "plot", "unit", "package"
KINDS = (KIND_PLOT, KIND_UNIT, KIND_PACKAGE)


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


def of_kind(kind, prefix=""):
    """A Q that keeps the sales (or rows reaching a sale) of one kind. Built only from the plot and unit columns of
    the sale itself, exactly as kind_of() reads them, so the filter and the serialized `sale_kind` cannot disagree."""
    has_plot, has_unit = f"{prefix}plot__isnull", f"{prefix}unit__isnull"
    if kind == KIND_PACKAGE:
        return Q(**{has_plot: False, has_unit: False})
    if kind == KIND_PLOT:
        return Q(**{has_plot: False, has_unit: True})
    if kind == KIND_UNIT:
        return Q(**{has_plot: True, has_unit: False})
    raise ValueError(f"Unknown sale kind {kind!r}.")


def select_related_paths(prefix=""):
    """The select_related() paths that make the Python helpers below free of queries."""
    return [f"{prefix}plot__estate", f"{prefix}unit__estate"]


# -------------------------------------------------------------------------------------------------- python helpers
def kind_of(sale):
    """"package" (plot and unit), "plot" or "unit"."""
    if sale.plot_id is not None and sale.unit_id is not None:
        return KIND_PACKAGE
    return KIND_PLOT if sale.plot_id is not None else KIND_UNIT


def plot_number_of(sale):
    """The plot's number, or None for a unit-only sale. The API field stays `plot_number` and is null in that case."""
    return sale.plot.plot_number if sale.plot_id is not None else None


def category_label_of(code):
    """The backend's own label for a category code (\"Detached house\"); the code itself if it is not a known one."""
    if not code:
        return None
    try:
        return PropertyCategory(code).label
    except ValueError:
        return code


def unit_identifier_of(sale):
    """The unit's identifier, or None for a plot-only sale. (The querysets select_related the unit: no query.)"""
    return sale.unit.identifier if sale.unit_id is not None else None


def unit_category_of(sale):
    return sale.unit.category if sale.unit_id is not None else None


def unit_category_label_of(sale):
    return category_label_of(unit_category_of(sale))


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
