import re
from dataclasses import dataclass, field as dc_field
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from .importing import clean_amount, clean_date
from .models import (
    Buyer, Estate, Obligation, ObligationEvent, ObligationType, Payment, Plot, PropertyUnit, Sale, SaleDocument,
    SaleEvent,
)
from .canonical import canonical_key
from .property_categories import category_allows_underlying_plot
from .sale_inventory import select_related_paths
from .unit_inventory_services import CHECK_VIOLATION, FOREIGN_KEY_VIOLATION, UNIQUE_VIOLATION, UNIT_SALE_FK, _db_error


class SaleStateError(Exception):
    """The sale is in the wrong state for this action (for example: editing a cancelled sale's obligations)."""


class PlotOccupied(SaleStateError):
    """The plot already has an active sale. `.sale` is that sale (buyer, plot and estate are loaded)."""

    def __init__(self, sale):
        self.sale = sale
        super().__init__(
            f"Plot {sale.plot.plot_number} in {sale.plot.estate.name} already has an active sale "
            f"to {sale.buyer.full_name}.")


class PlotChanged(SaleStateError):
    """The plot was renamed or removed after the person (or the file) picked it, so the sale was NOT recorded.
    Nothing was written; picking the plot again and retrying is the way forward. `.removed` says which."""

    def __init__(self, message, *, removed):
        self.removed = removed
        super().__init__(message)


class UnitOccupied(SaleStateError):
    """The unit already has an active sale. `.sale` is that sale (buyer, unit and estate are loaded)."""

    code = "unit_occupied"

    def __init__(self, sale):
        self.sale = sale
        super().__init__(
            f"Unit {sale.unit.identifier} in {sale.unit.estate.name} already has an active sale "
            f"to {sale.buyer.full_name}.")


class UnitChanged(SaleStateError):
    """The unit was removed, or its plot link changed, after the person picked it, so the sale was NOT recorded.
    Nothing was written; picking the unit again and retrying is the way forward. `.removed` says which."""

    code = "unit_changed"

    def __init__(self, message, *, removed):
        self.removed = removed
        super().__init__(message)


class SaleInventoryConflict(SaleStateError):
    """The plot / unit combination asked for breaks a linked-house rule in the current state. `.code` says which:
      plot_has_linked_house   a plot with a linked house was offered as land alone;
      house_requires_plot     a linked house was offered without its plot;
      house_not_linked        a package was asked for, but the house is not linked to any plot;
      package_plot_mismatch   a package was asked for with a plot other than the one the house stands on.
    Nothing was written. The caller can fix the choice (sell the package, or link or unlink the house first)."""

    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


# What a sale sells. A sale carries a plot, a unit, or both (Sale.plot, Sale.unit).
SALE_PLOT, SALE_UNIT, SALE_PACKAGE = "plot", "unit", "package"
SALE_TYPES = (SALE_PLOT, SALE_UNIT, SALE_PACKAGE)


TRACKED_FIELDS = (
    "status", "stage", "owner", "department", "external_party",
    "reason", "next_action", "next_review_date",
)

CENT = Decimal("0.01")
MAX_AMOUNT = Decimal(10) ** 12
EARLIEST_YEAR = 1990


def _ser(value):
    if value is None:
        return None
    if hasattr(value, "pk"):
        return value.pk
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


# ---------- input checks (same limits as the spreadsheet import) ----------

def _money(value, label):
    """A positive or negative amount with at most two decimals, below 10^12. Raises ValueError."""
    try:
        amount = clean_amount(value)
    except ValueError:
        raise ValueError(f"{label} is not a valid amount.") from None
    if not amount.is_finite():
        raise ValueError(f"{label} is not a valid amount.")
    if abs(amount) >= MAX_AMOUNT:
        raise ValueError(f"{label} is too large.")
    if amount != amount.quantize(CENT):
        raise ValueError(f"{label} can have at most two decimal places.")
    return amount.quantize(CENT)


def _checked_date(value, label):
    try:
        day = clean_date(value)
    except ValueError:
        raise ValueError(f"{label} is not a valid date.") from None
    if day.year < EARLIEST_YEAR or day > timezone.localdate() + timedelta(days=1):
        raise ValueError(f"{label} is implausible (before {EARLIEST_YEAR} or in the future).")
    return day


def _clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _key(value):
    return _clean_text(value).casefold()


def _required_text(value, label, limit):
    text = _clean_text(value)
    if not text:
        raise ValueError(f"{label} is required.")
    if len(text) > limit:
        raise ValueError(f"{label} is too long (maximum {limit} characters).")
    return text


def _log_sale(sale, actor, action, changes=None, note=""):
    return SaleEvent.objects.create(
        company_id=sale.company_id, sale=sale, actor=actor, action=action, changes=changes or {}, note=note)


# ---------- writes ----------

@transaction.atomic
def generate_obligations(sale):
    """Create any obligations this sale is now entitled to. Safe to call repeatedly.

    Legacy sales only: a document-managed sale gets exactly the documents chosen for it, never automatic ones.
    Only active types flagged auto_generate take part, and a type is skipped when the sale already has a
    document of any state for the same catalogue entry, whichever of the entry's work types it was created
    under: an owed document already has its own obligation, so generating another would duplicate it."""
    created = []
    if sale.status != Sale.Status.ACTIVE or sale.documents_managed:
        return created
    documented = set(SaleDocument.objects.filter(sale=sale).values_list("document_type_id", flat=True))
    for t in ObligationType.objects.filter(company=sale.company, is_active=True, auto_generate=True):
        if t.catalogue_entry_id in documented:
            continue
        if t.trigger == ObligationType.Trigger.ON_FULL_PAYMENT:
            if sale.fully_paid_on is None:
                continue
            start = sale.fully_paid_on
        else:
            start = sale.sale_date
        obj, was_created = Obligation.objects.get_or_create(
            sale=sale,
            obligation_type=t,
            defaults=dict(
                company=sale.company,
                started_on=start,
                due_date=start + timedelta(days=t.sla_days),
                department=t.default_department,
            ),
        )
        if was_created:
            ObligationEvent.objects.create(company=sale.company, obligation=obj, note="Created automatically")
            created.append(obj)
    return created


