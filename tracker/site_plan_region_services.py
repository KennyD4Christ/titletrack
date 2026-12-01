"""Plot outlines on a site plan: mapping a plot, changing its outline, removing it, moving it to another plot.

Every write goes through this module, as every other site plan write goes through tracker/site_plan_services.py, and
it follows the lock protocol documented there:

    estate  ->  storage budget  ->  site plan row  ->  plot row  ->  region row

A region write NEVER takes the estate or the storage lock. It takes the plan row first, through plan_layout_lock,
which also re-reads the plan after the lock so that a plan that was replaced (retired) a moment ago is refused: an
active or draft plan's outlines can be edited, a retired plan's are history. Then, in this order, only the rows it
needs:

  create    the plot FOR NO KEY UPDATE, the lock create_sale takes (so a plot is mapped either before a rename,
            removal or sale of it or not at all; a sale and an outline on the same plot wait for each other for the
            length of a very short transaction). NOTHING else is locked: of=("self",) keeps the estate row, which a
            select_related would otherwise lock too, out of it.
  edit      the region row FOR UPDATE.   remove: the same.
  reassign  the NEW plot, then the region row. The old plot is not locked, so no write ever holds two plot rows.

Because every region write on a plan takes the same plan row lock, two writers on one plan queue behind each other
for a few milliseconds. The revision check is what tells the second one that the first changed what it was about to
edit. All of this is PostgreSQL row locking: SQLite ignores select_for_update, so the lock behaviour is tested in
tracker/test_site_plan_postgres.py and test_site_plan_regions_postgres.py.

Errors, like the other services: ValueError (InvalidGeometry is one) for bad input; SitePlanConflict for a valid
request the state forbids (StaleRegion, DuplicateRegion, PlanFrozen); PermissionDenied for another company's record;
Plot.DoesNotExist / SitePlanRegion.DoesNotExist for a record that is gone."""
import uuid
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction

from . import site_plan_geometry as geometry
from . import site_plan_services as sps
from .models import Plot, SitePlanEvent, SitePlanRegion
from .site_plan_services import SitePlanConflict


class DuplicateRegion(SitePlanConflict):
    """The plot is already mapped on this plan. `.region` is its outline."""

    def __init__(self, region):
        self.region = region
        super().__init__(f"Plot {region.plot.plot_number!r} is already mapped on this site plan. "
                         "Change its outline instead of drawing it again.")


class StaleRegion(SitePlanConflict):
    """The outline changed since the person read it. `.region` is the outline as it is now."""

    def __init__(self, region):
        self.region = region
        super().__init__("This outline was changed by someone else after you opened it. "
                         "The current outline is shown: look at it, then make your change again if you still want it.")


@dataclass(frozen=True)
class RemovedRegion:
    id: int
    plot_id: int
    plot_number: str
    revision: int


