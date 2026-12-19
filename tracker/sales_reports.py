"""Sales reports by kind of sale (Phase 4D-1). Read-only, derived, never stored.

A sale is one of three kinds, read from the sale's own plot and unit columns exactly as `sale_inventory.of_kind` and
`kind_of` read them: "plot" (land only), "unit" (a unit on its own) or "package" (a house together with the plot it
stands on). A package is ONE Sale row, so it is one sale in every sale-based figure here and never counted twice. The
three kinds are disjoint, so the rows of a report add up to its total (the buyers counts are the one exception: a buyer
can hold sales of several kinds, so buyers are counted distinct per row and per total, never summed).

What is NOT here, on purpose:
  - Exposure keeps its definition. `exposure_by_kind` takes the very queryset `services.exposure_sales` returns and only
    splits it; its total is `services.exposure` itself, and the rows add up to it. Balance due, contract value and
    buyer debt are different figures with different names and are never used as exposure.
  - Plots and units are never merged in INVENTORY figures. `estate_summary` carries the plot block and the unit block
    of each estate side by side (taken from tracker/inventory_summary.py, which stays the one place that counts them)
    next to the estate's SALES by kind. A package is one plot sold and one unit sold in the inventory blocks and one sale
    in the sales block, as on the boards.

Cancelled sales. `services.cancel_sale` changes the status and records who, when and why. It does not reverse a
payment, touch `amount_paid` or write a refund, and a cancelled sale refuses new payments and reversals. The system
therefore holds NO refund information. Payments recorded on a cancelled sale are reported under their own name,
`payments_recorded`, in a block of their own; they are never part of `collected` or of exposure, and nothing here
says or implies that they were refunded or kept.

The report functions are not gated by PROPERTY_UNITS_ENABLED: they read Sale rows only, so a unit sale recorded while
the feature was on stays in the figures, and the exposure figures always reconcile. Only the inventory blocks that come
from inventory_summary follow the gate (units are null while it is off).
"""
from decimal import Decimal

from django.db.models import Case, CharField, Count, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Greatest

from . import inventory_summary, services
from .models import Sale
from .sale_inventory import KINDS, estate_id_expr, of_kind

ZERO = Decimal("0")
KIND_LABELS = {"plot": "Plot only", "unit": "Unit only", "package": "House and plot package"}


def kind_expr(prefix=""):
    """The sale's kind as a value the database can group on. Built from `of_kind`, so it cannot disagree with the
    `sale_kind` filter or the serialized `sale_kind`. (A sale with neither a plot nor a unit cannot exist: the
    sale_has_plot_or_unit constraint forbids it.)"""
    return Case(*[When(of_kind(kind, prefix), then=Value(kind)) for kind in KINDS],
                default=Value(""), output_field=CharField())


def _money(value):
    return value if value is not None else ZERO


def sales_by_kind(company, include_money=True):
    """Active sales and cancelled sales, each split into plot / unit / package, plus a total of the three.

    active[kind]:    sales, buyers, contract_value, collected, balance_due, fully_paid, part_paid
    cancelled[kind]: sales, contract_value, payments_recorded   (no collected, no balance: see the module notes)

    `collected` is money recorded on ACTIVE sales. `balance_due` is, per sale, the price not yet paid (never below
    zero), summed. Neither is exposure. `fully_paid` means amount_paid >= price, as on the boards.

    `include_money=False` is the counts-only report for a role that may not see company-wide money. The money is not
    computed and not returned (the keys do not exist, as on the public plot board), and neither are the payment-state
    counts (fully_paid, part_paid), which describe collection across the whole book:
    active[kind]:    sales, buyers
    cancelled[kind]: sales"""
    if not include_money:
        return _sales_by_kind_counts(company)
    base = Sale.objects.filter(company=company).order_by()
    rows = (base.annotate(kind=kind_expr()).values("status", "kind").annotate(
        sales=Count("id"),
        buyers=Count("buyer", distinct=True),
        contract_value=Sum("price"),
        paid=Sum("amount_paid"),
        balance_due=Sum(Greatest(F("price") - F("amount_paid"), Value(ZERO),
                                 output_field=DecimalField(max_digits=14, decimal_places=2))),
        fully_paid=Count("id", filter=Q(amount_paid__gte=F("price"))),
    ))
    distinct_buyers = {r["status"]: r["buyers"] for r in
                       base.values("status").annotate(buyers=Count("buyer", distinct=True))}
    by = {(r["status"], r["kind"]): r for r in rows}

    def empty_active():
        return {"sales": 0, "buyers": 0, "contract_value": ZERO, "collected": ZERO, "balance_due": ZERO,
                "fully_paid": 0, "part_paid": 0}

    def empty_cancelled():
        return {"sales": 0, "contract_value": ZERO, "payments_recorded": ZERO}

    active = {}
    cancelled = {}
    for kind in KINDS:
        r = by.get((Sale.Status.ACTIVE, kind))
        block = empty_active()
        if r:
            block.update(sales=r["sales"], buyers=r["buyers"], contract_value=_money(r["contract_value"]),
                         collected=_money(r["paid"]), balance_due=_money(r["balance_due"]),
                         fully_paid=r["fully_paid"], part_paid=r["sales"] - r["fully_paid"])
        active[kind] = block
        r = by.get((Sale.Status.CANCELLED, kind))
        block = empty_cancelled()
        if r:
            block.update(sales=r["sales"], contract_value=_money(r["contract_value"]),
                         payments_recorded=_money(r["paid"]))
        cancelled[kind] = block

    total = empty_active()
    for block in active.values():
        for key in total:
            if key != "buyers":
                total[key] += block[key]
    total["buyers"] = distinct_buyers.get(Sale.Status.ACTIVE, 0)
    active["total"] = total

    cancelled_total = empty_cancelled()
    for block in cancelled.values():
        for key in cancelled_total:
            cancelled_total[key] += block[key]
    cancelled["total"] = cancelled_total
    return {"active": active, "cancelled": cancelled, "refunds_tracked": False}


