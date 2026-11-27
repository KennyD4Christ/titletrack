"""Site plans. Two output serializers, chosen by the caller's permission, and never one serializer with fields taken
away (the same rule as the plot board): the public one cannot leak what it does not have.

Public (every role that may view site plans): id, estate, version, status, is_active, width, height, activated_at.
Manager (manage_site_plan, today MD and Manager): the same plus the note, the original file name, the content type,
the size in bytes, when it was uploaded and by whom. Neither contains the image bytes, the image hash, or anything
about plots, sales, buyers or money. Tests pin the exact key sets.

The input serializers only check shape. The rules (image content, limits, versions, activation) live once, in
tracker/site_plan_services.py and tracker/site_plan_images.py. An estate is a choice among the CALLER'S company's
estates, so another company's estate simply does not exist as a valid value."""
from rest_framework import serializers

from tracker.models import Estate, SitePlan


class SitePlanPublicSerializer(serializers.ModelSerializer):
    status = serializers.CharField(read_only=True)          # draft, active or retired (derived, never stored)

    class Meta:
        model = SitePlan
        fields = ["id", "estate", "version", "status", "is_active", "width", "height", "activated_at"]
        read_only_fields = fields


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
