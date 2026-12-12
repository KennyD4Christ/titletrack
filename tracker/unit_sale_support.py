"""Test support for sales of units (Phase 3B). Not a test module and not used by the application.

The service that CREATES unit and package sales is a later milestone, so tests build them as plain Sale rows. The rows
are valid by every database rule (the composite foreign keys, the CHECK, the triggers), so nothing here needs raw SQL or
a disabled constraint. A sale built here also gets the obligations a real one would, by the same function a real sale
uses (services.generate_obligations)."""
from datetime import timedelta

from django.utils import timezone

from . import services
from .models import Buyer, Sale


def make_unit_sale(company, unit, *, plot=None, buyer=None, price=1000, paid=0, sold_ago=10,
                   status=Sale.Status.ACTIVE, obligations=True):
    """A unit-only sale (plot=None), or a package sale when the house's own plot is given. A fully paid sale is dated
    as fully paid on its sale date, so the obligations that wait for full payment exist too."""
    buyer = buyer or Buyer.objects.create(company=company, full_name="Unit Buyer")
    sold_on = timezone.localdate() - timedelta(days=sold_ago)
    sale = Sale.objects.create(
        company=company, plot=plot, unit=unit, buyer=buyer, price=price, amount_paid=paid, sale_date=sold_on,
        fully_paid_on=sold_on if paid >= price else None, status=status)
    if obligations:
        services.generate_obligations(sale)
    return sale
