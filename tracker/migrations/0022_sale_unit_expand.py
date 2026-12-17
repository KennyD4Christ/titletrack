"""0022: a Sale can carry a unit as well as, or instead of, a plot (Phase 3A, "expand"). DRAFT FOR REVIEW.

WHAT THIS DOES, in one transaction (a Django migration is atomic, and PostgreSQL DDL is transactional, so either all
of it happens or none of it does):

  1. PostgreSQL only: SET LOCAL timeouts, then take ACCESS EXCLUSIVE on tracker_plot, tracker_propertyunit and
     tracker_sale ALL AT ONCE, WITHOUT EVER WAITING FOR THEM: a loop tries `LOCK TABLE ... NOWAIT` inside a sub-block;
     if any table is busy, PostgreSQL releases whatever that attempt got, the loop sleeps (holding nothing) and tries
     again, and after ACQUIRE_BUDGET_SECONDS it gives up with a clear message. Because this migration never waits
     while holding a lock, it cannot be part of a deadlock cycle with application transactions, whichever order they
     take plot / unit / sale in, and it does not queue in front of readers while it waits (a waiting ACCESS EXCLUSIVE
     request would block every new reader). This is the reason for the loop: there is no safe fixed table order.
  2. PostgreSQL only: a read-only preflight that refuses to continue if a linked unit already sits on a plot that has
     sale history, or on a plot of a different estate.
  3. Sale.plot becomes nullable; Sale.unit and Sale.land_ref (generated) are added. The generated column rewrites
     tracker_sale, which is why the lock is ACCESS EXCLUSIVE and why the statement timeout is lowered afterwards.
  4. The CHECK "a sale sells something" is added NOT VALID, so the existing rows are not scanned here.
  5. The partial unique index "one active sale per unit" and the two unique constraints that the composite foreign
     keys point at (tracker_plot (id, company_id) and tracker_propertyunit (id, land_ref, company_id)).
  6. PostgreSQL only: the two composite foreign keys, both NOT VALID (they are enforced for every new or changed row
     from this commit; 0023 validates the existing rows under a weaker lock).
  7. PostgreSQL only: two trigger functions and two triggers (see TRIGGER FUNCTIONS below).

BEFORE 0023 RUNS, the NOT VALID constraints already protect every new and changed row. Until a later milestone
teaches `manage.py check_inventory_integrity` about these constraints, `SELECT conname, convalidated FROM
pg_constraint WHERE conrelid = 'tracker_sale'::regclass` shows which are still NOT VALID.

TRIGGER FUNCTIONS. Both take the plot's row lock themselves, so the rule holds for every writer, not only for code
that follows the lock protocol, and a race between a sale and a link is decided by the database:
  * tracker_sale_guard (BEFORE INSERT / UPDATE OF status, plot_id, unit_id on tracker_sale): a sale with a plot and no
    unit ("land only") is refused if a unit is linked to that plot. It does nothing for updates that change none of
    those three columns, or that move a sale to a status other than active, so payments and cancellations take no new
    lock. It locks the plot row FOR NO KEY UPDATE, the mode create_sale already uses.
  * tracker_unit_link_guard (BEFORE INSERT / UPDATE OF underlying_plot_id, estate_id on tracker_propertyunit): a unit
    may only be linked to a plot of its OWN ESTATE, and only to a plot that has NEVER had a sale of any status.
    It does nothing unless the link or the estate actually changes, and locks the plot row FOR UPDATE.
Both raise SQLSTATE 23514 (check_violation), which Django reports as an IntegrityError.

THE COMPOSITE FOREIGN KEYS (with the three-column unique constraints above):
  * sale_unit_land_company_fk  (unit_id, land_ref, company_id) -> tracker_propertyunit (id, land_ref, company_id):
    a sale's unit exists, the sale carries exactly the plot that unit is linked to (or no plot, if it is not linked),
    the unit belongs to the sale's company, and the link cannot change while ANY sale (cancelled included) uses it.
  * sale_plot_company_fk       (plot_id, company_id) -> tracker_plot (id, company_id): the plot belongs to the sale's
    company.
Both ignore a row whose unit_id or plot_id is NULL (PostgreSQL's default MATCH SIMPLE), so a plot-only sale is
unaffected by the unit key and a unit-only sale by the plot key. Django cannot express a composite foreign key, so
they live only in RunSQL, as the 0020 triggers do. Django's own single-column foreign key on unit_id also exists.

LOCK FOOTPRINT: exactly tracker_plot, tracker_propertyunit and tracker_sale, all taken in step 1. Nothing else is
locked; the tables that reference these (payment, obligation, the identifier registry, ...) are not touched.

REVERSE: starts with the same NOWAIT acquisition (the last operation's reverse runs first), then REFUSES, before it
changes anything, if any sale references a unit (REVERSE_GUARD). Dropping tracker_sale.unit_id would otherwise
silently turn a package sale (plot + unit) into a sale of land alone and lose the fact that a house was sold. Only
then does it drop the triggers and functions, then the foreign keys; Django removes the constraints and columns and
puts NOT NULL back on tracker_sale.plot_id. Nothing about existing plot sales is touched in either direction.
The guard is PostgreSQL only, like the rest of the reverse's raw SQL.

ON SQLITE (the development fallback) the PostgreSQL-only steps are skipped; Django adds the columns and the
constraints it can express (nullable plot, unit, land_ref, the CHECK, the partial unique and the two unique
constraints). There are no composite foreign keys or triggers, and the PROPERTY_UNITS_ENABLED gate refuses to switch
on there (tracker/checks.py).

Needs PostgreSQL 12 or later (stored generated columns; the project's 14 and 18 both qualify).
"""
import django.db.models.deletion
import django.db.models.functions.comparison
from django.db import migrations, models

