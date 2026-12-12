-- Migration 009: include table-header shape in reusable PBP stat mapping scope.
-- This prevents a mapping learned from one table layout from leaking into a
-- different table that happens to reuse the same short source label.

ALTER TABLE pbp_stat_mappings
    ADD COLUMN IF NOT EXISTS header_signature VARCHAR(500) NOT NULL DEFAULT '';

DO $$
DECLARE
    unique_constraint_name TEXT;
BEGIN
    SELECT conname
      INTO unique_constraint_name
    FROM pg_constraint
    WHERE conrelid = 'pbp_stat_mappings'::regclass
      AND contype = 'u'
    ORDER BY conname
    LIMIT 1;

    IF unique_constraint_name IS NOT NULL THEN
        EXECUTE format(
            'ALTER TABLE pbp_stat_mappings DROP CONSTRAINT %I',
            unique_constraint_name
        );
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_pbp_stat_mappings_context
    ON pbp_stat_mappings (
        organization_id, source_domain, source_path, normalized_label,
        provider_family, extraction_mode, stat_scope, stat_group,
        header_signature
    );

DROP INDEX IF EXISTS idx_pbp_stat_mappings_context_lookup;

CREATE INDEX idx_pbp_stat_mappings_context_lookup
    ON pbp_stat_mappings (
        organization_id, source_domain, source_path, normalized_label,
        provider_family, extraction_mode, stat_scope, stat_group,
        header_signature, status
    );
