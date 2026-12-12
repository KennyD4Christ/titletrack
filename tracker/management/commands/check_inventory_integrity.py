"""Check (and optionally repair) the shared identifier registry, and check that sales, units and plots agree.

    python manage.py check_inventory_integrity            read-only report; exit status 1 if anything is wrong
    python manage.py check_inventory_integrity --fix      also repair what is mechanical, then report what remains

Never changes schema. See tracker/inventory_integrity.py for exactly what is detected and what --fix may do. Only the
registry findings are ever repaired; the sale, house and company findings (Phase 3A) always need a person.
Safe to run at any time, on any environment; on a non-PostgreSQL database it reports "not applicable".
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from tracker import inventory_integrity as integrity


class Command(BaseCommand):
    help = ("Check the identifier registry against the plots and units it protects, and that sales, units and plots "
            "agree; --fix repairs what is mechanical (registry claims only).")

    def add_arguments(self, parser):
        parser.add_argument("--fix", action="store_true",
                            help="Insert missing claims, correct stale ones and delete orphans. Schema is never changed.")
        parser.add_argument("--limit", type=int, default=20,
                            help="Most findings to list per kind (default 20). Counts are always complete.")

    def handle(self, *args, **options):
        report = integrity.inspect()
        if not report.applicable:
            self.stdout.write("Not applicable: the identifier-registry triggers exist only on PostgreSQL, and this "
                              "database is not PostgreSQL. Nothing was checked.")
            return
        if options["fix"] and report.findings:
            with transaction.atomic():
                fixed = integrity.repair(report)
            self.stdout.write(self.style.SUCCESS(f"Repaired {fixed} finding(s)."))
        self.write_report(report, options["limit"], fixed_pass=options["fix"])
        remaining = report.unresolved
        if remaining:
            raise CommandError(f"{len(remaining)} problem(s) need attention.")
        self.stdout.write(self.style.SUCCESS("OK: the identifier registry is consistent."))
        if report.sales_skipped:
            self.stdout.write("Sale and unit checks skipped: migration 0022 has not been applied to this database.")
        else:
            self.stdout.write(self.style.SUCCESS(
                "OK: sales, units and plots agree, and their constraints and triggers are in place."))

    def write_report(self, report, limit, fixed_pass):
        self.stdout.write(f"Checked {report.plots_checked} plot(s), {report.units_checked} unit(s), {report.claims} claim(s).")
        if not report.sales_skipped:
            self.stdout.write(f"Checked {report.sales_checked} sale(s) against their plots and units.")
        grouped = report.by_kind()
        for kind, label in integrity.LABELS.items():
            findings = grouped.get(kind, [])
            if not findings:
                continue
            open_ = [f for f in findings if f.unresolved]
            fixed = len(findings) - len(open_)
            line = f"{len(findings)} {label}"
            if fixed_pass:
                line += f" ({fixed} repaired, {len(open_)} remaining)"
            self.stdout.write(self.style.ERROR("PROBLEM  ") + line if open_ else self.style.SUCCESS("REPAIRED ") + line)
            for finding in open_[:limit]:
                self.stdout.write(f"           - {finding.detail}")
                if finding.manual_reason:
                    self.stdout.write(f"             manual: {finding.manual_reason}")
            if len(open_) > limit:
                self.stdout.write(f"           ... and {len(open_) - limit} more")