def _sales_by_kind_counts(company):
    """The counts-only half of sales_by_kind: the query itself selects no money column, so there is nothing to leak."""
    base = Sale.objects.filter(company=company).order_by()
    rows = base.annotate(kind=kind_expr()).values("status", "kind").annotate(
        sales=Count("id"), buyers=Count("buyer", distinct=True))
    distinct_buyers = {r["status"]: r["buyers"] for r in
                       base.values("status").annotate(buyers=Count("buyer", distinct=True))}
    by = {(r["status"], r["kind"]): r for r in rows}
    active, cancelled = {}, {}
    for kind in KINDS:
        r = by.get((Sale.Status.ACTIVE, kind))
        active[kind] = {"sales": r["sales"] if r else 0, "buyers": r["buyers"] if r else 0}
        r = by.get((Sale.Status.CANCELLED, kind))
        cancelled[kind] = {"sales": r["sales"] if r else 0}
    active["total"] = {"sales": sum(block["sales"] for block in active.values()),
                       "buyers": distinct_buyers.get(Sale.Status.ACTIVE, 0)}      # distinct, never a sum of the rows
    cancelled["total"] = {"sales": sum(block["sales"] for block in cancelled.values())}
    return {"active": active, "cancelled": cancelled}


def exposure_by_kind(company):
    """Exposure, split by kind of sale. Exposure itself is `services.exposure`, unchanged: the total here IS that
    function's answer, and the three rows are the same sales (services.exposure_sales) grouped by kind, so they add up
    to it (amounts, sales, fully-paid amounts); buyers are distinct per row and per total, not additive."""
    def grouped(sales):
        return {r["kind"]: r for r in sales.annotate(kind=kind_expr()).order_by().values("kind").annotate(
            amount=Sum("amount_paid"), buyers=Count("buyer", distinct=True), sales=Count("id"))}

    everything = grouped(services.exposure_sales(company))
    fully_paid = grouped(services.exposure_sales(company).filter(fully_paid_on__isnull=False))
    total = services.exposure(company)
    paid_total = services.exposure(company, fully_paid_only=True)
    rows = []
    for kind in KINDS:
        r, p = everything.get(kind), fully_paid.get(kind)
        rows.append({
            "kind": kind, "label": KIND_LABELS[kind],
            "amount": _money(r["amount"]) if r else ZERO, "buyers": r["buyers"] if r else 0,
            "sales": r["sales"] if r else 0,
            "fully_paid_amount": _money(p["amount"]) if p else ZERO,
        })
    return {"amount": total["amount"], "buyers": total["buyers"], "sales": total["sales"],
            "fully_paid_amount": paid_total["amount"], "fully_paid_buyers": paid_total["buyers"],
            "by_kind": rows}


def estate_summary(company, include_payment=False, units_enabled=False):
    """Per estate: the plot block and the unit block of the INVENTORY (from inventory_summary; units are null while
    the feature is off) beside the estate's ACTIVE SALES by kind and its cancelled count. A package is one sale in
    `sales` and, in the inventory blocks, one plot sold and one unit sold. `include_payment` (a role that may see
    sales) adds `collected` and `contract_value` of the estate's active sales; without it no money appears.

    An estate's sales are those whose plot is in it, else whose unit is (tracker/sale_inventory.py)."""
    inventory = inventory_summary.summary(company, include_payment=False, units_enabled=units_enabled)

    rows = (Sale.objects.filter(company=company).order_by()
            .annotate(est_id=estate_id_expr(), kind=kind_expr())
            .values("est_id", "kind", "status")
            .annotate(sales=Count("id"), paid=Sum("amount_paid"), contract_value=Sum("price")))

    def blank():
        out = {"plot": 0, "unit": 0, "package": 0, "total": 0, "cancelled": 0}
        if include_payment:
            out.update(collected=ZERO, contract_value=ZERO)
        return out

    per_estate, totals = {}, blank()
    for r in rows:
        for bucket in (per_estate.setdefault(r["est_id"], blank()), totals):
            if r["status"] == Sale.Status.CANCELLED:
                bucket["cancelled"] += r["sales"]
                continue
            if r["kind"] in KINDS:
                bucket[r["kind"]] += r["sales"]
            bucket["total"] += r["sales"]
            if include_payment:
                bucket["collected"] += _money(r["paid"])
                bucket["contract_value"] += _money(r["contract_value"])

    return {
        "units_enabled": bool(units_enabled),
        "sales": totals,
        "by_estate": [
            {"estate_id": e["estate_id"], "estate": e["estate"], "plots": e["plots"], "units": e["units"],
             "sales": per_estate.get(e["estate_id"], blank())}
            for e in inventory["by_estate"]
        ],
    }
