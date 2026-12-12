import contextvars
from decimal import Decimal

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q, Value
from django.db.models.functions import Coalesce, Lower
from django.utils import timezone

from .canonical import MAX_CASEFOLD_GROWTH, canonical_key, fields_with_derived_key, sync_key_on_save
from .property_categories import (
    HOUSE_CATEGORIES, DetailsValidationError, PropertyCategory, category_allows_underlying_plot,
    missing_required_fields, validate_details)


class Company(models.Model):
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [("onboard_company", "Can onboard a new company")]

    def __str__(self):
        return self.name


class Department(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="departments")
    name = models.CharField(max_length=100)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "name"], name="uniq_department_per_company")
        ]

    def __str__(self):
        return self.name


class User(AbstractUser):
    class Role(models.TextChoices):
        MD = "md", "MD / Director"
        MANAGER = "manager", "Documentation / Operations manager"
        STAFF = "staff", "Staff"
        SALES = "sales", "Sales"
        VIEWER = "viewer", "Viewer"

    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.CASCADE, related_name="users")
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="members")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.STAFF)
    # Bumped whenever a password-setup/reset link is issued, a password is set, or the account is
    # deactivated. It is part of every link's signed contents, so a bump kills all outstanding links.
    link_serial = models.PositiveIntegerField(default=0)

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(Lower("email"), condition=~Q(email=""), name="uniq_user_email_ci"),
        ]


# True only while CanonicalKeyQuerySet.bulk_update is running. Django's own bulk_update writes through
# QuerySet.update() with one CASE expression per column, including the key column; our bulk_update has already
# derived those keys from their sources, so update() lets that one internal call through. A context variable
# (not an attribute on the queryset) because Django runs that call on a clone of the queryset.
_bulk_update_in_progress = contextvars.ContextVar("canonical_key_bulk_update", default=False)


class CanonicalKeyQuerySet(models.QuerySet):
    """Keeps a stored canonical key in step with the field it is derived from, on every write path that does not
    go through Model.save() (which does the same for itself): bulk_create, bulk_update and update().

    A subclass names `source_field` and `key_field`. The key is DERIVED: it is always computed here from the
    source, and any attempt to write it independently is refused, so a stale or hand-written key cannot get in.

    Deliberately NOT covered, because they bypass the ORM's queryset methods altogether: raw SQL, QuerySet._update
    and Model.save_base. The database still refuses a blank key and a duplicate key, so the worst such a path can
    do is be refused. Migrations and maintenance code that must write a key use Model._base_manager."""

    source_field = None
    key_field = None

    def _source_value(self, value):
        if hasattr(value, "resolve_expression"):
            # An expression (F(), Concat() and so on) cannot be reduced to a key in Python.
            raise TypeError(
                f"{self.model.__name__}.{self.source_field} must be written as a plain value, not an expression, "
                f"so that {self.key_field} can be kept in step.")
        return value

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for obj in objs:
            setattr(obj, self.key_field, canonical_key(self._source_value(getattr(obj, self.source_field))))
        if kwargs.get("update_fields") is not None:        # update_conflicts: the columns rewritten on a conflict
            kwargs["update_fields"] = fields_with_derived_key(kwargs["update_fields"], self.source_field, self.key_field)
        return super().bulk_create(objs, *args, **kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        fields = fields_with_derived_key(fields, self.source_field, self.key_field)   # refuses the key on its own
        if self.source_field in fields:
            objs = list(objs)
            for obj in objs:
                setattr(obj, self.key_field, canonical_key(self._source_value(getattr(obj, self.source_field))))
        token = _bulk_update_in_progress.set(True)
        try:
            return super().bulk_update(objs, fields, *args, **kwargs)
        finally:
            _bulk_update_in_progress.reset(token)

    def update(self, **kwargs):
        if not _bulk_update_in_progress.get():
            if self.key_field in kwargs:
                raise ValueError(
                    f"{self.model.__name__}.{self.key_field} is derived from {self.source_field} and cannot be "
                    f"written directly: update {self.source_field} instead, and {self.key_field} will follow it.")
            if self.source_field in kwargs:
                kwargs[self.key_field] = canonical_key(self._source_value(kwargs[self.source_field]))
        return super().update(**kwargs)


class EstateQuerySet(CanonicalKeyQuerySet):
    source_field = "name"
    key_field = "name_key"


class PlotQuerySet(CanonicalKeyQuerySet):
    source_field = "plot_number"
    key_field = "plot_key"


class PropertyUnitQuerySet(CanonicalKeyQuerySet):
    source_field = "identifier"
    key_field = "identifier_key"


class Estate(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="estates")
    name = models.CharField(max_length=200)
    location = models.CharField(max_length=200, blank=True)
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # The canonical form of `name` (see tracker/canonical.py). Maintained by save() and the queryset above;
    # never set by hand. The database enforces it as unique per company, so "Palm Grove" and "palm  grove"
    # cannot both exist, whichever code path created them. db_default keeps older code able to insert while a
    # deployment is part-way through (migration 0014 then refuses a blank key, so a row that skipped save() is
    # caught rather than stored).
    name_key = models.CharField(
        max_length=200 * MAX_CASEFOLD_GROWTH, default="", db_default="", blank=True, editable=False)

    objects = EstateQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "name"], name="uniq_estate_per_company"),
            models.UniqueConstraint(fields=["company", "name_key"], name="uniq_estate_key_per_company"),
            models.CheckConstraint(condition=~Q(name_key=""), name="estate_key_not_blank"),
        ]

    def save(self, *args, **kwargs):
        kwargs = sync_key_on_save(self, "name", "name_key", args, kwargs)
        super().save(**kwargs)

    def __str__(self):
        return self.name


