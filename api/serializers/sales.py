from decimal import Decimal

from rest_framework import serializers

from api.permissions import can
from api.serializers.reference import BuyerSerializer
from api.serializers.sale_inventory import SALE_INVENTORY_FIELDS, SaleInventoryFieldsMixin
from tracker.models import (
    Buyer, DocumentType, Estate, Obligation, Payment, PropertyUnit, Sale, SaleDocument, SaleEvent,
)
from tracker.sale_document_services import REFERENCE_LIMIT, SaleDocumentError, _issue_date, _reference
from tracker.sale_inventory import estate_id_of, estate_name_of, plot_number_of
from tracker.services import SALE_PACKAGE, SALE_PLOT, SALE_TYPES, SALE_UNIT, _clean_text, reinstatement_blocker

_datetime = serializers.DateTimeField().to_representation


def _name(user):
    return (user.get_full_name() or user.username) if user else None


def _money(value):
    return f"{Decimal(value):.2f}"


def _day(value):
    return value.isoformat() if value else None


class SaleDeskListSerializer(SaleInventoryFieldsMixin, serializers.ModelSerializer):
    """One row of the Sales page. Needs a queryset annotated with obligations_total / obligations_open."""
    buyer_name = serializers.CharField(source="buyer.full_name", read_only=True)
    buyer_phone = serializers.CharField(source="buyer.phone", read_only=True)
    # A sale holds a plot, a unit, or both. These three keep their names and are always present: null for a unit-only
    # sale's plot_number, and the estate comes from whichever it holds (tracker/sale_inventory.py).
    plot_number = serializers.SerializerMethodField()
    estate = serializers.SerializerMethodField()
    estate_name = serializers.SerializerMethodField()
    is_fully_paid = serializers.BooleanField(read_only=True)
    balance_due = serializers.SerializerMethodField()
    obligations_total = serializers.IntegerField(read_only=True)
    obligations_open = serializers.IntegerField(read_only=True)

    class Meta:
        model = Sale
        fields = [
            "id", "buyer", "buyer_name", "buyer_phone", "plot", "plot_number", "estate", "estate_name",
            *SALE_INVENTORY_FIELDS,
            "price", "amount_paid", "balance_due", "is_fully_paid", "sale_date", "fully_paid_on", "status",
            "cancelled_at", "cancel_reason", "obligations_total", "obligations_open",
        ]
        read_only_fields = fields

    def get_plot_number(self, obj):
        return plot_number_of(obj)

    def get_estate(self, obj):
        return estate_id_of(obj)

    def get_estate_name(self, obj):
        return estate_name_of(obj)

    def get_balance_due(self, obj):
        return _money(max(obj.price - obj.amount_paid, Decimal("0")))


class PaymentSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = ["id", "kind", "amount", "paid_on", "reference", "note", "recorded_by_name", "created_at", "reverses"]
        read_only_fields = fields

    def get_recorded_by_name(self, obj):
        return _name(obj.recorded_by)


