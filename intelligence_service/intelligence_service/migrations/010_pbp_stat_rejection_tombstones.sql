-- Migration 010: persist contextual PBP stat rejections even when no mapping existed.
-- An inactive row with a NULL stat_code is a negative mapping (do not auto-map
-- this exact organization/source/provider/layout/scope/group/header context).

ALTER TABLE pbp_stat_mappings
    ALTER COLUMN stat_code DROP NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'pbp_stat_mappings'::regclass
          AND conname = 'ck_pbp_stat_mapping_code_required_when_active'
    ) THEN
        ALTER TABLE pbp_stat_mappings
            ADD CONSTRAINT ck_pbp_stat_mapping_code_required_when_active
            CHECK (status <> 'active' OR stat_code IS NOT NULL);
    END IF;
END $$;