def _lock_plot_for_sale(company, plot, expected_plot_number=None):
    """Lock the plot's row and re-read it, so a sale is only ever recorded against the plot that was picked.

    The plot instance a caller holds can be out of date: an inventory manager may have renamed or removed the
    plot since it was read. This takes the row lock FOR NO KEY UPDATE and returns the row as it is NOW (after any
    wait, PostgreSQL re-reads the row, or finds it gone). That lock conflicts with the FOR UPDATE that
    inventory_services.rename_plot and remove_plot take, so exactly one of the two goes first:
      - the sale first: the rename or removal waits for the sale's transaction, then sees the sale (a rename then
        needs a reason; a removal is refused);
      - the rename or removal first: the sale finds the plot gone or renamed, and is refused here, before any
        row is written.
    A weaker lock than FOR UPDATE is enough, and it leaves other transactions free to insert rows that point at
    the plot (the audit trail, for one).

    The picked plot is whatever the caller says it is: `expected_plot_number` (what a person typed, or the file
    row said) when given, and in any case the plot_key the passed instance was read with. Either differing from
    the locked row means the plot was renamed. Raises PlotChanged (renamed or removed), PermissionDenied (another
    company's plot), ValueError (an unsaved plot).

    Lock order, for anyone adding to this: one plot row at a time, and nothing else is locked while waiting for
    it, so a single sale cannot deadlock with a rename or a removal. A transaction that records several sales
    (an import) takes its plot locks in row order, as it has always taken its unique-index waits in row order."""
    if plot.pk is None:
        raise ValueError("The plot must be saved before it can be sold.")
    try:
        locked = Plot.objects.select_for_update(no_key=True).get(pk=plot.pk)
    except Plot.DoesNotExist:
        raise PlotChanged(
            f"Plot {plot.plot_number!r} no longer exists: it was removed while this sale was being prepared, so "
            "nothing was recorded. Choose the plot again.", removed=True) from None
    if locked.company_id != company.pk:
        raise PermissionDenied("Plot belongs to another company.")
    picked = expected_plot_number if expected_plot_number is not None else plot.plot_number
    renamed = (
        (expected_plot_number is not None and _key(expected_plot_number) != locked.plot_key)
        or (bool(plot.plot_key) and plot.plot_key != locked.plot_key)
        or (plot.estate_id is not None and plot.estate_id != locked.estate_id))
    if renamed:
        raise PlotChanged(
            f"Plot {_clean_text(picked)!r} is now numbered {locked.plot_number!r}: it was renamed while this sale "
            "was being prepared, so nothing was recorded. Check the plot number and try again.", removed=False)
    return locked


def _active_sale_on_unit(unit):
    return (Sale.objects.filter(unit=unit, status=Sale.Status.ACTIVE)
            .select_related("unit__estate", "buyer").first())


def _linked_house_of(plot):
    """The house linked to this plot (PropertyUnit.underlying_plot), or None. Exact only while the plot row is locked."""
    return PropertyUnit.objects.filter(underlying_plot=plot).only("identifier").first()


def _lock_inventory_for_sale(company, plot, unit, expected_plot_number=None, estate=None):
    """Lock what a sale is about to sell, check it, and return (plot, unit) as they are NOW (None for the one a sale
    does not hold). Three kinds of sale, told apart by what is passed:

      plot only    `plot` and no unit   land alone (the original sale). Refused if a house is linked to the plot.
      unit only    `unit` and no plot   an apartment, shop, office, or a house that is NOT linked to a plot.
      package      `plot` and `unit`    a house together with the plot it stands on (Sale.plot = its underlying plot).

    A linked house is never sold without its plot, and a linked plot is never sold without its house. The database
    enforces both (the composite foreign key sale_unit_land_company_fk and the trigger tracker_sale_guard); the
    checks here give the clear answer first, and they are EXACT because they run under the locks below.

    LOCK ORDER (the protocol of Phases 2A-3B, which reinstate_sale and the link services follow too): the plot row,
    then the unit row, both FOR NO KEY UPDATE, one row at a time, then (in create_sale) the insert. Those locks
    conflict with the FOR UPDATE that renaming, removing and re-linking take and with each other, so two sales of the
    same plot or unit run one at a time, and a sale and a link of the same plot are ordered by the plot lock.
    Which plot to lock depends on the unit's link, so it is read first WITHOUT a lock and verified once the locks are
    held: if the link moved in between, this raises UnitChanged (nothing written) rather than lock the plot out of
    order.

    Raises PlotChanged / UnitChanged (renamed or removed meanwhile), PermissionDenied (another company's record),
    ValueError (a combination that can never be valid, or the unit is in another estate than `estate`),
    SaleInventoryConflict (a linked-house rule), UnitOccupied (the unit already has an active sale).
    A plot that is already sold is still the database's answer (IntegrityError), as for every plot sale before."""
    if unit is None:
        if plot is None:
            raise ValueError("A sale needs a plot, a unit, or both.")
        locked_plot = _lock_plot_for_sale(company, plot, expected_plot_number)
        if estate is not None and locked_plot.estate_id != estate.pk:
            raise ValueError(f"Plot {locked_plot.plot_number!r} is not in {estate.name}.")
        house = _linked_house_of(locked_plot)
        if house is not None:
            raise SaleInventoryConflict(
                "plot_has_linked_house",
                f"Plot {locked_plot.plot_number!r} has a house linked to it ({house.identifier!r}), so it cannot be "
                "sold as land alone. Sell the house together with its plot (a package sale).")
        return locked_plot, None

    if unit.pk is None:
        raise ValueError("The unit must be saved before it can be sold.")
    held = PropertyUnit.objects.filter(pk=unit.pk).values("company_id", "estate_id", "category", "underlying_plot_id").first()
    if held is None:
        raise UnitChanged(
            f"Unit {unit.identifier!r} no longer exists: it was removed while this sale was being prepared, so "
            "nothing was recorded. Choose the unit again.", removed=True)
    if held["company_id"] != company.pk:                      # before anything is locked on another company's behalf
        raise PermissionDenied("Unit belongs to another company.")
    if estate is not None and held["estate_id"] != estate.pk:
        raise ValueError(f"Unit {unit.identifier!r} is not in {estate.name}.")
    linked_id = held["underlying_plot_id"]
    if plot is None:
        if linked_id is not None:
            number = Plot.objects.filter(pk=linked_id).values_list("plot_number", flat=True).first()
            raise SaleInventoryConflict(
                "house_requires_plot",
                f"House {unit.identifier!r} is linked to plot {number!r}, so it can only be sold together with that "
                "plot (a package sale).")
    else:
        if plot.pk is None:
            raise ValueError("The plot must be saved before it can be sold.")
        if not category_allows_underlying_plot(held["category"]):
            raise ValueError(f"Unit {unit.identifier!r} is not a house, so it cannot be sold together with a plot.")
        if linked_id is None:
            raise SaleInventoryConflict(
                "house_not_linked",
                f"House {unit.identifier!r} is not linked to a plot, so it cannot be sold as a package. Link it to "
                "the plot it stands on first, or sell it as a unit on its own.")
        if linked_id != plot.pk:
            raise SaleInventoryConflict(
                "package_plot_mismatch",
                f"House {unit.identifier!r} does not stand on plot {plot.plot_number!r}. A package is a house "
                "together with its own plot.")

    locked_plot = _lock_plot_for_sale(company, plot, expected_plot_number) if plot is not None else None
    try:
        locked_unit = (PropertyUnit.objects.select_for_update(no_key=True, of=("self",))
                       .select_related("estate").get(pk=unit.pk))
    except PropertyUnit.DoesNotExist:
        raise UnitChanged(
            f"Unit {unit.identifier!r} no longer exists: it was removed while this sale was being prepared, so "
            "nothing was recorded. Choose the unit again.", removed=True) from None
    if locked_unit.company_id != company.pk:
        raise PermissionDenied("Unit belongs to another company.")
    if locked_unit.underlying_plot_id != (locked_plot.pk if locked_plot is not None else None):
        raise UnitChanged(
            f"The plot link of unit {locked_unit.identifier!r} changed while this sale was being prepared, so "
            "nothing was recorded. Check the unit and try again.", removed=False)
    if estate is not None and locked_unit.estate_id != estate.pk:
        raise ValueError(f"Unit {locked_unit.identifier!r} is not in {estate.name}.")
    if locked_plot is not None and locked_plot.estate_id != locked_unit.estate_id:
        raise ValueError(f"Unit {locked_unit.identifier!r} and plot {locked_plot.plot_number!r} are in different estates.")
    current = _active_sale_on_unit(locked_unit)
    if current is not None:
        raise UnitOccupied(current)
    return locked_plot, locked_unit