class Plot(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="plots")
    estate = models.ForeignKey(Estate, on_delete=models.CASCADE, related_name="plots")
    plot_number = models.CharField(max_length=50)
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    inventory_registered = models.BooleanField(default=False)
    # The canonical form of `plot_number`; see Estate.name_key. Unique per estate.
    plot_key = models.CharField(
        max_length=50 * MAX_CASEFOLD_GROWTH, default="", db_default="", blank=True, editable=False)

    objects = PlotQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["estate", "plot_number"], name="uniq_plot_per_estate"),
            models.UniqueConstraint(fields=["estate", "plot_key"], name="uniq_plot_key_per_estate"),
            models.CheckConstraint(condition=~Q(plot_key=""), name="plot_key_not_blank"),
            # The target of a sale's composite foreign key (Phase 3A): a sale can only carry its own company's plot.
            # Always satisfiable, since id is unique.
            models.UniqueConstraint(fields=["id", "company"], name="plot_id_company_uniq"),
        ]

    def save(self, *args, **kwargs):
        kwargs = sync_key_on_save(self, "plot_number", "plot_key", args, kwargs)
        super().save(**kwargs)

    def __str__(self):
        return f"{self.estate.name} / {self.plot_number}"


class PropertyUnit(models.Model):
    """A saleable property that is not land: an apartment, a house, a shop or an office (see
    tracker/property_categories.py). Land stays a Plot. A unit is only ever created through the inventory
    services (tracker/unit_inventory_services.py), never implicitly by a sale or an import, so every unit is
    registered by construction and, unlike Plot, has no `inventory_registered` flag.

    Availability is derived from sales, exactly as for plots (tracker/unit_status.py); nothing here stores a status.

    underlying_plot links a HOUSE to the registered plot it stands on, one house per plot. A house with an
    underlying plot is always sold together with it (a "package" sale), and the database enforces that through
    `land_ref`: a stored generated column, `COALESCE(underlying_plot_id, 0)`, where 0 means "no land". A sale's
    composite foreign key (sale_unit_land_company_fk, migration 0022) references (id, land_ref, company), so a sale can
    only ever carry the plot its house is linked to, and the link cannot change while ANY sale, cancelled included,
    references the unit.

    The database also enforces, through the trigger tracker_unit_link_guard (migration 0022), that a house is linked
    only to a plot of its own ESTATE and only to a plot that has NEVER had a sale of any status; and, through
    tracker_sale_guard, that a plot with a linked house is never sold as land alone.

    What the database does NOT enforce, and tracker/unit_inventory_services.py (_check_link) checks instead: that the
    linked plot is in the same COMPANY as the unit and is registered. `manage.py check_inventory_integrity` reports a
    link that breaks either."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="property_units")
    estate = models.ForeignKey(Estate, on_delete=models.CASCADE, related_name="property_units")
    category = models.CharField(max_length=30, choices=PropertyCategory.choices)
    identifier = models.CharField(max_length=50)
    # The canonical form of `identifier`; see Estate.name_key. Unique per estate among units. Uniqueness across
    # plots AND units together is the job of InventoryIdentifier (below), maintained by PostgreSQL triggers.
    identifier_key = models.CharField(
        max_length=50 * MAX_CASEFOLD_GROWTH, default="", db_default="", blank=True, editable=False)
    underlying_plot = models.OneToOneField(
        Plot, null=True, blank=True, on_delete=models.PROTECT, related_name="built_unit")
    land_ref = models.GeneratedField(
        expression=Coalesce("underlying_plot", Value(0)), output_field=models.BigIntegerField(), db_persist=True)

    # Attributes that are filtered, sorted or reported on across categories get real columns. Every one is optional.
    block = models.CharField(max_length=50, blank=True)                       # the "B2" of APT-B2-04
    floor = models.SmallIntegerField(null=True, blank=True)                   # 0 = ground, negative = basement
    bedrooms = models.PositiveSmallIntegerField(null=True, blank=True)
    bathrooms = models.PositiveSmallIntegerField(null=True, blank=True)
    floor_area_sqm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # Optional, category-specific facts. Validated by tracker/property_categories.validate_details.
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = PropertyUnitQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["estate", "identifier"], name="uniq_unit_per_estate"),
            models.UniqueConstraint(fields=["estate", "identifier_key"], name="uniq_unit_key_per_estate"),
            models.CheckConstraint(condition=~Q(identifier_key=""), name="unit_key_not_blank"),
            # The target of a sale's composite foreign key (Phase 3A). Always satisfiable, since id is unique.
            models.UniqueConstraint(fields=["id", "land_ref"], name="unit_id_land_ref_uniq"),
            # The target of a sale's composite foreign key (Phase 3A): the sale's unit, that unit's linked plot, and
            # the company must all agree. Always satisfiable, since id is unique.
            models.UniqueConstraint(fields=["id", "land_ref", "company"], name="unit_id_land_ref_company_uniq"),
            models.CheckConstraint(
                condition=Q(underlying_plot__isnull=True) | Q(category__in=HOUSE_CATEGORIES),
                name="unit_link_only_for_houses"),
            models.CheckConstraint(
                condition=Q(floor_area_sqm__isnull=True) | Q(floor_area_sqm__gt=0), name="unit_floor_area_positive"),
        ]
        indexes = [models.Index(fields=["company", "estate", "category"], name="unit_company_estate_cat_idx")]

    def save(self, *args, **kwargs):
        kwargs = sync_key_on_save(self, "identifier", "identifier_key", args, kwargs)
        super().save(**kwargs)

    def clean(self):
        """Application-level rules that the database cannot (or, for the details, should not) enforce."""
        errors = {}
        if self.category:
            try:
                self.details = validate_details(self.category, self.details)
            except DetailsValidationError as exc:
                errors["details"] = [f"{key}: {message}" if key != "__all__" else message
                                     for key, message in exc.errors.items()]
            else:
                missing = missing_required_fields(self.category, {
                    "block": self.block, "floor": self.floor, "bedrooms": self.bedrooms,
                    "bathrooms": self.bathrooms, "floor_area_sqm": self.floor_area_sqm})
                for name in missing:
                    errors[name] = ["This field is required for this category."]
        if self.underlying_plot_id:
            if not category_allows_underlying_plot(self.category):
                errors["underlying_plot"] = ["Only a house can be linked to an underlying plot."]
            else:
                plot = self.underlying_plot
                if plot.estate_id != self.estate_id or plot.company_id != self.company_id:
                    errors["underlying_plot"] = ["The plot must belong to the same estate and company as the unit."]
                elif not plot.inventory_registered:
                    errors["underlying_plot"] = ["The plot must be a registered plot."]
        if errors:
            raise ValidationError(errors)

    @property
    def label(self):
        return self.identifier

    def __str__(self):
        return f"{self.estate.name} / {self.identifier}"


class ReadOnlyRegistryError(RuntimeError):
    """Raised on any attempt to write InventoryIdentifier through the ORM."""


class InventoryIdentifierQuerySet(models.QuerySet):
    """Every public way of writing through the ORM is refused. Reads are unrestricted."""

    def _refuse(self, *args, **kwargs):
        raise ReadOnlyRegistryError(
            "InventoryIdentifier is maintained by PostgreSQL triggers on tracker_plot and tracker_propertyunit "
            "and is read-only in Python. To repair a damaged registry use `manage.py check_inventory_integrity --fix`.")

    create = bulk_create = bulk_update = update = update_or_create = get_or_create = delete = _refuse


class InventoryIdentifier(models.Model):
    """The shared identifier namespace: one row per Plot or PropertyUnit, keyed by (estate, canonical identifier).

    Plot and PropertyUnit are separate tables, so no constraint on either can stop the same identifier being used
    by a plot and a unit in one development. This table can: it holds one claim per saleable item, and its unique
    constraint on (estate, identifier_key) is the guarantee, across every category and for concurrent writers.

    WHO WRITES IT: only PostgreSQL triggers (migration 0020), never Python. An INSERT, an UPDATE of the key,
    estate or company, or a DELETE on tracker_plot or tracker_propertyunit, by any route (save, bulk_create,
    QuerySet.update, raw SQL), makes the matching change here in the same statement and transaction. A clash
    therefore fails the statement with a unique violation of `inventory_identifier_unique_per_estate`. Because the
    database owns it, application code running during a deploy (old or new) is covered too. The relations are
    DO_NOTHING for the same reason: the ORM must not touch these rows when it deletes a plot or an estate.

    On the SQLite fallback the table exists but is empty and unmaintained: there are no triggers there.

    It does not replace Plot.plot_key or PropertyUnit.identifier_key; those remain the per-table keys and are the
    source the triggers copy from."""

    company = models.ForeignKey(Company, on_delete=models.DO_NOTHING, related_name="+")
    estate = models.ForeignKey(Estate, on_delete=models.DO_NOTHING, related_name="+")
    identifier_key = models.CharField(max_length=50 * MAX_CASEFOLD_GROWTH)
    plot = models.OneToOneField(Plot, null=True, blank=True, on_delete=models.DO_NOTHING, related_name="identifier_claim")
    unit = models.OneToOneField(
        PropertyUnit, null=True, blank=True, on_delete=models.DO_NOTHING, related_name="identifier_claim")

    objects = InventoryIdentifierQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["estate", "identifier_key"], name="inventory_identifier_unique_per_estate"),
            models.CheckConstraint(
                condition=(Q(plot__isnull=False) & Q(unit__isnull=True)) | (Q(plot__isnull=True) & Q(unit__isnull=False)),
                name="inventory_identifier_exactly_one_owner"),
            models.CheckConstraint(condition=~Q(identifier_key=""), name="inventory_identifier_key_not_blank"),
        ]

    def save(self, *args, **kwargs):
        InventoryIdentifierQuerySet._refuse(self)

    def delete(self, *args, **kwargs):
        InventoryIdentifierQuerySet._refuse(self)

    @property
    def owner(self):
        return self.plot if self.plot_id else self.unit

    def __str__(self):
        return f"{self.estate_id}: {self.identifier_key} -> {'plot' if self.plot_id else 'unit'} {self.plot_id or self.unit_id}"


class Buyer(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="buyers")
    full_name = models.CharField(max_length=200)
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    def __str__(self):
        return self.full_name


class Sale(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CANCELLED = "cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="sales")
    # A sale carries a plot, a unit, or both (a "package": a house together with the plot it stands on). Plot is
    # therefore nullable since Phase 3A. Every sale that exists today has a plot and no unit; nothing creates a unit
    # sale until Phase 3B. The database (not this class) enforces which combinations are valid; see migration 0022.
    plot = models.ForeignKey(Plot, null=True, on_delete=models.PROTECT, related_name="sales")
    unit = models.ForeignKey("PropertyUnit", null=True, blank=True, on_delete=models.PROTECT, related_name="sales")
    # COALESCE(plot_id, 0), where 0 means "no land": the other half of the composite foreign keys that tie a sale to
    # its unit's linked plot (see PropertyUnit.land_ref). Generated by PostgreSQL; never written.
    land_ref = models.GeneratedField(
        expression=Coalesce("plot", Value(0)), output_field=models.BigIntegerField(), db_persist=True)
    buyer = models.ForeignKey(Buyer, on_delete=models.PROTECT, related_name="sales")
    price = models.DecimalField(max_digits=14, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    sale_date = models.DateField()
    fully_paid_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancel_reason = models.TextField(blank=True)
    # True only for a sale created with an explicit document selection. Such a sale gets exactly the documents
    # chosen for it and never the automatic ones. Every sale that already exists stays False (legacy behaviour).
    documents_managed = models.BooleanField(default=False, db_default=False)

    class Meta:
        constraints = [
            # A plot can have only one ACTIVE sale. Cancelled sales do not block a resale.
            models.UniqueConstraint(
                fields=["plot"], condition=Q(status="active"), name="one_active_sale_per_plot"
            ),
            models.CheckConstraint(condition=Q(amount_paid__gte=0), name="sale_amount_paid_non_negative"),
            # A unit can have only one ACTIVE sale, exactly like a plot. Cancelled sales do not block a resale.
            models.UniqueConstraint(
                fields=["unit"], condition=Q(status="active"), name="one_active_sale_per_unit"
            ),
            # A sale must sell something. (PostgreSQL adds this as NOT VALID and validates it in 0023.)
            models.CheckConstraint(
                condition=Q(plot__isnull=False) | Q(unit__isnull=False), name="sale_has_plot_or_unit"),
        ]

    @property
    def is_fully_paid(self):
        return self.amount_paid >= self.price


class ObligationType(models.Model):
    class Trigger(models.TextChoices):
        ON_SALE = "on_sale", "When the sale is created"
        ON_FULL_PAYMENT = "on_full_payment", "When the buyer is fully paid"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="obligation_types")
    name = models.CharField(max_length=120)
    trigger = models.CharField(max_length=20, choices=Trigger.choices, default=Trigger.ON_FULL_PAYMENT)
    sla_days = models.PositiveIntegerField(default=90)
    default_department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL)
    is_active = models.BooleanField(default=True)
    # False for catalogue-only types: they are never created automatically. Every existing type stays True.
    auto_generate = models.BooleanField(default=True, db_default=True)
    # The catalogue entry this type is the work-tracking twin of. Multiple obligation types may share one entry.
    catalogue_entry = models.ForeignKey(
        "DocumentType", null=True, blank=True, on_delete=models.PROTECT, related_name="obligation_types")
    # Exactly one work type per catalogue entry is current: the one used for new documents. The others are
    # earlier work types, kept so obligations created under an earlier name keep it. Set only by the catalogue
    # services (tracker/document_services.py).
    is_current = models.BooleanField(default=False, db_default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "name"], name="uniq_obltype_per_company"),
            # At most one current work type per catalogue entry. Rows without an entry are not constrained:
            # NULLs never collide in a unique index.
            models.UniqueConstraint(
                fields=["catalogue_entry"], condition=Q(is_current=True), name="one_current_worktype_per_entry"),
            # ...and a current work type must belong to an entry.
            models.CheckConstraint(
                condition=Q(is_current=False) | Q(catalogue_entry__isnull=False), name="current_worktype_has_entry"),
        ]

    def __str__(self):
        return self.name


class DocumentType(models.Model):
    """One kind of document in a company's catalogue: what a sale can include. The app never deletes a row; a
    type that has been used is deactivated instead. Its work-tracking twin is the ObligationType that points
    at it through `ObligationType.catalogue_entry` (reverse name: `obligation_type`)."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="document_types")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=60, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint("company", Lower("name"), name="uniq_doctype_name_ci_per_company"),
        ]

    def __str__(self):
        return self.name


