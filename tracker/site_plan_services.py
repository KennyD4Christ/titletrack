"""Estate site plans: uploading a version, activating one, and the plan lock every layout write must take.

Every write goes through this module, as every inventory write goes through tracker/inventory_services.py. The
views (added later) check the role; this module checks the company, enforces the rules and writes the audit trail.

Errors, in the same shape as inventory_services:
- ValueError (ImageRejected is one)   bad input (the API answers 400)
- SitePlanConflict                    valid input, but not possible in the current state (409)
- PermissionDenied                    another company's record

LOCK ORDER. Row locks are always taken in this order, and a writer that holds a later lock never asks for an
earlier one, so no two writers can wait for each other:

    estate  ->  storage budget (advisory)  ->  site plan row  ->  plot row  ->  region row

  upload        estate, then the storage budget; inserts the new plan row (a key-share lock on the estate only)
  activate      estate, then EVERY plan row of the estate (FOR NO KEY UPDATE, in primary-key order)
  layout write  the plan row (plan_layout_lock below), then whatever plot and region rows it needs. It NEVER
                takes the estate lock: plan_layout_lock marks the plan lock as held and _lock_estate and
                _lock_storage_budget refuse to run while it is (LockOrderViolation).
  existing      create_sale locks the plot FOR NO KEY UPDATE; rename_plot and remove_plot lock it FOR UPDATE;
                edit_estate locks the estate FOR UPDATE. None of them takes a plan lock.

A layout writer and an activation both lock plan rows FOR NO KEY UPDATE, which conflicts with itself, so they
cannot overlap. Whichever comes second waits for the first to finish, and the layout writer re-reads the plan
AFTER it has the lock, so it sees whether the plan was retired in the meantime (a retired plan is read-only).
The locks are PostgreSQL row locks. SQLite ignores select_for_update, so only a PostgreSQL run of the tests
proves any of this.
"""
import contextvars
import re
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.models import Max, Sum
from django.utils import timezone

from . import site_plan_images as images
from .models import Estate, SitePlan, SitePlanEvent
from .site_plan_storage import DEFAULT_BACKEND, store_for

DEFAULT_MAX_VERSIONS = 10
DEFAULT_MAX_TOTAL_BYTES = 250 * 1024 * 1024
FILENAME_MAX = SitePlan._meta.get_field("original_filename").max_length
NOTE_MAX = SitePlan._meta.get_field("note").max_length

# The advisory lock that serialises the global image-storage budget. RESERVED: no other code may use this
# identifier. It is a transaction-level lock (pg_advisory_xact_lock), released automatically when the transaction
# ends; a session-level advisory lock is never used (it would outlive the transaction and misbehave behind a
# connection pooler). The value is the ASCII bytes "TITLSP_1".
STORAGE_BUDGET_LOCK_ID = 0x5449544C53505F31

_WHITESPACE = re.compile(r"\s+")
# Set while plan_layout_lock's body runs. See LOCK ORDER above.
_plan_lock_held = contextvars.ContextVar("site_plan_lock_held", default=False)


def max_versions_per_estate():
    return int(getattr(settings, "SITE_PLAN_MAX_VERSIONS_PER_ESTATE", DEFAULT_MAX_VERSIONS))


def max_total_bytes():
    return int(getattr(settings, "SITE_PLAN_MAX_TOTAL_BYTES", DEFAULT_MAX_TOTAL_BYTES))


# ---------- errors ----------

class SitePlanConflict(Exception):
    """The request is valid, but cannot be done in the current state."""


class VersionCapReached(SitePlanConflict):
    def __init__(self, limit):
        self.limit = limit
        super().__init__(
            f"This estate already has {limit} site plan versions, which is the most it can hold. Nothing is "
            "deleted automatically. Ask an administrator to raise SITE_PLAN_MAX_VERSIONS_PER_ESTATE if another "
            "version is really needed.")


