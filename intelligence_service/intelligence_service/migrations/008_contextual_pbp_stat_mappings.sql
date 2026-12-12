-- Migration 008: reusable PBP stat mappings with strict source context.
-- These mappings are organization-scoped and match only the exact provider,
-- extraction mode, page path, player/team scope, and stat group that were reviewed.

CREATE TABLE IF NOT EXISTS pbp_stat_mappings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id VARCHAR(128) NOT NULL,
    source_domain VARCHAR(255) NOT NULL,
    source_path VARCHAR(1000) NOT NULL,
    source_label VARCHAR(150) NOT NULL,
    normalized_label VARCHAR(150) NOT NULL,
    provider_family VARCHAR(80) NOT NULL,
    extraction_mode VARCHAR(100) NOT NULL,
    stat_scope VARCHAR(20) NOT NULL
        CHECK (stat_scope IN ('player', 'team')),
    stat_group VARCHAR(40) NOT NULL
        CHECK (stat_group IN (
            'passing', 'rushing', 'receiving', 'defense',
            'punting', 'kick_returns', 'punt_returns', 'kicking', 'scoring'
        )),
    stat_code VARCHAR(100) NOT NULL
        CHECK (stat_code ~ '^[a-z][a-z0-9_]{1,99}$'),
    status VARCHAR(20) NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (
        organization_id, source_domain, source_path, normalized_label,
        provider_family, extraction_mode, stat_scope, stat_group
    )
);

CREATE INDEX IF NOT EXISTS idx_pbp_stat_mappings_context_lookup
    ON pbp_stat_mappings (
        organization_id, source_domain, source_path, normalized_label,
        provider_family, extraction_mode, stat_scope, stat_group, status
    );