def _translate_sale_integrity_error(exc, *, plot, unit):
    """The domain error for an IntegrityError raised while inserting a sale, or None when this module cannot explain
    it (the caller then re-raises the original, unchanged: an unknown error is never relabelled).

    With the locks of _lock_inventory_for_sale held and the checks made under them, the database only refuses a sale
    when a writer got in without the locks (admin, a script, a bug), so this is the second line, and it names the
    reason accurately by looking at the state. CALL IT OUTSIDE the transaction.atomic() block that failed (its
    savepoint is rolled back by then, so these queries are safe).

    A sale of a plot ALONE that finds the plot already sold is deliberately NOT translated here: the database's
    IntegrityError has always been what create_sale raises for that (add_sale turns it into PlotOccupied)."""
    sqlstate, constraint = _db_error(exc)
    if unit is not None:
        if sqlstate in (UNIQUE_VIOLATION, None):                      # None: a database without SQLSTATEs
            current = _active_sale_on_unit(unit)
            if current is not None:
                return UnitOccupied(current)
            if plot is not None:
                current = _active_sale_on(plot)
                if current is not None:
                    return PlotOccupied(current)
        if sqlstate == FOREIGN_KEY_VIOLATION and constraint == UNIT_SALE_FK:
            row = PropertyUnit.objects.filter(pk=unit.pk).values("underlying_plot_id").first()
            if row is None:
                return UnitChanged(
                    f"Unit {unit.identifier!r} no longer exists, so nothing was recorded. Choose the unit again.",
                    removed=True)
            if row["underlying_plot_id"] != (plot.pk if plot is not None else None):
                return UnitChanged(
                    f"The plot link of unit {unit.identifier!r} changed while this sale was being recorded, so "
                    "nothing was recorded. Check the unit and try again.", removed=False)
        return None
    if plot is not None and sqlstate == CHECK_VIOLATION and constraint is None:      # tracker_sale_guard
        house = _linked_house_of(plot)
        if house is not None:
            return SaleInventoryConflict(
                "plot_has_linked_house",
                f"Plot {plot.plot_number!r} has a house linked to it ({house.identifier!r}), so it cannot be sold "
                "as land alone. Sell the house together with its plot (a package sale).")
    return None


