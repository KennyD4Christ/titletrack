"""Inspection and repair of the shared identifier registry (InventoryIdentifier). Phase 2B.

The registry is maintained by PostgreSQL triggers (migration 0020). This module answers one question: is it in the
state the triggers guarantee, and if not, why? It exists because the triggers can be bypassed by an operator who
deliberately turns enforcement off (`ALTER TABLE ... DISABLE TRIGGER`, `session_replication_role = replica`, a
restore made with triggers disabled), or who drops or un-validates a constraint. Nothing in normal operation can.

Two functions: `inspect()` reads and reports; `repair()` fixes only what is mechanical. It never changes schema:
re-creating a missing trigger or constraint is a migration or a DBA decision, so those are reported, not repaired.

What is detected
  data     plot or unit with no claim; claim whose key, estate or company differs from its owner; claim whose owner
           no longer exists
  triggers each of the four expected triggers present and enabled (tgenabled = 'O', the normal state); a trigger
           set to 'D' (disabled) or 'R'/'A' (replica/always) is reported
  schema   the registry table, its three named constraints and its foreign keys present and validated; no invalid
           index on it

What `repair()` can fix (each in its own savepoint, so one failure cannot spoil the rest)
  missing claim  -> insert it from the owner's current values
  stale claim    -> update it from the owner (the owner is the source of truth)
  orphan claim   -> delete it
What needs a person: a missing claim whose key is already held by another row (a real duplicate created while
enforcement was off), a stale claim that cannot be corrected for the same reason, and every trigger or schema finding.

PHASE 3A ADDS sales, units and the plots they stand on (migrations 0022 and 0023). The same premise holds: these
relationships are guaranteed by validated constraints and triggers, so a data problem here means enforcement was
bypassed (a restore with triggers off, `session_replication_role = replica`, a constraint dropped or left NOT VALID).
What is checked, and why it is worth a query:
  schema   the three sale constraints, the unit/plot composite-key targets, the two partial unique indexes and the two
           triggers (tracker_sale_guard, tracker_unit_link_guard) present, enabled and validated. NOT checked as data:
           "a sale has a plot or a unit", because a validated CHECK is enforced even with triggers off.
  data     sale company vs its plot's and its unit's company; a sale's plot vs its unit's linked plot; a package sale's
           plot and unit in different estates; a linked house and its plot in different estates or companies (the trigger
           checks the estate only; NOTHING in the database ties the companies); a land-only sale on a plot that has a
           linked house; a plot's or unit's company vs its estate's company (also not enforced by the database).
None of these is ever repaired by `repair()`: each needs a person's decision about which record is right.

On anything but PostgreSQL there are no triggers and the registry is intentionally unmaintained, so the check is
reported as not applicable rather than as a thousand false problems.
"""
from dataclasses import dataclass, field

from django.db import IntegrityError, connection, transaction

TABLE = "tracker_inventoryidentifier"

EXPECTED_TRIGGERS = {
    "tracker_plot_claim_upsert": ("tracker_plot", "tracker_claim_plot_identifier"),
    "tracker_plot_claim_delete": ("tracker_plot", "tracker_claim_plot_identifier"),
    "tracker_unit_claim_upsert": ("tracker_propertyunit", "tracker_claim_unit_identifier"),
    "tracker_unit_claim_delete": ("tracker_propertyunit", "tracker_claim_unit_identifier"),
}
EXPECTED_CONSTRAINTS = {
    "inventory_identifier_unique_per_estate": "u",
    "inventory_identifier_exactly_one_owner": "c",
    "inventory_identifier_key_not_blank": "c",
}

# finding kinds
MISSING_CLAIM, STALE_CLAIM, ORPHAN_CLAIM = "missing_claim", "stale_claim", "orphan_claim"
TRIGGER_MISSING, TRIGGER_NOT_ENABLED = "trigger_missing", "trigger_not_enabled"
TABLE_MISSING, CONSTRAINT_MISSING, CONSTRAINT_NOT_VALIDATED, INDEX_INVALID = (
    "table_missing", "constraint_missing", "constraint_not_validated", "index_invalid")
FIXABLE = {MISSING_CLAIM, STALE_CLAIM, ORPHAN_CLAIM}

