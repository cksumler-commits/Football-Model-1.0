-- Additive desktop football intelligence schema.
-- Existing game location text and historical records are intentionally untouched.

ALTER TABLE games
    ADD COLUMN IF NOT EXISTS home_team_id INTEGER,
    ADD COLUMN IF NOT EXISTS away_team_id INTEGER,
    ADD COLUMN IF NOT EXISTS venue TEXT;

ALTER TABLE organizations
    ADD COLUMN IF NOT EXISTS main_team_id INTEGER,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE plays
    ADD COLUMN IF NOT EXISTS event_type VARCHAR(32),
    ADD COLUMN IF NOT EXISTS possession_team_id INTEGER;

ALTER TABLE players
    ADD COLUMN IF NOT EXISTS needs_identity_review BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS identity_review_notes TEXT;

ALTER TABLE games
    ADD CONSTRAINT games_home_team_id_fkey
        FOREIGN KEY (home_team_id) REFERENCES teams(id);
ALTER TABLE games
    ADD CONSTRAINT games_away_team_id_fkey
        FOREIGN KEY (away_team_id) REFERENCES teams(id);
ALTER TABLE organizations
    ADD CONSTRAINT organizations_main_team_id_fkey
        FOREIGN KEY (main_team_id) REFERENCES teams(id) ON DELETE SET NULL;
ALTER TABLE plays
    ADD CONSTRAINT plays_possession_team_id_fkey
        FOREIGN KEY (possession_team_id) REFERENCES teams(id);



-- Membership is historical state, not account existence. Removed users remain accounts.
-- Older application databases used org_members(org_id, user_id).
-- Normalize that legacy name before applying the current membership model.
DO $compat$
BEGIN
    IF to_regclass('organization_members') IS NULL
       AND to_regclass('org_members') IS NOT NULL THEN
        ALTER TABLE org_members RENAME TO organization_members;
    END IF;

    IF to_regclass('organization_members') IS NOT NULL
       AND EXISTS (
           SELECT 1
           FROM information_schema.columns
           WHERE table_schema = current_schema()
             AND table_name = 'organization_members'
             AND column_name = 'org_id'
       )
       AND NOT EXISTS (
           SELECT 1
           FROM information_schema.columns
           WHERE table_schema = current_schema()
             AND table_name = 'organization_members'
             AND column_name = 'organization_id'
       ) THEN
        ALTER TABLE organization_members
            RENAME COLUMN org_id TO organization_id;
    END IF;
END
$compat$;

ALTER TABLE organization_members
    ADD COLUMN IF NOT EXISTS membership_status VARCHAR(20) NOT NULL DEFAULT 'active',
    ADD COLUMN IF NOT EXISTS joined_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ADD COLUMN IF NOT EXISTS ended_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS status_notes TEXT;

ALTER TABLE organization_members
    DROP CONSTRAINT IF EXISTS organization_members_user_id_key;
ALTER TABLE organization_members
    DROP CONSTRAINT IF EXISTS org_members_user_id_key;
DROP INDEX IF EXISTS organization_members_user_id_key;
DROP INDEX IF EXISTS org_members_user_id_key;

ALTER TABLE organization_members
    ADD CONSTRAINT organization_members_membership_status_check
    CHECK (membership_status IN ('active', 'removed', 'suspended'));

CREATE UNIQUE INDEX IF NOT EXISTS uq_organization_members_one_active_user
    ON organization_members (user_id)
    WHERE membership_status = 'active';

CREATE TABLE IF NOT EXISTS organization_membership_events (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES app_users(id),
    actor_user_id INTEGER REFERENCES app_users(id),
    event_type VARCHAR(32) NOT NULL,
    previous_role VARCHAR(32),
    new_role VARCHAR(32),
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT organization_membership_events_type_check
        CHECK (event_type IN (
            'joined', 'reinstated', 'removed', 'suspended',
            'reactivated', 'role_changed', 'owner_transferred'
        ))
);

CREATE INDEX IF NOT EXISTS idx_organization_membership_events_history
    ON organization_membership_events (organization_id, user_id, created_at);

