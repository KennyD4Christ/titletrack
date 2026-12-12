"""0020: the shared identifier registry (Phase 2B).

WHAT THIS DOES, in one transaction (a Django migration is atomic, and PostgreSQL DDL is transactional, so either
all of it happens or none of it does):

  1. PostgreSQL only: SET LOCAL lock_timeout / statement_timeout, then LOCK tracker_plot and tracker_propertyunit
     IN SHARE ROW EXCLUSIVE MODE. Readers carry on; any writer of a plot or a unit waits until this transaction
     commits. If the lock cannot be had within the lock_timeout the migration fails at once instead of hanging a
     deploy, and nothing has changed.
  2. Creates tracker_inventoryidentifier (the registry) with its unique constraint on (estate, identifier_key).
  3. PostgreSQL only: back-fills one claim per existing plot and per existing unit, while the lock is held.
  4. PostgreSQL only: creates two trigger functions and four triggers that keep the registry in step from then on.

BECAUSE the lock is held until commit, and the triggers exist from the same commit, no plot can be written without
a claim: a write that arrived during the migration waits, and is then claimed by the trigger. This is why the
mechanism lives in the database rather than in Python: the old release may keep serving during a deploy, against
this new schema, and it is covered.

ON SQLITE (the development fallback) only the empty table is created. There are no triggers or back-fill, the
registry stays empty, and the PROPERTY_UNITS_ENABLED gate refuses to switch on (tracker/checks.py).

REVERSE: drops the triggers, then the functions, then the table (the claims are derived data and are discarded).
Nothing in tracker_plot or tracker_propertyunit is touched in either direction.

IF THE BACK-FILL FAILS with a unique violation it means two rows (a plot and a unit) already share an identifier
in one estate. Nothing is half-applied; rename one of them and run the migration again.

Needs PostgreSQL 11 or later for `EXECUTE FUNCTION`; the project's PostgreSQL 14 and 18 both qualify.
"""
import django.db.models.deletion
from django.db import migrations, models

LOCK_AND_TIMEOUTS = [
    "SET LOCAL lock_timeout = '5s'",
    "SET LOCAL statement_timeout = '120s'",
    "LOCK TABLE tracker_plot, tracker_propertyunit IN SHARE ROW EXCLUSIVE MODE",
]

BACKFILL = [
    """INSERT INTO tracker_inventoryidentifier (company_id, estate_id, identifier_key, plot_id)
SELECT company_id, estate_id, plot_key, id FROM tracker_plot ORDER BY id""",
    """INSERT INTO tracker_inventoryidentifier (company_id, estate_id, identifier_key, unit_id)
SELECT company_id, estate_id, identifier_key, id FROM tracker_propertyunit ORDER BY id""",
]

# One function per owning table. INSERT and UPDATE run AFTER the row is written (so NEW.id exists); DELETE runs
# BEFORE the row is deleted, so the claim is gone before the foreign key from the claim to the owner is checked.
PLOT_FUNCTION = """
CREATE FUNCTION tracker_claim_plot_identifier() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO tracker_inventoryidentifier (company_id, estate_id, identifier_key, plot_id)
        VALUES (NEW.company_id, NEW.estate_id, NEW.plot_key, NEW.id);
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        UPDATE tracker_inventoryidentifier
           SET company_id = NEW.company_id, estate_id = NEW.estate_id, identifier_key = NEW.plot_key
         WHERE plot_id = NEW.id
           AND (company_id, estate_id, identifier_key) IS DISTINCT FROM (NEW.company_id, NEW.estate_id, NEW.plot_key);
        IF NOT EXISTS (SELECT 1 FROM tracker_inventoryidentifier WHERE plot_id = NEW.id) THEN
            RAISE EXCEPTION 'plot % has no identifier claim; run manage.py check_inventory_integrity', NEW.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    ELSE
        DELETE FROM tracker_inventoryidentifier WHERE plot_id = OLD.id;
        RETURN OLD;
    END IF;
END
$fn$
"""