class Obligation(models.Model):
    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        IN_PROGRESS = "in_progress", "In progress"
        AWAITING_EXTERNAL = "awaiting_external", "Awaiting external party"
        COMPLETED = "completed", "Completed"
        NOT_APPLICABLE = "not_applicable", "Not applicable"

    OPEN_STATUSES = (Status.NOT_STARTED, Status.IN_PROGRESS, Status.AWAITING_EXTERNAL)

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="obligations")
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="obligations")
    obligation_type = models.ForeignKey(ObligationType, on_delete=models.PROTECT, related_name="obligations")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NOT_STARTED)
    stage = models.CharField(max_length=120, blank=True)
    owner = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="owned_obligations")
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL)
    external_party = models.CharField(max_length=200, blank=True)
    reason = models.TextField(blank=True)
    next_action = models.TextField(blank=True)
    next_review_date = models.DateField(null=True, blank=True)
    started_on = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    completed_on = models.DateField(null=True, blank=True)
    # Last HUMAN update. System saves must not touch this, or stale flags become meaningless.
    last_updated_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["sale", "obligation_type"], name="one_obligation_per_sale_and_type")
        ]
        indexes = [models.Index(fields=["company", "status"]), models.Index(fields=["company", "due_date"])]


class ObligationEvent(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    obligation = models.ForeignKey(Obligation, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField(default=dict, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "id"]


class ImportBatch(models.Model):
    """One spreadsheet import: the parsed file, how columns were mapped, the dry-run report and the outcome."""

    class Status(models.TextChoices):
        UPLOADED = "uploaded", "Uploaded"
        MAPPED = "mapped", "Mapped"
        VALIDATED = "validated", "Dry run done"
        COMMITTED = "committed", "Imported"
        UNDONE = "undone", "Undone"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="import_batches")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    filename = models.CharField(max_length=255)
    sheet_name = models.CharField(max_length=200, blank=True)
    sheets = models.JSONField(default=list, blank=True)
    file_sha256 = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UPLOADED)
    headers = models.JSONField(default=list)
    rows = models.JSONField(default=list)            # [{"n": sheet row number, "v": [cell values]}]
    row_count = models.PositiveIntegerField(default=0)
    mapping = models.JSONField(default=dict, blank=True)
    status_mapping = models.JSONField(default=dict, blank=True)
    report = models.JSONField(default=dict, blank=True)
    counts = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    committed_at = models.DateTimeField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class Payment(models.Model):
    """Append-only payment ledger. Rows are never edited or deleted by the app: a mistake is fixed with a
    reversal entry. `Sale.amount_paid` is the stored total, updated only by tracker/services.py in the same
    transaction as the ledger row."""

    class Kind(models.TextChoices):
        PAYMENT = "payment", "Payment"
        REVERSAL = "reversal", "Reversal"
        OPENING = "opening", "Opening balance"
        ADJUSTMENT = "adjustment", "Adjustment"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="payments")
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="payments")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    amount = models.DecimalField(max_digits=14, decimal_places=2)      # negative for reversals
    paid_on = models.DateField()
    reference = models.CharField(max_length=120, blank=True)
    note = models.TextField(blank=True)                                # a reversal's note is its reason
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.RESTRICT, related_name="reversed_by")
    recorded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    idempotency_key = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["sale", "idempotency_key"], condition=~Q(idempotency_key=""),
                name="uniq_payment_key_per_sale"),
            models.CheckConstraint(condition=~Q(amount=0), name="payment_amount_non_zero"),
            models.CheckConstraint(
                condition=(
                    Q(kind__in=["payment", "opening"], amount__gt=0)
                    | Q(kind="reversal", amount__lt=0)
                    | Q(kind="adjustment")
                ),
                name="payment_amount_sign_matches_kind"),
        ]