@transaction.atomic
def create_sale(company, plot, buyer, price, sale_date, amount_paid=0, paid_on=None, actor=None, *,
                documents_managed=False, expected_plot_number=None, unit=None, estate=None):
    """Record ONE sale of a plot, a unit, or a house together with its plot (see _lock_inventory_for_sale for the
    three kinds and the lock order). What is sold is locked and re-read first, and the sale is attached to those
    fresh rows. Callers that hold an external statement of which plot was meant (a typed number, a spreadsheet row)
    pass it as `expected_plot_number`; `estate`, when given, must be the estate of what is sold.

    Everything after the insert is the same for every kind of sale: the opening payment, the audit event and the
    obligations the sale is entitled to. Raises what _lock_inventory_for_sale raises. A plot sold twice ends in the
    database's IntegrityError, as before (add_sale turns that into PlotOccupied); a unit sold twice is UnitOccupied."""
    plot, unit = _lock_inventory_for_sale(company, plot, unit, expected_plot_number, estate)
    amount_paid = Decimal(amount_paid)
    sale = Sale(
        company=company, plot=plot, unit=unit, buyer=buyer, price=Decimal(price),
        amount_paid=amount_paid, sale_date=sale_date, documents_managed=documents_managed,
    )
    if amount_paid >= sale.price:
        sale.fully_paid_on = paid_on or sale_date
    try:
        with transaction.atomic():
            sale.save()
    except IntegrityError as exc:
        translated = _translate_sale_integrity_error(exc, plot=plot, unit=unit)
        if translated is not None:
            raise translated from None
        raise
    if amount_paid > 0:
        # The opening balance keeps the ledger equal to the stored total from the very first day.
        Payment.objects.create(
            company=company, sale=sale, kind=Payment.Kind.OPENING, amount=amount_paid,
            paid_on=paid_on or sale_date, note="Opening balance", recorded_by=actor)
    changes = {"price": [None, f"{sale.price:.2f}"], "amount_paid": [None, f"{amount_paid:.2f}"]}
    if unit is not None:                                   # a plot-only sale's history is exactly what it always was
        changes["unit"] = [None, unit.identifier]
        if plot is not None:
            changes["plot"] = [None, plot.plot_number]
    _log_sale(sale, actor, SaleEvent.Action.CREATED, changes)
    generate_obligations(sale)
    return sale


@transaction.atomic
def register_payment_total(sale, amount_paid, paid_on=None):
    """Set the total paid to date directly (the original MVP path, kept for compatibility).
    Any difference is written to the ledger as an 'adjustment' so the ledger still adds up.
    New code should use record_payment."""
    sale = Sale.objects.select_for_update().get(pk=sale.pk)
    new_total = Decimal(amount_paid)
    difference = new_total - sale.amount_paid
    sale.amount_paid = new_total
    if sale.amount_paid >= sale.price and sale.fully_paid_on is None:
        sale.fully_paid_on = paid_on or timezone.localdate()
    sale.save()
    if difference != 0:
        Payment.objects.create(
            company_id=sale.company_id, sale=sale, kind=Payment.Kind.ADJUSTMENT, amount=difference,
            paid_on=paid_on or timezone.localdate(), note="Total set directly")
    generate_obligations(sale)
    return sale


@dataclass
class PaymentResult:
    payment: Payment
    sale: Sale
    obligations_created: list = dc_field(default_factory=list)
    duplicate: bool = False        # True when the request key had already been used: nothing new was recorded


@transaction.atomic
def record_payment(sale, actor, amount, paid_on=None, reference="", note="", idempotency_key=""):
    """Record one payment against an active sale.

    - Locks the sale row, so concurrent requests are handled one at a time.
    - The same idempotency key for the same sale records the payment once and returns the original.
    - A payment that would take the total above the price is refused.
    - When the payment completes the price, the obligations the sale is now entitled to are created
      exactly once (generate_obligations is idempotent) and returned in `obligations_created`.
    Raises ValueError (bad input), SaleStateError (cancelled sale), PermissionDenied (other company)."""
    amount = _money(amount, "Amount")
    if amount <= 0:
        raise ValueError("The payment amount must be greater than zero.")
    explicit_date = paid_on is not None and paid_on != ""
    paid_on = _checked_date(paid_on, "Payment date") if explicit_date else timezone.localdate()
    reference = _clean_text(reference)
    if len(reference) > 120:
        raise ValueError("Reference is too long (maximum 120 characters).")
    note = (note or "").strip()
    key = (idempotency_key or "").strip()
    if len(key) > 64:
        raise ValueError("The request key is too long (maximum 64 characters).")

    locked = Sale.objects.select_for_update().get(pk=sale.pk)
    if actor.company_id != locked.company_id:
        raise PermissionDenied("Sale belongs to another company.")

    if key:
        previous = Payment.objects.filter(sale=locked, idempotency_key=key).first()
        if previous is not None:
            if previous.amount != amount or (explicit_date and previous.paid_on != paid_on):
                raise ValueError("This request key was already used for a different payment.")
            return PaymentResult(previous, locked, [], duplicate=True)

    if locked.status != Sale.Status.ACTIVE:
        raise SaleStateError("This sale is cancelled, so payments cannot be recorded.")

    before = locked.amount_paid
    new_total = before + amount
    if new_total > locked.price:
        raise ValueError(
            f"This payment would take the total paid to {new_total}, which is more than the price "
            f"{locked.price}. The most that can still be recorded is {max(locked.price - before, Decimal('0'))}.")

    payment = Payment.objects.create(
        company_id=locked.company_id, sale=locked, kind=Payment.Kind.PAYMENT, amount=amount, paid_on=paid_on,
        reference=reference, note=note, recorded_by=actor, idempotency_key=key)
    locked.amount_paid = new_total
    changes = {"amount_paid": [str(before), str(new_total)]}
    if new_total >= locked.price and locked.fully_paid_on is None:
        locked.fully_paid_on = max(paid_on, locked.sale_date)
        changes["fully_paid_on"] = [None, locked.fully_paid_on.isoformat()]
    locked.save(update_fields=["amount_paid", "fully_paid_on"])
    _log_sale(locked, actor, SaleEvent.Action.PAYMENT, changes,
              f"Payment #{payment.pk}" + (f" ({reference})" if reference else "") + (f": {note}" if note else ""))
    created = generate_obligations(locked)
    return PaymentResult(payment, locked, created)


