"""Input and output for the unit endpoints. Like api/serializers/inventory.py, the input serializers check shape
only; tracker/unit_inventory_services.py is the one place with the rules, so a rule and its message live once. An
estate or plot id is a choice among the CALLER'S company's records, so another company's simply does not exist as
a valid value."""
from rest_framework import serializers

from api.serializers.inventory import BulkPreviewSerializer, _InEstate, _text
from tracker.models import Plot, PropertyUnit


class _InPlot(serializers.Serializer):
    plot = serializers.PrimaryKeyRelatedField(queryset=Plot.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plot"].queryset = Plot.objects.filter(company_id=self.context["request"].user.company_id)


# Typed attributes are taken as sent (a JSON number, string or null) and judged by the service: True is not a
# number, 2.0 is not a whole number, nothing is coerced.
_attribute = dict(required=False, allow_null=True)


class UnitAttributeFields(serializers.Serializer):
    block = serializers.JSONField(**_attribute)
    floor = serializers.JSONField(**_attribute)
    bedrooms = serializers.JSONField(**_attribute)
    bathrooms = serializers.JSONField(**_attribute)
    floor_area_sqm = serializers.JSONField(**_attribute)
    details = serializers.JSONField(required=False)

    ATTRIBUTES = ("block", "floor", "bedrooms", "bathrooms", "floor_area_sqm", "details")


class UnitRegisterSerializer(_InEstate, UnitAttributeFields):
    category = serializers.CharField(**_text)
    identifier = serializers.CharField(**_text)
    underlying_plot = serializers.PrimaryKeyRelatedField(queryset=Plot.objects.none(), required=False, allow_null=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["underlying_plot"].queryset = Plot.objects.filter(
            company_id=self.context["request"].user.company_id)


class UnitUpdateSerializer(UnitAttributeFields):
    identifier = serializers.CharField(required=False, **_text)
    reason = serializers.CharField(required=False, **_text)


class UnitRemoveSerializer(serializers.Serializer):
    reason = serializers.CharField(**_text)


class UnitLinkSerializer(_InPlot):
    reason = serializers.CharField(required=False, **_text)


class UnitUnlinkSerializer(serializers.Serializer):
    reason = serializers.CharField(**_text)


class UnitBulkPreviewSerializer(BulkPreviewSerializer):
    category = serializers.CharField(**_text)


class UnitBulkCommitSerializer(UnitBulkPreviewSerializer):
    input_fingerprint = serializers.CharField(**_text)
    preview_fingerprint = serializers.CharField(**_text)


# ---------- output ----------

class UnitSerializer(serializers.ModelSerializer):
    estate_name = serializers.CharField(source="estate.name", read_only=True)
    underlying_plot_number = serializers.CharField(source="underlying_plot.plot_number", read_only=True, default=None)

    class Meta:
        model = PropertyUnit
        fields = ["id", "estate", "estate_name", "category", "identifier", "block", "floor", "bedrooms", "bathrooms",
                  "floor_area_sqm", "details", "underlying_plot", "underlying_plot_number"]


class UnitBoardPublicSerializer(serializers.Serializer):
    """Reads a PropertyUnit from tracker.unit_status.units_with_status. Two serializers chosen by permission, and
    never one with fields taken away (see api/serializers/plot_board.py)."""
    id = serializers.IntegerField(read_only=True)
    identifier = serializers.CharField(read_only=True)
    category = serializers.CharField(read_only=True)
    block = serializers.CharField(read_only=True)
    floor = serializers.IntegerField(read_only=True)
    bedrooms = serializers.IntegerField(read_only=True)
    bathrooms = serializers.IntegerField(read_only=True)
    floor_area_sqm = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    underlying_plot = serializers.IntegerField(source="underlying_plot_id", read_only=True)
    status = serializers.SerializerMethodField()

    def get_status(self, unit):
        from tracker import unit_status
        return unit_status.status_of(unit)


class UnitBoardSalesSerializer(UnitBoardPublicSerializer):
    payment_state = serializers.SerializerMethodField()
    active_sale_id = serializers.IntegerField(read_only=True)

    def get_payment_state(self, unit):
        from tracker import unit_status
        return unit_status.payment_state_of(unit)