class SaleEvent(models.Model):
    """Sale-level audit history: who did what, when, with before/after values."""

    class Action(models.TextChoices):
        CREATED = "created", "Sale created"
        PAYMENT = "payment", "Payment recorded"
        PAYMENT_REVERSED = "payment_reversed", "Payment reversed"
        BUYER_EDITED = "buyer_edited", "Buyer details edited"
        CANCELLED = "cancelled", "Sale cancelled"
        REINSTATED = "reinstated", "Sale reinstated"
        DOCUMENT_ADDED = "document_added", "Document added"
        DOCUMENT_ISSUED = "document_issued", "Document issued"
        DOCUMENT_ISSUANCE_CORRECTED = "document_issuance_corrected", "Document issuance corrected"
        DOCUMENT_NOT_APPLICABLE = "document_not_applicable", "Document marked not applicable"

    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=30, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField(default=dict, blank=True)     # {"field": [before, after]}
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "id"]


class DocumentTypeEvent(models.Model):
    """Catalogue history: who did what to which document type, when, with before/after values.
    Rows are append-only: the app never edits or deletes them."""

    class Action(models.TextChoices):
        CREATED = "created", "Document type created"
        EDITED = "edited", "Document type edited"
        RENAMED = "renamed", "Document type renamed"
        ACTIVATED = "activated", "Document type activated"
        DEACTIVATED = "deactivated", "Document type deactivated"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="document_type_events")
    document_type = models.ForeignKey(DocumentType, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=30, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField(default=dict, blank=True)     # {"field": [before, after]}
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["company", "document_type"], name="doctypeevent_company_type_idx")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Document type history cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Document type history cannot be deleted.")


