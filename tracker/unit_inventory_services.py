"""Unit inventory: registering apartments, houses, shops and offices without a sale, and keeping them tidy.

The unit counterpart of tracker/inventory_services.py, and deliberately written the same way: every write goes
through this module; the views check the role, this module checks the company and enforces the rules and writes the
audit trail (InventoryEvent); errors have the same shapes (ValueError -> 400, InventoryConflict -> 409,
PermissionDenied -> another company's record).

WHAT KEEPS DUPLICATES OUT is the database, not this module. Plots and units share one identifier list per estate
(the registry, migration 0020, maintained by PostgreSQL triggers), and PropertyUnit has its own per-estate unique
constraints. The checks here give a clear answer before the database has to refuse, and an IntegrityError that
still happens (a writer got in between the check and the insert) is turned into the same answer.

WHAT PROTECTS A HOUSE'S LINK is also the database since migration 0022, with this module as the clear first answer:
a house may only be linked to a plot of its own estate that has NEVER had a sale of any status (trigger
tracker_unit_link_guard); a plot with a linked house can never be sold as land alone (trigger tracker_sale_guard);
and a link cannot change while any sale, cancelled included, references the unit (composite foreign key
sale_unit_land_company_fk). With the locks below held, the checks here and those constraints look at the same state,
so a database refusal means a writer that bypassed this module; `_translate_link_error` still names it accurately.

LOCK ORDER, the same protocol as for plots: estate -> plot -> unit. register_unit locks the estate row (so the cap is
counted once at a time); linking locks the plot row and then the unit row, never the other way round; rename, edit
and remove lock the unit row alone.

`unit_has_sales` (tracker/unit_status.py) reads Sale.unit, so renaming or editing a unit that has ever had a sale
needs a reason, and removing it, linking it or unlinking it is refused.
"""
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError

from .canonical import canonical_key
from .inventory_services import (
    BULK_MAX_LABELS, DuplicateIdentifier, InventoryConflict, RegistrationRace, RemovalBlocked, StalePreview,
    _check_actor, _clean, _digest, _fetch_estate, _log, _own, _reason, classify_labels, expand_entries,
    identifier_holder, plot_has_sales, preview_fingerprint)
from .models import InventoryEvent, Plot, PropertyUnit
from .property_categories import DetailsValidationError, PropertyCategory, category_allows_underlying_plot, validate_details
from .unit_status import unit_has_sales

UNIT_LABEL_MAX = PropertyUnit._meta.get_field("identifier").max_length
BLOCK_MAX = PropertyUnit._meta.get_field("block").max_length
SMALLINT_MIN, SMALLINT_MAX = -32768, 32767
COUNT_MAX = 99                                   # bedrooms and bathrooms
AREA_MAX = Decimal("99999999.99")                # what DecimalField(10, 2) can hold

UNSET = object()                                 # "the caller did not mention this field" (None means "clear it")


def max_units_per_estate():
    """The registration cap (settings.INVENTORY_MAX_UNITS_PER_ESTATE, 3,000 unless configured)."""
    return int(getattr(settings, "INVENTORY_MAX_UNITS_PER_ESTATE", 3000))


# ---------- errors ----------

class UnitCapExceeded(InventoryConflict):
    def __init__(self, limit, existing, requested):
        self.limit, self.existing, self.requested = limit, existing, requested
        super().__init__(
            f"An estate can hold at most {limit} registered units. This one has {existing}, so {requested} more "
            "cannot be registered.")


class LinkRefused(InventoryConflict):
    """The house cannot be linked (or unlinked) in the current state."""


# ---------- input rules ----------

def clean_unit_label(value):
    return _clean(value, "Unit identifier", UNIT_LABEL_MAX)


def clean_block(value):
    return _clean(value, "Block", BLOCK_MAX, required=False)


def clean_category(value):
    if value not in PropertyCategory.values:
        raise ValueError("Category must be one of: " + ", ".join(PropertyCategory.values) + ".")
    return value


def _whole(value, label, low, high):
    """None stays None; otherwise a whole number in range. Booleans and floats are refused, not coerced."""
    if value is None:
        return None
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be a whole number.")
    if not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}.")
    return value