@transaction.atomic
def reverse_payment(payment, actor, reason):
    """Undo a payment with a NEW negative ledger entry that keeps the reason. The original is never changed.
    Obligations already created stay as they are (reversing a payment never deletes work)."""
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise ValueError("A reason for the reversal is required.")
    locked_sale = Sale.objects.select_for_update().get(pk=payment.sale_id)
    original = Payment.objects.select_for_update().get(pk=payment.pk)
    if actor.company_id != locked_sale.company_id:
        raise PermissionDenied("Sale belongs to another company.")
    if original.kind == Payment.Kind.REVERSAL or original.amount <= 0:
        raise ValueError("This entry cannot be reversed.")
    if Payment.objects.filter(reverses=original).exists():
        raise SaleStateError("This payment has already been reversed.")
    if locked_sale.status != Sale.Status.ACTIVE:
        raise SaleStateError("This sale is cancelled, so payments cannot be reversed.")
    before = locked_sale.amount_paid
    new_total = before - original.amount
    if new_total < 0:
        raise ValueError("Reversing this payment would take the total paid below zero.")
    reversal = Payment.objects.create(
        company_id=locked_sale.company_id, sale=locked_sale, kind=Payment.Kind.REVERSAL, amount=-original.amount,
        paid_on=timezone.localdate(), reference=f"Reversal of payment #{original.pk}", note=reason,
        reverses=original, recorded_by=actor)
    locked_sale.amount_paid = new_total
    locked_sale.save(update_fields=["amount_paid"])
    _log_sale(locked_sale, actor, SaleEvent.Action.PAYMENT_REVERSED,
              {"amount_paid": [str(before), str(new_total)]}, reason)
    return reversal


def _active_sale_on(plot):
    return (Sale.objects.filter(plot=plot, status=Sale.Status.ACTIVE)
            .select_related("plot__estate", "buyer").first())


def _get_or_create_estate(company, name):
    for estate in Estate.objects.filter(company=company):
        if _key(estate.name) == _key(name):
            return estate
    try:
        with transaction.atomic():
            return Estate.objects.create(company=company, name=name)
    except IntegrityError:                                   # someone created it a moment ago
        for estate in Estate.objects.filter(company=company):
            if _key(estate.name) == _key(name):
                return estate
        raise


def _get_or_create_plot(company, estate, number):
    for plot in Plot.objects.filter(estate=estate):
        if _key(plot.plot_number) == _key(number):
            return plot
    try:
        with transaction.atomic():
            return Plot.objects.create(company=company, estate=estate, plot_number=number)
    except IntegrityError:
        for plot in Plot.objects.filter(estate=estate):
            if _key(plot.plot_number) == _key(number):
                return plot
        raise


def _resolve_sale_type(sale_type, unit):
    """What kind of sale this is. Omitted: a plot sale when no unit is named; with a unit it must be said, because the
    choice changes what the price covers (a house with or without the land it stands on)."""
    if sale_type in (None, ""):
        if unit is None:
            return SALE_PLOT
        raise ValueError("Say what is being sold: a unit on its own (sale_type 'unit') or a house together with its "
                         "plot (sale_type 'package').")
    if sale_type not in SALE_TYPES:
        raise ValueError("Sale type must be one of: " + ", ".join(SALE_TYPES) + ".")
    return sale_type


def _package_plot(company, unit, plot_number):
    """The plot a package sells: the one the house is linked to, read now. Raises ValueError (not a house),
    SaleInventoryConflict (not linked, or the plot number given names another plot), UnitChanged (the unit is gone).
    The locks and the exact checks are _lock_inventory_for_sale's; this only finds the plot to lock."""
    row = PropertyUnit.objects.filter(pk=unit.pk).values("company_id", "category", "underlying_plot_id").first()
    if row is None:
        raise UnitChanged(f"Unit {unit.identifier!r} no longer exists. Choose the unit again.", removed=True)
    if row["company_id"] != company.pk:
        raise PermissionDenied("Unit belongs to another company.")
    if not category_allows_underlying_plot(row["category"]):
        raise ValueError(f"Unit {unit.identifier!r} is not a house, so it cannot be sold together with a plot.")
    plot = Plot.objects.filter(pk=row["underlying_plot_id"]).first() if row["underlying_plot_id"] else None
    if plot is None:
        raise SaleInventoryConflict(
            "house_not_linked",
            f"House {unit.identifier!r} is not linked to a plot, so it cannot be sold as a package. Link it to the "
            "plot it stands on first, or sell it as a unit on its own.")
    if _clean_text(plot_number) and _key(plot_number) != plot.plot_key:
        raise SaleInventoryConflict(
            "package_plot_mismatch",
            f"House {unit.identifier!r} stands on plot {plot.plot_number!r}, not plot {_clean_text(plot_number)!r}. "
            "A package is a house together with its own plot.")
    return plot