# --- tunables: set from the local measurement before this is applied anywhere -----------------------------------------
ACQUIRE_BUDGET_SECONDS = 60       # how long the NOWAIT loop keeps trying before it gives up
RETRY_SLEEP_SECONDS = 0.25        # pause between attempts, holding nothing
DDL_STATEMENT_TIMEOUT = "30s"     # per statement once the lock is held; bounds how long the app can be stalled
# ------------------------------------------------------------------------------------------------------------------

_ATTEMPTS = int(ACQUIRE_BUDGET_SECONDS / RETRY_SLEEP_SECONDS)

ACQUIRE_LOCKS = [
    "SET LOCAL lock_timeout = '5s'",
    "SET LOCAL statement_timeout = '120s'",
    f"""DO $acquire$
DECLARE
    attempts integer := 0;
BEGIN
    LOOP
        BEGIN
            LOCK TABLE tracker_plot, tracker_propertyunit, tracker_sale IN ACCESS EXCLUSIVE MODE NOWAIT;
            EXIT;
        EXCEPTION WHEN lock_not_available THEN
            attempts := attempts + 1;
            IF attempts >= {_ATTEMPTS} THEN
                RAISE EXCEPTION 'could not lock tracker_plot, tracker_propertyunit and tracker_sale after about {ACQUIRE_BUDGET_SECONDS} seconds because other transactions kept using them'
                    USING ERRCODE = 'lock_not_available',
                          HINT = 'Nothing was changed. Run the migration again when the application is quiet, or stop the web service first.';
            END IF;
            PERFORM pg_sleep({RETRY_SLEEP_SECONDS});
        END;
    END LOOP;
END
$acquire$""",
    f"SET LOCAL statement_timeout = '{DDL_STATEMENT_TIMEOUT}'",
]