class SaleDocument(models.Model):
    """One document on one sale: owed to the buyer, already issued, or not required. Never deleted by the app.
    An owed document is backed by an Obligation (the work of preparing it); the link is kept after issuance.
    `name_snapshot` is the catalogue name when the document was added, so later renames never change history."""

    class State(models.TextChoices):
        OWED = "owed", "Owed"
        ISSUED = "issued", "Issued"
        NOT_APPLICABLE = "not_applicable", "Not applicable"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="sale_documents")
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="documents")
    document_type = models.ForeignKey(DocumentType, on_delete=models.PROTECT, related_name="sale_documents")
    name_snapshot = models.CharField(max_length=120)
    state = models.CharField(max_length=20, choices=State.choices, default=State.OWED)
    obligation = models.OneToOneField(
        Obligation, null=True, blank=True, on_delete=models.PROTECT, related_name="sale_document")
    issued_on = models.DateField(null=True, blank=True)
    reference = models.CharField(max_length=120, blank=True)
    issued_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    issued_at = models.DateTimeField(null=True, blank=True)
    not_applicable_reason = models.TextField(blank=True)
    not_applicable_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    not_applicable_at = models.DateTimeField(null=True, blank=True)
    added_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["sale", "document_type"], name="one_document_per_sale_and_type"),
            models.CheckConstraint(
                condition=~Q(state="owed") | Q(obligation__isnull=False), name="saledoc_owed_has_obligation"),
            models.CheckConstraint(
                condition=~Q(state="issued") | Q(issued_on__isnull=False), name="saledoc_issued_has_date"),
            models.CheckConstraint(
                condition=~Q(state="not_applicable") | ~Q(not_applicable_reason=""), name="saledoc_na_has_reason"),
        ]
        # `sale` needs no explicit index: the foreign key already has one.
        indexes = [models.Index(fields=["company", "state"], name="saledoc_company_state_idx")]