class SaleDeskDetailSerializer(SaleDeskListSerializer):
    buyer_detail = BuyerSerializer(source="buyer", read_only=True)
    obligations = serializers.SerializerMethodField()
    payments = serializers.SerializerMethodField()
    history = serializers.SerializerMethodField()
    can = serializers.SerializerMethodField()

    class Meta(SaleDeskListSerializer.Meta):
        fields = SaleDeskListSerializer.Meta.fields + ["buyer_detail", "obligations", "payments", "history", "can"]
        read_only_fields = fields

    def get_obligations(self, obj):
        active = obj.status == Sale.Status.ACTIVE
        rows = (Obligation.objects.filter(sale=obj).select_related("obligation_type", "owner")
                .order_by("obligation_type__name", "id"))
        return [{
            "id": o.pk, "type_name": o.obligation_type.name, "status": o.status, "owner_name": _name(o.owner),
            "started_on": _day(o.started_on), "due_date": _day(o.due_date), "completed_on": _day(o.completed_on),
            "is_open": active and o.status in Obligation.OPEN_STATUSES,
        } for o in rows]

    def get_payments(self, obj):
        active = obj.status == Sale.Status.ACTIVE
        payments = list(Payment.objects.filter(sale=obj).select_related("recorded_by").order_by("created_at", "id"))
        reversed_ids = {p.reverses_id for p in payments if p.reverses_id}
        return [{
            "id": p.pk, "kind": p.kind, "amount": _money(p.amount), "paid_on": _day(p.paid_on),
            "reference": p.reference, "note": p.note, "recorded_by_name": _name(p.recorded_by),
            "created_at": _datetime(p.created_at), "reverses": p.reverses_id,
            "is_reversed": p.pk in reversed_ids,
            "reversible": active and p.kind != Payment.Kind.REVERSAL and p.amount > 0 and p.pk not in reversed_ids,
        } for p in payments]

    def get_history(self, obj):
        events = SaleEvent.objects.filter(sale=obj).select_related("actor").order_by("created_at", "id")
        return [{
            "id": e.pk, "action": e.action, "action_label": e.get_action_display(), "actor_name": _name(e.actor),
            "created_at": _datetime(e.created_at), "note": e.note,
            "changes_display": [{"field": field, "from": pair[0], "to": pair[1]} for field, pair in e.changes.items()],
        } for e in events]

    def get_can(self, obj):
        """What the screen may offer this person for this sale: role AND the sale's state."""
        user = self.context["request"].user
        active = obj.status == Sale.Status.ACTIVE
        # The same read-only question reinstate_sale asks, so the button and the service cannot disagree.
        resold = (not active) and reinstatement_blocker(obj) is not None
        return {
            "record_payment": can(user, "record_payment") and active and obj.amount_paid < obj.price,
            "reverse_payment": can(user, "reverse_payment") and active,
            "edit_buyer": can(user, "edit_buyer"),
            "cancel": can(user, "manage_sales") and active,
            "reinstate": can(user, "manage_sales") and (not active) and not resold,
        }


MAX_DOCUMENTS = 50
_OWED, _ISSUED = SaleDocument.State.OWED, SaleDocument.State.ISSUED


class SaleCreateDocumentList(serializers.ListSerializer):
    """The `documents` list of a new sale. It remembers which document types the request has chosen so far, so a
    type chosen twice is reported against its LATER position, in the same answer as every other problem."""

    def to_internal_value(self, data):
        self.chosen_types = set()
        return super().to_internal_value(data)


class SaleCreateDocumentSerializer(serializers.Serializer):
    """One document chosen while a sale is created: owed, or already issued (with its issue date).
    There is deliberately NO obligation or company field: tracker/sale_document_services.py finds or creates the
    obligation and uses the sale's own company, so a client can never attach someone else's. Anything not listed
    here is ignored. The types offered are the caller's own company's (set in SaleCreateSerializer.__init__)."""
    document_type = serializers.PrimaryKeyRelatedField(queryset=DocumentType.objects.none())
    state = serializers.ChoiceField(choices=[_OWED, _ISSUED])
    issued_on = serializers.DateField(required=False, allow_null=True)
    reference = serializers.CharField(required=False, allow_blank=True, max_length=REFERENCE_LIMIT)

    class Meta:
        list_serializer_class = SaleCreateDocumentList

    def validate_document_type(self, entry):
        chosen = getattr(self.parent, "chosen_types", None)
        if chosen is not None:
            if entry.pk in chosen:
                raise serializers.ValidationError("This document type is already in the list.")
            chosen.add(entry.pk)
        return entry

    def validate(self, attrs):
        """The same rules (and wording) as add_document, checked here so every problem in the list is reported at
        once. add_document checks them again, so this is only a convenience, never the only guard."""
        if attrs["state"] == _ISSUED:
            try:
                _issue_date(attrs.get("issued_on"))
                _reference(attrs.get("reference", ""))
            except SaleDocumentError as exc:
                raise serializers.ValidationError({exc.field: [str(exc)]}) from None
        elif attrs.get("issued_on") is not None or _clean_text(attrs.get("reference", "")):
            raise serializers.ValidationError(
                {"issued_on": ["An issue date and reference can only be given for an issued document."]})
        return attrs