# Read-only. The tables are locked by now, so what these see cannot change before the commit.
PREFLIGHT = [
    """DO $pre$
DECLARE
    bad text;
BEGIN
    SELECT string_agg('unit ' || id || ' on plot ' || underlying_plot_id, ', ' ORDER BY id) INTO bad
      FROM (SELECT DISTINCT u.id, u.underlying_plot_id
              FROM tracker_propertyunit u
              JOIN tracker_sale s ON s.plot_id = u.underlying_plot_id
             ORDER BY u.id LIMIT 10) found;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION 'migration 0022 refused: a linked house sits on a plot that has sale history (first ones: %)', bad
            USING ERRCODE = 'check_violation',
                  HINT = 'A plot that has ever had a sale cannot carry a linked house. Nothing was changed.';
    END IF;
END
$pre$""",
    """DO $pre$
DECLARE
    bad text;
BEGIN
    SELECT string_agg('unit ' || id || ' (estate ' || unit_estate || ') on plot ' || underlying_plot_id || ' (estate ' || plot_estate || ')', ', ' ORDER BY id) INTO bad
      FROM (SELECT u.id, u.underlying_plot_id, u.estate_id AS unit_estate, p.estate_id AS plot_estate
              FROM tracker_propertyunit u
              JOIN tracker_plot p ON p.id = u.underlying_plot_id
             WHERE p.estate_id <> u.estate_id
             ORDER BY u.id LIMIT 10) found;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION 'migration 0022 refused: a unit is linked to a plot of another estate (first ones: %)', bad
            USING ERRCODE = 'check_violation',
                  HINT = 'Correct or unlink those units. Nothing was changed.';
    END IF;
END
$pre$""",
]

# NOT VALID: enforced for every row inserted or updated from now on, existing rows are checked by 0023.
# Not deferrable: a violation is reported by the statement that causes it.
COMPOSITE_FOREIGN_KEYS = [
    """ALTER TABLE tracker_sale ADD CONSTRAINT sale_plot_company_fk
    FOREIGN KEY (plot_id, company_id) REFERENCES tracker_plot (id, company_id) NOT VALID""",
    """ALTER TABLE tracker_sale ADD CONSTRAINT sale_unit_land_company_fk
    FOREIGN KEY (unit_id, land_ref, company_id) REFERENCES tracker_propertyunit (id, land_ref, company_id) NOT VALID""",
]
DROP_COMPOSITE_FOREIGN_KEYS = [
    "ALTER TABLE tracker_sale DROP CONSTRAINT IF EXISTS sale_unit_land_company_fk",
    "ALTER TABLE tracker_sale DROP CONSTRAINT IF EXISTS sale_plot_company_fk",
]

SALE_FUNCTION = """CREATE FUNCTION tracker_sale_guard() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    -- Only a sale of land alone can break the rule (a sale with a unit is covered by the composite foreign key).
    IF NEW.unit_id IS NULL AND NEW.plot_id IS NOT NULL THEN
        IF TG_OP = 'UPDATE' THEN
            -- Nothing relevant changed (a payment, a contact edit, a cancellation): no lock, no check.
            IF NEW.plot_id IS NOT DISTINCT FROM OLD.plot_id
               AND NEW.unit_id IS NOT DISTINCT FROM OLD.unit_id
               AND NOT (NEW.status = 'active' AND OLD.status <> 'active') THEN
                RETURN NEW;
            END IF;
        END IF;
        -- The same lock mode create_sale takes. It conflicts with the FOR UPDATE that tracker_unit_link_guard takes,
        -- so a sale and a link on one plot are serialised, and the check below then sees the other's committed work.
        PERFORM 1 FROM tracker_plot WHERE id = NEW.plot_id FOR NO KEY UPDATE;
        IF EXISTS (SELECT 1 FROM tracker_propertyunit WHERE underlying_plot_id = NEW.plot_id) THEN
            RAISE EXCEPTION 'plot % has a linked house and cannot be sold as land alone', NEW.plot_id
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END
$fn$"""

