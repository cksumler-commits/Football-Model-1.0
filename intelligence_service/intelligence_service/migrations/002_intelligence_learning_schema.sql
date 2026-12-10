-- Migration 002: Complete the shared intelligence review/evidence foundation.
--
-- Migration 001 creates knowledge_concepts and knowledge_aliases.
-- The current API already reads/writes knowledge_candidates and
-- knowledge_candidate_evidence; those tables and the matching conflict
-- index were missing from the original migration set.
--
-- This migration is additive. It preserves the existing API's column names
-- and adds the contextual observation and decision history needed by the
-- next intelligence-service implementation phase.
--
-- Apply after 001_initial_schema.sql.

CREATE TABLE IF NOT EXISTS knowledge_candidates (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    candidate_type VARCHAR(30) NOT NULL DEFAULT 'alias',

    -- Alias candidates use proposed_alias + normalized_alias.
    -- Concept candidates use proposed_display_name + proposed_category.
    proposed_alias VARCHAR(150),
    normalized_alias VARCHAR(150),

    proposed_knowledge_key VARCHAR(100),
    proposed_display_name VARCHAR(150),
    proposed_category VARCHAR(50),
    proposed_description TEXT,

    -- This is an interpretation context (for example, roster field),
    -- not a team or school scope.
    context VARCHAR(100),

    status VARCHAR(30) NOT NULL DEFAULT 'pending_review',

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT valid_knowledge_candidate_type
        CHECK (candidate_type IN ('alias', 'concept')),

    CONSTRAINT valid_knowledge_candidate_status
        CHECK (status IN ('pending_review', 'approved', 'rejected', 'superseded')),

    CONSTRAINT valid_knowledge_candidate_payload
        CHECK (
            (
                candidate_type = 'alias'
                AND proposed_alias IS NOT NULL
                AND normalized_alias IS NOT NULL
            )
            OR
            (
                candidate_type = 'concept'
                AND proposed_display_name IS NOT NULL
                AND proposed_category IS NOT NULL
            )
        )
);

-- Required by the existing API's ON CONFLICT target. The expression makes
-- NULL context behave consistently with an empty context for deduplication.
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_candidates_alias_context
    ON knowledge_candidates (
        normalized_alias,
        (COALESCE(context, ''))
    );

CREATE INDEX IF NOT EXISTS idx_knowledge_candidates_status_created
    ON knowledge_candidates(status, created_at, id);

CREATE INDEX IF NOT EXISTS idx_knowledge_candidates_type_status
    ON knowledge_candidates(candidate_type, status);


