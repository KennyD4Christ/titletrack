"""The plot board: one row per plot. Two serializers, chosen by the caller's permission, and never one serializer
with fields taken away: the public one cannot leak what it does not have.

Public (every role): id, plot_number, status (available or sold), and inventory_registered (whether the plot has
been formally registered for sale).
Sales-capable (roles with view_sales: MD, Manager and Sales): the same plus payment_state and active_sale_id, the
sale to open. Neither contains a buyer, a price, an amount or a date: those come only from the Sales desk's own
endpoint, which enforces its own permission. Tests pin the exact key sets.

While PROPERTY_UNITS_ENABLED is on, the board uses the two "...WithHouse" subclasses below, which add the house that
stands on a plot (`linked_house`, `linked_house_identifier`, `linked_house_category`, `linked_house_category_label`,
all null for a plot with no house). The house fields are inventory identity (what the unit board already tells every
role); like the rest of the board they carry no buyer, price or date."""
from rest_framework import serializers

from tracker import plot_status
from tracker.sale_inventory import category_label_of


class PlotBoardPublicSerializer(serializers.Serializer):
    """Reads a Plot from tracker.plot_status.plots_with_status."""
    id = serializers.IntegerField(read_only=True)
    plot_number = serializers.CharField(read_only=True)
    status = serializers.SerializerMethodField()
    inventory_registered = serializers.BooleanField(read_only=True)

    def get_status(self, plot):
        return plot_status.status_of(plot)


class PlotBoardSalesSerializer(PlotBoardPublicSerializer):
    payment_state = serializers.SerializerMethodField()
    active_sale_id = serializers.IntegerField(read_only=True)

    def get_payment_state(self, plot):
        return plot_status.payment_state_of(plot)


class LinkedHouseFieldsMixin(serializers.Serializer):
    linked_house = serializers.SerializerMethodField()
    linked_house_identifier = serializers.SerializerMethodField()
    linked_house_category = serializers.SerializerMethodField()
    linked_house_category_label = serializers.SerializerMethodField()

    def get_linked_house(self, plot):
        house = plot_status.linked_house_of(plot)
        return house.pk if house else None

    def get_linked_house_identifier(self, plot):
        house = plot_status.linked_house_of(plot)
        return house.identifier if house else None

    def get_linked_house_category(self, plot):
        house = plot_status.linked_house_of(plot)
        return house.category if house else None

    def get_linked_house_category_label(self, plot):
        house = plot_status.linked_house_of(plot)
        return category_label_of(house.category) if house else None


class PlotBoardPublicWithHouseSerializer(LinkedHouseFieldsMixin, PlotBoardPublicSerializer):
    pass


class PlotBoardSalesWithHouseSerializer(LinkedHouseFieldsMixin, PlotBoardSalesSerializer):
    pass
