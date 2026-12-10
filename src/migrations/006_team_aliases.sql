-- Organization-scoped aliases for canonical team records.
CREATE UNIQUE INDEX IF NOT EXISTS idx_teams_id_organization_unique
    ON teams (id, organization_id);

CREATE TABLE IF NOT EXISTS team_aliases (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL,
    alias TEXT NOT NULL CHECK (BTRIM(alias) <> ''),
    alias_key TEXT NOT NULL CHECK (alias_key <> ''),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT team_aliases_team_org_fk
        FOREIGN KEY (team_id, organization_id)
        REFERENCES teams (id, organization_id)
        ON DELETE CASCADE,
    CONSTRAINT team_aliases_org_alias_key_uq
        UNIQUE (organization_id, alias_key)
);

CREATE INDEX IF NOT EXISTS idx_team_aliases_team
    ON team_aliases (organization_id, team_id);
