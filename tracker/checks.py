"""Django system checks for the multi-property feature.

The integrity mechanisms behind PropertyUnit (the identifier-registry triggers, and later the package-sale
constraints) exist only on PostgreSQL. The SQLite development fallback has none of them, so the feature must not be
switchable on there: Django refuses to start (and `manage.py check` fails) rather than run with the guarantees
silently missing. The check reads settings and the configured engine only; it never opens a connection.
"""
from django.conf import settings
from django.core.checks import Error, register
from django.db import connections


@register()
def property_units_require_postgresql(app_configs, **kwargs):
    if not getattr(settings, "PROPERTY_UNITS_ENABLED", False):
        return []
    vendor = connections["default"].vendor
    if vendor == "postgresql":
        return []
    return [Error(
        f"PROPERTY_UNITS_ENABLED is on, but the database is {vendor}, not PostgreSQL.",
        hint="The multi-property integrity guarantees (identifier registry triggers, package-sale constraints) exist "
             "only on PostgreSQL. Point DATABASE_URL at PostgreSQL, or leave PROPERTY_UNITS_ENABLED off.",
        id="tracker.E001")]