class SaleCreateSerializer(serializers.Serializer):
    """Add a sale. Amounts are taken as text and checked by tracker/services.py, the one place with the rules.

    THREE KINDS OF SALE, chosen by `sale_type` (Phase 3C):
      plot     land alone. `plot_number` is required (and `estate` or `estate_name`), exactly as before. This is the
               default when no `unit` is sent, so every existing client keeps working unchanged.
      unit     `unit` (the id of a PropertyUnit) and `estate`; no `plot_number`. An apartment, a shop, an office, or a
               house that is not linked to a plot.
      package  `unit` (the id of a house linked to a plot) and `estate`; `plot_number` is optional and, if sent, must
               be the number of the plot the house stands on. The sale holds both the house and that plot.
    `sale_type` is REQUIRED whenever `unit` is sent: what the price covers must never be guessed. The unit rules
    that depend on the current state (available, linked, estate) are checked by the service, under locks, and answer
    409 or 400 there.

    `documents` is optional. Omitted or [] creates the sale exactly as before; a non-empty list creates it
    document-managed with exactly those documents (null is refused). It works the same for every kind of sale."""
    sale_type = serializers.ChoiceField(choices=SALE_TYPES, required=False)
    estate = serializers.PrimaryKeyRelatedField(queryset=Estate.objects.none(), required=False)
    estate_name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    unit = serializers.PrimaryKeyRelatedField(queryset=PropertyUnit.objects.none(), required=False)
    plot_number = serializers.CharField(max_length=50, required=False)
    buyer = serializers.PrimaryKeyRelatedField(queryset=Buyer.objects.none(), required=False)
    buyer_name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    phone = serializers.CharField(required=False, allow_blank=True, max_length=40)
    email = serializers.CharField(required=False, allow_blank=True, max_length=254)
    price = serializers.CharField()
    amount_paid = serializers.CharField(required=False, default="0")
    sale_date = serializers.DateField()
    documents = SaleCreateDocumentSerializer(many=True, required=False, max_length=MAX_DOCUMENTS)
    paid_on = serializers.DateField(required=False, allow_null=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        company_id = self.context["request"].user.company_id
        # Another company's estate, unit or buyer simply does not exist as a valid choice.
        self.fields["estate"].queryset = Estate.objects.filter(company_id=company_id)
        self.fields["unit"].queryset = PropertyUnit.objects.filter(company_id=company_id)
        self.fields["buyer"].queryset = Buyer.objects.filter(company_id=company_id)
        # Likewise another company's document type does not exist as a choice. An INACTIVE type of the caller's
        # own company is a valid choice here and is refused (409) by add_document.
        self.fields["documents"].child.fields["document_type"].queryset = DocumentType.objects.filter(
            company_id=company_id)
        # A plot number is required for a plot sale: a missing one is then reported together with every other field
        # problem, in DRF's usual words, exactly as before. It is not required when a unit is being sold (a unit is
        # named, or the sale_type says unit or package); validate() then says what is missing instead.
        data = kwargs.get("data")
        selling_a_unit = hasattr(data, "get") and (
            data.get("unit") not in (None, "") or data.get("sale_type") in (SALE_UNIT, SALE_PACKAGE))
        self.fields["plot_number"].required = not selling_a_unit

    def validate(self, attrs):
        unit = attrs.get("unit")
        kind = attrs.get("sale_type")
        problems = {}
        if kind is None:
            if unit is not None:
                problems["sale_type"] = ["Say what is being sold: 'unit' (a unit on its own) or 'package' "
                                         "(a house together with its plot)."]
            kind = SALE_PLOT
        if kind == SALE_PLOT:
            if unit is not None:
                problems["unit"] = ["A plot sale cannot include a unit. Use sale_type 'unit' or 'package'."]
        else:
            if unit is None:
                problems["unit"] = ["This field is required for a unit or package sale."]
            if attrs.get("estate") is None:
                problems["estate"] = ["This field is required for a unit or package sale."]
            if kind == SALE_UNIT and _clean_text(attrs.get("plot_number", "")):
                problems["plot_number"] = ["A unit sold on its own does not take a plot number. To sell a house "
                                           "with its plot, use sale_type 'package'."]
        if problems:
            raise serializers.ValidationError(problems)
        attrs["sale_type"] = kind
        return attrs


class PaymentCreateSerializer(serializers.Serializer):
    amount = serializers.CharField()
    paid_on = serializers.DateField(required=False, allow_null=True)
    reference = serializers.CharField(required=False, allow_blank=True, max_length=120)
    note = serializers.CharField(required=False, allow_blank=True)
    idempotency_key = serializers.CharField(max_length=64)       # required: one key per submit of the form


class ReversePaymentSerializer(serializers.Serializer):
    reason = serializers.CharField()


class BuyerEditSerializer(serializers.Serializer):
    full_name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    phone = serializers.CharField(required=False, allow_blank=True, max_length=40)
    email = serializers.CharField(required=False, allow_blank=True, max_length=254)


class CancelSerializer(serializers.Serializer):
    reason = serializers.CharField()


class ReinstateSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True)
