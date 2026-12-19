"""Reports by kind of sale (Phase 4D-1): three read-only GET endpoints under /api/reports/.

  sales-by-kind/     view_sales      active and cancelled sales split into plot / unit / package. The COUNTS (sales,
                                     buyers) are for everyone who holds view_sales (MD, Manager, Sales). The money
                                     (contract value, collected, balance due, payments on cancelled sales, and the
                                     fully/part-paid counts) is returned only to a role that also holds
                                     view_sales_financials (MD, Manager); for any other role those keys do not exist.
  exposure-by-kind/  view_dashboard  the existing exposure, split by kind (aggregate only: no buyer, no sale rows)
  estate-summary/    view_dashboard  per estate: plot and unit inventory blocks beside its sales by kind; money
                                     (collected, contract value) only for a role that also has view_sales

Every one is company-scoped (the caller's company, never a parameter) and answers `Cache-Control: private, no-cache`,
because the content is live and depends on the role. None of them is gated by PROPERTY_UNITS_ENABLED: they read sales.
Only the unit block of estate-summary follows the gate (null while it is off), exactly as the dashboard inventory does.
The existing dashboard payloads are not touched.
"""
from decimal import Decimal

from django.conf import settings
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from api.permissions import ActionPermission, can
from tracker import sales_reports


def money(value):
    """Two decimals, as a string: the dashboard's own convention."""
    return f"{Decimal(value or 0):.2f}"


def _format(block, *money_keys):
    return {k: (money(v) if k in money_keys else v) for k, v in block.items()}


def _stamp(data):
    response = Response({"as_of": serializers.DateTimeField().to_representation(timezone.now()), **data})
    response["Cache-Control"] = "private, no-cache"
    return response


class ReportsViewSet(viewsets.ViewSet):
    permission_classes = [ActionPermission]
    required_actions = {
        "sales_by_kind": "view_sales",
        "exposure_by_kind": "view_dashboard",
        "estate_summary": "view_dashboard",
    }

    @staticmethod
    def _units_enabled():
        return bool(getattr(settings, "PROPERTY_UNITS_ENABLED", False))

    @action(detail=False, methods=["get"], url_path="sales-by-kind", url_name="sales-by-kind")
    def sales_by_kind(self, request):
        # The permission above (view_sales) lets a role in; what it may SEE is decided here, on the server. A role
        # without view_sales_financials gets a counts-only report that is built without selecting any money.
        if not can(request.user, "view_sales_financials"):
            report = sales_reports.sales_by_kind(request.user.company, include_money=False)
            return _stamp({"units_enabled": self._units_enabled(), "active": report["active"],
                           "cancelled": report["cancelled"]})
        report = sales_reports.sales_by_kind(request.user.company)
        active_money = ("contract_value", "collected", "balance_due")
        return _stamp({
            "units_enabled": self._units_enabled(),
            "refunds_tracked": report["refunds_tracked"],
            "active": {k: _format(v, *active_money) for k, v in report["active"].items()},
            "cancelled": {k: _format(v, "contract_value", "payments_recorded") for k, v in report["cancelled"].items()},
        })

    @action(detail=False, methods=["get"], url_path="exposure-by-kind", url_name="exposure-by-kind")
    def exposure_by_kind(self, request):
        report = sales_reports.exposure_by_kind(request.user.company)
        return _stamp({
            "units_enabled": self._units_enabled(),
            **_format({k: v for k, v in report.items() if k != "by_kind"}, "amount", "fully_paid_amount"),
            "by_kind": [_format(row, "amount", "fully_paid_amount") for row in report["by_kind"]],
        })

    @action(detail=False, methods=["get"], url_path="estate-summary", url_name="estate-summary")
    def estate_summary(self, request):
        with_money = can(request.user, "view_sales")
        report = sales_reports.estate_summary(
            request.user.company, include_payment=with_money, units_enabled=self._units_enabled())
        sale_money = ("collected", "contract_value")
        return _stamp({
            "units_enabled": report["units_enabled"],
            "sales": _format(report["sales"], *sale_money),
            "by_estate": [{**row, "sales": _format(row["sales"], *sale_money)} for row in report["by_estate"]],
        })
