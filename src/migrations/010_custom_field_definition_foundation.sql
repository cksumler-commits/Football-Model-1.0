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
       'text', 'long_text', 'number', 'integer', 'decimal',
       'boolean', 'dropdown', 'multi_select', 'date', 'url'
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


-- Staff identity is organization-owned. It was previously created lazily by
-- the roster window; create it here so custom fields can reference it safely.
CREATE TABLE IF NOT EXISTS staff (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    full_name VARCHAR NOT NULL,
    first_name VARCHAR,
    last_name VARCHAR,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS roster_staff_memberships (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    roster_id INTEGER NOT NULL REFERENCES team_rosters(id),
    staff_id BIGINT NOT NULL REFERENCES staff(id),
    role_title VARCHAR,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_at TIMESTAMPTZ,
    UNIQUE (organization_id, roster_id, staff_id)
);

CREATE INDEX IF NOT EXISTS idx_roster_staff_memberships_roster
    ON roster_staff_memberships (organization_id, roster_id, archived_at);

CREATE TABLE IF NOT EXISTS roster_membership_custom_field_values (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL,
    roster_id INTEGER NOT NULL,
    membership_id INTEGER NOT NULL REFERENCES roster_memberships(id),
    field_id BIGINT NOT NULL REFERENCES organization_roster_custom_fields(id),
    field_value TEXT,
    source_type TEXT,
    source_reference TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (membership_id, field_id)
);

CREATE TABLE IF NOT EXISTS roster_staff_custom_field_values (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL,
    roster_id INTEGER NOT NULL,
    staff_membership_id BIGINT NOT NULL REFERENCES roster_staff_memberships(id),
    field_id BIGINT NOT NULL REFERENCES organization_roster_custom_fields(id),
    field_value TEXT,
    source_type TEXT,
    source_reference TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (staff_membership_id, field_id)
);

-- Composite unique indexes let custom-value rows enforce tenant consistency
-- in both their entity reference and their field-definition reference.
CREATE UNIQUE INDEX IF NOT EXISTS uq_custom_fields_org_id
    ON organization_roster_custom_fields (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_players_org_id
    ON players (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_staff_org_id
    ON staff (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_teams_org_id
    ON teams (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_games_org_id
    ON games (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_plays_org_id
    ON plays (organization_id, id);

CREATE TABLE IF NOT EXISTS organization_player_custom_field_values (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL,
    field_id BIGINT NOT NULL,
    field_value TEXT,
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_reference TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (organization_id, player_id, field_id),
    FOREIGN KEY (organization_id, player_id)
        REFERENCES players (organization_id, id) ON DELETE CASCADE,
    FOREIGN KEY (organization_id, field_id)
        REFERENCES organization_roster_custom_fields (organization_id, id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS organization_staff_custom_field_values (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    staff_id BIGINT NOT NULL,
    field_id BIGINT NOT NULL,
    field_value TEXT,
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_reference TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (organization_id, staff_id, field_id),
    FOREIGN KEY (organization_id, staff_id)
        REFERENCES staff (organization_id, id) ON DELETE CASCADE,
    FOREIGN KEY (organization_id, field_id)
        REFERENCES organization_roster_custom_fields (organization_id, id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS organization_team_custom_field_values (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL,
    field_id BIGINT NOT NULL,
    field_value TEXT,
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_reference TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (organization_id, team_id, field_id),
    FOREIGN KEY (organization_id, team_id)
        REFERENCES teams (organization_id, id) ON DELETE CASCADE,
    FOREIGN KEY (organization_id, field_id)
        REFERENCES organization_roster_custom_fields (organization_id, id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS organization_game_custom_field_values (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    game_id INTEGER NOT NULL,
    field_id BIGINT NOT NULL,
    field_value TEXT,
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_reference TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (organization_id, game_id, field_id),
    FOREIGN KEY (organization_id, game_id)
        REFERENCES games (organization_id, id) ON DELETE CASCADE,
    FOREIGN KEY (organization_id, field_id)
        REFERENCES organization_roster_custom_fields (organization_id, id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS organization_play_custom_field_values (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    play_id INTEGER NOT NULL,
    field_id BIGINT NOT NULL,
    field_value TEXT,
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_reference TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (organization_id, play_id, field_id),
    FOREIGN KEY (organization_id, play_id)
        REFERENCES plays (organization_id, id) ON DELETE CASCADE,
    FOREIGN KEY (organization_id, field_id)
        REFERENCES organization_roster_custom_fields (organization_id, id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_player_custom_field_values_field
    ON organization_player_custom_field_values (organization_id, field_id, player_id);
CREATE INDEX IF NOT EXISTS idx_staff_custom_field_values_field
    ON organization_staff_custom_field_values (organization_id, field_id, staff_id);
CREATE INDEX IF NOT EXISTS idx_team_custom_field_values_field
    ON organization_team_custom_field_values (organization_id, field_id, team_id);
CREATE INDEX IF NOT EXISTS idx_game_custom_field_values_field
    ON organization_game_custom_field_values (organization_id, field_id, game_id);
CREATE INDEX IF NOT EXISTS idx_play_custom_field_values_field
    ON organization_play_custom_field_values (organization_id, field_id, play_id);
