"""Estate site plans: the version list, the image, uploading a version, activating one.

Reads need view_site_plan (every role); writes need manage_site_plan (MD and Manager). Every write goes through
tracker/site_plan_services.py. Company scoped, so another company's plan is a 404.

  GET  /api/site-plans/?estate=<id>        the versions of one estate (viewers: only the active one)
  GET  /api/site-plans/<id>/               one version
  GET  /api/site-plans/<id>/image/         the image bytes (ETag, 304)
  POST /api/site-plans/                    upload a version (multipart: estate, image, note)
  POST /api/site-plans/<id>/activate/      {"expected_active_id": <id or null>}

  GET   /api/site-plans/<id>/regions/                       the plot outlines on one version (every role)
  POST  /api/site-plans/<id>/regions/                       {plot, points}: map a plot
  PATCH /api/site-plans/<id>/regions/<rid>/                 {points, expected_revision}: change an outline
  POST  /api/site-plans/<id>/regions/<rid>/remove/          {expected_revision}: take a plot off the plan
  POST  /api/site-plans/<id>/regions/<rid>/reassign/        {plot, expected_revision}: move the outline to another plot

Drafts and replaced (retired) versions are visible only to roles that can manage site plans. For everyone else
they do not exist: not in the list, and 404 for their id and their image."""
import functools
import logging

from django.db.models import Count
from django.http import HttpResponse, HttpResponseNotModified
from django.utils.cache import patch_vary_headers
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from api.mixins import CompanyScopedMixin
from api.permissions import can
from api.serializers.reference import EstateSerializer
from api.serializers.site_plan import (
    RegionCreateSerializer, RegionEditSerializer, RegionReassignSerializer, RegionRemoveSerializer,
    SitePlanActivateSerializer, SitePlanManagerSerializer, SitePlanPublicSerializer, SitePlanRegionSerializer,
    SitePlanUploadSerializer,
)
from tracker import site_plan_images as images
from tracker import site_plan_region_services as regions_svc
from tracker import site_plan_services as sps
from tracker.models import Estate, Plot, SitePlan, SitePlanImage, SitePlanRegion
from tracker.site_plan_storage import store_for

log = logging.getLogger(__name__)

# What a multipart body adds to the image itself (boundaries, the other fields). A request that declares more than
# the image limit plus this is refused before anything is read.
MULTIPART_OVERHEAD = 64 * 1024
_EXTENSION = {"image/png": "png", "image/jpeg": "jpg"}


class PayloadTooLarge(APIException):
    status_code = 413
    default_detail = "The upload is too large."
    default_code = "payload_too_large"


class LengthRequired(APIException):
    """Django reads a multipart body only up to its declared Content-Length, and reads nothing if there is none
    (a chunked upload). Saying so is better than the misleading "no file was submitted" that would follow."""
    status_code = 411
    default_detail = "The upload did not say how large it is, so it was not read. Try again."
    default_code = "length_required"


def _refusal(exc):
    """The same mapping as the rest of the API: 400 for bad input (an unusable image included), 409 for a valid
    request the current state forbids. The 409 messages are written for the person using the screen: they carry
    no configuration names and no storage totals (the storage budget is shared by every company, so its figures
    are not shown to any one of them)."""
    if isinstance(exc, sps.DuplicateImage):
        body = {"detail": str(exc), "existing_plan": {"id": exc.plan.pk, "version": exc.plan.version}}
    elif isinstance(exc, sps.ActiveChanged):
        current = exc.current
        body = {"detail": str(exc),
                "active_plan": {"id": current.pk, "version": current.version} if current else None}
    elif isinstance(exc, sps.VersionCapReached):
        body = {"detail": f"This estate already has {exc.limit} site plan versions, the most it can hold. "
                          "Contact your administrator if another version is really needed.",
                "limit": exc.limit}
    elif isinstance(exc, sps.StorageBudgetReached):
        body = {"detail": "The storage set aside for site plan images is full. Contact your administrator."}
    elif isinstance(exc, regions_svc.StaleRegion):
        body = {"detail": str(exc), "region": SitePlanRegionSerializer(exc.region).data}
    elif isinstance(exc, regions_svc.DuplicateRegion):
        body = {"detail": str(exc), "existing_region": {"id": exc.region.pk, "revision": exc.region.revision}}
    elif isinstance(exc, sps.SitePlanConflict):
        body = {"detail": str(exc)}
    else:
        return Response({"detail": str(exc)}, status=400)
    return Response(body, status=409)


def refusals(method):
    """Turn the service's refusals into responses, and a record that vanished between the lookup and the service
    into the same 404 an unknown id gets."""

    @functools.wraps(method)
    def wrapper(self, request, *args, **kwargs):
        try:
            return method(self, request, *args, **kwargs)
        except (ValueError, sps.SitePlanConflict) as exc:
            return _refusal(exc)
        except (Estate.DoesNotExist, SitePlan.DoesNotExist, SitePlanRegion.DoesNotExist, Plot.DoesNotExist):
            raise NotFound() from None

    return wrapper