@transaction.atomic
def add_sale(company, actor, *, plot_number=None, price, sale_date, estate=None, estate_name="", buyer=None,
             buyer_name="", phone="", email="", amount_paid=0, paid_on=None, documents_managed=False,
             require_registered_plot=False, unit=None, sale_type=None):
    """Direct entry of a new sale. Everything is checked first and written in one transaction, so a refusal
    leaves nothing behind (no stray estate, plot or buyer). A new buyer is ALWAYS a new person: buyers are
    never merged on name alone. To reuse a person, pass `buyer`.

    THREE KINDS OF SALE (`sale_type`; see _lock_inventory_for_sale):
      "plot"     (the default without a unit) land alone, found by `plot_number`: unchanged since the first release.
      "unit"     `unit` (a PropertyUnit) and no plot_number: an apartment, shop, office or a house with no linked plot.
      "package"  `unit` (a linked house); the sale also holds the plot the house is linked to. `plot_number` is
                 optional and, when given, must be that plot's number (a guard against a stale screen).
    A unit sale needs an existing `estate` that the unit belongs to: units are never created by a sale, and the
    estate is checked against the unit under the lock.

    The plot or unit is locked inside create_sale, and a plot number requested here is checked against it there, so
    a plot renamed or removed while the sale was being prepared ends in PlotChanged, and a unit removed or re-linked
    in UnitChanged, with nothing written.
    Raises ValueError (bad input), PlotOccupied, UnitOccupied, PlotChanged, UnitChanged and SaleInventoryConflict
    (all SaleStateError: 409-type), PermissionDenied (other company's records)."""
    if actor.company_id != company.pk:
        raise PermissionDenied("You belong to another company.")
    price = _money(price, "Price")
    if price <= 0:
        raise ValueError("Price must be greater than zero.")
    amount_paid = _money(amount_paid, "Amount paid")
    if amount_paid < 0:
        raise ValueError("Amount paid cannot be negative.")
    if amount_paid > price:
        raise ValueError("Amount paid cannot be more than the price.")
    sale_date = _checked_date(sale_date, "Sale date")
    if amount_paid > 0:
        paid_on = _checked_date(paid_on, "Payment date") if paid_on else sale_date
        if paid_on < sale_date:
            raise ValueError("Payment date cannot be before the sale date.")
    else:
        paid_on = None

    kind = _resolve_sale_type(sale_type, unit)
    if kind == SALE_PLOT:
        if unit is not None:
            raise ValueError("A plot sale cannot name a unit. Use sale_type 'unit' or 'package'.")
        plot_number = _required_text(plot_number, "Plot number", 50)
        if require_registered_plot and estate is None:
            raise ValueError("Select an existing estate.")
    else:
        if unit is None:
            raise ValueError("Choose the unit to sell.")
        if kind == SALE_UNIT and _clean_text(plot_number):
            raise ValueError("A sale of a unit on its own does not take a plot number. To sell a house with its "
                             "plot, use sale_type 'package'.")
        if estate is None:
            raise ValueError("Select an existing estate.")
        if unit.company_id != company.pk:
            raise PermissionDenied("Unit belongs to another company.")
    if estate is not None:
        if estate.company_id != company.pk:
            raise PermissionDenied("Estate belongs to another company.")
    else:
        estate_name = _required_text(estate_name, "Estate", 200)
    if buyer is not None:
        if buyer.company_id != company.pk:
            raise PermissionDenied("Buyer belongs to another company.")
    else:
        buyer_name = _required_text(buyer_name, "Buyer name", 200)
        phone = _clean_text(phone)
        if len(phone) > 40:
            raise ValueError("Phone is too long (maximum 40 characters).")
        email = (email or "").strip()
        if email:
            try:
                validate_email(email)
            except ValidationError:
                raise ValueError("Email address is not valid.") from None
            if len(email) > 254:
                raise ValueError("Email address is too long.")

    if kind != SALE_PLOT:
        return _add_unit_sale(company, actor, kind, unit, estate, plot_number, buyer, buyer_name, phone, email,
                              price, sale_date, amount_paid, paid_on, documents_managed)

    estate = estate or _get_or_create_estate(company, estate_name)
    if require_registered_plot:
        plot = Plot.objects.filter(
            company=company,
            estate=estate,
            plot_key=canonical_key(plot_number),
            inventory_registered=True,
        ).first()
        if plot is None:
            raise ValueError(
                f"Plot {plot_number!r} is not registered in {estate.name}. "
                "Register it in Estates before recording the sale."
            )
    else:
        plot = _get_or_create_plot(company, estate, plot_number)
    current = _active_sale_on(plot)
    if current is not None:
        raise PlotOccupied(current)
    if buyer is None:
        buyer = Buyer.objects.create(company=company, full_name=buyer_name, phone=phone, email=email)
    try:
        with transaction.atomic():
            return create_sale(company, plot, buyer, price, sale_date, amount_paid, paid_on, actor=actor,
                               documents_managed=documents_managed, expected_plot_number=plot_number)
    except IntegrityError:
        current = _active_sale_on(plot)                       # lost a race for the same plot
        if current is not None:
            raise PlotOccupied(current) from None
        raise


def _add_unit_sale(company, actor, kind, unit, estate, plot_number, buyer, buyer_name, phone, email, price,
                   sale_date, amount_paid, paid_on, documents_managed):
    """The unit and package half of add_sale (everything is already validated). Runs inside add_sale's transaction."""
    plot = _package_plot(company, unit, plot_number) if kind == SALE_PACKAGE else None
    current = _active_sale_on_unit(unit)                      # a friendly early answer; create_sale decides under the lock
    if current is not None:
        raise UnitOccupied(current)
    if buyer is None:
        buyer = Buyer.objects.create(company=company, full_name=buyer_name, phone=phone, email=email)
    # An IntegrityError that create_sale can explain comes back as a domain error; any other is raised as it is.
    return create_sale(company, plot, buyer, price, sale_date, amount_paid, paid_on, actor=actor,
                       documents_managed=documents_managed, unit=unit, estate=estate)


@transaction.atomic
def edit_buyer(sale, actor, *, full_name=None, phone=None, email=None):
    """Edit the contact details of the sale's buyer. Only the fields passed are changed. The buyer is a shared
    record: every sale of this buyer shows the change in its history. Nothing is merged and no sale changes
    owner. Raises ValueError (bad input or nothing to change), PermissionDenied (other company)."""
    sale = Sale.objects.get(pk=sale.pk)
    if actor.company_id != sale.company_id:
        raise PermissionDenied("Sale belongs to another company.")
    buyer = Buyer.objects.select_for_update().get(pk=sale.buyer_id)
    new = {}
    if full_name is not None:
        new["full_name"] = _required_text(full_name, "Name", 200)
    if phone is not None:
        value = _clean_text(phone)
        if len(value) > 40:
            raise ValueError("Phone is too long (maximum 40 characters).")
        new["phone"] = value
    if email is not None:
        value = email.strip()
        if value:
            try:
                validate_email(value)
            except ValidationError:
                raise ValueError("Email address is not valid.") from None
        new["email"] = value
    diff = {}
    for name, value in new.items():
        old = getattr(buyer, name)
        if old != value:
            diff[name] = [old, value]
            setattr(buyer, name, value)
    if not diff:
        raise ValueError("Nothing to change.")
    buyer.save(update_fields=list(diff))
    SaleEvent.objects.bulk_create([
        SaleEvent(company_id=sale.company_id, sale_id=pk, actor=actor, action=SaleEvent.Action.BUYER_EDITED,
                  changes=diff, note="Buyer details edited")
        for pk in Sale.objects.filter(buyer=buyer).values_list("pk", flat=True)
    ])
    return buyer


