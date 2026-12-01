-- Migration 003: Upgrade pre-existing candidate tables to the current API contract.
--
-- Migration 002 creates these tables on fresh databases. Some development
-- databases may already contain earlier hand-created versions, in which case
-- CREATE TABLE IF NOT EXISTS cannot add the columns required by the API.

ALTER TABLE knowledge_candidates
    ADD COLUMN IF NOT EXISTS candidate_type VARCHAR(30) NOT NULL DEFAULT 'alias',
    ADD COLUMN IF NOT EXISTS proposed_alias VARCHAR(150),
    ADD COLUMN IF NOT EXISTS normalized_alias VARCHAR(150),
    ADD COLUMN IF NOT EXISTS proposed_knowledge_key VARCHAR(100),
    ADD COLUMN IF NOT EXISTS proposed_display_name VARCHAR(150),
    ADD COLUMN IF NOT EXISTS proposed_category VARCHAR(50),
    ADD COLUMN IF NOT EXISTS proposed_description TEXT,
    ADD COLUMN IF NOT EXISTS context VARCHAR(100),
    ADD COLUMN IF NOT EXISTS status VARCHAR(30) NOT NULL DEFAULT 'pending_review',
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- Fail clearly rather than silently allowing the API's ON CONFLICT target
-- to become invalid because historical duplicate candidates exist.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM knowledge_candidates
        WHERE normalized_alias IS NOT NULL
        GROUP BY normalized_alias, COALESCE(context, '')
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION
            'Duplicate knowledge_candidates exist for normalized_alias/context. '
            'Resolve duplicates before applying migration 003.';
    END IF;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_candidates_alias_context
    ON knowledge_candidates(normalized_alias, (COALESCE(context, '')));

CREATE INDEX IF NOT EXISTS idx_knowledge_candidates_status_created
    ON knowledge_candidates(status, created_at, id);

CREATE INDEX IF NOT EXISTS idx_knowledge_candidates_type_status
    ON knowledge_candidates(candidate_type, status);


ALTER TABLE knowledge_candidate_evidence
    ADD COLUMN IF NOT EXISTS candidate_id BIGINT,
    ADD COLUMN IF NOT EXISTS batch_id UUID,
    ADD COLUMN IF NOT EXISTS source_domain VARCHAR(255),
    ADD COLUMN IF NOT EXISTS occurrence_count INTEGER NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM knowledge_candidate_evidence
        WHERE candidate_id IS NULL OR batch_id IS NULL
    ) THEN
        RAISE EXCEPTION
            'knowledge_candidate_evidence contains rows without candidate_id or batch_id. '
            'Backfill these values before applying migration 003.';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM knowledge_candidate_evidence
        GROUP BY candidate_id, batch_id
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION
            'Duplicate candidate/batch evidence rows exist. Resolve them before migration 003.';
    END IF;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_candidate_evidence_batch
    ON knowledge_candidate_evidence(candidate_id, batch_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_candidate_evidence_batch
    ON knowledge_candidate_evidence(batch_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_candidate_evidence_domain
    ON knowledge_candidate_evidence(source_domain);
