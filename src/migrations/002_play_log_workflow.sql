-- Play Log workflow: explicit calculation provenance, drive boundaries,
-- and team archival. Existing game/play history remains intact.

ALTER TABLE plays
    ADD COLUMN IF NOT EXISTS yards_gained_origin VARCHAR(16) NOT NULL DEFAULT 'manual',
    ADD COLUMN IF NOT EXISTS down_origin VARCHAR(16) NOT NULL DEFAULT 'manual',
    ADD COLUMN IF NOT EXISTS distance_origin VARCHAR(16) NOT NULL DEFAULT 'manual',
    ADD COLUMN IF NOT EXISTS drive_ended BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS drive_end_reason VARCHAR(32);

ALTER TABLE teams
    ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'plays_yards_gained_origin_check'
          AND conrelid = 'plays'::regclass
    ) THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_yards_gained_origin_check
            CHECK (yards_gained_origin IN ('manual', 'auto', 'source'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'plays_down_origin_check'
          AND conrelid = 'plays'::regclass
    ) THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_down_origin_check
            CHECK (down_origin IN ('manual', 'auto', 'source'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'plays_distance_origin_check'
          AND conrelid = 'plays'::regclass
    ) THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_distance_origin_check
            CHECK (distance_origin IN ('manual', 'auto', 'source'));
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_teams_organization_archived
    ON teams (organization_id, archived_at, name);

CREATE INDEX IF NOT EXISTS idx_plays_game_series_sequence
    ON plays (organization_id, game_id, series_number, play_number, id);
