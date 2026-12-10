-- Normalize legacy roster custom-field type labels to the supported application types.
-- The roster custom-field table is lazily created by the roster workspace, so
-- skip this update on a brand-new database until that table exists.
DO $$
BEGIN
    IF to_regclass('organization_roster_custom_fields') IS NOT NULL THEN
        UPDATE organization_roster_custom_fields
        SET data_type = CASE
            WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
                 IN ('text', 'string', 'str', 'varchar', 'char', 'memo', 'long_text')
                THEN 'text'
            WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
                 IN ('number', 'numeric', 'int', 'integer', 'float', 'decimal', 'double', 'real')
                THEN 'number'
            WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
                 IN ('boolean', 'bool', 'yes_no', 'yes/no', 'checkbox')
                THEN 'boolean'
            WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
                 IN ('dropdown', 'choice', 'select', 'single_select')
                THEN 'dropdown'
            WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
                 IN ('multi_select', 'multiselect', 'multi', 'multiple', 'multiple_values', 'tags')
                THEN 'multi_select'
            WHEN LOWER(REPLACE(BTRIM(COALESCE(data_type, 'text')), '-', '_'))
                 IN ('url', 'link', 'uri')
                THEN 'url'
            ELSE 'text'
        END,
        updated_at = CURRENT_TIMESTAMP
        WHERE data_type IS NULL
           OR LOWER(REPLACE(BTRIM(data_type), '-', '_')) NOT IN (
               'text', 'string', 'str', 'varchar', 'char', 'memo', 'long_text',
               'number', 'numeric', 'int', 'integer', 'float', 'decimal', 'double', 'real',
               'boolean', 'bool', 'yes_no', 'yes/no', 'checkbox',
               'dropdown', 'choice', 'select', 'single_select',
               'multi_select', 'multiselect', 'multi', 'multiple', 'multiple_values', 'tags',
               'url', 'link', 'uri'
           );
    END IF;
END;
$$;
