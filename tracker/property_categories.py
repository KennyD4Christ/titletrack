"""Property categories for non-land inventory (PropertyUnit), and the validation of their optional details.

Land stays a `Plot`; everything else saleable is a `PropertyUnit` distinguished by `category`. This module is the
single place that knows what each category is, which optional "details" it may carry, and what those details
must look like. It has no database dependency, so it can be imported anywhere (models, services, tests).

Adding a category later is an entry here plus a member of `PropertyCategory`. No column is added: Django records
a choices change in a migration, but it runs no SQL for it. The one place a category list is frozen into the
database is the house-only CHECK on `PropertyUnit.underlying_plot` (see the model); a new category that may
stand on a plot would need that constraint widened.

The detail keys below are the illustrative set agreed in the Phase 1B assessment (section 22). They are cheap to
change: editing this file needs no migration.
"""
import json
import math
from dataclasses import dataclass, field

from django.db import models


class PropertyCategory(models.TextChoices):
    APARTMENT = "apartment", "Apartment"
    DETACHED_HOUSE = "detached_house", "Detached house"
    SEMI_DETACHED_HOUSE = "semi_detached_house", "Semi-detached house"
    TERRACED_HOUSE = "terraced_house", "Terraced house"
    SHOP = "shop", "Shop"
    OFFICE = "office", "Office"


class Group:
    RESIDENTIAL = "residential"
    COMMERCIAL = "commercial"
    ANCILLARY = "ancillary"      # reserved for later (parking, storage); no category uses it yet


# The most keys and the most serialised bytes a `details` object may hold. Details are small optional facts, not a
# document store; the limits keep a runaway payload out of the row.
MAX_DETAIL_KEYS = 20
MAX_DETAILS_BYTES = 2048

# Typed columns on PropertyUnit that a category may require. None does yet.
TYPED_FIELDS = ("block", "floor", "bedrooms", "bathrooms", "floor_area_sqm")


@dataclass(frozen=True)
class DetailSpec:
    """One allowed key in `details`. kind is one of: bool, int, number, text, choice."""
    kind: str
    label: str
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = None
    choices: tuple = ()


@dataclass(frozen=True)
class CategorySpec:
    code: str
    group: str
    allows_underlying_plot: bool = False       # may this category be linked to the plot it stands on?
    required_fields: tuple = ()                # typed columns that must be filled (subset of TYPED_FIELDS)
    details: dict = field(default_factory=dict)


def _storeys():
    return DetailSpec("int", "Storeys", minimum=1, maximum=10)


SPECS = {
    PropertyCategory.APARTMENT: CategorySpec(
        PropertyCategory.APARTMENT, Group.RESIDENTIAL,
        details={
            "balcony": DetailSpec("bool", "Balcony"),
            "parking_spaces": DetailSpec("int", "Parking spaces", minimum=0, maximum=20),
            "view": DetailSpec("text", "View", max_length=50),
        }),
    PropertyCategory.DETACHED_HOUSE: CategorySpec(
        PropertyCategory.DETACHED_HOUSE, Group.RESIDENTIAL, allows_underlying_plot=True,
        details={
            "storeys": _storeys(),
            "boys_quarters": DetailSpec("bool", "Boys' quarters"),
            "garage_spaces": DetailSpec("int", "Garage spaces", minimum=0, maximum=10),
        }),
    PropertyCategory.SEMI_DETACHED_HOUSE: CategorySpec(
        PropertyCategory.SEMI_DETACHED_HOUSE, Group.RESIDENTIAL, allows_underlying_plot=True,
        details={
            "storeys": _storeys(),
            "shared_wall": DetailSpec("bool", "Shared wall"),
        }),
    PropertyCategory.TERRACED_HOUSE: CategorySpec(
        PropertyCategory.TERRACED_HOUSE, Group.RESIDENTIAL, allows_underlying_plot=True,
        details={
            "storeys": _storeys(),
            "shared_wall": DetailSpec("bool", "Shared wall"),
        }),
    PropertyCategory.SHOP: CategorySpec(
        PropertyCategory.SHOP, Group.COMMERCIAL,
        details={
            "frontage_m": DetailSpec("number", "Frontage (m)", minimum=0, maximum=200),
            "ceiling_height_m": DetailSpec("number", "Ceiling height (m)", minimum=0, maximum=20),
            "power_supply": DetailSpec("choice", "Power supply", choices=("single-phase", "three-phase")),
        }),
    PropertyCategory.OFFICE: CategorySpec(
        PropertyCategory.OFFICE, Group.COMMERCIAL,
        details={
            "open_plan": DetailSpec("bool", "Open plan"),
            "meeting_rooms": DetailSpec("int", "Meeting rooms", minimum=0, maximum=50),
            "lift_access": DetailSpec("bool", "Lift access"),
        }),
}