# Phase 3A. These are kept apart from EXPECTED_TRIGGERS / EXPECTED_CONSTRAINTS, which describe the registry only.
SALE, PLOT, UNIT = "tracker_sale", "tracker_plot", "tracker_propertyunit"
SALE_CONSTRAINTS = {                                   # (table, name) -> pg_constraint.contype
    (SALE, "sale_has_plot_or_unit"): "c",
    (SALE, "sale_plot_company_fk"): "f",
    (SALE, "sale_unit_land_company_fk"): "f",
    (PLOT, "plot_id_company_uniq"): "u",
    (UNIT, "unit_id_land_ref_uniq"): "u",
    (UNIT, "unit_id_land_ref_company_uniq"): "u",
}
SALE_INDEXES = {"one_active_sale_per_plot": SALE, "one_active_sale_per_unit": SALE}      # unique, valid
SALE_TRIGGERS = {
    "tracker_sale_guard": (SALE, "tracker_sale_guard"),
    "tracker_unit_link_guard": (UNIT, "tracker_unit_link_guard"),
}
SALE_SCHEMA_MISSING, SALE_SCHEMA_NOT_VALIDATED, SALE_TRIGGER_NOT_ENABLED = (
    "sale_schema_missing", "sale_schema_not_validated", "sale_trigger_not_enabled")
SALE_COMPANY_MISMATCH, SALE_LAND_MISMATCH, PACKAGE_ESTATE_MISMATCH = (
    "sale_company_mismatch", "sale_land_mismatch", "package_estate_mismatch")
LINK_MISMATCH, LAND_ONLY_SALE_ON_LINKED_PLOT, INVENTORY_COMPANY_MISMATCH = (
    "link_mismatch", "land_only_sale_on_linked_plot", "inventory_company_mismatch")

LABELS = {
    MISSING_CLAIM: "plots or units without an identifier claim",
    STALE_CLAIM: "claims that disagree with their plot or unit",
    ORPHAN_CLAIM: "claims whose plot or unit no longer exists",
    TRIGGER_MISSING: "expected triggers that are missing",
    TRIGGER_NOT_ENABLED: "triggers that are not enabled",
    TABLE_MISSING: "the registry table is missing",
    CONSTRAINT_MISSING: "expected registry constraints that are missing",
    CONSTRAINT_NOT_VALIDATED: "registry constraints that are not validated",
    INDEX_INVALID: "invalid indexes on the registry",
    SALE_SCHEMA_MISSING: "expected sale, plot or unit constraints, indexes or triggers that are missing",
    SALE_SCHEMA_NOT_VALIDATED: "sale, plot or unit constraints or indexes that are not validated",
    SALE_TRIGGER_NOT_ENABLED: "sale and house-link triggers that are not enabled",
    SALE_COMPANY_MISMATCH: "sales whose company differs from their plot's or unit's company",
    SALE_LAND_MISMATCH: "sales whose plot is not the plot their unit is linked to",
    PACKAGE_ESTATE_MISMATCH: "package sales whose plot and unit are in different estates",
    LINK_MISMATCH: "linked houses whose estate or company differs from their plot's",
    LAND_ONLY_SALE_ON_LINKED_PLOT: "land-only sales on plots that have a linked house",
    INVENTORY_COMPANY_MISMATCH: "plots or units whose company differs from their estate's",
}


@dataclass
class Finding:
    kind: str
    detail: str                      # one line, safe to print
    data: dict = field(default_factory=dict)
    fixed: bool = False
    manual_reason: str = ""

    @property
    def fixable(self):
        return self.kind in FIXABLE

    @property
    def unresolved(self):
        return not self.fixed


@dataclass
class Report:
    applicable: bool = True
    findings: list = field(default_factory=list)
    plots_checked: int = 0
    units_checked: int = 0
    claims: int = 0
    sales_checked: int = 0
    sales_skipped: bool = False          # migration 0022 is not applied: not a problem, the checks simply do not apply

    @property
    def unresolved(self):
        return [f for f in self.findings if f.unresolved]

    def by_kind(self):
        grouped = {}
        for finding in self.findings:
            grouped.setdefault(finding.kind, []).append(finding)
        return grouped


