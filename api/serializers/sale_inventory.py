"""The five flat fields that say WHAT a sale sells (Phase 4C), in one place.

  sale_kind            "plot", "unit" or "package" (tracker.sale_inventory.kind_of)
  unit                 the id of the unit the sale holds, or null
  unit_identifier      that unit's identifier ("HSE-01"), or null
  unit_category        its category code ("detached_house"), or null
  unit_category_label  the backend's label for it ("Detached house"), or null

`plot_number` stays exactly as it was (null for a unit-only sale); a package carries both the house and its plot.
The fields are always present and never gated by PROPERTY_UNITS_ENABLED: a unit sale recorded while the feature was
on must stay readable after it is switched off. They are read from the sale's own plot and unit references, so a
cancelled sale keeps them.

Mix this into a serializer that describes a sale or a row that reaches one; override `inventory_sale` when the object
is not itself the sale (an obligation or a sale document: `obj.sale`). The querysets that feed these serializers
already select_related `unit__estate` (tracker.sale_inventory.select_related_paths), so this costs no query.
"""
from rest_framework import serializers

from tracker import sale_inventory

SALE_INVENTORY_FIELDS = ["sale_kind", "unit", "unit_identifier", "unit_category", "unit_category_label"]


class SaleInventoryFieldsMixin(serializers.Serializer):
    sale_kind = serializers.SerializerMethodField()
    unit = serializers.SerializerMethodField()
    unit_identifier = serializers.SerializerMethodField()
    unit_category = serializers.SerializerMethodField()
    unit_category_label = serializers.SerializerMethodField()

    def inventory_sale(self, obj):
        return obj

    def get_sale_kind(self, obj):
        return sale_inventory.kind_of(self.inventory_sale(obj))

    def get_unit(self, obj):
        return self.inventory_sale(obj).unit_id

    def get_unit_identifier(self, obj):
        return sale_inventory.unit_identifier_of(self.inventory_sale(obj))

    def get_unit_category(self, obj):
        return sale_inventory.unit_category_of(self.inventory_sale(obj))

    def get_unit_category_label(self, obj):
        return sale_inventory.unit_category_label_of(self.inventory_sale(obj))