# Every category in the TextChoices must have a spec, and no spec may exist without one.
assert set(SPECS) == set(PropertyCategory.values), "property_categories: SPECS and PropertyCategory disagree"

# The categories that may be linked to the plot they stand on. Frozen into the database CHECK
# `unit_link_only_for_houses` in migration 0019; widening it needs a migration.
HOUSE_CATEGORIES = tuple(sorted(code for code, spec in SPECS.items() if spec.allows_underlying_plot))


class DetailsValidationError(ValueError):
    """Details (or a category) were refused. `errors` maps a key (or '__all__') to a plain-English message."""

    def __init__(self, errors):
        self.errors = dict(errors)
        super().__init__("; ".join(f"{k}: {v}" for k, v in self.errors.items()))


def get_spec(category):
    try:
        return SPECS[category]
    except KeyError:
        raise DetailsValidationError({"category": f"'{category}' is not a recognised property category."}) from None


def category_allows_underlying_plot(category):
    spec = SPECS.get(category)
    return bool(spec and spec.allows_underlying_plot)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_value(key, spec, value):
    """Return the cleaned value, or raise DetailsValidationError for this key. Types are strict: True is not a
    number, 2.0 is not an integer, and nothing is coerced from a string."""
    def refuse(message):
        raise DetailsValidationError({key: message})

    if spec.kind == "bool":
        if not isinstance(value, bool):
            refuse(f"{spec.label} must be true or false.")
        return value
    if spec.kind in ("int", "number"):
        ok = isinstance(value, int) and not isinstance(value, bool) if spec.kind == "int" else _is_number(value)
        if not ok:
            refuse(f"{spec.label} must be {'a whole number' if spec.kind == 'int' else 'a number'}.")
        if spec.minimum is not None and value < spec.minimum:
            refuse(f"{spec.label} must be at least {spec.minimum:g}.")
        if spec.maximum is not None and value > spec.maximum:
            refuse(f"{spec.label} must be at most {spec.maximum:g}.")
        return value
    if spec.kind == "text":
        if not isinstance(value, str):
            refuse(f"{spec.label} must be text.")
        cleaned = value.strip()
        if not cleaned:
            refuse(f"{spec.label} cannot be empty; leave it out instead.")
        if spec.max_length is not None and len(cleaned) > spec.max_length:
            refuse(f"{spec.label} must be at most {spec.max_length} characters.")
        return cleaned
    if spec.kind == "choice":
        if value not in spec.choices:
            refuse(f"{spec.label} must be one of: {', '.join(spec.choices)}.")
        return value
    raise AssertionError(f"unknown detail kind {spec.kind!r}")      # a bug in SPECS, not a user error


def validate_details(category, details):
    """Validate a `details` object for `category` and return the cleaned dict (text values trimmed).

    Refuses, collecting every problem rather than stopping at the first: a non-object, more than MAX_DETAIL_KEYS
    keys, a key the category does not define, a value of the wrong type or outside its range, and a serialised size
    over MAX_DETAILS_BYTES. An empty object is valid."""
    spec = get_spec(category)
    if details is None:
        details = {}
    if not isinstance(details, dict):
        raise DetailsValidationError({"__all__": "Details must be an object of key and value pairs."})
    errors = {}
    if len(details) > MAX_DETAIL_KEYS:
        errors["__all__"] = f"Details may hold at most {MAX_DETAIL_KEYS} entries."
    cleaned = {}
    for key, value in details.items():
        if not isinstance(key, str) or key not in spec.details:
            allowed = ", ".join(sorted(spec.details)) or "none"
            errors[str(key)] = f"'{key}' is not a recognised detail for this category (allowed: {allowed})."
            continue
        try:
            cleaned[key] = _check_value(key, spec.details[key], value)
        except DetailsValidationError as exc:
            errors.update(exc.errors)
    if not errors and len(json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_DETAILS_BYTES:
        errors["__all__"] = f"Details may take at most {MAX_DETAILS_BYTES} bytes."
    if errors:
        raise DetailsValidationError(errors)
    return cleaned


def missing_required_fields(category, values):
    """The typed columns this category requires that `values` (a dict of column name -> value) leaves empty."""
    spec = get_spec(category)
    return [name for name in spec.required_fields if values.get(name) in (None, "")]