def _expected(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("expected_revision must be the revision you last read: a whole number, 1 or more.")
    return value


def _lock_plot(plot_id, plan):
    """The plot, FOR NO KEY UPDATE and re-read, checked to be in this plan's company and estate. `of=("self",)` locks
    the plot row only; the join to its estate is a plain read."""
    locked = Plot.objects.select_for_update(no_key=True, of=("self",)).select_related("estate").get(pk=plot_id)
    if locked.company_id != plan.company_id:
        raise PermissionDenied("Plot belongs to another company.")
    if locked.estate_id != plan.estate_id:
        raise ValueError(f"Plot {locked.plot_number!r} is not in the estate of this site plan.")
    return locked


def _lock_region(region_id, plan):
    """The region row FOR UPDATE (that row only) and re-read, with its plot for the audit label."""
    locked = (SitePlanRegion.objects.select_for_update(of=("self",))
              .select_related("plot", "plot__estate").get(pk=region_id))
    if locked.site_plan_id != plan.pk:
        raise SitePlanRegion.DoesNotExist("This outline is not on this site plan.")
    return locked


def _insert(plan, plot, points):
    try:
        with transaction.atomic():
            region = SitePlanRegion.objects.create(
                company_id=plan.company_id, site_plan=plan, plot=plot, points=points)
    except IntegrityError:           # another writer got in first (every writer here holds the plan lock: a backstop)
        existing = SitePlanRegion.objects.filter(site_plan=plan, plot=plot).select_related("plot").first()
        if existing is None:
            raise
        raise DuplicateRegion(existing) from None
    return region


def _log(action, actor, plan, plot, changes):
    return sps._log(plan.company_id, action, actor, estate=plot.estate, plan=plan, plot=plot, changes=changes)


def create_region(plan, actor, *, plot, points):
    """Map a plot on a plan: give it an outline. Raises InvalidGeometry and other ValueErrors, DuplicateRegion,
    PlanFrozen, PermissionDenied, Plot.DoesNotExist."""
    cleaned = geometry.clean_points(points)                     # pure, so before any lock
    with transaction.atomic():
        with sps.plan_layout_lock(plan, actor) as locked_plan:
            locked_plot = _lock_plot(plot.pk, locked_plan)
            sps._checkpoint("plot_locked")
            existing = (SitePlanRegion.objects.filter(site_plan=locked_plan, plot=locked_plot)
                        .select_related("plot").first())
            if existing is not None:
                raise DuplicateRegion(existing)
            region = _insert(locked_plan, locked_plot, cleaned)
            _log(SitePlanEvent.Action.REGION_CREATED, actor, locked_plan, locked_plot,
                 {"region_id": region.pk, "points": [None, cleaned], "revision": [None, 1]})
    return region


def edit_region(region, actor, *, points, expected_revision):
    """Change an outline. `expected_revision` is the revision the caller read: if the outline has moved on, nothing
    is written and StaleRegion carries the current one. Raises InvalidGeometry and other ValueErrors ("Nothing to
    change." included), StaleRegion, PlanFrozen, PermissionDenied, SitePlanRegion.DoesNotExist."""
    expected = _expected(expected_revision)
    cleaned = geometry.clean_points(points)
    known = SitePlanRegion.objects.select_related("site_plan").get(pk=region.pk)      # which plan to lock
    with transaction.atomic():
        with sps.plan_layout_lock(known.site_plan, actor) as plan:
            locked = _lock_region(region.pk, plan)
            sps._checkpoint("region_locked")
            if locked.revision != expected:
                raise StaleRegion(locked)
            if locked.points == cleaned:
                raise ValueError("Nothing to change.")
            before, revision = locked.points, locked.revision
            locked.points, locked.revision = cleaned, revision + 1
            locked.save(update_fields=["points", "revision", "updated_at"])
            _log(SitePlanEvent.Action.REGION_EDITED, actor, plan, locked.plot,
                 {"region_id": locked.pk, "points": [before, cleaned], "revision": [revision, revision + 1]})
    return locked


def remove_region(region, actor, *, expected_revision):
    """Take a plot off a plan. The audit record keeps its outline. Raises ValueError, StaleRegion, PlanFrozen,
    PermissionDenied, SitePlanRegion.DoesNotExist."""
    expected = _expected(expected_revision)
    known = SitePlanRegion.objects.select_related("site_plan").get(pk=region.pk)
    with transaction.atomic():
        with sps.plan_layout_lock(known.site_plan, actor) as plan:
            locked = _lock_region(region.pk, plan)
            sps._checkpoint("region_locked")
            if locked.revision != expected:
                raise StaleRegion(locked)
            removed = RemovedRegion(locked.pk, locked.plot_id, locked.plot.plot_number, locked.revision)
            _log(SitePlanEvent.Action.REGION_REMOVED, actor, plan, locked.plot,
                 {"region_id": locked.pk, "points": [locked.points, None], "revision": [locked.revision, None]})
            locked.delete()
    return removed


def reassign_region(region, actor, *, plot, expected_revision):
    """Move an outline to another plot of the same estate: the old outline is deleted and a new one (revision 1)
    created with the same points, in ONE transaction, with two audit events that share an `operation` token. Either
    both happen or neither. Raises ValueError ("already on this plot" included), StaleRegion, DuplicateRegion (the
    target plot is already mapped on this plan), PlanFrozen, PermissionDenied, DoesNotExist."""
    expected = _expected(expected_revision)
    known = SitePlanRegion.objects.select_related("site_plan").get(pk=region.pk)
    operation = uuid.uuid4().hex
    with transaction.atomic():
        with sps.plan_layout_lock(known.site_plan, actor) as plan:
            new_plot = _lock_plot(plot.pk, plan)                 # plan, then plot, then region: the documented order
            sps._checkpoint("plot_locked")
            old = _lock_region(region.pk, plan)
            sps._checkpoint("region_locked")
            if old.revision != expected:
                raise StaleRegion(old)
            if old.plot_id == new_plot.pk:
                raise ValueError("This outline is already on that plot.")
            clash = SitePlanRegion.objects.filter(site_plan=plan, plot=new_plot).select_related("plot").first()
            if clash is not None:
                raise DuplicateRegion(clash)
            old_plot, points = old.plot, old.points
            _log(SitePlanEvent.Action.REGION_REMOVED, actor, plan, old_plot,
                 {"region_id": old.pk, "points": [points, None], "revision": [old.revision, None],
                  "operation": operation, "reassigned_to": new_plot.plot_number})
            old.delete()
            created = _insert(plan, new_plot, points)
            _log(SitePlanEvent.Action.REGION_CREATED, actor, plan, new_plot,
                 {"region_id": created.pk, "points": [None, points], "revision": [None, 1],
                  "operation": operation, "reassigned_from": old_plot.plot_number})
    return created