UNIT_FUNCTION = """CREATE FUNCTION tracker_unit_link_guard() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    plot_estate bigint;
    link_changed boolean := TRUE;
    estate_changed boolean := TRUE;
BEGIN
    IF NEW.underlying_plot_id IS NULL THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        link_changed := OLD.underlying_plot_id IS DISTINCT FROM NEW.underlying_plot_id;
        estate_changed := OLD.estate_id IS DISTINCT FROM NEW.estate_id;
        -- Nothing relevant changed (any other edit of a house): no lock, no check.
        IF NOT link_changed AND NOT estate_changed THEN
            RETURN NEW;
        END IF;
    END IF;
    -- FOR UPDATE conflicts with the FOR NO KEY UPDATE that tracker_sale_guard and create_sale take on the same row.
    SELECT estate_id INTO plot_estate FROM tracker_plot WHERE id = NEW.underlying_plot_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN NEW;                      -- no such plot: the foreign key on underlying_plot_id reports it
    END IF;
    IF plot_estate <> NEW.estate_id THEN
        RAISE EXCEPTION 'unit % cannot be linked to plot %, which belongs to another estate', NEW.id, NEW.underlying_plot_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF link_changed AND EXISTS (SELECT 1 FROM tracker_sale WHERE plot_id = NEW.underlying_plot_id) THEN
        RAISE EXCEPTION 'plot % has sale history and can never carry a linked house', NEW.underlying_plot_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$fn$"""

TRIGGERS = [
    """CREATE TRIGGER tracker_sale_guard
    BEFORE INSERT OR UPDATE OF status, plot_id, unit_id ON tracker_sale
    FOR EACH ROW EXECUTE FUNCTION tracker_sale_guard()""",
    """CREATE TRIGGER tracker_unit_link_guard
    BEFORE INSERT OR UPDATE OF underlying_plot_id, estate_id ON tracker_propertyunit
    FOR EACH ROW EXECUTE FUNCTION tracker_unit_link_guard()""",
]
# Runs on REVERSE only, right after the locks are taken and before anything is dropped. Read-only; a refusal is atomic.
REVERSE_GUARD = [
    """DO $guard$
DECLARE
    total bigint;
    bad text;
BEGIN
    SELECT count(*) INTO total FROM tracker_sale WHERE unit_id IS NOT NULL;
    IF total > 0 THEN
        SELECT string_agg(id::text, ', ' ORDER BY id) INTO bad
          FROM (SELECT id FROM tracker_sale WHERE unit_id IS NOT NULL ORDER BY id LIMIT 10) found;
        RAISE EXCEPTION 'migration 0022 cannot be reversed: % sale(s) reference a unit (first ids: %)', total, bad
            USING ERRCODE = 'check_violation',
                  HINT = 'Reversing would drop tracker_sale.unit_id and turn package sales into sales of land alone. Nothing was changed.';
    END IF;
END
$guard$""",
]
REMOVE_TRIGGERS = [
    "DROP TRIGGER IF EXISTS tracker_unit_link_guard ON tracker_propertyunit",
    "DROP TRIGGER IF EXISTS tracker_sale_guard ON tracker_sale",
    "DROP FUNCTION IF EXISTS tracker_unit_link_guard()",
    "DROP FUNCTION IF EXISTS tracker_sale_guard()",
]


class PostgresOnlyRunSQL(migrations.RunSQL):
    """RunSQL that does nothing on any other database (the SQLite fallback). Same as in 0020: it is RunSQL rather than
    RunPython so that `manage.py sqlmigrate tracker 0022` prints every statement that will run."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_backwards(app_label, schema_editor, from_state, to_state)


class AlterSalePlotNullable(migrations.AlterField):
    """AlterField for Sale.plot that, on PostgreSQL, runs ONLY the one catalogue statement that is needed.

    Django's own AlterField would also drop and re-create the foreign key on plot_id (it does that for any change to
    a foreign-key field), which re-validates every sale against its plot while the tables are locked. Nothing about
    the foreign key changes, so this does not touch it. Every other database uses Django's AlterField unchanged."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor != "postgresql":
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        schema_editor.execute('ALTER TABLE "tracker_sale" ALTER COLUMN "plot_id" DROP NOT NULL')

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor != "postgresql":
            return super().database_backwards(app_label, schema_editor, from_state, to_state)
        schema_editor.execute('ALTER TABLE "tracker_sale" ALTER COLUMN "plot_id" SET NOT NULL')


