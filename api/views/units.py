"""The unit endpoints: registering and maintaining apartments, houses, shops and offices, and the unit board.

Everything here is GATED: while settings.PROPERTY_UNITS_ENABLED is off (the default) every route answers 404, to
everyone, as if it did not exist. Permissions reuse the existing actions, so the permission matrix does not change:
writes need `manage_inventory`, the board `view_plot_board`, the read-only list `view_reference`.

The pattern is api/views/inventory.py and api/views/plot_board.py; the rules are in
tracker/unit_inventory_services.py, the derived availability in tracker/unit_status.py.
"""
from django.conf import settings
from django.db import transaction
from django.http import Http404
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.mixins import CompanyScopedMixin
from api.permissions import ActionPermission, can
from api.serializers.units import (
    UnitAttributeFields, UnitBoardPublicSerializer, UnitBoardSalesSerializer, UnitBulkCommitSerializer,
    UnitBulkPreviewSerializer, UnitLinkSerializer, UnitRegisterSerializer, UnitRemoveSerializer, UnitSerializer,
    UnitUnlinkSerializer, UnitUpdateSerializer)
from api.views.inventory import _InventoryViewSet, refusals
from tracker import unit_inventory_services as unit_inv
from tracker import unit_status
from tracker.models import Estate, PropertyUnit
from tracker.property_categories import PropertyCategory


class UnitsGateMixin:
    """404 for everything while the multi-property feature is off. Checked before authentication so that a disabled
    feature is indistinguishable from a route that does not exist."""

    def initial(self, request, *args, **kwargs):
        if not getattr(settings, "PROPERTY_UNITS_ENABLED", False):
            raise Http404
        super().initial(request, *args, **kwargs)


class InventoryUnitViewSet(UnitsGateMixin, _InventoryViewSet):
    queryset = PropertyUnit.objects.select_related("estate", "underlying_plot")
    required_actions = {
        "create": "manage_inventory", "partial_update": "manage_inventory", "remove": "manage_inventory",
        "link": "manage_inventory", "unlink": "manage_inventory",
        "bulk_preview": "manage_inventory", "bulk_commit": "manage_inventory",
    }

    @refusals
    def create(self, request, *args, **kwargs):
        data = self._input(UnitRegisterSerializer)
        extra = {name: data[name] for name in UnitAttributeFields.ATTRIBUTES if name in data}
        unit = unit_inv.register_unit(
            request.user.company, request.user, estate=data["estate"], category=data["category"],
            identifier=data["identifier"], underlying_plot=data.get("underlying_plot"), **extra)
        return Response(UnitSerializer(unit).data, status=201)

    @refusals
    def partial_update(self, request, *args, **kwargs):
        """Rename and/or change attributes, in one request and one transaction. A unit that has ever had a sale
        needs a reason. The category cannot be changed."""
        unit = self.get_object()
        data = self._input(UnitUpdateSerializer)
        attributes = {name: data[name] for name in UnitAttributeFields.ATTRIBUTES if name in data}
        if "identifier" not in data and not attributes:
            raise ValueError("Nothing to change.")
        reason = data.get("reason", "")
        with transaction.atomic():
            if "identifier" in data:
                unit = unit_inv.rename_unit(unit, request.user, identifier=data["identifier"], reason=reason)
            if attributes:
                unit = unit_inv.edit_unit(unit, request.user, reason=reason, **attributes)
        return Response(UnitSerializer(PropertyUnit.objects.select_related("estate", "underlying_plot").get(pk=unit.pk)).data)

    @action(detail=True, methods=["post"])
    @refusals
    def remove(self, request, *args, **kwargs):
        """Remove a unit that was registered by mistake: only one that never had a sale (cancelled sales count)."""
        unit = self.get_object()
        data = self._input(UnitRemoveSerializer)
        label = unit.identifier
        unit_inv.remove_unit(unit, request.user, reason=data["reason"])
        return Response({"id": unit.pk, "identifier": label, "removed": True})

    @action(detail=True, methods=["post"])
    @refusals
    def link(self, request, *args, **kwargs):
        """Link a house to the registered plot it stands on."""
        unit = self.get_object()
        data = self._input(UnitLinkSerializer)
        linked = unit_inv.set_underlying_plot(unit, request.user, plot=data["plot"], reason=data.get("reason", ""))
        return Response(UnitSerializer(linked).data)

    @action(detail=True, methods=["post"])
    @refusals
    def unlink(self, request, *args, **kwargs):
        unit = self.get_object()
        data = self._input(UnitUnlinkSerializer)
        unlinked = unit_inv.clear_underlying_plot(unit, request.user, reason=data["reason"])
        return Response(UnitSerializer(unlinked).data)

    @action(detail=False, methods=["post"], url_path="bulk-preview", url_name="bulk-preview")
    @refusals
    def bulk_preview(self, request, *args, **kwargs):
        data = self._input(UnitBulkPreviewSerializer)
        return Response(unit_inv.preview_units_bulk(
            request.user.company, request.user, estate=data["estate"], category=data["category"],
            entries=data["entries"]))

    @action(detail=False, methods=["post"], url_path="bulk-commit", url_name="bulk-commit")
    @refusals
    def bulk_commit(self, request, *args, **kwargs):
        """Register the new identifiers of a previewed request, all or none, as units of one category. The two
        fingerprints the preview returned must be sent back; a stale preview is a 409 that carries the fresh one."""
        data = self._input(UnitBulkCommitSerializer)
        result = unit_inv.commit_units_bulk(
            request.user.company, request.user, estate=data["estate"], category=data["category"],
            entries=data["entries"], input_fingerprint_sent=data["input_fingerprint"],
            preview_fingerprint_sent=data["preview_fingerprint"])
        return Response({
            "created": len(result.created),
            "units": [{"id": unit.pk, "identifier": unit.identifier} for unit in result.created],
            "skipped_existing": result.skipped_existing,
            "skipped_repeated": result.skipped_repeated,
        }, status=201)