class StorageBudgetReached(SitePlanConflict):
    def __init__(self, limit, used, requested):
        self.limit, self.used, self.requested = limit, used, requested
        super().__init__(
            f"The storage set aside for site plan images is full ({_mb(used)} of {_mb(limit)} used, and this "
            f"image needs {_mb(requested)}). Ask an administrator to raise SITE_PLAN_MAX_TOTAL_BYTES.")


class DuplicateImage(SitePlanConflict):
    def __init__(self, plan):
        self.plan = plan
        super().__init__(f"This image is already version {plan.version} of the estate's site plan, "
                         "so nothing was added. (If an upload seemed to fail, it may have succeeded: check the "
                         "version list.)")


class ActiveChanged(SitePlanConflict):
    """The active plan is not the one the person last saw. `.current` is the plan that is active now (or None)."""

    def __init__(self, current):
        self.current = current
        super().__init__("The active site plan changed since you opened this page. Reload to see the current "
                         "version, then activate again if you still want to.")


class PlanFrozen(SitePlanConflict):
    """The plan was replaced (retired), so its layout is read-only."""

    def __init__(self, plan):
        self.plan = plan
        super().__init__(f"Version {plan.version} was replaced by a newer site plan, so its layout can no longer "
                         "be changed. Activate it again first, if you need to correct it.")


class UploadRace(SitePlanConflict):
    def __init__(self):
        super().__init__("Another upload for this estate finished at the same moment, so nothing was added. "
                         "Reload the version list and try again.")


class LockOrderViolation(RuntimeError):
    """A programming error: a lock was requested out of the documented order."""


def _mb(count):
    return f"{count / (1024 * 1024):.1f} MB"


# ---------- input rules ----------

def collapse(value):
    return _WHITESPACE.sub(" ", str(value or "")).strip()


def clean_filename(value):
    """The uploaded file's name reduced to something safe to show: no directories, no control or invisible
    characters, collapsed spaces, at most FILENAME_MAX characters. It is display text only."""
    text = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))
    return collapse(text)[:FILENAME_MAX]


def clean_note(value):
    text = collapse(value)
    if len(text) > NOTE_MAX:
        raise ValueError(f"The note is too long (maximum {NOTE_MAX} characters).")
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in text):
        raise ValueError("The note contains an invisible or control character. Retype it instead of pasting.")
    return text


# ---------- shared helpers ----------

def _check_actor(actor, company):
    if actor.company_id != company.pk:
        raise PermissionDenied("You belong to another company.")


def _own(actor, company_id, what):
    if actor.company_id != company_id:
        raise PermissionDenied(f"{what} belongs to another company.")


def _checkpoint(name):
    """A seam for tests. They replace it to pause or look inside a transaction at a named point
    ('estate_locked', 'storage_locked', 'budget_checked', 'plans_locked', 'plan_locked'). It does nothing in production."""


def _forbid_after_plan_lock(what):
    if _plan_lock_held.get():
        raise LockOrderViolation(f"The {what} lock was requested while a site plan lock is held. "
                                 "Lock order is estate, storage budget, site plan, plot, region.")


def _lock_estate(estate_id, company_id):
    """The estate row, FOR NO KEY UPDATE (the lock registrations use): it serialises uploads and activations in
    this estate and nothing else. Inserting a plot, a sale or a plan takes only a key-share lock on the row."""
    _forbid_after_plan_lock("estate")
    locked = Estate.objects.select_for_update(no_key=True).get(pk=estate_id)
    if locked.company_id != company_id:
        raise PermissionDenied("Estate belongs to another company.")
    return locked


def _lock_storage_budget():
    """Take the global storage-budget lock. Must be inside a transaction: the lock lasts until it ends, so the
    storage total read afterwards and the insert that follows cannot be interleaved with another upload's.
    PostgreSQL only; SQLite has a single writer and needs no such lock."""
    _forbid_after_plan_lock("storage budget")
    if not connection.in_atomic_block:
        raise RuntimeError("The storage budget lock must be taken inside a transaction.")
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [STORAGE_BUDGET_LOCK_ID])


