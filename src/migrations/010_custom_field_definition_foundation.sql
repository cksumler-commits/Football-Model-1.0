-- Establish organization-scoped custom-field definitions before any UI opens.
-- Existing roster values and field IDs remain intact; this migration only
-- expands the definition metadata used by the roster importer today.
CREATE TABLE IF NOT EXISTS organization_roster_custom_fields (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    field_key TEXT NOT NULL,
    display_name TEXT NOT NULL,
    data_type TEXT NOT NULL DEFAULT 'text',
    applies_to TEXT NOT NULL DEFAULT 'both',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (organization_id, field_key)
);

ALTER TABLE organization_roster_custom_fields
    ADD COLUMN IF NOT EXISTS description TEXT,
    ADD COLUMN IF NOT EXISTS is_required BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS default_value TEXT,
    ADD COLUMN IF NOT EXISTS options JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS section_name TEXT NOT NULL DEFAULT 'General',
    ADD COLUMN IF NOT EXISTS display_order INTEGER NOT NULL DEFAULT 0;

-- Normalize known legacy aliases without collapsing long text, integer, or
-- decimal into a less-specific type.
UPDATE organization_roster_custom_fields
SET data_type = CASE
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('long_text', 'memo', 'textarea') THEN 'long_text'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('integer', 'int', 'whole_number') THEN 'integer'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('decimal', 'numeric', 'float', 'double', 'real') THEN 'decimal'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('number') THEN 'number'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('boolean', 'bool', 'yes_no', 'yes/no', 'checkbox') THEN 'boolean'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('dropdown', 'choice', 'select', 'single_select') THEN 'dropdown'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('multi_select', 'multiselect', 'multi', 'multiple',
             'multiple_values', 'tags') THEN 'multi_select'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('date', 'calendar') THEN 'date'
    WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
         IN ('url', 'link', 'uri') THEN 'url'
    ELSE 'text'
END
WHERE data_type IS NULL
   OR LOWER(REPLACE(BTRIM(data_type), '-', '_')) NOT IN (
       'text', 'string', 'str', 'varchar', 'char',
       'long_text', 'memo', 'textarea',
       'number', 'integer', 'int', 'whole_number',
       'decimal', 'numeric', 'float', 'double', 'real',
       'boolean', 'bool', 'yes_no', 'yes/no', 'checkbox',
       'dropdown', 'choice', 'select', 'single_select',
       'multi_select', 'multiselect', 'multi', 'multiple',
       'multiple_values', 'tags', 'date', 'calendar',
       'url', 'link', 'uri'
   );

ALTER TABLE organization_roster_custom_fields
    DROP CONSTRAINT IF EXISTS organization_roster_custom_fields_options_array_check;
ALTER TABLE organization_roster_custom_fields
    ADD CONSTRAINT organization_roster_custom_fields_options_array_check
    CHECK (jsonb_typeof(options) = 'array') NOT VALID;
ALTER TABLE organization_roster_custom_fields
    VALIDATE CONSTRAINT organization_roster_custom_fields_options_array_check;

ALTER TABLE organization_roster_custom_fields
    DROP CONSTRAINT IF EXISTS organization_roster_custom_fields_display_order_check;
ALTER TABLE organization_roster_custom_fields
    ADD CONSTRAINT organization_roster_custom_fields_display_order_check
    CHECK (display_order >= 0) NOT VALID;
ALTER TABLE organization_roster_custom_fields
    VALIDATE CONSTRAINT organization_roster_custom_fields_display_order_check;

CREATE INDEX IF NOT EXISTS idx_organization_custom_fields_scope_active
    ON organization_roster_custom_fields (
        organization_id, applies_to, is_active, display_order, display_name
    );