class UnitViewSet(UnitsGateMixin, CompanyScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Read-only list of the company's units (the counterpart of /api/plots/). Filters: ?estate=&category="""
    queryset = PropertyUnit.objects.select_related("estate", "underlying_plot").order_by(
        "estate__name", "identifier_key", "pk")
    serializer_class = UnitSerializer
    permission_classes = [ActionPermission]
    required_action = "view_reference"
    filterset_fields = ["estate", "category"]


class UnitBoardView(UnitsGateMixin, APIView):
    """GET /api/unit-board/?estate=<id>[&category=<code>]: one estate's units with their live availability, one
    query. The counterpart of /api/plot-board/, with the same two-serializer split by `view_sales`: payment state and
    the sale link only for people who may see sales. Before Phase 3A no unit can have a sale, so every unit is
    available. Capped at INVENTORY_BOARD_MAX_PLOTS rows, `truncated` says when the cap bit."""
    permission_classes = [ActionPermission]
    required_action = "view_plot_board"

    def get(self, request):
        raw = (request.query_params.get("estate") or "").strip()
        if not raw:
            raise ValidationError({"estate": ["This query parameter is required."]})
        if not raw.isdigit() or len(raw) > 18:
            raise ValidationError({"estate": ["Use a whole number."]})
        estate = Estate.objects.filter(company_id=request.user.company_id, pk=int(raw)).first()
        if estate is None:
            raise NotFound()
        category = request.query_params.get("category") or None
        if category is not None and category not in PropertyCategory.values:
            raise ValidationError({"category": ["Category must be one of: " + ", ".join(PropertyCategory.values) + "."]})
        ceiling = unit_status.board_max_plots()
        rows = list(unit_status.units_with_status(estate, category)[: ceiling + 1])
        truncated = len(rows) > ceiling
        rows = rows[:ceiling]
        serializer = UnitBoardSalesSerializer if can(request.user, "view_sales") else UnitBoardPublicSerializer
        return Response({
            "estate": {"id": estate.pk, "name": estate.name},
            "category": category,
            "truncated": truncated,
            "limit": ceiling,
            "units": serializer(rows, many=True).data,
        })