def is_applicable():
    return connection.vendor == "postgresql"


def _rows(sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def inspect():
    """Read-only. Returns a Report."""
    report = Report(applicable=is_applicable())
    if not report.applicable:
        return report
    if not _rows("SELECT to_regclass(%s) IS NOT NULL", [TABLE])[0][0]:
        report.findings.append(Finding(TABLE_MISSING, f"{TABLE} does not exist; migration 0020 has not been applied"))
        return report
    report.plots_checked = _rows("SELECT count(*) FROM tracker_plot")[0][0]
    report.units_checked = _rows("SELECT count(*) FROM tracker_propertyunit")[0][0]
    report.claims = _rows(f"SELECT count(*) FROM {TABLE}")[0][0]
    _inspect_schema(report)
    _inspect_triggers(report)
    _inspect_data(report)
    _inspect_sales(report)
    return report


def _inspect_schema(report):
    found = {name: (kind, validated) for name, kind, validated in _rows(
        "SELECT conname, contype, convalidated FROM pg_constraint WHERE conrelid = %s::regclass", [TABLE])}
    for name, kind in EXPECTED_CONSTRAINTS.items():
        if name not in found or found[name][0] != kind:
            report.findings.append(Finding(CONSTRAINT_MISSING, f"constraint {name} is missing", {"name": name}))
    for name, (kind, validated) in sorted(found.items()):
        if not validated:
            report.findings.append(Finding(
                CONSTRAINT_NOT_VALIDATED, f"constraint {name} exists but is NOT VALID", {"name": name}))
    for (index,) in _rows(
            "SELECT indexrelid::regclass::text FROM pg_index WHERE indrelid = %s::regclass AND NOT indisvalid", [TABLE]):
        report.findings.append(Finding(INDEX_INVALID, f"index {index} is invalid", {"name": index}))


def _inspect_triggers(report):
    present = {name: (table, function, enabled) for name, table, function, enabled in _rows(
        "SELECT t.tgname, c.relname, p.proname, t.tgenabled FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid "
        "WHERE NOT t.tgisinternal AND c.relname IN ('tracker_plot', 'tracker_propertyunit')")}
    for name, (table, function) in EXPECTED_TRIGGERS.items():
        if name not in present or present[name][:2] != (table, function):
            report.findings.append(Finding(
                TRIGGER_MISSING, f"trigger {name} on {table} is missing or calls the wrong function", {"name": name}))
        elif present[name][2] != "O":
            state = {"D": "disabled", "R": "enabled for replicas only", "A": "set to always fire"}.get(
                present[name][2], f"in state {present[name][2]!r}")
            report.findings.append(Finding(
                TRIGGER_NOT_ENABLED, f"trigger {name} on {table} is {state}", {"name": name}))


_MISSING = {
    "plot": "SELECT p.id, p.company_id, p.estate_id, p.plot_key FROM tracker_plot p "
            f"LEFT JOIN {TABLE} i ON i.plot_id = p.id WHERE i.id IS NULL ORDER BY p.id",
    "unit": "SELECT u.id, u.company_id, u.estate_id, u.identifier_key FROM tracker_propertyunit u "
            f"LEFT JOIN {TABLE} i ON i.unit_id = u.id WHERE i.id IS NULL ORDER BY u.id",
}
_STALE = {
    "plot": f"SELECT i.id, p.id, p.company_id, p.estate_id, p.plot_key FROM {TABLE} i JOIN tracker_plot p ON p.id = i.plot_id "
            "WHERE (i.company_id, i.estate_id, i.identifier_key) IS DISTINCT FROM (p.company_id, p.estate_id, p.plot_key) "
            "ORDER BY i.id",
    "unit": f"SELECT i.id, u.id, u.company_id, u.estate_id, u.identifier_key FROM {TABLE} i JOIN tracker_propertyunit u "
            "ON u.id = i.unit_id "
            "WHERE (i.company_id, i.estate_id, i.identifier_key) IS DISTINCT FROM (u.company_id, u.estate_id, u.identifier_key) "
            "ORDER BY i.id",
}
_ORPHAN = (
    f"SELECT i.id, i.plot_id, i.unit_id FROM {TABLE} i "
    "LEFT JOIN tracker_plot p ON p.id = i.plot_id LEFT JOIN tracker_propertyunit u ON u.id = i.unit_id "
    "WHERE (i.plot_id IS NOT NULL AND p.id IS NULL) OR (i.unit_id IS NOT NULL AND u.id IS NULL) ORDER BY i.id")


def _inspect_data(report):
    for kind, sql in _MISSING.items():
        for owner_id, company_id, estate_id, key in _rows(sql):
            report.findings.append(Finding(
                MISSING_CLAIM, f"{kind} {owner_id} (estate {estate_id}, key {key!r}) has no claim",
                {"owner": kind, "owner_id": owner_id, "company_id": company_id, "estate_id": estate_id, "key": key}))
    for kind, sql in _STALE.items():
        for claim_id, owner_id, company_id, estate_id, key in _rows(sql):
            report.findings.append(Finding(
                STALE_CLAIM, f"claim {claim_id} disagrees with {kind} {owner_id} (should be estate {estate_id}, key {key!r})",
                {"claim_id": claim_id, "owner": kind, "owner_id": owner_id, "company_id": company_id,
                 "estate_id": estate_id, "key": key}))
    for claim_id, plot_id, unit_id in _rows(_ORPHAN):
        owner = f"plot {plot_id}" if plot_id else f"unit {unit_id}"
        report.findings.append(Finding(ORPHAN_CLAIM, f"claim {claim_id} points at {owner}, which does not exist",
                                       {"claim_id": claim_id}))


def _sales_columns_present():
    return bool(_rows("SELECT count(*) FROM information_schema.columns "
                      "WHERE table_name = 'tracker_sale' AND column_name = 'unit_id'")[0][0])


def _inspect_sales(report):
    """Phase 3A: sales, units and the plots they stand on. Read-only; every query joins on primary keys."""
    report.sales_checked = _rows("SELECT count(*) FROM tracker_sale")[0][0]
    if not _sales_columns_present():            # a database migrated only as far as 0020 or 0021 is legitimate
        report.sales_skipped = True
        return
    _inspect_sale_schema(report)
    _inspect_sale_data(report)


_THREE_TABLES = "('tracker_sale', 'tracker_plot', 'tracker_propertyunit')"


def _inspect_sale_schema(report):
    found = {(table, name): (kind, validated) for table, name, kind, validated in _rows(
        "SELECT c.relname, co.conname, co.contype, co.convalidated FROM pg_constraint co "
        f"JOIN pg_class c ON c.oid = co.conrelid WHERE c.relname IN {_THREE_TABLES}")}
    for (table, name), kind in SALE_CONSTRAINTS.items():
        if (table, name) not in found or found[(table, name)][0] != kind:
            report.findings.append(Finding(
                SALE_SCHEMA_MISSING, f"constraint {name} on {table} is missing", {"table": table, "name": name}))
    for (table, name), (kind, validated) in sorted(found.items()):
        if not validated:
            report.findings.append(Finding(
                SALE_SCHEMA_NOT_VALIDATED, f"constraint {name} on {table} exists but is NOT VALID",
                {"table": table, "name": name}))
    indexes = {name: (table, unique, valid) for name, table, unique, valid in _rows(
        "SELECT i.relname, c.relname, ix.indisunique, ix.indisvalid FROM pg_index ix "
        f"JOIN pg_class i ON i.oid = ix.indexrelid JOIN pg_class c ON c.oid = ix.indrelid WHERE c.relname IN {_THREE_TABLES}")}
    for name, table in SALE_INDEXES.items():
        if name not in indexes or indexes[name][0] != table or not indexes[name][1]:
            report.findings.append(Finding(
                SALE_SCHEMA_MISSING, f"unique index {name} on {table} is missing", {"table": table, "name": name}))
    for name, (table, unique, valid) in sorted(indexes.items()):
        if not valid:
            report.findings.append(Finding(
                SALE_SCHEMA_NOT_VALIDATED, f"index {name} on {table} is invalid", {"table": table, "name": name}))
    present = {name: (table, function, enabled) for name, table, function, enabled in _rows(
        "SELECT t.tgname, c.relname, p.proname, t.tgenabled FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid "
        f"WHERE NOT t.tgisinternal AND c.relname IN {_THREE_TABLES}")}
    for name, (table, function) in SALE_TRIGGERS.items():
        if name not in present or present[name][:2] != (table, function):
            report.findings.append(Finding(
                SALE_SCHEMA_MISSING, f"trigger {name} on {table} is missing or calls the wrong function",
                {"table": table, "name": name}))
        elif present[name][2] != "O":
            state = {"D": "disabled", "R": "enabled for replicas only", "A": "set to always fire"}.get(
                present[name][2], f"in state {present[name][2]!r}")
            report.findings.append(Finding(
                SALE_TRIGGER_NOT_ENABLED, f"trigger {name} on {table} is {state}", {"table": table, "name": name}))


# Each query returns the offending rows only. Guaranteed by a constraint or trigger unless enforcement was bypassed,
# except the two marked NOT ENFORCED, which no database rule covers.
_SALE_PLOT_COMPANY = (
    "SELECT s.id, s.company_id, p.id, p.company_id FROM tracker_sale s JOIN tracker_plot p ON p.id = s.plot_id "
    "WHERE p.company_id <> s.company_id ORDER BY s.id")                                  # sale_plot_company_fk
_SALE_UNIT_COMPANY = (
    "SELECT s.id, s.company_id, u.id, u.company_id FROM tracker_sale s JOIN tracker_propertyunit u ON u.id = s.unit_id "
    "WHERE u.company_id <> s.company_id ORDER BY s.id")                                  # sale_unit_land_company_fk
_SALE_LAND = (
    "SELECT s.id, s.plot_id, u.id, u.underlying_plot_id FROM tracker_sale s "
    "JOIN tracker_propertyunit u ON u.id = s.unit_id WHERE s.land_ref <> u.land_ref ORDER BY s.id")   # same foreign key
_PACKAGE_ESTATE = (
    "SELECT s.id, p.id, p.estate_id, u.id, u.estate_id FROM tracker_sale s JOIN tracker_plot p ON p.id = s.plot_id "
    "JOIN tracker_propertyunit u ON u.id = s.unit_id WHERE p.estate_id <> u.estate_id ORDER BY s.id")  # the link trigger
_LINK = (
    "SELECT u.id, p.id, u.estate_id, p.estate_id, u.company_id, p.company_id FROM tracker_propertyunit u "
    "JOIN tracker_plot p ON p.id = u.underlying_plot_id "
    "WHERE p.estate_id <> u.estate_id OR p.company_id <> u.company_id ORDER BY u.id")    # estate: trigger; company: NOT ENFORCED
_LAND_ONLY_ON_LINKED = (
    "SELECT s.id, s.plot_id, u.id FROM tracker_sale s JOIN tracker_propertyunit u ON u.underlying_plot_id = s.plot_id "
    "WHERE s.unit_id IS NULL ORDER BY s.id")                                             # tracker_sale_guard
_INVENTORY_COMPANY = {                                                                   # NOT ENFORCED
    "plot": "SELECT p.id, p.company_id, e.id, e.company_id FROM tracker_plot p JOIN tracker_estate e ON e.id = p.estate_id "
            "WHERE e.company_id <> p.company_id ORDER BY p.id",
    "unit": "SELECT u.id, u.company_id, e.id, e.company_id FROM tracker_propertyunit u JOIN tracker_estate e ON e.id = u.estate_id "
            "WHERE e.company_id <> u.company_id ORDER BY u.id",
}


def _inspect_sale_data(report):
    for sale_id, sale_company, plot_id, plot_company in _rows(_SALE_PLOT_COMPANY):
        report.findings.append(Finding(
            SALE_COMPANY_MISMATCH, f"sale {sale_id} (company {sale_company}) is on plot {plot_id} (company {plot_company})",
            {"sale_id": sale_id, "other": "plot", "other_id": plot_id}))
    for sale_id, sale_company, unit_id, unit_company in _rows(_SALE_UNIT_COMPANY):
        report.findings.append(Finding(
            SALE_COMPANY_MISMATCH, f"sale {sale_id} (company {sale_company}) is on unit {unit_id} (company {unit_company})",
            {"sale_id": sale_id, "other": "unit", "other_id": unit_id}))
    for sale_id, plot_id, unit_id, linked in _rows(_SALE_LAND):
        report.findings.append(Finding(
            SALE_LAND_MISMATCH, f"sale {sale_id} has plot {plot_id} but unit {unit_id} is linked to plot {linked}",
            {"sale_id": sale_id, "unit_id": unit_id}))
    for sale_id, plot_id, plot_estate, unit_id, unit_estate in _rows(_PACKAGE_ESTATE):
        report.findings.append(Finding(
            PACKAGE_ESTATE_MISMATCH,
            f"package sale {sale_id}: plot {plot_id} is in estate {plot_estate}, unit {unit_id} in estate {unit_estate}",
            {"sale_id": sale_id}))
    for unit_id, plot_id, unit_estate, plot_estate, unit_company, plot_company in _rows(_LINK):
        what = []
        if unit_estate != plot_estate:
            what.append(f"estate {unit_estate} vs {plot_estate}")
        if unit_company != plot_company:
            what.append(f"company {unit_company} vs {plot_company}")
        report.findings.append(Finding(
            LINK_MISMATCH, f"house {unit_id} is linked to plot {plot_id}, but they differ in " + " and ".join(what),
            {"unit_id": unit_id, "plot_id": plot_id}))
    for sale_id, plot_id, unit_id in _rows(_LAND_ONLY_ON_LINKED):
        report.findings.append(Finding(
            LAND_ONLY_SALE_ON_LINKED_PLOT, f"sale {sale_id} sells plot {plot_id} as land alone, but house {unit_id} is linked to it",
            {"sale_id": sale_id, "plot_id": plot_id, "unit_id": unit_id}))
    for kind, sql in _INVENTORY_COMPANY.items():
        for owner_id, owner_company, estate_id, estate_company in _rows(sql):
            report.findings.append(Finding(
                INVENTORY_COMPANY_MISMATCH,
                f"{kind} {owner_id} (company {owner_company}) is in estate {estate_id} (company {estate_company})",
                {"owner": kind, "owner_id": owner_id, "estate_id": estate_id}))


def _holder(estate_id, key):
    rows = _rows(f"SELECT plot_id, unit_id FROM {TABLE} WHERE estate_id = %s AND identifier_key = %s", [estate_id, key])
    if not rows:
        return "another row"
    plot_id, unit_id = rows[0]
    return f"plot {plot_id}" if plot_id else f"unit {unit_id}"


def repair(report):
    """Fix what is mechanical, marking each Finding `fixed` or giving it a `manual_reason`. Returns the number fixed.
    The caller should run this inside transaction.atomic()."""
    fixed = 0
    for finding in report.findings:
        if not finding.fixable:
            finding.manual_reason = (
                "needs a person: schema and trigger findings are repaired by migration or a DBA, and sale, house and "
                "company findings by deciding which record is right; never by this command")
            continue
        d = finding.data
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                if finding.kind == MISSING_CLAIM:
                    owner_column = "plot_id" if d["owner"] == "plot" else "unit_id"
                    cursor.execute(
                        f"INSERT INTO {TABLE} (company_id, estate_id, identifier_key, {owner_column}) VALUES (%s, %s, %s, %s)",
                        [d["company_id"], d["estate_id"], d["key"], d["owner_id"]])
                elif finding.kind == STALE_CLAIM:
                    cursor.execute(
                        f"UPDATE {TABLE} SET company_id = %s, estate_id = %s, identifier_key = %s WHERE id = %s",
                        [d["company_id"], d["estate_id"], d["key"], d["claim_id"]])
                else:                                                   # ORPHAN_CLAIM
                    cursor.execute(f"DELETE FROM {TABLE} WHERE id = %s", [d["claim_id"]])
        except IntegrityError:
            finding.manual_reason = (
                f"the key {d.get('key')!r} is already held by {_holder(d['estate_id'], d['key'])} in estate {d['estate_id']}: "
                "a real duplicate created while enforcement was off; one of the two must be renamed")
            continue
        finding.fixed = True
        fixed += 1
    return fixed
