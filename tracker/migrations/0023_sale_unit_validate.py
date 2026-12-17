"""0023: validate what 0022 added NOT VALID (Phase 3A, "validate"). DRAFT FOR REVIEW.

0022 added three constraints on tracker_sale without scanning the existing rows, so that its exclusive lock stays
short: the CHECK sale_has_plot_or_unit and the composite foreign keys sale_plot_company_fk and
sale_unit_land_company_fk. They already refuse every new or changed row. This migration checks the rows that were
there before, and flips the constraints to VALID.

HOW IT STAYS OUT OF THE WAY: VALIDATE CONSTRAINT takes SHARE UPDATE EXCLUSIVE on tracker_sale (and ROW SHARE on the
table a foreign key points at). Neither blocks reads or ordinary writes (SELECT, INSERT, UPDATE, DELETE), so unlike
0022 this can run while the application is serving. It waits for no table while holding another: it takes its one
table lock first, and `lock_timeout` makes it fail fast rather than queue.

IF IT FAILS, only this migration fails (0022 stays applied; the application keeps working and the constraints keep
refusing new bad rows). The first step is a readable preflight that names the sale ids whose company differs from
their plot's company, so you know what to correct. A release must not go ahead until this migration has passed.
`SELECT conname, convalidated FROM pg_constraint WHERE conrelid = 'tracker_sale'::regclass` shows any that is still
NOT VALID (a later milestone teaches `manage.py check_inventory_integrity` to report it).

REVERSE: does nothing. A constraint cannot be made NOT VALID again, and 0022's reverse drops them anyway.

ON SQLITE: nothing to do. 0022 there adds the CHECK already valid, and has no composite foreign keys.
"""
from django.db import migrations

STATEMENTS = [
    "SET LOCAL lock_timeout = '5s'",
    "SET LOCAL statement_timeout = '120s'",
    # Existing sales whose company differs from their plot's company would make the foreign key fail to validate.
    # Say which ones, in plain words, before PostgreSQL's own (terser) message would.
    """DO $pre$
DECLARE
    bad text;
    total bigint;
BEGIN
    SELECT count(*) INTO total
      FROM tracker_sale s JOIN tracker_plot p ON p.id = s.plot_id
     WHERE p.company_id <> s.company_id;
    IF total > 0 THEN
        SELECT string_agg(id::text, ', ' ORDER BY id) INTO bad
          FROM (SELECT s.id FROM tracker_sale s JOIN tracker_plot p ON p.id = s.plot_id
                 WHERE p.company_id <> s.company_id ORDER BY s.id LIMIT 10) found;
        RAISE EXCEPTION 'migration 0023 refused: % sale(s) belong to a different company than their plot (first ids: %)', total, bad
            USING ERRCODE = 'check_violation',
                  HINT = 'Correct those sales, then run the migration again. Nothing was changed.';
    END IF;
END
$pre$""",
    "ALTER TABLE tracker_sale VALIDATE CONSTRAINT sale_has_plot_or_unit",
    "ALTER TABLE tracker_sale VALIDATE CONSTRAINT sale_plot_company_fk",
    "ALTER TABLE tracker_sale VALIDATE CONSTRAINT sale_unit_land_company_fk",
]


class PostgresOnlyRunSQL(migrations.RunSQL):
    """RunSQL that does nothing on any other database (the SQLite fallback). Same as in 0020 and 0022."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_backwards(app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ('tracker', '0022_sale_unit_expand'),
    ]

    operations = [
        PostgresOnlyRunSQL(STATEMENTS, reverse_sql=migrations.RunSQL.noop),
    ]
