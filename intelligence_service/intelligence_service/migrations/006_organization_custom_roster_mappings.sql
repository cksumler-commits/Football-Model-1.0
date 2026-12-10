-- Migration 006: organization-scoped custom roster destinations for website mappings.
-- Existing standard mappings remain valid and are treated as shared mappings
-- unless an organization_id is assigned to them by a future administrative action.

ALTER TABLE website_field_mappings
    ADD COLUMN IF NOT EXISTS organization_id VARCHAR(128);

ALTER TABLE website_field_mappings
    ADD COLUMN IF NOT EXISTS custom_field_name VARCHAR(80);

ALTER TABLE website_field_mappings
    ALTER COLUMN concept_id DROP NOT NULL;

DROP INDEX IF EXISTS uq_website_field_mapping;

CREATE UNIQUE INDEX IF NOT EXISTS uq_website_field_mapping
    ON website_field_mappings (
        source_domain,
        (COALESCE(source_path, '')),
        normalized_label,
        context,
        (COALESCE(organization_id, ''))
    );

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'website_field_mapping_destination_check'
          AND conrelid = 'website_field_mappings'::regclass
    ) THEN
        ALTER TABLE website_field_mappings
            ADD CONSTRAINT website_field_mapping_destination_check
            CHECK (
                (
                    concept_id IS NOT NULL
                    AND custom_field_name IS NULL
                )
                OR
                (
                    concept_id IS NULL
                    AND custom_field_name IS NOT NULL
                    AND length(btrim(custom_field_name)) > 0
                    AND organization_id IS NOT NULL
                )
            );
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_website_field_mappings_org_lookup
    ON website_field_mappings (
        organization_id,
        source_domain,
        normalized_label,
        context,
        status
    );
