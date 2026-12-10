CREATE TABLE knowledge_concepts (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    knowledge_key VARCHAR(100) NOT NULL UNIQUE,

    display_name VARCHAR(150) NOT NULL,

    category VARCHAR(50) NOT NULL,

    description TEXT,

    status VARCHAR(30) NOT NULL DEFAULT 'active',

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT valid_concept_status
        CHECK (status IN ('active', 'historical', 'inactive'))
);


CREATE TABLE knowledge_aliases (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    concept_id BIGINT NOT NULL
        REFERENCES knowledge_concepts(id),

    alias VARCHAR(150) NOT NULL,

    normalized_alias VARCHAR(150) NOT NULL,

    context VARCHAR(100),

    status VARCHAR(30) NOT NULL DEFAULT 'active',

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT valid_alias_status
        CHECK (status IN ('active', 'historical', 'inactive'))
);


CREATE INDEX idx_knowledge_aliases_normalized
    ON knowledge_aliases(normalized_alias);


CREATE INDEX idx_knowledge_aliases_concept
    ON knowledge_aliases(concept_id);