class AccountEvent(models.Model):
    """Account-level audit history (who did what to which account, when, with before/after values).
    Never holds passwords, tokens or links. Rows are append-only: the app never edits or deletes them."""

    class Action(models.TextChoices):
        CREATED = "created", "Account created"
        PROFILE_UPDATED = "profile_updated", "Profile updated"
        ROLE_CHANGED = "role_changed", "Role changed"
        DEACTIVATED = "deactivated", "Account deactivated"
        REACTIVATED = "reactivated", "Account reactivated"
        SETUP_LINK_ISSUED = "setup_link_issued", "Setup link issued"
        RESET_LINK_ISSUED = "reset_link_issued", "Reset link issued"
        PASSWORD_SET = "password_set", "Password set through a link"
        PASSWORD_CHANGED = "password_changed", "Password changed"
        EMAIL_FAILED = "email_failed", "Link email not delivered"
        LINK_REVEALED = "link_revealed", "Link shown to an administrator"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="account_events")
    target_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="account_events")
    target_email = models.CharField(max_length=254, blank=True)   # the address at the time of the event
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=30, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField(default=dict, blank=True)     # {"field": [before, after]}
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["company", "target_user"])]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Account history cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Account history cannot be deleted.")


class InventoryEvent(models.Model):
    """Inventory audit history: who registered, renamed, edited or removed which estate or plot, and when.
    Rows are append-only: the app never edits or deletes them.

    The estate, plot and unit links are SET_NULL, and the name and labels are copied into the row, so the history
    survives the removal of a plot or unit registered by mistake and the undo of an import that created the record.
    Estates and plots created by a sale or a spreadsheet import are recorded by those workflows (the sale
    history, the import batch), not here."""

    class Action(models.TextChoices):
        ESTATE_CREATED = "estate_created", "Estate created"
        ESTATE_EDITED = "estate_edited", "Estate edited"
        PLOT_REGISTERED = "plot_registered", "Plot registered"
        PLOTS_BULK_REGISTERED = "plots_bulk_registered", "Plots registered in bulk"
        PLOT_RENAMED = "plot_renamed", "Plot renamed"
        PLOT_REMOVED = "plot_removed", "Plot removed"
        # Units (apartments, houses, shops, offices): see tracker/unit_inventory_services.py.
        UNIT_REGISTERED = "unit_registered", "Unit registered"
        UNITS_BULK_REGISTERED = "units_bulk_registered", "Units registered in bulk"
        UNIT_RENAMED = "unit_renamed", "Unit renamed"
        UNIT_UPDATED = "unit_updated", "Unit details changed"
        UNIT_REMOVED = "unit_removed", "Unit removed"
        UNIT_LINKED = "unit_linked", "Unit linked to its plot"
        UNIT_UNLINKED = "unit_unlinked", "Unit unlinked from its plot"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="inventory_events")
    estate = models.ForeignKey(Estate, null=True, blank=True, on_delete=models.SET_NULL, related_name="inventory_events")
    plot = models.ForeignKey(Plot, null=True, blank=True, on_delete=models.SET_NULL, related_name="inventory_events")
    unit = models.ForeignKey(
        "PropertyUnit", null=True, blank=True, on_delete=models.SET_NULL, related_name="inventory_events")
    estate_name = models.CharField(max_length=200, blank=True)      # the estate's name when the event happened
    plot_label = models.CharField(max_length=50, blank=True)        # the plot number when the event happened
    unit_label = models.CharField(max_length=50, blank=True)        # the unit's identifier when the event happened
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=30, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    # {"field": [before, after]} for an edit; for a bulk registration the labels and the two fingerprints.
    changes = models.JSONField(default=dict, blank=True)
    note = models.TextField(blank=True)                              # the reason, where one is required

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["company", "estate"], name="invevent_company_estate_idx")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Inventory history cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Inventory history cannot be deleted.")