def _check_document_status_change(document_state, new_status):
    """An obligation that belongs to a sale document may not move to a status that contradicts the document.
    Raises SaleStateError. Only STATUS changes are checked: owner, notes and the rest stay editable."""
    if document_state == SaleDocument.State.OWED and new_status == Obligation.Status.NOT_APPLICABLE:
        raise SaleStateError(
            "This obligation belongs to a document that is still owed. Use 'mark not applicable' on the "
            "document instead.")
    if document_state == SaleDocument.State.ISSUED and new_status != Obligation.Status.COMPLETED:
        raise SaleStateError("The document for this obligation has been issued, so the obligation stays completed.")
    if document_state == SaleDocument.State.NOT_APPLICABLE and new_status != Obligation.Status.NOT_APPLICABLE:
        raise SaleStateError(
            "The document for this obligation was marked not applicable, so the obligation stays not applicable.")


@transaction.atomic
def update_obligation(obligation, actor, note="", **changes):
    """The ONLY way obligations should be edited. Logs before/after and refreshes last_updated_at."""
    obligation = Obligation.objects.select_for_update().get(pk=obligation.pk)
    if actor.company_id != obligation.company_id:
        raise PermissionDenied("Obligation belongs to another company.")
    if obligation.sale.status != Sale.Status.ACTIVE:
        raise SaleStateError("This sale is cancelled, so its obligations are read-only.")
    if "status" in changes and changes["status"] != obligation.status:
        document_state = SaleDocument.objects.filter(obligation=obligation).values_list("state", flat=True).first()
        if document_state is not None:
            _check_document_status_change(document_state, changes["status"])
    diff = {}
    for field, new in changes.items():
        if field not in TRACKED_FIELDS:
            raise ValueError(f"Field not editable: {field}")
        old = getattr(obligation, field)
        if old != new:
            diff[field] = [_ser(old), _ser(new)]
            setattr(obligation, field, new)
    if not diff and not note:
        return obligation
    if obligation.status == Obligation.Status.COMPLETED:
        obligation.completed_on = obligation.completed_on or timezone.localdate()
    else:
        obligation.completed_on = None
    obligation.last_updated_at = timezone.now()
    obligation.save()
    ObligationEvent.objects.create(
        company=obligation.company, obligation=obligation, actor=actor, changes=diff, note=note
    )
    return obligation


# ---------- reads (all scoped by company) ----------

def ledger_total(sale):
    """The sum of every ledger entry of this sale. For sales made through the services it equals amount_paid."""
    return Payment.objects.filter(sale=sale).aggregate(total=Sum("amount"))["total"] or Decimal("0")


def open_obligations(company):
    """ACTIVE WORK: an open obligation on an ACTIVE sale. Obligations of cancelled sales are kept for
    audit but never counted here, so every queue, overdue, stale, ageing and exposure figure ignores them."""
    return Obligation.objects.filter(
        company=company, status__in=Obligation.OPEN_STATUSES, sale__status=Sale.Status.ACTIVE)


def exposure_sales(company):
    """The sales that count towards exposure: ACTIVE sales with at least one open obligation OR at least one
    owed document. Each sale appears once, however many of either it has. A document stays owed until it is
    actually issued, so a sale whose preparation work is finished still counts until then."""
    owed = SaleDocument.objects.filter(company=company, state=SaleDocument.State.OWED)
    return Sale.objects.filter(company=company, status=Sale.Status.ACTIVE).filter(
        Q(id__in=open_obligations(company).values("sale_id")) | Q(id__in=owed.values("sale_id")))


def exposure(company, fully_paid_only=False):
    """Money collected on active sales that still have at least one open obligation or owed document.
    Each sale is counted once, however many of either it has."""
    sales = exposure_sales(company)
    if fully_paid_only:
        sales = sales.filter(fully_paid_on__isnull=False)
    agg = sales.aggregate(amount=Sum("amount_paid"), buyers=Count("buyer", distinct=True), sales=Count("id"))
    return {"amount": agg["amount"] or Decimal("0"), "buyers": agg["buyers"], "sales": agg["sales"]}


def ageing(company, today=None):
    """Open obligations bucketed by days since they started (date-range filters: DB-agnostic)."""
    today = today or timezone.localdate()
    d30, d60, d90 = (today - timedelta(days=n) for n in (30, 60, 90))
    return open_obligations(company).aggregate(
        d0_30=Count("id", filter=Q(started_on__gte=d30)),
        d31_60=Count("id", filter=Q(started_on__lt=d30, started_on__gte=d60)),
        d61_90=Count("id", filter=Q(started_on__lt=d60, started_on__gte=d90)),
        d90_plus=Count("id", filter=Q(started_on__lt=d90)),
    )


def overdue(company, today=None):
    today = today or timezone.localdate()
    return open_obligations(company).filter(due_date__lt=today)


def stale(company, days=14, now=None):
    now = now or timezone.now()
    return open_obligations(company).filter(last_updated_at__lt=now - timedelta(days=days))


def my_queue(user, today=None):
    today = today or timezone.localdate()
    return (
        open_obligations(user.company)
        .filter(owner=user)
        .select_related("sale__buyer", *select_related_paths("sale__"), "obligation_type")
        .order_by("due_date", "id")
    )


def who_has_the_ball(company, today=None):
    today = today or timezone.localdate()
    return (
        open_obligations(company)
        .values("department__name", "owner__username")
        .annotate(open=Count("id"), late=Count("id", filter=Q(due_date__lt=today)))
        .order_by("-late", "-open")
    )


# ---------- cancelling and reinstating a sale ----------

@transaction.atomic
def cancel_sale(sale, actor, reason):
    """Cancel a sale. Its obligations are NOT changed (they keep the state they had) but leave all
    active-work counts and become read-only. Who/when/why is recorded on the sale, in the sale's history
    and in each obligation's history."""
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise ValueError("A reason for the cancellation is required.")
    sale = Sale.objects.select_for_update().get(pk=sale.pk)
    if actor.company_id != sale.company_id:
        raise PermissionDenied("Sale belongs to another company.")
    if sale.status != Sale.Status.ACTIVE:
        raise SaleStateError("This sale is already cancelled.")
    sale.status = Sale.Status.CANCELLED
    sale.cancelled_at = timezone.now()
    sale.cancelled_by = actor
    sale.cancel_reason = reason
    sale.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancel_reason"])
    _log_sale(sale, actor, SaleEvent.Action.CANCELLED, {"status": ["active", "cancelled"]}, reason)
    ObligationEvent.objects.bulk_create([
        ObligationEvent(company=sale.company, obligation=ob, actor=actor, note=f"Sale cancelled: {reason}")
        for ob in sale.obligations.all()
    ])
    return sale


