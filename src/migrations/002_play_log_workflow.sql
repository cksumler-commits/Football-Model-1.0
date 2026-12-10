-- Play Log workflow: explicit calculation provenance, drive boundaries,
-- and team archival. Existing game/play history remains intact.

ALTER TABLE plays
    ADD COLUMN IF NOT EXISTS yards_gained_origin VARCHAR(16) NOT NULL DEFAULT 'unset',
    ADD COLUMN IF NOT EXISTS down_origin VARCHAR(16) NOT NULL DEFAULT 'unset',
    ADD COLUMN IF NOT EXISTS distance_origin VARCHAR(16) NOT NULL DEFAULT 'unset',
    ADD COLUMN IF NOT EXISTS drive_ended BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS drive_end_reason VARCHAR(32);

ALTER TABLE teams
    ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;

-- Existing populated fields are treated as historical/manual values.
-- Newly created blank rows must remain unset so the calculator can fill them.
UPDATE plays
SET yards_gained_origin = 'manual'
WHERE yards_gained IS NOT NULL
  AND yards_gained_origin = 'unset';

UPDATE plays
SET down_origin = 'manual'
WHERE down IS NOT NULL
  AND down_origin = 'unset';

UPDATE plays
SET distance_origin = 'manual'
WHERE distance IS NOT NULL
  AND distance_origin = 'unset';

ALTER TABLE plays
    ALTER COLUMN yards_gained_origin SET DEFAULT 'unset',
    ALTER COLUMN down_origin SET DEFAULT 'unset',
    ALTER COLUMN distance_origin SET DEFAULT 'unset';

UPDATE plays
SET yards_gained_origin = 'manual'
WHERE yards_gained IS NOT NULL AND yards_gained_origin = 'unset';

UPDATE plays
SET down_origin = 'manual'
WHERE down IS NOT NULL AND down_origin = 'unset';

UPDATE plays
SET distance_origin = 'manual'
WHERE distance IS NOT NULL AND distance_origin = 'unset';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'plays_yards_gained_origin_check'
          AND conrelid = 'plays'::regclass
    ) THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_yards_gained_origin_check
            CHECK (yards_gained_origin IN ('unset', 'manual', 'auto', 'source'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'plays_down_origin_check'
          AND conrelid = 'plays'::regclass
    ) THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_down_origin_check
            CHECK (down_origin IN ('unset', 'manual', 'auto', 'source'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'plays_distance_origin_check'
          AND conrelid = 'plays'::regclass
    ) THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_distance_origin_check
            CHECK (distance_origin IN ('unset', 'manual', 'auto', 'source'));
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_teams_organization_archived
    ON teams (organization_id, archived_at, name);

CREATE INDEX IF NOT EXISTS idx_plays_game_series_sequence
    ON plays (organization_id, game_id, series_number, play_number, id);