def _log(company_id, action, actor, *, estate, plan, changes=None, note="", plot=None, plot_label=""):
    return SitePlanEvent.objects.create(
        company_id=company_id, estate=estate, site_plan=plan, plot=plot, estate_name=estate.name,
        plan_version=plan.version, plot_label=plot_label or (plot.plot_number if plot else ""),
        actor=actor, actor_username=actor.get_username(), action=action, changes=changes or {}, note=note)


# ---------- upload ----------

@dataclass
class UploadResult:
    plan: SitePlan
    activated: bool        # True when this was the estate's first plan, which becomes active at once


def upload_site_plan(company, actor, *, estate, data, filename="", note=""):
    """Add an image as the next version of an estate's site plan. The estate's FIRST plan becomes active at
    once; every later one is a draft that changes nothing anyone sees until it is activated.

    The image is checked and cleaned BEFORE any lock is taken (that is the slow, memory-hungry part); only the
    database work happens under the locks. Raises ValueError (ImageRejected: the file is unusable; or a bad
    note), VersionCapReached, StorageBudgetReached, DuplicateImage, UploadRace, PermissionDenied."""
    _check_actor(actor, company)
    known = Estate.objects.get(pk=estate.pk)
    if known.company_id != company.pk:                  # refuse another company's estate before any image work
        raise PermissionDenied("Estate belongs to another company.")
    note, filename = clean_note(note), clean_filename(filename)
    processed = images.process_upload(data)
    return _store_upload(company, actor, known.pk, processed, filename, note)


@transaction.atomic
def _store_upload(company, actor, estate_id, processed, filename, note):
    estate = _lock_estate(estate_id, company.pk)
    _checkpoint("estate_locked")

    existing = SitePlan.objects.filter(estate=estate)
    count = existing.count()
    if count >= max_versions_per_estate():
        raise VersionCapReached(max_versions_per_estate())
    same = existing.filter(sha256=processed.sha256).first()
    if same is not None:
        raise DuplicateImage(same)

    # The hard storage ceiling. Estate locks do not serialise uploads to DIFFERENT estates, so a total read
    # under only an estate lock could be stale. The advisory lock makes "read the total, then insert" one step.
    _lock_storage_budget()
    _checkpoint("storage_locked")
    used = SitePlan.objects.aggregate(total=Sum("byte_size"))["total"] or 0
    if used + processed.byte_size > max_total_bytes():
        raise StorageBudgetReached(max_total_bytes(), used, processed.byte_size)
    _checkpoint("budget_checked")

    version = (existing.aggregate(top=Max("version"))["top"] or 0) + 1
    first = count == 0
    now = timezone.now()
    plan = SitePlan(
        company=company, estate=estate, version=version, is_active=first, note=note, original_filename=filename,
        storage_backend=DEFAULT_BACKEND, content_type=processed.content_type, byte_size=processed.byte_size,
        width=processed.width, height=processed.height, sha256=processed.sha256, uploaded_by=actor,
        activated_by=actor if first else None, activated_at=now if first else None)
    try:
        with transaction.atomic():
            plan.save()
            store_for(DEFAULT_BACKEND).save(plan, processed.data)
    except IntegrityError:
        # Every uploader holds the estate lock, so this is a backstop for a writer that did not take it.
        clash = SitePlan.objects.filter(estate=estate, sha256=processed.sha256).first()
        if clash is not None:
            raise DuplicateImage(clash) from None
        raise UploadRace() from None
    _log(company.pk, SitePlanEvent.Action.PLAN_UPLOADED, actor, estate=estate, plan=plan, note=note, changes={
        "version": version, "activated": first, "source_format": processed.source_format,
        "content_type": processed.content_type, "byte_size": processed.byte_size,
        "width": processed.width, "height": processed.height, "sha256": processed.sha256,
        "original_filename": filename})
    return UploadResult(plan=plan, activated=first)