# ---------- Estate site plans ----------
# An uploaded image of an estate layout, kept as numbered versions. Each estate has no site plan, or exactly one
# ACTIVE version (what everyone sees) plus drafts (uploaded, not yet shown) and retired versions (once active).
# The image of a version, its hash and its size never change. Its active flag and its mapped regions (a later
# phase) do. Availability of a plot is never stored here: the map reads it from tracker/plot_status.py.
# Writes go through tracker/site_plan_services.py.


class SitePlan(models.Model):
    class ContentType(models.TextChoices):
        PNG = "image/png", "PNG"
        JPEG = "image/jpeg", "JPEG"

    DRAFT, ACTIVE, RETIRED = "draft", "active", "retired"
    # The only columns that may change after a version is created.
    MUTABLE_FIELDS = frozenset({"is_active", "activated_by", "activated_at"})

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="site_plans")
    # RESTRICT, not PROTECT: an estate that has a site plan cannot be deleted by itself, but deleting a whole
    # company (which deletes its plans in the same operation) is still allowed when it has no sales.
    estate = models.ForeignKey(Estate, on_delete=models.RESTRICT, related_name="site_plans")
    version = models.PositiveIntegerField()
    is_active = models.BooleanField(default=False)
    note = models.CharField(max_length=200, blank=True)                  # what this version is, for the history list
    original_filename = models.CharField(max_length=120, blank=True)     # display only; never used as a path
    storage_backend = models.CharField(max_length=20, default="database")
    content_type = models.CharField(max_length=20, choices=ContentType.choices)
    byte_size = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)                             # of the stored bytes
    uploaded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    # When and by whom this version was MOST RECENTLY made active. Null for a draft that was never active.
    activated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    activated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["estate_id", "version"]
        constraints = [
            models.UniqueConstraint(fields=["estate", "version"], name="uniq_siteplan_version_per_estate"),
            # At most one active version per estate. The services keep it true; the database refuses the rest.
            models.UniqueConstraint(fields=["estate"], condition=Q(is_active=True),
                                    name="one_active_siteplan_per_estate"),
            # The same image twice in one estate is almost always a retried upload.
            models.UniqueConstraint(fields=["estate", "sha256"], name="uniq_siteplan_image_per_estate"),
            models.CheckConstraint(condition=Q(version__gte=1), name="siteplan_version_positive"),
            models.CheckConstraint(condition=Q(width__gt=0, height__gt=0, byte_size__gt=0),
                                   name="siteplan_image_size_positive"),
            models.CheckConstraint(condition=Q(is_active=False) | Q(activated_at__isnull=False),
                                   name="siteplan_active_has_activated_at"),
        ]

    @property
    def status(self):
        """draft (never active), active, or retired (was active, replaced). Retired versions are read-only."""
        if self.is_active:
            return self.ACTIVE
        return self.RETIRED if self.activated_at is not None else self.DRAFT

    def save(self, *args, **kwargs):
        if not self._state.adding:
            changed = kwargs.get("update_fields")
            if args or changed is None or not set(changed) <= self.MUTABLE_FIELDS:
                raise ValueError("Only the active flag and the activation details of a site plan can change.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("A site plan version cannot be deleted.")

    def __str__(self):
        return f"{self.estate.name} site plan v{self.version}"


class SitePlanImage(models.Model):
    """The bytes of a site plan version, apart from its row so that listing plans and answering "has this image
    changed?" never loads megabytes. Written once, in the same transaction as its SitePlan."""

    site_plan = models.OneToOneField(SitePlan, primary_key=True, on_delete=models.CASCADE, related_name="image")
    data = models.BinaryField(editable=False)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("A site plan image cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("A site plan image cannot be deleted.")


class SitePlanEvent(models.Model):
    """Site plan audit history, append-only like InventoryEvent. The links are SET_NULL and the names are copied
    into the row, so the history stays readable if an estate, a plot or a user is later removed, and an event never
    stops an estate or a plot from being deleted."""

    class Action(models.TextChoices):
        PLAN_UPLOADED = "plan_uploaded", "Site plan uploaded"
        PLAN_ACTIVATED = "plan_activated", "Site plan activated"
        REGION_CREATED = "region_created", "Plot mapped on the site plan"
        REGION_EDITED = "region_edited", "Plot outline changed"
        REGION_REMOVED = "region_removed", "Plot removed from the site plan"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="site_plan_events")
    estate = models.ForeignKey(Estate, null=True, blank=True, on_delete=models.SET_NULL, related_name="site_plan_events")
    site_plan = models.ForeignKey(SitePlan, null=True, blank=True, on_delete=models.SET_NULL, related_name="events")
    plot = models.ForeignKey(Plot, null=True, blank=True, on_delete=models.SET_NULL, related_name="site_plan_events")
    estate_name = models.CharField(max_length=200, blank=True)       # the estate's name when it happened
    plan_version = models.PositiveIntegerField(null=True, blank=True)
    plot_label = models.CharField(max_length=50, blank=True)         # the plot number when it happened
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    actor_username = models.CharField(max_length=150, blank=True)    # who, even after the account is gone
    action = models.CharField(max_length=30, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField(default=dict, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["company", "estate"], name="spevent_company_estate_idx")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Site plan history cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Site plan history cannot be deleted.")


class SitePlanRegion(models.Model):
    """One plot's outline on one version of a site plan. A plot has at most one outline per plan version.

    `points` are the corners, [x, y] in the plan's own coordinates (0 to 1 from the top-left of the image), so an
    outline lands on the same spot of the picture at any size. They are checked and rounded by
    tracker/site_plan_geometry.py before they get here. `revision` counts the changes: a writer says which revision
    it read, and a stale one is refused (the app has no other concurrency token; updated_at is for display only).

    The plot an outline belongs to never changes (moving an outline to another plot is delete and create, in one
    transaction), nor does its plan. Only the points and the revision can change, through
    tracker/site_plan_region_services.py. RESTRICT on the plot: a plot that is mapped cannot be deleted, by itself,
    but a whole company (which deletes its plans and outlines in the same operation) still can, when it has no sales."""

    MUTABLE_FIELDS = frozenset({"points", "revision", "updated_at"})

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="site_plan_regions")
    site_plan = models.ForeignKey(SitePlan, on_delete=models.CASCADE, related_name="regions")
    plot = models.ForeignKey(Plot, on_delete=models.RESTRICT, related_name="site_plan_regions")
    points = models.JSONField()
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)             # for display: NOT the concurrency token

    class Meta:
        ordering = ["site_plan_id", "id"]
        constraints = [
            models.UniqueConstraint(fields=["site_plan", "plot"], name="uniq_region_plot_per_plan"),
            models.CheckConstraint(condition=Q(revision__gte=1), name="siteplanregion_revision_positive"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            changed = kwargs.get("update_fields")
            if args or changed is None or not set(changed) <= self.MUTABLE_FIELDS:
                raise ValueError("Only the points and the revision of a site plan region can change.")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.plot.plot_number} on {self.site_plan}"
