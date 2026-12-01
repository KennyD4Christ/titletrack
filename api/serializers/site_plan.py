"""Site plans. Two output serializers, chosen by the caller's permission, and never one serializer with fields taken
away (the same rule as the plot board): the public one cannot leak what it does not have.

Public (every role that may view site plans): id, estate, version, status, is_active, width, height, activated_at,
mapped_count (how many plots have an outline on this version).
Manager (manage_site_plan, today MD and Manager): the same plus the note, the original file name, the content type,
the size in bytes, when it was uploaded and by whom. Neither contains the image bytes, the image hash, or anything
about plots, sales, buyers or money. Tests pin the exact key sets.

The input serializers only check shape. The rules (image content, limits, versions, activation) live once, in
tracker/site_plan_services.py and tracker/site_plan_images.py. An estate is a choice among the CALLER'S company's
estates, so another company's estate simply does not exist as a valid value."""
from rest_framework import serializers

from tracker.models import Estate, Plot, SitePlan, SitePlanRegion


class SitePlanPublicSerializer(serializers.ModelSerializer):
    status = serializers.CharField(read_only=True)          # draft, active or retired (derived, never stored)
    mapped_count = serializers.SerializerMethodField()

    class Meta:
        model = SitePlan
        fields = ["id", "estate", "version", "status", "is_active", "width", "height", "activated_at",
                  "mapped_count"]
        read_only_fields = fields

    def get_mapped_count(self, plan):
        # The list view annotates it for all plans in one query; a plan that comes from a service has no annotation.
        count = getattr(plan, "mapped_count", None)
        return plan.regions.count() if count is None else count


class SitePlanManagerSerializer(SitePlanPublicSerializer):
    uploaded_by_name = serializers.SerializerMethodField()

    class Meta(SitePlanPublicSerializer.Meta):
        fields = SitePlanPublicSerializer.Meta.fields + [
            "note", "original_filename", "content_type", "byte_size", "uploaded_at", "uploaded_by_name"]
        read_only_fields = fields

    def get_uploaded_by_name(self, plan):
        user = plan.uploaded_by
        return (user.get_full_name() or user.username) if user else ""


class SitePlanUploadSerializer(serializers.Serializer):
    estate = serializers.PrimaryKeyRelatedField(queryset=Estate.objects.none())
    # A plain file field: the image is judged by tracker/site_plan_images.py, not by DRF's ImageField.
    image = serializers.FileField(allow_empty_file=False)
    note = serializers.CharField(required=False, trim_whitespace=False, allow_blank=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["estate"].queryset = Estate.objects.filter(company_id=self.context["request"].user.company_id)


class SitePlanActivateSerializer(serializers.Serializer):
    # The id of the plan the person saw as active when they decided, or null if they saw none. Required, so a
    # client cannot activate "blindly" by leaving it out.
    expected_active_id = serializers.IntegerField(allow_null=True, required=True)


class SitePlanRegionSerializer(serializers.ModelSerializer):
    """A plot's outline. The same for every role, because it holds nothing but the plot's id and number, the corners
    and the revision: availability and everything about sales come from the plot board, which has its own rules."""
    plot_number = serializers.CharField(source="plot.plot_number", read_only=True)

    class Meta:
        model = SitePlanRegion
        fields = ["id", "plot", "plot_number", "points", "revision"]
        read_only_fields = fields


class _PlotInTheCallersCompany(serializers.Serializer):
    plot = serializers.PrimaryKeyRelatedField(queryset=Plot.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plot"].queryset = Plot.objects.filter(company_id=self.context["request"].user.company_id)


class RegionCreateSerializer(_PlotInTheCallersCompany):
    points = serializers.JSONField()                         # the corners; tracker/site_plan_geometry.py judges them


class RegionEditSerializer(serializers.Serializer):
    points = serializers.JSONField()
    expected_revision = serializers.IntegerField(min_value=1)


class RegionRemoveSerializer(serializers.Serializer):
    expected_revision = serializers.IntegerField(min_value=1)


class RegionReassignSerializer(_PlotInTheCallersCompany):
    expected_revision = serializers.IntegerField(min_value=1)
