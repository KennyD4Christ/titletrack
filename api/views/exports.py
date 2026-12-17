"""CSV exports (Phase 4D-2): four read-only GET endpoints under /api/exports/. The first use of the `export` action.

  sales/      export + view_sales        MD, Manager     one row per sale: buyer name, price, payments (sale level)
  exposure/   export + view_dashboard    MD, Manager, Viewer   aggregate only: company, kind, estate
  inventory/  export + view_plot_board   MD, Manager, Viewer   per estate: plot and unit counts
  units/      export + view_plot_board   MD, Manager, Viewer   one row per unit, inventory only; 404 while
                                                                PROPERTY_UNITS_ENABLED is off

TWO KEYS. `export` alone is never enough: the matrix gives it to the Viewer, who may not see sales, so each export also
requires the permission that governs the data inside it. The permission matrix is not changed.

Sale-based exports (sales, exposure, inventory's plot counts) are not gated by the unit feature; only `units` and the
unit columns of `inventory` follow it, as everywhere else. A header never changes with the gate.

Safeguards: text cells are protected against spreadsheet formulas (api/csv_export.py); a file larger than
settings.REPORT_EXPORT_MAX_ROWS (default 5,000 rows; a value that is not a whole number of 1 or more is ignored, with a
warning, and the default used) is refused with 413 and a message rather than built; every file
served is recorded in the server log (logger `titletrack.export_audit`: user, role, company, report, row count, time),
with no buyer data and no filter values; nothing is written to the database. Responses are `Cache-Control: private,
no-store`. Every export is company-scoped from the caller, never from a parameter.
"""
import logging
import sys

from django.conf import settings
from django.http import Http404, HttpResponse
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from api.csv_export import to_csv
from api.permissions import can
from api.views.sales_desk import SaleDeskFilter
from tracker import export_data
from tracker.models import Estate

DEFAULT_MAX_ROWS = 5000

audit_log = logging.getLogger("titletrack.export_audit")
if not audit_log.handlers:
    # The project configures no logging of its own, so an INFO record from a plain logger would be dropped. This
    # logger writes to stderr (where the host collects its logs) without touching the project's settings.
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    audit_log.addHandler(_handler)
    audit_log.setLevel(logging.INFO)
    audit_log.propagate = False


_warned_limits = set()      # bad REPORT_EXPORT_MAX_ROWS values already reported, so each is warned about once