class AddSaleCheckNotValid(migrations.AddConstraint):
    """AddConstraint that, on PostgreSQL, adds the CHECK NOT VALID: no scan of the existing rows while the tables are
    locked (0023 validates it under a weaker lock). Every other database uses Django's AddConstraint unchanged."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor != "postgresql":
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        schema_editor.execute(
            'ALTER TABLE "tracker_sale" ADD CONSTRAINT "sale_has_plot_or_unit" '
            'CHECK (("plot_id" IS NOT NULL OR "unit_id" IS NOT NULL)) NOT VALID')

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor != "postgresql":
            return super().database_backwards(app_label, schema_editor, from_state, to_state)
        schema_editor.execute('ALTER TABLE "tracker_sale" DROP CONSTRAINT "sale_has_plot_or_unit"')


class Migration(migrations.Migration):
    atomic = True            # explicit: the lock, the columns, the constraints and the triggers commit together or not at all

    dependencies = [
        ('tracker', '0021_inventoryevent_unit'),
    ]

    operations = [
        # 1. All three table locks, all at once, never waiting. (Reversing this operation does nothing: the same lock
        #    is taken by the LAST operation's reverse, which runs first when the migration is reversed.)
        PostgresOnlyRunSQL(ACQUIRE_LOCKS, reverse_sql=migrations.RunSQL.noop),
        # 2. Refuse to continue if existing data already breaks a rule this migration is about to enforce.
        PostgresOnlyRunSQL(PREFLIGHT, reverse_sql=migrations.RunSQL.noop),
        # 3. Columns.
        AlterSalePlotNullable(
            model_name='sale',
            name='plot',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='sales', to='tracker.plot'),
        ),
        migrations.AddField(
            model_name='sale',
            name='unit',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='sales', to='tracker.propertyunit'),
        ),
        migrations.AddField(
            model_name='sale',
            name='land_ref',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.functions.comparison.Coalesce('plot', models.Value(0)), output_field=models.BigIntegerField()),
        ),
        # 4. The CHECK, NOT VALID on PostgreSQL.
        AddSaleCheckNotValid(
            model_name='sale',
            constraint=models.CheckConstraint(condition=models.Q(('plot__isnull', False), ('unit__isnull', False), _connector='OR'), name='sale_has_plot_or_unit'),
        ),
        # 5. One active sale per unit, and the unique constraints the composite foreign keys point at.
        migrations.AddConstraint(
            model_name='sale',
            constraint=models.UniqueConstraint(condition=models.Q(('status', 'active')), fields=('unit',), name='one_active_sale_per_unit'),
        ),
        migrations.AddConstraint(
            model_name='plot',
            constraint=models.UniqueConstraint(fields=('id', 'company'), name='plot_id_company_uniq'),
        ),
        migrations.AddConstraint(
            model_name='propertyunit',
            constraint=models.UniqueConstraint(fields=('id', 'land_ref', 'company'), name='unit_id_land_ref_company_uniq'),
        ),
        # 6. The composite foreign keys (PostgreSQL only), NOT VALID.
        PostgresOnlyRunSQL(COMPOSITE_FOREIGN_KEYS, reverse_sql=DROP_COMPOSITE_FOREIGN_KEYS),
        # 7. The trigger functions and triggers (PostgreSQL only).
        PostgresOnlyRunSQL([SALE_FUNCTION, UNIT_FUNCTION] + TRIGGERS, reverse_sql=REMOVE_TRIGGERS),
        # 8. Does nothing going forward. Going backward it runs FIRST: it takes the table locks again, then refuses if any
        #    sale references a unit.
        PostgresOnlyRunSQL(migrations.RunSQL.noop, reverse_sql=ACQUIRE_LOCKS + REVERSE_GUARD),
    ]