CREATE TABLE IF NOT EXISTS game_player_participation (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES teams(id),
    player_id INTEGER NOT NULL REFERENCES players(id),
    roster_membership_id BIGINT,
    participation_status VARCHAR(32) NOT NULL DEFAULT 'unknown',
    is_starter BOOLEAN NOT NULL DEFAULT FALSE,
    jersey_number_snapshot VARCHAR(20),
    position_snapshot VARCHAR(80),
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT game_player_participation_status_check
        CHECK (participation_status IN (
            'unknown', 'active', 'inactive', 'played', 'did_not_play',
            'injured', 'suspended'
        )),
    CONSTRAINT game_player_participation_game_player_key
        UNIQUE (organization_id, game_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_game_player_participation_game_team
    ON game_player_participation (organization_id, game_id, team_id);
CREATE INDEX IF NOT EXISTS idx_game_player_participation_player
    ON game_player_participation (organization_id, player_id, game_id);

CREATE TABLE IF NOT EXISTS player_identity_aliases (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    alias_type VARCHAR(24) NOT NULL,
    alias_value TEXT NOT NULL,
    normalized_value TEXT NOT NULL,
    data_source_id BIGINT,
    import_batch_id BIGINT,
    source_record_id BIGINT,
    verification_status VARCHAR(24) NOT NULL DEFAULT 'pending',
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT player_identity_alias_type_check
        CHECK (alias_type IN ('name', 'external_id')),
    CONSTRAINT player_identity_alias_status_check
        CHECK (verification_status IN ('pending', 'verified', 'rejected'))
);

CREATE INDEX IF NOT EXISTS idx_player_identity_alias_lookup
    ON player_identity_aliases
       (organization_id, alias_type, normalized_value, verification_status);
CREATE INDEX IF NOT EXISTS idx_player_identity_alias_player
    ON player_identity_aliases (organization_id, player_id);

CREATE TABLE IF NOT EXISTS stat_definitions (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER REFERENCES organizations(id) ON DELETE CASCADE,
    stat_code VARCHAR(64) NOT NULL,
    stat_name VARCHAR(120) NOT NULL,
    category VARCHAR(80) NOT NULL,
    scope VARCHAR(16) NOT NULL,
    unit VARCHAR(40) NOT NULL DEFAULT 'count',
    aggregation_method VARCHAR(24) NOT NULL DEFAULT 'sum',
    is_derived BOOLEAN NOT NULL DEFAULT FALSE,
    display_order INTEGER NOT NULL DEFAULT 0,
    description TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT stat_definitions_scope_check
        CHECK (scope IN ('player', 'team')),
    CONSTRAINT stat_definitions_aggregation_check
        CHECK (aggregation_method IN (
            'sum', 'max', 'min', 'average', 'ratio', 'weighted'
        ))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_stat_definitions_global_code
    ON stat_definitions (stat_code)
    WHERE organization_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_stat_definitions_org_code
    ON stat_definitions (organization_id, stat_code)
    WHERE organization_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_stat_definitions_org_scope
    ON stat_definitions (organization_id, scope, is_active, display_order);

CREATE TABLE IF NOT EXISTS play_participants (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    play_id INTEGER NOT NULL REFERENCES plays(id) ON DELETE CASCADE,
    game_player_participation_id BIGINT NOT NULL
        REFERENCES game_player_participation(id) ON DELETE CASCADE,
    participation_role VARCHAR(64) NOT NULL,
    side_of_ball VARCHAR(24) NOT NULL DEFAULT 'unknown',
    data_origin VARCHAR(32) NOT NULL DEFAULT 'manual',
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT play_participants_side_check
        CHECK (side_of_ball IN ('offense', 'defense', 'special_teams', 'unknown')),
    CONSTRAINT play_participants_origin_check
        CHECK (data_origin IN ('manual', 'play_by_play_import', 'coach_adjusted')),
    CONSTRAINT play_participants_play_player_role_key
        UNIQUE (play_id, game_player_participation_id, participation_role)
);

ALTER TABLE play_participants
    ADD COLUMN IF NOT EXISTS data_origin VARCHAR(32) NOT NULL DEFAULT 'manual';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'play_participants_origin_check'
          AND conrelid = 'play_participants'::regclass
    ) THEN
        ALTER TABLE play_participants
            ADD CONSTRAINT play_participants_origin_check
            CHECK (data_origin IN (
                'manual', 'play_by_play_import', 'coach_adjusted'
            ));
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_play_participants_game
    ON play_participants (organization_id, game_id, play_id);

CREATE TABLE IF NOT EXISTS player_stat_credits (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    game_player_participation_id BIGINT NOT NULL
        REFERENCES game_player_participation(id) ON DELETE CASCADE,
    play_id INTEGER REFERENCES plays(id) ON DELETE CASCADE,
    stat_definition_id BIGINT NOT NULL REFERENCES stat_definitions(id),
    stat_value NUMERIC(14, 3) NOT NULL,
    data_origin VARCHAR(32) NOT NULL DEFAULT 'manual',
    record_status VARCHAR(24) NOT NULL DEFAULT 'accepted',
    created_by_user_id INTEGER,
    source_record_id BIGINT,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT player_stat_credits_origin_check
        CHECK (data_origin IN (
            'manual', 'manual_entry', 'coach_entered', 'coach_adjusted',
            'coach', 'user_entered', 'official_box_score',
            'play_by_play_import', 'calculated', 'system'
        )),
    CONSTRAINT player_stat_credits_status_check
        CHECK (record_status IN ('accepted', 'pending', 'rejected', 'superseded'))
);

CREATE INDEX IF NOT EXISTS idx_player_stat_credits_game
    ON player_stat_credits (organization_id, game_id, stat_definition_id);
CREATE INDEX IF NOT EXISTS idx_player_stat_credits_participation
    ON player_stat_credits (organization_id, game_player_participation_id);
CREATE INDEX IF NOT EXISTS idx_player_stat_credits_play
    ON player_stat_credits (organization_id, play_id)
    WHERE play_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS team_game_stat_records (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES teams(id),
    stat_definition_id BIGINT NOT NULL REFERENCES stat_definitions(id),
    stat_value NUMERIC(14, 3) NOT NULL,
    data_origin VARCHAR(32) NOT NULL DEFAULT 'manual',
    record_status VARCHAR(24) NOT NULL DEFAULT 'accepted',
    created_by_user_id INTEGER,
    source_record_id BIGINT,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT team_game_stat_records_origin_check
        CHECK (data_origin IN (
            'manual', 'manual_entry', 'coach_entered', 'coach_adjusted',
            'coach', 'user_entered', 'official_box_score',
            'play_by_play_import', 'calculated', 'system'
        )),
    CONSTRAINT team_game_stat_records_status_check
        CHECK (record_status IN ('accepted', 'pending', 'rejected', 'superseded'))
);

CREATE INDEX IF NOT EXISTS idx_team_game_stat_records_game
    ON team_game_stat_records (organization_id, game_id, team_id, stat_definition_id);

CREATE TABLE IF NOT EXISTS play_import_batches (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    source_type VARCHAR(24) NOT NULL,
    source_reference TEXT,
    source_url TEXT,
    source_file_name TEXT,
    import_status VARCHAR(32) NOT NULL DEFAULT 'staged',
    source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_by_user_id INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMPTZ,
    CONSTRAINT play_import_batches_source_check
        CHECK (source_type IN ('website', 'clipboard', 'pdf', 'manual', 'other')),
    CONSTRAINT play_import_batches_status_check
        CHECK (import_status IN (
            'staged', 'parsed', 'reconciliation_required', 'accepted',
            'rejected', 'failed'
        ))
);

CREATE TABLE IF NOT EXISTS play_import_source_records (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    import_batch_id BIGINT NOT NULL
        REFERENCES play_import_batches(id) ON DELETE CASCADE,
    source_sequence INTEGER NOT NULL,
    source_record_key TEXT,
    source_text TEXT NOT NULL,
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    normalized_event_type VARCHAR(32) NOT NULL DEFAULT 'unknown',
    normalized_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_fingerprint VARCHAR(64),
    record_status VARCHAR(24) NOT NULL DEFAULT 'pending',
    matched_play_id INTEGER REFERENCES plays(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT play_import_source_records_status_check
        CHECK (record_status IN (
            'pending', 'matched', 'inserted', 'ignored', 'rejected', 'conflict'
        )),
    CONSTRAINT play_import_source_records_batch_sequence_key
        UNIQUE (import_batch_id, source_sequence)
);

CREATE INDEX IF NOT EXISTS idx_play_import_source_records_batch_status
    ON play_import_source_records (import_batch_id, record_status);

CREATE TABLE IF NOT EXISTS play_import_participant_candidates (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    source_record_id BIGINT NOT NULL
        REFERENCES play_import_source_records(id) ON DELETE CASCADE,
    play_id INTEGER REFERENCES plays(id) ON DELETE CASCADE,
    source_jersey_number VARCHAR(12),
    source_player_name TEXT NOT NULL,
    participant_yards NUMERIC(10, 2),
    role_guess VARCHAR(64),
    side_of_ball VARCHAR(24) NOT NULL DEFAULT 'unknown',
    match_status VARCHAR(24) NOT NULL DEFAULT 'unmatched',
    confidence NUMERIC(5, 4) NOT NULL DEFAULT 0,
    game_player_participation_id BIGINT
        REFERENCES game_player_participation(id) ON DELETE SET NULL,
    player_id INTEGER REFERENCES players(id) ON DELETE SET NULL,
    team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
    reviewer_user_id INTEGER,
    reviewed_at TIMESTAMPTZ,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT play_import_participant_side_check
        CHECK (side_of_ball IN ('offense', 'defense', 'special_teams', 'unknown')),
    CONSTRAINT play_import_participant_match_check
        CHECK (match_status IN ('matched', 'ambiguous', 'unmatched', 'confirmed', 'rejected')),
    CONSTRAINT play_import_participant_confidence_check
        CHECK (confidence >= 0 AND confidence <= 1)
);

CREATE INDEX IF NOT EXISTS idx_play_import_participants_source
    ON play_import_participant_candidates (organization_id, source_record_id);
CREATE INDEX IF NOT EXISTS idx_play_import_participants_review
    ON play_import_participant_candidates (organization_id, match_status);

CREATE TABLE IF NOT EXISTS play_import_record_play_links (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    source_record_id BIGINT NOT NULL
        REFERENCES play_import_source_records(id) ON DELETE CASCADE,
    play_id INTEGER NOT NULL REFERENCES plays(id) ON DELETE CASCADE,
    relationship_type VARCHAR(24) NOT NULL DEFAULT 'matched',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT play_import_record_play_links_relationship_check
        CHECK (relationship_type IN ('matched', 'split', 'combined')),
    CONSTRAINT play_import_record_play_links_unique
        UNIQUE (source_record_id, play_id)
);

CREATE TABLE IF NOT EXISTS play_import_reconciliations (
    id BIGSERIAL PRIMARY KEY,
    organization_id INTEGER NOT NULL REFERENCES organizations(id),
    import_batch_id BIGINT NOT NULL
        REFERENCES play_import_batches(id) ON DELETE CASCADE,
    source_record_id BIGINT
        REFERENCES play_import_source_records(id) ON DELETE CASCADE,
    existing_play_id INTEGER REFERENCES plays(id) ON DELETE SET NULL,
    proposed_action VARCHAR(24) NOT NULL,
    conflict_type VARCHAR(40),
    decision_status VARCHAR(24) NOT NULL DEFAULT 'pending',
    before_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    proposed_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    reviewer_user_id INTEGER,
    reviewed_at TIMESTAMPTZ,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT play_import_reconciliations_action_check
        CHECK (proposed_action IN (
            'insert', 'update', 'ignore', 'split', 'combine', 'unmatched'
        )),
    CONSTRAINT play_import_reconciliations_status_check
        CHECK (decision_status IN ('pending', 'accepted', 'rejected', 'corrected'))
);

CREATE INDEX IF NOT EXISTS idx_play_import_reconciliations_pending
    ON play_import_reconciliations (organization_id, import_batch_id, decision_status);