CREATE TABLE IF NOT EXISTS knowledge_candidate_evidence (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    candidate_id BIGINT NOT NULL
        REFERENCES knowledge_candidates(id) ON DELETE CASCADE,

    batch_id UUID NOT NULL,

    source_domain VARCHAR(255),

    occurrence_count INTEGER NOT NULL DEFAULT 1,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT positive_candidate_occurrence_count
        CHECK (occurrence_count >= 1),

    CONSTRAINT uq_knowledge_candidate_evidence_batch
        UNIQUE (candidate_id, batch_id)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_candidate_evidence_batch
    ON knowledge_candidate_evidence(batch_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_candidate_evidence_domain
    ON knowledge_candidate_evidence(source_domain);


-- Individual encounters preserve distinct contexts. Candidate evidence above
-- remains a batch-level summary for compatibility with the current API.
CREATE TABLE IF NOT EXISTS knowledge_observations (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    candidate_id BIGINT
        REFERENCES knowledge_candidates(id) ON DELETE SET NULL,

    batch_id UUID NOT NULL,

    source_label VARCHAR(150) NOT NULL,
    normalized_label VARCHAR(150) NOT NULL,

    source_url TEXT,
    source_domain VARCHAR(255),

    extraction_method VARCHAR(50),
    page_section TEXT,

    element_tag VARCHAR(50),
    element_classes TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],

    nearby_headers JSONB NOT NULL DEFAULT '[]'::JSONB,
    sample_values JSONB NOT NULL DEFAULT '[]'::JSONB,
    surrounding_record JSONB NOT NULL DEFAULT '{}'::JSONB,
    structural_context JSONB NOT NULL DEFAULT '{}'::JSONB,

    proposed_concept_id BIGINT
        REFERENCES knowledge_concepts(id) ON DELETE SET NULL,

    proposed_knowledge_key VARCHAR(100),

    interpretation_status VARCHAR(30) NOT NULL DEFAULT 'needs_review',

    observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT valid_observation_interpretation_status
        CHECK (
            interpretation_status IN (
                'needs_review',
                'auto_applied',
                'manually_mapped',
                'unmapped',
                'excluded'
            )
        ),

    CONSTRAINT observation_nearby_headers_array
        CHECK (jsonb_typeof(nearby_headers) = 'array'),

    CONSTRAINT observation_sample_values_array
        CHECK (jsonb_typeof(sample_values) = 'array'),

    CONSTRAINT observation_surrounding_record_object
        CHECK (jsonb_typeof(surrounding_record) = 'object'),

    CONSTRAINT observation_structural_context_object
        CHECK (jsonb_typeof(structural_context) = 'object')
);

CREATE INDEX IF NOT EXISTS idx_knowledge_observations_candidate
    ON knowledge_observations(candidate_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_observations_batch
    ON knowledge_observations(batch_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_observations_label
    ON knowledge_observations(normalized_label);

CREATE INDEX IF NOT EXISTS idx_knowledge_observations_status
    ON knowledge_observations(interpretation_status);


CREATE TABLE IF NOT EXISTS knowledge_evidence (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    observation_id BIGINT NOT NULL
        REFERENCES knowledge_observations(id) ON DELETE CASCADE,

    evidence_type VARCHAR(50) NOT NULL,

    evidence_text TEXT,
    evidence_data JSONB NOT NULL DEFAULT '{}'::JSONB,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT knowledge_evidence_data_object
        CHECK (jsonb_typeof(evidence_data) = 'object')
);

CREATE INDEX IF NOT EXISTS idx_knowledge_evidence_observation
    ON knowledge_evidence(observation_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_evidence_type
    ON knowledge_evidence(evidence_type);


-- Append-only decision history. A rejected mapping records the target concept
-- in selected_concept_id, so rejecting STAR -> Position does not blacklist
-- STAR for every other possible concept.
CREATE TABLE IF NOT EXISTS knowledge_decisions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    candidate_id BIGINT
        REFERENCES knowledge_candidates(id) ON DELETE SET NULL,

    observation_id BIGINT
        REFERENCES knowledge_observations(id) ON DELETE SET NULL,

    decision_type VARCHAR(40) NOT NULL,

    selected_concept_id BIGINT
        REFERENCES knowledge_concepts(id) ON DELETE SET NULL,

    actor_type VARCHAR(20) NOT NULL DEFAULT 'human',
    actor_label VARCHAR(150),

    reason TEXT,
    evidence_snapshot JSONB NOT NULL DEFAULT '{}'::JSONB,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT valid_knowledge_decision_type
        CHECK (
            decision_type IN (
                'alias_approved',
                'mapping_rejected',
                'mapping_corrected',
                'concept_approved',
                'candidate_rejected'
            )
        ),

    CONSTRAINT valid_knowledge_decision_actor
        CHECK (actor_type IN ('human', 'system')),

    CONSTRAINT knowledge_decision_has_subject
        CHECK (candidate_id IS NOT NULL OR observation_id IS NOT NULL),

    CONSTRAINT knowledge_decision_evidence_object
        CHECK (jsonb_typeof(evidence_snapshot) = 'object')
);

CREATE INDEX IF NOT EXISTS idx_knowledge_decisions_candidate
    ON knowledge_decisions(candidate_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_knowledge_decisions_observation
    ON knowledge_decisions(observation_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_knowledge_decisions_concept
    ON knowledge_decisions(selected_concept_id, created_at DESC);
