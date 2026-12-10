-- Track who owns a play's starting yardline so gain edits can safely
-- propagate forward without overwriting coach-entered or imported positions.

ALTER TABLE plays
    ADD COLUMN IF NOT EXISTS yardline_origin VARCHAR(16) NOT NULL DEFAULT 'unset';

UPDATE plays
SET yardline_origin = 'manual'
WHERE yardline IS NOT NULL
  AND yardline_origin = 'unset';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'plays_yardline_origin_check'
          AND conrelid = 'plays'::regclass
    ) THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_yardline_origin_check
            CHECK (yardline_origin IN ('unset', 'manual', 'auto', 'source'));
    END IF;
END
$$;