def _whole_positive(raw):
    """`raw` as a whole number of 1 or more, or None. Accepted: an int (never a bool) and a string of ASCII digits with
    optional surrounding spaces. Everything else is refused, not coerced: floats, zero, negatives, blank or non-numeric
    strings, None, lists. There is no upper bound; a large value is the operator's explicit choice."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not (text.isascii() and text.isdigit()):
            return None
        try:
            value = int(text)
        except ValueError:                      # a string of thousands of digits, beyond what Python will convert
            return None
    else:
        return None
    return value if value >= 1 else None


def max_rows():
    """The row cap for the sales and units exports: settings.REPORT_EXPORT_MAX_ROWS when it is a valid whole number of
    1 or more, otherwise the default of 5,000 (and a warning, once per distinct bad value, on the audit logger). A wrong
    setting therefore cannot turn into a server error or into a cap that refuses every file."""
    raw = getattr(settings, "REPORT_EXPORT_MAX_ROWS", DEFAULT_MAX_ROWS)
    limit = _whole_positive(raw)
    if limit is not None:
        return limit
    shown = repr(raw)
    if len(shown) > 80:
        shown = shown[:77] + "..."
    if shown not in _warned_limits:
        _warned_limits.add(shown)
        audit_log.warning("export config REPORT_EXPORT_MAX_ROWS=%s is not a whole number of 1 or more; using the default of %d",
                          shown, DEFAULT_MAX_ROWS)
    return DEFAULT_MAX_ROWS


class AllActionsPermission(BasePermission):
    """The view maps each of its actions to a TUPLE of matrix actions, and the caller must hold every one of them. An
    action with no entry is denied; a request whose method has no handler gets the honest 405 (as ActionPermission)."""

    def has_permission(self, request, view):
        user = request.user
        if getattr(view, "action", None) is None:
            return bool(user and user.is_authenticated and user.company_id)
        needed = view.required_all.get(view.action)
        return bool(needed) and all(can(user, name) for name in needed)


class ExportsViewSet(viewsets.ViewSet):
    permission_classes = [AllActionsPermission]
    required_all = {
        "sales": ("export", "view_sales"),
        "exposure": ("export", "view_dashboard"),
        "inventory": ("export", "view_plot_board"),
        "units": ("export", "view_plot_board"),
    }

    @staticmethod
    def _units_enabled():
        return bool(getattr(settings, "PROPERTY_UNITS_ENABLED", False))

    def initial(self, request, *args, **kwargs):
        # While the unit feature is off the unit export does not exist: 404, before authentication, like every unit route.
        if getattr(self, "action", None) == "units" and not self._units_enabled():
            raise Http404
        super().initial(request, *args, **kwargs)

    # ---- helpers

    def _file(self, report, columns, rows):
        user = self.request.user
        body = to_csv(columns, rows)
        today = timezone.localdate().isoformat()
        response = HttpResponse(body, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="titletrack-{report}-{today}.csv"'
        response["Cache-Control"] = "private, no-store"
        audit_log.info("export report=%s rows=%d user_id=%s username=%s role=%s company_id=%s at=%s",
                       report, len(rows), user.pk, user.get_username(), user.role, user.company_id,
                       timezone.now().isoformat())
        return response

    @staticmethod
    def _too_big(limit):
        return Response({"detail": f"This export has more than {limit} rows. Narrow it with a filter and try again.",
                         "code": "export_too_large", "limit": limit}, status=413)

    # ---- exports

    @action(detail=False, methods=["get"], url_path="sales", url_name="sales")
    def sales(self, request):
        """The Sales desk's own filters apply: estate, status, sale_kind, fully_paid, q."""
        filterset = SaleDeskFilter(request.query_params, queryset=export_data.sales_queryset(request.user.company),
                                   request=request)
        if not filterset.is_valid():
            raise ValidationError(filterset.errors)
        limit = max_rows()
        sales = list(filterset.qs[: limit + 1])
        if len(sales) > limit:
            return self._too_big(limit)
        return self._file("sales", export_data.SALES_COLUMNS, [export_data.sale_row(s) for s in sales])

    @action(detail=False, methods=["get"], url_path="exposure", url_name="exposure")
    def exposure(self, request):
        return self._file("exposure", export_data.EXPOSURE_COLUMNS, export_data.exposure_rows(request.user.company))

    @action(detail=False, methods=["get"], url_path="inventory", url_name="inventory")
    def inventory(self, request):
        return self._file("inventory", export_data.INVENTORY_COLUMNS,
                          export_data.inventory_rows(request.user.company, self._units_enabled()))

    @action(detail=False, methods=["get"], url_path="units", url_name="units")
    def units(self, request):
        """Optional `estate` (id) and `category` (code), validated as the unit board validates them."""
        company = request.user.company
        raw = (request.query_params.get("estate") or "").strip()
        estate_id = None
        if raw:
            if not raw.isdigit() or len(raw) > 18:
                raise ValidationError({"estate": ["Use a whole number."]})
            if not Estate.objects.filter(company_id=company.pk, pk=int(raw)).exists():
                raise NotFound()
            estate_id = int(raw)
        category = request.query_params.get("category") or None
        if category is not None and category not in export_data.CATEGORY_CODES:
            raise ValidationError({"category": ["Category must be one of: " + ", ".join(export_data.CATEGORY_CODES) + "."]})
        limit = max_rows()
        units = list(export_data.unit_queryset(company, estate_id, category)[: limit + 1])
        if len(units) > limit:
            return self._too_big(limit)
        return self._file("units", export_data.UNIT_COLUMNS, [export_data.unit_row(u) for u in units])