def _etag_matches(header, etag):
    """True if an If-None-Match header names this ETag: exactly, weakly (W/"..."), in a list, or as *."""
    for candidate in (header or "").split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == etag:
            return True
    return False


def _megabytes(count):
    return f"{count / (1024 * 1024):.1f} MB"


class SitePlanViewSet(CompanyScopedMixin, viewsets.GenericViewSet):
    queryset = SitePlan.objects.select_related("uploaded_by")
    http_method_names = ["get", "post", "patch", "head", "options"]
    required_actions = {
        "list": "view_site_plan", "retrieve": "view_site_plan", "image": "view_site_plan",
        "regions": "view_site_plan",
        "create": "manage_site_plan", "activate": "manage_site_plan", "create_region": "manage_site_plan",
        "edit_region": "manage_site_plan", "remove_region": "manage_site_plan", "reassign_region": "manage_site_plan",
    }
    throttle_scope = "site_plan_upload"

    # ----- what a caller can see -----

    def get_queryset(self):
        queryset = super().get_queryset().annotate(mapped_count=Count("regions"))
        if not can(self.request.user, "manage_site_plan"):
            queryset = queryset.filter(is_active=True)           # drafts and retired versions do not exist for them
        return queryset

    def _serializer_class(self):
        return SitePlanManagerSerializer if can(self.request.user, "manage_site_plan") else SitePlanPublicSerializer

    # ----- request handling that differs per action -----

    def get_parsers(self):
        # DRF builds the request's parsers BEFORE it sets self.action, so the action is read from the method map.
        method = (getattr(getattr(self, "request", None), "method", "") or "").lower()
        if getattr(self, "action_map", {}).get(method) == "create":
            return [MultiPartParser()]                           # an upload is a file, never JSON
        return super().get_parsers()

    def get_throttles(self):
        return [ScopedRateThrottle()] if getattr(self, "action", None) == "create" else []

    def perform_content_negotiation(self, request, force=False):
        # The image action answers with raw bytes, so a client that asks only for image/png must not get a 406.
        # Errors on it are still JSON.
        if getattr(self, "action", None) == "image":
            force = True
        return super().perform_content_negotiation(request, force)

    def initial(self, request, *args, **kwargs):
        # BEFORE authentication: DRF's session authentication reads the POST body for its CSRF check, which parses
        # the whole upload. An oversize upload is refused on its declared size, before a byte of it is read.
        if getattr(self, "action", None) == "create":
            try:
                declared = int(request.META.get("CONTENT_LENGTH") or "")
            except (TypeError, ValueError):
                raise LengthRequired() from None
            if declared > images.max_upload_bytes() + MULTIPART_OVERHEAD:
                raise PayloadTooLarge(f"The upload is larger than the {_megabytes(images.max_upload_bytes())} "
                                      "limit for a site plan image. Export it at a lower resolution.")
        super().initial(request, *args, **kwargs)

    # ----- reads -----

    def list(self, request, *args, **kwargs):
        raw = (request.query_params.get("estate") or "").strip()
        if not raw:
            raise ValidationError({"estate": ["This query parameter is required."]})
        if not raw.isdigit() or len(raw) > 18:
            raise ValidationError({"estate": ["Use a whole number."]})
        estate = Estate.objects.filter(company_id=request.user.company_id, pk=int(raw)).first()
        if estate is None:
            raise NotFound()
        plans = list(self.get_queryset().filter(estate=estate).order_by("-version"))
        body = {"estate": EstateSerializer(estate).data, "plans": self._serializer_class()(plans, many=True).data}
        if can(request.user, "manage_site_plan"):
            body["limits"] = {
                "max_versions": sps.max_versions_per_estate(), "versions_used": len(plans),
                "max_upload_bytes": images.max_upload_bytes(), "max_pixels": images.max_pixels(),
                "max_dimension": images.max_dimension(), "min_dimension": images.min_dimension(),
            }
        response = Response(body)
        response["Cache-Control"] = "private, no-cache"              # permission-dependent, and it changes
        return response

    def retrieve(self, request, *args, **kwargs):
        response = Response(self._serializer_class()(self.get_object()).data)
        response["Cache-Control"] = "private, no-cache"
        return response

    @action(detail=True, methods=["get"])
    def image(self, request, *args, **kwargs):
        """The image bytes. The plan row (metadata only) is looked up first, with the company and visibility
        rules; the bytes are read only if they are going to be sent. An image never changes, so its hash is its
        ETag, and a caller who already has it gets a 304 without the bytes being read."""
        plan = self.get_object()
        etag = f'"{plan.sha256}"'
        if _etag_matches(request.META.get("HTTP_IF_NONE_MATCH"), etag):
            response = HttpResponseNotModified()
        else:
            if request.method == "HEAD":
                data = b""
            else:
                try:
                    data = store_for(plan.storage_backend).read(plan)
                except SitePlanImage.DoesNotExist:
                    log.error("Site plan %s has no stored image bytes.", plan.pk)
                    raise NotFound("The image is not available.") from None
            response = HttpResponse(data, content_type=plan.content_type)
            response["Content-Length"] = str(plan.byte_size)
            response["Content-Disposition"] = f'inline; filename="site-plan-v{plan.version}.{_EXTENSION[plan.content_type]}"'
        response["ETag"] = etag
        response["Cache-Control"] = "private, no-cache"             # revalidate every time; the ETag makes it cheap
        patch_vary_headers(response, ("Cookie",))
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return response

    # ----- writes -----

    @refusals
    def create(self, request, *args, **kwargs):
        serializer = SitePlanUploadSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        upload = data["image"]
        result = sps.upload_site_plan(
            request.user.company, request.user, estate=data["estate"], data=upload.read(),
            filename=upload.name, note=data.get("note", ""))
        return Response({"plan": SitePlanManagerSerializer(result.plan).data, "activated": result.activated},
                        status=201)

    @action(detail=True, methods=["post"])
    @refusals
    def activate(self, request, *args, **kwargs):
        plan = self.get_object()
        serializer = SitePlanActivateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = sps.activate_site_plan(plan, request.user,
                                        expected_active_id=serializer.validated_data["expected_active_id"])
        previous = result.previous
        return Response({
            "plan": SitePlanManagerSerializer(result.plan).data,
            "changed": result.changed,
            "previous": {"id": previous.pk, "version": previous.version} if previous else None,
        })

    # ----- plot outlines -----

    @action(detail=True, methods=["get"], url_path="regions")
    def regions(self, request, *args, **kwargs):
        """The outlines on one version, for every role: plot id, plot number, corners, revision. Nothing about the
        plot's sale (that is the plot board's, under its own rules). The same visibility as the plan itself: a
        viewer asking for a draft or a replaced version gets a 404."""
        plan = self.get_object()
        outlines = SitePlanRegion.objects.filter(site_plan=plan).select_related("plot").order_by("id")
        body = {"site_plan": plan.pk, "regions": SitePlanRegionSerializer(outlines, many=True).data}
        if can(request.user, "manage_site_plan"):
            body["editable"] = plan.status != SitePlan.RETIRED      # a replaced version's outlines are read-only
        response = Response(body)
        response["Cache-Control"] = "private, no-cache"
        return response

    @regions.mapping.post
    @refusals
    def create_region(self, request, *args, **kwargs):
        plan = self.get_object()
        serializer = RegionCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        region = regions_svc.create_region(plan, request.user, plot=serializer.validated_data["plot"],
                                           points=serializer.validated_data["points"])
        return Response(SitePlanRegionSerializer(region).data, status=201)

    def _outline_of(self, plan, region_id):
        outline = SitePlanRegion.objects.filter(site_plan=plan, pk=int(region_id)).first()
        if outline is None:
            raise NotFound()
        return outline

    @action(detail=True, methods=["patch"], url_path=r"regions/(?P<region_id>[0-9]{1,18})")
    @refusals
    def edit_region(self, request, region_id=None, *args, **kwargs):
        outline = self._outline_of(self.get_object(), region_id)
        serializer = RegionEditSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        region = regions_svc.edit_region(outline, request.user, points=serializer.validated_data["points"],
                                         expected_revision=serializer.validated_data["expected_revision"])
        return Response(SitePlanRegionSerializer(region).data)

    @action(detail=True, methods=["post"], url_path=r"regions/(?P<region_id>[0-9]{1,18})/remove")
    @refusals
    def remove_region(self, request, region_id=None, *args, **kwargs):
        outline = self._outline_of(self.get_object(), region_id)
        serializer = RegionRemoveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        removed = regions_svc.remove_region(outline, request.user,
                                            expected_revision=serializer.validated_data["expected_revision"])
        return Response({"removed": {"id": removed.id, "plot": removed.plot_id, "plot_number": removed.plot_number,
                                     "revision": removed.revision}})

    @action(detail=True, methods=["post"], url_path=r"regions/(?P<region_id>[0-9]{1,18})/reassign")
    @refusals
    def reassign_region(self, request, region_id=None, *args, **kwargs):
        outline = self._outline_of(self.get_object(), region_id)
        serializer = RegionReassignSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        region = regions_svc.reassign_region(outline, request.user, plot=serializer.validated_data["plot"],
                                             expected_revision=serializer.validated_data["expected_revision"])
        return Response(SitePlanRegionSerializer(region).data)
