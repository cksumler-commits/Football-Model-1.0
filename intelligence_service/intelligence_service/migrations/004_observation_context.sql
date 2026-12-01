-- Migration 004: Persist the interpretation context on each observation.
--
-- Context is global semantic scope (for example, college_roster), not a
-- school/team identifier. It lets negative mapping decisions stay specific.

ALTER TABLE knowledge_observations
    ADD COLUMN IF NOT EXISTS context VARCHAR(100);

CREATE INDEX IF NOT EXISTS idx_knowledge_observations_context_label
    ON knowledge_observations(context, normalized_label);