# ---------- activation ----------

@dataclass
class ActivationResult:
    plan: SitePlan
    changed: bool                  # False when the plan was already the active one
    previous: SitePlan = None      # the plan that was replaced, if any


def activate_site_plan(plan, actor, *, expected_active_id):
    """Make `plan` the estate's active version. `expected_active_id` is the id of the plan the person saw as
    active when they decided (None if they saw none); if the active plan is not that one any more, nothing
    happens and ActiveChanged says what is active now. Activating the plan that is already active is a no-op.
    Any non-active version can be activated, including a retired one (a rollback).

    Raises ValueError, ActiveChanged, PermissionDenied."""
    if expected_active_id is not None and (isinstance(expected_active_id, bool)
                                           or not isinstance(expected_active_id, int)):
        raise ValueError("expected_active_id must be the id of the plan that was active, or null for none.")
    known = SitePlan.objects.get(pk=plan.pk)
    _own(actor, known.company_id, "Site plan")
    return _activate(known, actor, expected_active_id)


@transaction.atomic
def _activate(known, actor, expected_active_id):
    estate = _lock_estate(known.estate_id, known.company_id)
    # Every plan row of the estate, FOR NO KEY UPDATE, in primary-key order. This is the lock a layout writer
    # (plan_layout_lock) also takes on its plan, so the two cannot overlap.
    plans = list(SitePlan.objects.select_for_update(no_key=True).filter(estate_id=known.estate_id).order_by("pk"))
    _checkpoint("plans_locked")
    target = next(p for p in plans if p.pk == known.pk)
    current = next((p for p in plans if p.is_active), None)
    if target.is_active:
        return ActivationResult(plan=target, changed=False)
    if (current.pk if current else None) != expected_active_id:
        raise ActiveChanged(current)
    # The partial unique index is checked after every statement, so the old plan is deactivated FIRST.
    if current is not None:
        current.is_active = False
        current.save(update_fields=["is_active"])
    target.is_active = True
    target.activated_by = actor
    target.activated_at = timezone.now()
    target.save(update_fields=["is_active", "activated_by", "activated_at"])
    _log(known.company_id, SitePlanEvent.Action.PLAN_ACTIVATED, actor, estate=estate, plan=target, changes={
        "version": [current.version if current else None, target.version],
        "previous_active_id": current.pk if current else None, "expected_active_id": expected_active_id,
        "was_retired": known.activated_at is not None})
    return ActivationResult(plan=target, changed=True, previous=current)


# ---------- the lock every layout (region) write takes ----------

@contextmanager
def plan_layout_lock(plan, actor):
    """Lock a plan row for a layout write and hand back the plan AS IT IS NOW. Use inside `transaction.atomic()`:

        with transaction.atomic():
            with plan_layout_lock(plan, actor) as locked:
                ...lock the plot, then the region; change it; write the event...

    The plan is locked FOR NO KEY UPDATE (the lock activation takes on it) and then RE-READ, so what the body
    sees is the plan after any activation that was in progress has finished. A retired plan is refused
    (PlanFrozen): draft and active plans can be edited, retired ones are history. While the body runs, asking for
    an estate or storage lock raises LockOrderViolation. Raises PermissionDenied, PlanFrozen, RuntimeError."""
    if not connection.in_atomic_block:
        raise RuntimeError("plan_layout_lock must be used inside a transaction: the lock lasts until it ends.")
    locked = SitePlan.objects.select_for_update(no_key=True).get(pk=plan.pk)
    _own(actor, locked.company_id, "Site plan")
    _checkpoint("plan_locked")
    if locked.status == SitePlan.RETIRED:
        raise PlanFrozen(locked)
    token = _plan_lock_held.set(True)
    try:
        yield locked
    finally:
        _plan_lock_held.reset(token)
