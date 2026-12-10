-- Organization-scoped alternate team identities.
-- A nickname, mascot, abbreviation, or provider label resolves to one canonical team.
CREATE TABLE IF NOT EXISTS team_identity_aliases (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    alias_type VARCHAR(24) NOT NULL DEFAULT 'nickname',
    alias_value TEXT NOT NULL,
    normalized_value TEXT NOT NULL,
    verification_status VARCHAR(24) NOT NULL DEFAULT 'verified',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT team_identity_alias_type_check
        CHECK (alias_type IN ('name', 'abbreviation', 'nickname', 'mascot', 'external_id')),
    CONSTRAINT team_identity_alias_status_check
        CHECK (verification_status IN ('pending', 'verified', 'rejected')),
    CONSTRAINT team_identity_alias_org_value_key
        UNIQUE (organization_id, normalized_value)
);

CREATE INDEX IF NOT EXISTS idx_team_identity_alias_team
    ON team_identity_aliases (organization_id, team_id);

-- UAPB and Golden Lions are alternate names for the same program, not two teams.
-- Seed these aliases only for organizations that already have a matching team.
WITH matching_uapb_teams AS (
    SELECT
        t.organization_id,
        t.id,
        COUNT(*) OVER (PARTITION BY t.organization_id) AS matching_team_count
    FROM teams t
    WHERE REGEXP_REPLACE(LOWER(COALESCE(t.name, '')), '[^a-z0-9]', '', 'g')
              IN ('uapb', 'universityofarkansasatpinebluff', 'goldenlions')
       OR REGEXP_REPLACE(LOWER(COALESCE(t.abbreviation, '')), '[^a-z0-9]', '', 'g') = 'uapb'
)
INSERT INTO team_identity_aliases (
    organization_id, team_id, alias_type, alias_value, normalized_value
)
SELECT t.organization_id, t.id, seed.alias_type, seed.alias_value, seed.normalized_value
FROM matching_uapb_teams t
CROSS JOIN (
    VALUES
        ('abbreviation', 'UAPB', 'uapb'),
        ('nickname', 'Golden Lions', 'goldenlions'),
        ('name', 'University of Arkansas at Pine Bluff', 'universityofarkansasatpinebluff')
) AS seed(alias_type, alias_value, normalized_value)
WHERE t.matching_team_count = 1
ON CONFLICT (organization_id, normalized_value) DO NOTHING;