def clean_floor(value):
    return _whole(value, "Floor", SMALLINT_MIN, SMALLINT_MAX)


def clean_bedrooms(value):
    return _whole(value, "Bedrooms", 0, COUNT_MAX)


def clean_bathrooms(value):
    return _whole(value, "Bathrooms", 0, COUNT_MAX)


def clean_area(value):
    """None stays None; otherwise a positive Decimal with at most two decimal places. Nothing is rounded silently."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError("Floor area must be a number.")
    try:
        area = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError("Floor area must be a number.") from None
    if not area.is_finite():
        raise ValueError("Floor area must be a number.")
    if area <= 0:
        raise ValueError("Floor area must be greater than zero.")
    if area != area.quantize(Decimal("0.01")):
        raise ValueError("Floor area can have at most two decimal places.")
    if area > AREA_MAX:
        raise ValueError(f"Floor area must be at most {AREA_MAX}.")
    return area.quantize(Decimal("0.01"))


_TYPED = {"block": clean_block, "floor": clean_floor, "bedrooms": clean_bedrooms, "bathrooms": clean_bathrooms,
          "floor_area_sqm": clean_area}


def _clean_details(category, details):
    try:
        return validate_details(category, details)
    except DetailsValidationError as exc:
        raise ValueError("; ".join(message if key == "__all__" else f"{key}: {message}"
                                   for key, message in exc.errors.items())) from None


def _jsonable(value):
    return str(value) if isinstance(value, Decimal) else value


# ---------- shared helpers ----------

def _duplicate(estate, holder):
    """DuplicateIdentifier for whoever holds the key (a plot or another unit)."""
    kind, row = holder
    if kind == "plot":
        return DuplicateIdentifier("plot", row.pk, row.plot_number, estate.name)
    return DuplicateIdentifier("unit", row.pk, row.identifier, estate.name, row.category)


def _holder(estate, key, exclude=None):
    return identifier_holder(estate, key, exclude_unit=exclude)


def _log_unit(company_id, action, actor, *, estate, unit=None, unit_label="", changes=None, note=""):
    return _log(company_id, action, actor, estate=estate, unit=unit, unit_label=unit_label, changes=changes, note=note)


def _lock_unit(unit, of_self=True):
    queryset = PropertyUnit.objects.select_for_update(of=("self",)) if of_self else PropertyUnit.objects
    return queryset.select_related("estate").get(pk=unit.pk)


def _check_link(category, estate, plot, company_id, unit=None):
    """The clear, first answer to the link rules, before the database has to refuse. The database enforces the same
    rules as the last word (house category is a CHECK, one house per plot a unique constraint, same estate and no
    sale history are the trigger tracker_unit_link_guard). `plot` must already be locked."""
    if not category_allows_underlying_plot(category):
        raise ValueError("Only a house can be linked to an underlying plot.")
    if plot.company_id != company_id or plot.estate_id != estate.pk:
        raise ValueError("The plot must belong to the same estate and company as the unit.")
    if not plot.inventory_registered:
        raise LinkRefused(f"Plot {plot.plot_number!r} is not a registered plot, so a house cannot be linked to it.")
    other = PropertyUnit.objects.filter(underlying_plot=plot)
    if unit is not None:
        other = other.exclude(pk=unit.pk)
    taken = other.first()
    if taken is not None:
        raise LinkRefused(f"Plot {plot.plot_number!r} already has a house linked to it ({taken.identifier!r}).")
    if plot_has_sales(plot):
        raise LinkRefused(_plot_history_message(plot))


def _plot_history_message(plot):
    return (f"Plot {plot.plot_number!r} has sales history (cancelled sales count), "
            f"so a house can never be linked to it.")


def _unit_history_message(unit):
    return f"Unit {unit.identifier!r} has sales history, so its plot link can no longer change."


# What the database says when it refuses a link write: the SQLSTATE, and for constraints their name. Neither is
# parsed out of a message.
UNIQUE_VIOLATION, FOREIGN_KEY_VIOLATION, CHECK_VIOLATION = "23505", "23503", "23514"
UNIT_SALE_FK = "sale_unit_land_company_fk"           # migration 0022: (unit_id, land_ref, company_id)
HOUSE_ONLY_CHECK = "unit_link_only_for_houses"       # PropertyUnit.Meta


def _db_error(exc):
    """(sqlstate, constraint name) of the database error behind a Django IntegrityError. Either can be None: SQLite
    has no SQLSTATE, and a RAISE EXCEPTION from a trigger carries no constraint name."""
    cause = exc.__cause__
    sqlstate = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
    return sqlstate, getattr(getattr(cause, "diag", None), "constraint_name", None)


def _translate_link_error(exc, *, unit, plot, estate):
    """The domain error for an IntegrityError raised while writing a house's plot link, or None when it is not one
    this module can explain (the caller then re-raises the original, unchanged: an unknown error is never relabelled).

    CALL IT OUTSIDE the `transaction.atomic()` block that failed. That block's savepoint has been rolled back by then,
    so the diagnostic queries here are safe; inside it PostgreSQL would refuse every further statement.

    The two triggers raise the same SQLSTATE (23514) and name no constraint, so they are told apart by looking at the
    actual state: estates differ, or the plot has sales. A foreign-key refusal is reported as sales history only when
    a sale really references the unit. `unit` is None while a unit is being registered, `plot` is None when unlinking."""
    sqlstate, constraint = _db_error(exc)
    unit_pk = getattr(unit, "pk", None)
    if plot is not None and sqlstate in (UNIQUE_VIOLATION, None):         # None: a database without SQLSTATEs
        other = PropertyUnit.objects.filter(underlying_plot=plot)
        if unit_pk is not None:
            other = other.exclude(pk=unit_pk)
        taken = other.first()
        if taken is not None:
            return LinkRefused(f"Plot {plot.plot_number!r} already has a house linked to it ({taken.identifier!r}).")
    if sqlstate == CHECK_VIOLATION:
        if constraint == HOUSE_ONLY_CHECK:
            return ValueError("Only a house can be linked to an underlying plot.")
        if constraint is None and plot is not None:                       # tracker_unit_link_guard
            if plot.estate_id != estate.pk:
                return ValueError("The plot must belong to the same estate and company as the unit.")
            if plot_has_sales(plot):
                return LinkRefused(_plot_history_message(plot))
    if sqlstate == FOREIGN_KEY_VIOLATION and constraint == UNIT_SALE_FK and unit_pk is not None:
        if unit_has_sales(unit):
            return LinkRefused(_unit_history_message(unit))
    return None


def _lock_plot(plot_ref, actor):
    locked = Plot.objects.select_for_update(of=("self",)).get(pk=plot_ref.pk)
    _own(actor, locked.company_id, "Plot")
    return locked


def _typed_values(supplied):
    """Clean every typed column that was supplied (not UNSET)."""
    return {name: _TYPED[name](value) for name, value in supplied.items() if value is not UNSET}


# ---------- single unit ----------

@transaction.atomic
def register_unit(company, actor, *, estate, category, identifier, underlying_plot=None, block="", floor=None,
                  bedrooms=None, bathrooms=None, floor_area_sqm=None, details=None):
    """Register one unit in an estate, with no sale. A house may be registered already linked to the plot it stands
    on. Raises ValueError, DuplicateIdentifier (a plot or another unit already uses the identifier; `.kind` says
    which), UnitCapExceeded, LinkRefused, PermissionDenied."""
    _check_actor(actor, company)
    category = clean_category(category)
    locked = _fetch_estate(estate, company, lock=True)
    label = clean_unit_label(identifier)
    key = canonical_key(label)
    typed = _typed_values(dict(block=block, floor=floor, bedrooms=bedrooms, bathrooms=bathrooms,
                               floor_area_sqm=floor_area_sqm))
    clean_details = _clean_details(category, details)
    held = _holder(locked, key)
    if held is not None:
        raise _duplicate(locked, held)
    count = PropertyUnit.objects.filter(estate=locked).count()
    if count + 1 > max_units_per_estate():
        raise UnitCapExceeded(max_units_per_estate(), count, 1)
    plot = None
    if underlying_plot is not None:
        plot = _lock_plot(underlying_plot, actor)                     # estate -> plot -> unit
        _check_link(category, locked, plot, company.pk)
    try:
        with transaction.atomic():
            unit = PropertyUnit.objects.create(
                company=company, estate=locked, category=category, identifier=label, underlying_plot=plot,
                details=clean_details, **typed)
    except IntegrityError as exc:
        held = _holder(locked, key)                                   # the database refused: someone got in first
        if held is not None:
            raise _duplicate(locked, held) from None
        translated = _translate_link_error(exc, unit=None, plot=plot, estate=locked) if plot is not None else None
        if translated is not None:
            raise translated from None
        raise
    changes = {"identifier": [None, label], "category": [None, category]}
    changes.update({name: [None, _jsonable(getattr(unit, name))] for name in typed
                    if typed[name] not in (None, "")})
    if clean_details:
        changes["details"] = [None, clean_details]
    if plot is not None:
        changes["underlying_plot"] = [None, plot.plot_number]
    _log_unit(company.pk, InventoryEvent.Action.UNIT_REGISTERED, actor, estate=locked, unit=unit, changes=changes)
    return unit


@transaction.atomic
def rename_unit(unit, actor, *, identifier, reason=""):
    """Change a unit's identifier. A unit that has ever had a sale needs a reason. Raises ValueError,
    DuplicateIdentifier, PermissionDenied."""
    locked = _lock_unit(unit)
    _own(actor, locked.company_id, "Unit")
    new_label = clean_unit_label(identifier)
    old_label = locked.identifier
    if new_label == old_label:
        raise ValueError("Nothing to change.")
    held = _holder(locked.estate, canonical_key(new_label), exclude=locked)
    if held is not None:
        raise _duplicate(locked.estate, held)
    note = _reason(reason) if unit_has_sales(locked) else (reason or "").strip()
    locked.identifier = new_label
    try:
        with transaction.atomic():
            locked.save(update_fields=["identifier"])                  # the key follows the identifier
    except IntegrityError:
        held = _holder(locked.estate, canonical_key(new_label), exclude=locked)
        if held is None:
            raise
        raise _duplicate(locked.estate, held) from None
    _log_unit(locked.company_id, InventoryEvent.Action.UNIT_RENAMED, actor, estate=locked.estate, unit=locked,
              changes={"identifier": [old_label, new_label]}, note=note)
    return locked


@transaction.atomic
def edit_unit(unit, actor, *, block=UNSET, floor=UNSET, bedrooms=UNSET, bathrooms=UNSET, floor_area_sqm=UNSET,
              details=UNSET, reason=""):
    """Change a unit's attributes. Only the fields passed are touched; None clears a typed field, and `details`
    replaces the whole details object ({} clears it). The category cannot be changed: a unit registered under the
    wrong category is removed and registered again. A unit that has ever had a sale needs a reason. Raises
    ValueError, PermissionDenied."""
    locked = _lock_unit(unit)
    _own(actor, locked.company_id, "Unit")
    typed = _typed_values(dict(block=block, floor=floor, bedrooms=bedrooms, bathrooms=bathrooms,
                               floor_area_sqm=floor_area_sqm))
    changes = {}
    for name, new in typed.items():
        if name == "block" and new is None:
            new = ""                                       # block is text: "cleared" is the empty string
        old = getattr(locked, name)
        if new != old:
            changes[name] = [_jsonable(old), _jsonable(new)]
            setattr(locked, name, new)
    if details is not UNSET:
        new_details = _clean_details(locked.category, details)
        if new_details != locked.details:
            changes["details"] = [locked.details, new_details]
            locked.details = new_details
    if not changes:
        raise ValueError("Nothing to change.")
    note = _reason(reason) if unit_has_sales(locked) else (reason or "").strip()
    locked.save(update_fields=list(changes))
    _log_unit(locked.company_id, InventoryEvent.Action.UNIT_UPDATED, actor, estate=locked.estate, unit=locked,
              changes=changes, note=note)
    return locked


@transaction.atomic
def remove_unit(unit, actor, *, reason):
    """Remove a unit that was registered by mistake. Only a unit that has NEVER had a sale (cancelled sales count)
    can be removed; anything else raises RemovalBlocked. A reason is required. The history keeps the identifier
    (and, for a house, the plot it was linked to). Raises ValueError, RemovalBlocked, PermissionDenied."""
    note = _reason(reason)
    locked = _lock_unit(unit)
    _own(actor, locked.company_id, "Unit")
    if unit_has_sales(locked):
        raise RemovalBlocked(
            f"Unit {locked.identifier!r} has sales history (cancelled sales count), so it cannot be removed.")
    estate, label, company_id = locked.estate, locked.identifier, locked.company_id
    changes = {"identifier": [label, None], "category": [locked.category, None]}
    if locked.underlying_plot_id:
        changes["underlying_plot"] = [locked.underlying_plot.plot_number, None]
    try:
        locked.delete()
    except (ProtectedError, RestrictedError):     # defence only: unit_has_sales above is the real answer
        raise RemovalBlocked(f"Unit {label!r} is still referenced by other records, so it cannot be removed.") from None
    _log_unit(company_id, InventoryEvent.Action.UNIT_REMOVED, actor, estate=estate, unit=None, unit_label=label,
              changes=changes, note=note)


@transaction.atomic
def set_underlying_plot(unit, actor, *, plot, reason=""):
    """Link a house to the registered plot it stands on (one house per plot). Raises ValueError (not a house,
    plot of another estate or company), LinkRefused (plot not registered, already has a house, has any sales history,
    or this unit already has sales), PermissionDenied. Lock order: plot, then unit."""
    locked_plot = _lock_plot(plot, actor)
    locked = _lock_unit(unit)
    _own(actor, locked.company_id, "Unit")
    if locked.underlying_plot_id == locked_plot.pk:
        raise ValueError("Nothing to change.")
    if locked.underlying_plot_id is not None:
        raise LinkRefused(f"Unit {locked.identifier!r} is already linked to plot "
                          f"{locked.underlying_plot.plot_number!r}. Unlink it first.")
    if unit_has_sales(locked):
        raise LinkRefused(_unit_history_message(locked))
    _check_link(locked.category, locked.estate, locked_plot, locked.company_id, unit=locked)
    locked.underlying_plot = locked_plot
    try:
        with transaction.atomic():
            locked.save(update_fields=["underlying_plot"])
    except IntegrityError as exc:
        translated = _translate_link_error(exc, unit=locked, plot=locked_plot, estate=locked.estate)
        if translated is not None:
            raise translated from None
        raise
    _log_unit(locked.company_id, InventoryEvent.Action.UNIT_LINKED, actor, estate=locked.estate, unit=locked,
              changes={"underlying_plot": [None, locked_plot.plot_number]}, note=(reason or "").strip())
    return locked


@transaction.atomic
def clear_underlying_plot(unit, actor, *, reason):
    """Unlink a house from its plot, with a reason. Raises ValueError, LinkRefused (this unit has sales history,
    so the link can no longer change), PermissionDenied."""
    note = _reason(reason)
    first = PropertyUnit.objects.only("underlying_plot_id").get(pk=unit.pk)
    locked_plot = _lock_plot(Plot(pk=first.underlying_plot_id), actor) if first.underlying_plot_id else None
    locked = _lock_unit(unit)                                          # plot first, then unit
    _own(actor, locked.company_id, "Unit")
    if locked.underlying_plot_id is None:
        raise ValueError("This unit is not linked to a plot.")
    if locked_plot is None or locked_plot.pk != locked.underlying_plot_id:
        raise LinkRefused("The unit's plot link changed while this was being processed. Try again.")
    if unit_has_sales(locked):
        raise LinkRefused(_unit_history_message(locked))
    label = locked_plot.plot_number
    locked.underlying_plot = None
    try:
        with transaction.atomic():
            locked.save(update_fields=["underlying_plot"])
    except IntegrityError as exc:
        translated = _translate_link_error(exc, unit=locked, plot=None, estate=locked.estate)
        if translated is not None:
            raise translated from None
        raise
    _log_unit(locked.company_id, InventoryEvent.Action.UNIT_UNLINKED, actor, estate=locked.estate, unit=locked,
              changes={"underlying_plot": [label, None]}, note=note)
    return locked


# ---------- bulk registration ----------

def unit_input_fingerprint(company_id, estate_id, category, labels):
    """Like inventory_services.input_fingerprint, plus the category: a preview made for apartments cannot be
    committed as shops."""
    return _digest({"company": company_id, "estate": estate_id, "category": category, "labels": list(labels)})


def _describe_units(estate, classification, category, labels, company_id):
    summary = classification.summary
    return {
        "estate": {"id": estate.pk, "name": estate.name},
        "category": category,
        "items": classification.items,
        "summary": summary,
        "can_commit": summary["new"] > 0 and summary["invalid"] == 0 and not summary["cap_exceeded"],
        "input_fingerprint": unit_input_fingerprint(company_id, estate.pk, category, labels),
        "preview_fingerprint": preview_fingerprint(classification.items),
    }


def preview_units_bulk(company, actor, *, estate, category, entries):
    """What registering these identifiers (all of one category) would do. Writes nothing, takes no lock."""
    _check_actor(actor, company)
    category = clean_category(category)
    found = _fetch_estate(estate, company)
    labels = expand_entries(entries)
    return _describe_units(found, classify_labels(found, labels, kind="unit"), category, labels, company.pk)


@dataclass
class UnitBulkResult:
    created: list
    skipped_existing: list
    skipped_repeated: list


def _insert_units(units):
    """The one place the bulk insert happens (a seam: tests use it to put a competing writer in the gap)."""
    return PropertyUnit.objects.bulk_create(units)


@transaction.atomic
def commit_units_bulk(company, actor, *, estate, category, entries, input_fingerprint_sent, preview_fingerprint_sent):
    """Register the new identifiers of a previewed request, all or none, as units of `category`. Same protocol as
    inventory_services.commit_bulk: nothing the preview said is trusted; the input and the outcomes are re-derived
    inside the transaction and must match the two fingerprints the person reviewed. Identifiers that already exist
    (as a plot or a unit) are skipped and reported, never changed. Raises ValueError, StalePreview, UnitCapExceeded,
    RegistrationRace, PermissionDenied."""
    _check_actor(actor, company)
    category = clean_category(category)
    labels = expand_entries(entries)
    if not input_fingerprint_sent or not preview_fingerprint_sent:
        raise ValueError("Preview the identifiers first: the commit needs the fingerprints the preview returned.")
    locked = _fetch_estate(estate, company, lock=True)
    if unit_input_fingerprint(company.pk, locked.pk, category, labels) != input_fingerprint_sent:
        raise ValueError("These are not the identifiers that were previewed. Preview them again.")
    classification = classify_labels(locked, labels, kind="unit")
    if preview_fingerprint(classification.items) != preview_fingerprint_sent:
        raise StalePreview(_describe_units(locked, classification, category, labels, company.pk))
    summary = classification.summary
    if summary["invalid"]:
        raise ValueError(f"{summary['invalid']} identifier(s) are invalid. Fix them and preview again.")
    if summary["new"] == 0:
        raise ValueError("Nothing to register: every identifier already exists or is repeated.")
    if summary["cap_exceeded"]:
        raise UnitCapExceeded(summary["limit"], summary["existing_units"], summary["new"])

    new_items = [item for item in classification.items if item["outcome"] == "new"]
    ordered = sorted(new_items, key=lambda item: (item["key"], item["index"]))       # same order for overlapping writers
    units = [PropertyUnit(company=company, estate=locked, category=category, identifier=item["label"])
             for item in ordered]
    try:
        with transaction.atomic():
            created = _insert_units(units)
    except IntegrityError:
        raise RegistrationRace() from None
    skipped_existing = [item["label"] for item in classification.items if item["outcome"] == "exists"]
    skipped_repeated = [item["label"] for item in classification.items if item["outcome"] == "duplicate_in_request"]
    _log_unit(company.pk, InventoryEvent.Action.UNITS_BULK_REGISTERED, actor, estate=locked, changes={
        "count": len(created), "category": category, "labels": [item["label"] for item in new_items],
        "skipped_existing": skipped_existing, "skipped_repeated": skipped_repeated,
        "input_fingerprint": input_fingerprint_sent, "preview_fingerprint": preview_fingerprint_sent})
    return UnitBulkResult(created=created, skipped_existing=skipped_existing, skipped_repeated=skipped_repeated)
