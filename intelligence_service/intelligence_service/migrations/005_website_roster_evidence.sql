-- Migration 005: Website-scoped roster mappings and immutable import evidence.
-- These records are separate from shared terminology observations/candidates.

CREATE TABLE IF NOT EXISTS website_field_mappings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_domain VARCHAR(255) NOT NULL,
    source_path TEXT,
    source_label VARCHAR(150) NOT NULL,
    normalized_label VARCHAR(150) NOT NULL,
    context VARCHAR(100) NOT NULL DEFAULT 'college_roster',
    concept_id BIGINT NOT NULL REFERENCES knowledge_concepts(id),
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT valid_website_mapping_status
        CHECK (status IN ('active', 'inactive'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_website_field_mapping
    ON website_field_mappings (
        source_domain, (COALESCE(source_path, '')), normalized_label, context
    );

CREATE INDEX IF NOT EXISTS idx_website_field_mappings_lookup
    ON website_field_mappings(source_domain, source_path, normalized_label, context, status);

CREATE TABLE IF NOT EXISTS roster_import_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id UUID,
    source_domain VARCHAR(255),
    source_url TEXT,
    record_type VARCHAR(30),
    context VARCHAR(100) NOT NULL DEFAULT 'college_roster',
    source_label TEXT NOT NULL,
    source_value TEXT,
    stage VARCHAR(80) NOT NULL,
    status VARCHAR(30) NOT NULL,
    reason TEXT,
    proposed_field VARCHAR(100),
    interpretation_status VARCHAR(30),
    interpretation_source VARCHAR(80),
    interpretation_explanation TEXT,
    evidence JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT valid_roster_import_event_status
        CHECK (status IN ('accepted', 'rejected', 'unresolved', 'ignored'))
);

CREATE INDEX IF NOT EXISTS idx_roster_import_events_batch
    ON roster_import_events(batch_id);
CREATE INDEX IF NOT EXISTS idx_roster_import_events_domain_status
    ON roster_import_events(source_domain, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_roster_import_events_label
    ON roster_import_events(source_label);

CREATE TABLE IF NOT EXISTS roster_import_decisions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id BIGINT NOT NULL REFERENCES roster_import_events(id),
    decision_type VARCHAR(40) NOT NULL,
    selected_field VARCHAR(100),
    scope VARCHAR(20) NOT NULL DEFAULT 'import',
    reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT valid_roster_import_decision_scope
        CHECK (scope IN ('import', 'website', 'page', 'global'))
);

CREATE INDEX IF NOT EXISTS idx_roster_import_decisions_event
    ON roster_import_decisions(event_id, created_at DESC);

-- Ensure every standard website roster destination has a canonical concept.
INSERT INTO knowledge_concepts (knowledge_key, display_name, category, description)
VALUES
    ('name', 'Player Name', 'roster', 'Full player name as displayed by the source.'),
    ('first_name', 'First Name', 'roster', 'Player first or given name.'),
    ('last_name', 'Last Name', 'roster', 'Player last or family name.'),
    ('jersey_number', 'Jersey Number', 'roster', 'Player uniform number.'),
    ('position', 'Position', 'roster', 'Player football position.'),
    ('height', 'Height', 'roster', 'Player listed height.'),
    ('weight', 'Weight', 'roster', 'Player listed weight.'),
    ('class_year', 'Class Year', 'roster', 'Academic or eligibility classification.'),
    ('experience', 'Experience', 'roster', 'College or playing experience.'),
    ('hometown', 'Hometown', 'roster', 'Player hometown.'),
    ('high_school', 'High School', 'roster', 'Player high school or prep school.'),
    ('previous_school', 'Previous School', 'roster', 'Prior college or school.'),
    ('major', 'Major', 'roster', 'Player academic major.'),
    ('transfer_status', 'Transfer Status', 'roster', 'Player transfer classification or status.'),
    ('social_links', 'Social Links', 'roster', 'Player social media links.'),
    ('staff_role', 'Staff Role', 'personnel', 'Staff job title or team role.'),
    ('record_type', 'Record Type', 'personnel', 'Whether the record is a player or staff member.')
ON CONFLICT (knowledge_key) DO NOTHING;

-- Evidence and decisions are append-only. Corrections create new decisions;
-- they never rewrite the original source observation.
CREATE OR REPLACE FUNCTION prevent_roster_import_history_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Roster import evidence and decisions are append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_roster_import_events_immutable
    ON roster_import_events;
CREATE TRIGGER trg_roster_import_events_immutable
    BEFORE UPDATE OR DELETE ON roster_import_events
    FOR EACH ROW EXECUTE FUNCTION prevent_roster_import_history_mutation();

DROP TRIGGER IF EXISTS trg_roster_import_decisions_immutable
    ON roster_import_decisions;
CREATE TRIGGER trg_roster_import_decisions_immutable
    BEFORE UPDATE OR DELETE ON roster_import_decisions
    FOR EACH ROW EXECUTE FUNCTION prevent_roster_import_history_mutation();