UNIT_FUNCTION = """
CREATE FUNCTION tracker_claim_unit_identifier() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO tracker_inventoryidentifier (company_id, estate_id, identifier_key, unit_id)
        VALUES (NEW.company_id, NEW.estate_id, NEW.identifier_key, NEW.id);
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        UPDATE tracker_inventoryidentifier
           SET company_id = NEW.company_id, estate_id = NEW.estate_id, identifier_key = NEW.identifier_key
         WHERE unit_id = NEW.id
           AND (company_id, estate_id, identifier_key) IS DISTINCT FROM (NEW.company_id, NEW.estate_id, NEW.identifier_key);
        IF NOT EXISTS (SELECT 1 FROM tracker_inventoryidentifier WHERE unit_id = NEW.id) THEN
            RAISE EXCEPTION 'unit % has no identifier claim; run manage.py check_inventory_integrity', NEW.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    ELSE
        DELETE FROM tracker_inventoryidentifier WHERE unit_id = OLD.id;
        RETURN OLD;
    END IF;
END
$fn$
"""

TRIGGERS = [
    """CREATE TRIGGER tracker_plot_claim_upsert
    AFTER INSERT OR UPDATE OF company_id, estate_id, plot_key ON tracker_plot
    FOR EACH ROW EXECUTE FUNCTION tracker_claim_plot_identifier()""",
    """CREATE TRIGGER tracker_plot_claim_delete
    BEFORE DELETE ON tracker_plot
    FOR EACH ROW EXECUTE FUNCTION tracker_claim_plot_identifier()""",
    """CREATE TRIGGER tracker_unit_claim_upsert
    AFTER INSERT OR UPDATE OF company_id, estate_id, identifier_key ON tracker_propertyunit
    FOR EACH ROW EXECUTE FUNCTION tracker_claim_unit_identifier()""",
    """CREATE TRIGGER tracker_unit_claim_delete
    BEFORE DELETE ON tracker_propertyunit
    FOR EACH ROW EXECUTE FUNCTION tracker_claim_unit_identifier()""",
]

REMOVE = [
    "DROP TRIGGER IF EXISTS tracker_plot_claim_upsert ON tracker_plot",
    "DROP TRIGGER IF EXISTS tracker_plot_claim_delete ON tracker_plot",
    "DROP TRIGGER IF EXISTS tracker_unit_claim_upsert ON tracker_propertyunit",
    "DROP TRIGGER IF EXISTS tracker_unit_claim_delete ON tracker_propertyunit",
    "DROP FUNCTION IF EXISTS tracker_claim_plot_identifier()",
    "DROP FUNCTION IF EXISTS tracker_claim_unit_identifier()",
]


class PostgresOnlyRunSQL(migrations.RunSQL):
    """RunSQL that does nothing on any other database (the SQLite fallback). It is RunSQL rather than RunPython so
    that `manage.py sqlmigrate tracker 0020` prints every statement that will run, for review before it is applied."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_backwards(app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):
    atomic = True            # explicit: the lock, the table, the back-fill and the triggers commit together or not at all

    dependencies = [
        ('tracker', '0019_propertyunit'),
    ]

    operations = [
        PostgresOnlyRunSQL(LOCK_AND_TIMEOUTS, reverse_sql=LOCK_AND_TIMEOUTS),
        migrations.CreateModel(
            name='InventoryIdentifier',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('identifier_key', models.CharField(max_length=150)),
                ('company', models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='tracker.company')),
                ('estate', models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='tracker.estate')),
                ('plot', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='identifier_claim', to='tracker.plot')),
                ('unit', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='identifier_claim', to='tracker.propertyunit')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('estate', 'identifier_key'), name='inventory_identifier_unique_per_estate'), models.CheckConstraint(condition=models.Q(models.Q(('plot__isnull', False), ('unit__isnull', True)), models.Q(('plot__isnull', True), ('unit__isnull', False)), _connector='OR'), name='inventory_identifier_exactly_one_owner'), models.CheckConstraint(condition=models.Q(('identifier_key', ''), _negated=True), name='inventory_identifier_key_not_blank')],
            },
        ),
        PostgresOnlyRunSQL(BACKFILL + [PLOT_FUNCTION.strip(), UNIT_FUNCTION.strip()] + TRIGGERS, reverse_sql=REMOVE),
    ]
