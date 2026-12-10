-- Game deletion is a game-scoped lifecycle operation.
--
-- Every row whose foreign key directly references a game belongs to that
-- game's record graph (plays, game roster associations, stat credits, imports,
-- reconciliation history, and similar records). Deleting a game must remove
-- those dependent rows atomically while leaving players, seasonal rosters,
-- teams, and other games untouched.
--
-- Older installations may have both legacy single-column game_id foreign
-- keys and newer organization-scoped composite foreign keys. Convert every
-- direct FK to games to ON DELETE CASCADE without assuming constraint names.

DO $game_delete_cascade$
DECLARE
    fk RECORD;
    definition TEXT;
    validation_suffix TEXT;
BEGIN
    FOR fk IN
        SELECT
            c.conrelid,
            c.conname,
            pg_get_constraintdef(c.oid, TRUE) AS definition,
            c.convalidated
        FROM pg_constraint c
        WHERE c.contype = 'f'
          AND c.confrelid = 'games'::regclass
          AND c.confdeltype <> 'c'
        ORDER BY c.conrelid, c.conname
    LOOP
        definition := fk.definition;

        -- Remove the prior delete action, if one was explicitly specified.
        definition := regexp_replace(
            definition,
            E'\\s+ON DELETE\\s+(NO ACTION|RESTRICT|CASCADE|SET NULL|SET DEFAULT)(\\s*\\([^)]*\\))?',
            '',
            'gi'
        );
        -- pg_get_constraintdef normally omits NOT VALID, but strip it if a
        -- PostgreSQL version includes it in the rendered definition.
        definition := regexp_replace(definition, E'\\s+NOT VALID\\s*$', '', 'i');

        EXECUTE format(
            'ALTER TABLE %s DROP CONSTRAINT %I',
            fk.conrelid::regclass,
            fk.conname
        );

        validation_suffix := CASE
            WHEN fk.convalidated THEN ''
            ELSE ' NOT VALID'
        END;

        EXECUTE format(
            'ALTER TABLE %s ADD CONSTRAINT %I %s ON DELETE CASCADE%s',
            fk.conrelid::regclass,
            fk.conname,
            definition,
            validation_suffix
        );

        IF fk.convalidated THEN
            EXECUTE format(
                'ALTER TABLE %s VALIDATE CONSTRAINT %I',
                fk.conrelid::regclass,
                fk.conname
            );
        END IF;
    END LOOP;
END
$game_delete_cascade$;