def reinstatement_blocker(sale):
    """Why a cancelled sale cannot be reinstated, or None. READ-ONLY: no lock, no write, so a serializer can ask it
    (to decide whether to offer the button) and reinstate_sale asks the very same function, and the two cannot differ.

    A sale holds a plot, a unit, or both (a package), and each it holds must be free of any OTHER active sale. It is
    built from the references the sale really has: never from a missing one (a plain filter on a null plot would match
    every other unit-only sale)."""
    if sale.plot_id is not None and Sale.objects.filter(
            plot_id=sale.plot_id, status=Sale.Status.ACTIVE).exclude(pk=sale.pk).exists():
        return "The plot has been sold again, so this cancelled sale cannot be reinstated."
    if sale.unit_id is not None and Sale.objects.filter(
            unit_id=sale.unit_id, status=Sale.Status.ACTIVE).exclude(pk=sale.pk).exists():
        return "The unit has been sold again, so this cancelled sale cannot be reinstated."
    return None


def _inventory_of(sale_id):
    """What a sale holds, read BEFORE anything is locked: {company_id, plot_id, unit_id}. A sale never changes the plot
    or unit it holds, so reinstate_sale can lock them first, in the order create_sale and the inventory services use
    (the plot, then the unit; each FOR NO KEY UPDATE, which conflicts with the FOR UPDATE that renaming, removing and
    re-linking take and with create_sale's own lock, so a reinstatement and a new sale of the same plot or unit run one
    at a time), and only then the sale's own row."""
    row = Sale.objects.filter(pk=sale_id).values("company_id", "plot_id", "unit_id").first()
    if row is None:
        raise Sale.DoesNotExist("No such sale.")
    return row


@transaction.atomic
def reinstate_sale(sale, actor, note=""):
    """Undo a mistaken cancellation. Only possible while neither its plot nor its unit has been sold again (a unit-only
    sale holds only a unit, a package holds both). Any obligation the sale is entitled to but does not have is created
    now (see `sale.obligations_created`).

    Lock order: plot, then unit, then the sale row. The check below runs under those locks, so it is exact; the
    database's one-active-sale-per-plot and per-unit indexes remain the last word and, for a writer that bypassed
    these locks, are turned into the same answer."""
    held = _inventory_of(sale.pk)
    if actor.company_id != held["company_id"]:                 # before anything is locked on another company's behalf
        raise PermissionDenied("Sale belongs to another company.")
    if held["plot_id"] is not None:
        Plot.objects.select_for_update(no_key=True, of=("self",)).get(pk=held["plot_id"])
    if held["unit_id"] is not None:
        PropertyUnit.objects.select_for_update(no_key=True, of=("self",)).get(pk=held["unit_id"])
    sale = Sale.objects.select_for_update().get(pk=sale.pk)
    if actor.company_id != sale.company_id:
        raise PermissionDenied("Sale belongs to another company.")
    if sale.status != Sale.Status.CANCELLED:
        raise SaleStateError("Only a cancelled sale can be reinstated.")
    blocker = reinstatement_blocker(sale)
    if blocker:
        raise SaleStateError(blocker)
    sale.status = Sale.Status.ACTIVE
    sale.cancelled_at, sale.cancelled_by, sale.cancel_reason = None, None, ""
    try:
        with transaction.atomic():
            sale.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancel_reason"])
    except IntegrityError:
        # A writer that did not take the locks got in between. Ask the same question again, outside the failed
        # savepoint: if the answer is "sold again" say so, and if it is anything else this is not ours to explain.
        blocker = reinstatement_blocker(sale)
        if blocker:
            raise SaleStateError(blocker) from None
        raise
    text = f"Sale reinstated: {note.strip()}" if (note or "").strip() else "Sale reinstated"
    _log_sale(sale, actor, SaleEvent.Action.REINSTATED, {"status": ["cancelled", "active"]}, (note or "").strip())
    ObligationEvent.objects.bulk_create([
        ObligationEvent(company=sale.company, obligation=ob, actor=actor, note=text)
        for ob in sale.obligations.all()
    ])
    sale.obligations_created = generate_obligations(sale)
    return sale


# ---------- bulk update ----------

BULK_LIMIT = 200


class BulkUpdateError(Exception):
    """Some selected obligations cannot be changed. Nothing was changed. `problems` lists each one."""

    def __init__(self, problems):
        self.problems = problems
        super().__init__(f"{len(problems)} obligation(s) cannot be changed.")


def bulk_update_obligations(ids, actor, note="", **changes):
    """Apply the same change to many obligations, ALL OR NOTHING. Each one still goes through
    update_obligation, so each gets its own history entry (who, when, before/after, note)."""
    ids = list(dict.fromkeys(int(i) for i in ids))
    if not ids:
        raise ValueError("Select at least one obligation.")
    if len(ids) > BULK_LIMIT:
        raise ValueError(f"You can change at most {BULK_LIMIT} obligations at once.")
    if not changes and not (note or "").strip():
        raise ValueError("Nothing to change.")
    with transaction.atomic():
        found = {o.pk: o for o in Obligation.objects.filter(pk__in=ids, company_id=actor.company_id).select_related("sale")}
        problems = []
        for pk in ids:
            ob = found.get(pk)
            if ob is None:
                problems.append({"id": pk, "error": "Not found."})
            elif ob.sale.status != Sale.Status.ACTIVE:
                problems.append({"id": pk, "error": "The sale is cancelled."})
        if problems:
            raise BulkUpdateError(problems)
        return [update_obligation(found[pk], actor, note=note, **changes) for pk in ids]
