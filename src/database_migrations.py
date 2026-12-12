"""Checksum-verified, transactional migrations for the desktop database."""

from hashlib import sha256
from pathlib import Path

from database import get_connection


MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATION_TABLE = "football_model_schema_migrations"

# Kept inline because this project explicitly avoids adding project files.
# The migration is versioned and checksummed exactly like the SQL-file history.
INLINE_MIGRATIONS = (
    (
        "009_play_action_model.inline",
        r"""
        CREATE TABLE IF NOT EXISTS play_actions (
            id BIGSERIAL PRIMARY KEY,
            organization_id INTEGER NOT NULL REFERENCES organizations(id),
            game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
            play_id INTEGER NOT NULL REFERENCES plays(id) ON DELETE CASCADE,
            source_record_id BIGINT REFERENCES play_import_source_records(id) ON DELETE SET NULL,
            action_sequence INTEGER NOT NULL CHECK (action_sequence > 0),
            action_type VARCHAR(64) NOT NULL,
            data_origin VARCHAR(32) NOT NULL DEFAULT 'play_by_play_import'
                CHECK (data_origin IN ('play_by_play_import', 'manual', 'coach_adjusted')),
            action_detail TEXT,
            yards NUMERIC(10, 2),
            field_position_before TEXT,
            field_position_after TEXT,
            possession_team_before_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
            possession_team_after_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
            possession_transition_reason VARCHAR(64),
            possession_transition_confidence NUMERIC(5, 4)
                CHECK (possession_transition_confidence IS NULL OR
                       possession_transition_confidence BETWEEN 0 AND 1),
            source_context_before TEXT,
            source_context_after TEXT,
            source_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT play_actions_play_sequence_uq
                UNIQUE (organization_id, play_id, action_sequence)
        );

        CREATE INDEX IF NOT EXISTS idx_play_actions_play_sequence
            ON play_actions (organization_id, game_id, play_id, action_sequence);

        CREATE TABLE IF NOT EXISTS play_action_participants (
            id BIGSERIAL PRIMARY KEY,
            organization_id INTEGER NOT NULL REFERENCES organizations(id),
            game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
            play_id INTEGER NOT NULL REFERENCES plays(id) ON DELETE CASCADE,
            action_id BIGINT NOT NULL REFERENCES play_actions(id) ON DELETE CASCADE,
            source_record_id BIGINT REFERENCES play_import_source_records(id) ON DELETE SET NULL,
            participant_candidate_id BIGINT
                REFERENCES play_import_participant_candidates(id) ON DELETE SET NULL,
            game_player_participation_id BIGINT
                REFERENCES game_player_participation(id) ON DELETE SET NULL,
            player_id INTEGER REFERENCES players(id) ON DELETE SET NULL,
            team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
            source_player_name TEXT NOT NULL DEFAULT '',
            source_jersey_number VARCHAR(12),
            participant_role VARCHAR(64),
            side_of_ball VARCHAR(24) NOT NULL DEFAULT 'unknown',
            match_status VARCHAR(24) NOT NULL DEFAULT 'unmatched',
            confidence NUMERIC(5, 4) NOT NULL DEFAULT 0
                CHECK (confidence BETWEEN 0 AND 1),
            notes TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT play_action_participants_side_check
                CHECK (side_of_ball IN ('offense', 'defense', 'special_teams', 'unknown')),
            CONSTRAINT play_action_participants_match_check
                CHECK (match_status IN ('matched', 'ambiguous', 'unmatched', 'confirmed', 'rejected')),
            CONSTRAINT play_action_participants_action_identity_uq
                UNIQUE (action_id, source_player_name, participant_role)
        );

        CREATE INDEX IF NOT EXISTS idx_play_action_participants_play
            ON play_action_participants (organization_id, game_id, play_id, action_id);
        CREATE INDEX IF NOT EXISTS idx_play_action_participants_player
            ON play_action_participants (organization_id, player_id)
            WHERE player_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_play_actions_source_record
            ON play_actions (organization_id, source_record_id)
            WHERE source_record_id IS NOT NULL;
        """
    ),
    (
        "010_source_document_archive.inline",
        r"""
        CREATE TABLE IF NOT EXISTS source_documents (
            id BIGSERIAL PRIMARY KEY,
            organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            source_type VARCHAR(24) NOT NULL,
            content_sha256 VARCHAR(64) NOT NULL,
            content_encoding VARCHAR(24) NOT NULL DEFAULT 'zlib',
            content_bytes BYTEA NOT NULL,
            original_size_bytes BIGINT NOT NULL CHECK (original_size_bytes >= 0),
            compressed_size_bytes BIGINT NOT NULL CHECK (compressed_size_bytes >= 0),
            source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            intelligence_status VARCHAR(24) NOT NULL DEFAULT 'pending'
                CHECK (intelligence_status IN ('pending', 'preserved', 'not_required')),
            imported_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMPTZ NOT NULL DEFAULT (CURRENT_TIMESTAMP + INTERVAL '1 year'),
            deleted_at TIMESTAMPTZ,
            CONSTRAINT source_documents_org_hash_uq
                UNIQUE (organization_id, content_sha256)
        );

        ALTER TABLE play_import_batches
            ADD COLUMN IF NOT EXISTS source_document_id BIGINT
            REFERENCES source_documents(id) ON DELETE SET NULL;

        ALTER TABLE play_import_source_records
            ADD COLUMN IF NOT EXISTS source_document_id BIGINT
            REFERENCES source_documents(id) ON DELETE SET NULL;

        ALTER TABLE play_import_source_records
            ADD COLUMN IF NOT EXISTS source_locator JSONB NOT NULL DEFAULT '{}'::jsonb;

        CREATE INDEX IF NOT EXISTS idx_source_documents_expiration
            ON source_documents (expires_at)
            WHERE deleted_at IS NULL;

        CREATE INDEX IF NOT EXISTS idx_play_import_source_records_document
            ON play_import_source_records (organization_id, source_document_id)
            WHERE source_document_id IS NOT NULL;

        CREATE INDEX IF NOT EXISTS idx_play_import_batches_source_document
            ON play_import_batches (organization_id, source_document_id)
            WHERE source_document_id IS NOT NULL;
        """
    ),

    (
        "011_source_reported_stat_observations.inline",
        r"""
        CREATE TABLE IF NOT EXISTS play_import_stat_observations (
            id BIGSERIAL PRIMARY KEY,
            organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
            import_batch_id BIGINT NOT NULL REFERENCES play_import_batches(id) ON DELETE CASCADE,
            source_document_id BIGINT REFERENCES source_documents(id) ON DELETE SET NULL,
            source_section_type VARCHAR(32) NOT NULL,
            stat_group VARCHAR(32),
            stat_scope VARCHAR(16) NOT NULL CHECK (stat_scope IN ('player', 'team', 'unknown')),
            source_table_index INTEGER,
            source_row_index INTEGER NOT NULL,
            source_record_id BIGINT REFERENCES play_import_source_records(id) ON DELETE SET NULL,
            source_team_label TEXT,
            team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
            source_player_name TEXT,
            source_jersey_number VARCHAR(12),
            player_id INTEGER REFERENCES players(id) ON DELETE SET NULL,
            game_player_participation_id BIGINT
                REFERENCES game_player_participation(id) ON DELETE SET NULL,
            source_stat_label TEXT NOT NULL,
            stat_code VARCHAR(64),
            stat_definition_id BIGINT REFERENCES stat_definitions(id) ON DELETE SET NULL,
            raw_value TEXT NOT NULL,
            numeric_value NUMERIC(14, 3),
            identity_status VARCHAR(20) NOT NULL DEFAULT 'unresolved'
                CHECK (identity_status IN (
                    'not_applicable', 'matched', 'ambiguous', 'unmatched', 'unresolved'
                )),
            mapping_status VARCHAR(20) NOT NULL DEFAULT 'unmapped'
                CHECK (mapping_status IN ('mapped', 'unmapped', 'unsupported', 'ambiguous')),
            review_status VARCHAR(20) NOT NULL DEFAULT 'pending'
                CHECK (review_status IN ('pending', 'accepted', 'rejected')),
            accepted_stat_record_id BIGINT,
            source_row_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
            source_locator JSONB NOT NULL DEFAULT '{}'::jsonb,
            reviewer_user_id INTEGER,
            reviewed_at TIMESTAMPTZ,
            notes TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT play_import_stat_observation_unique
                UNIQUE (
                    import_batch_id, source_table_index,
                    source_row_index, source_stat_label
                )
        );

        CREATE INDEX IF NOT EXISTS idx_play_import_stat_observations_review
            ON play_import_stat_observations (
                organization_id, import_batch_id, review_status, stat_scope
            );

        CREATE INDEX IF NOT EXISTS idx_play_import_stat_observations_player
            ON play_import_stat_observations (
                organization_id, game_player_participation_id, stat_code
            )
            WHERE game_player_participation_id IS NOT NULL;

        CREATE INDEX IF NOT EXISTS idx_play_import_stat_observations_team
            ON play_import_stat_observations (
                organization_id, game_id, team_id, stat_code
            )
            WHERE team_id IS NOT NULL;
        """
    ),


    (
        "012_structured_import_source_sections.inline",
        r"""
        CREATE TABLE IF NOT EXISTS play_import_source_sections (
            id BIGSERIAL PRIMARY KEY,
            organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
            import_batch_id BIGINT NOT NULL REFERENCES play_import_batches(id) ON DELETE CASCADE,
            source_document_id BIGINT REFERENCES source_documents(id) ON DELETE SET NULL,
            section_index INTEGER NOT NULL,
            section_type VARCHAR(32) NOT NULL,
            stat_group VARCHAR(32),
            source_table_index INTEGER,
            source_page INTEGER,
            title TEXT,
            headers JSONB NOT NULL DEFAULT '[]'::jsonb,
            rows JSONB NOT NULL DEFAULT '[]'::jsonb,
            source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            source_locator JSONB NOT NULL DEFAULT '{}'::jsonb,
            extraction_status VARCHAR(32) NOT NULL DEFAULT 'raw_section_extracted',
            interpretation_status VARCHAR(32) NOT NULL DEFAULT 'unreconciled',
            review_status VARCHAR(20) NOT NULL DEFAULT 'pending'
                CHECK (review_status IN ('pending', 'accepted', 'rejected', 'not_required')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT play_import_source_sections_batch_index_uq
                UNIQUE (import_batch_id, section_index)
        );

        ALTER TABLE play_import_stat_observations
            ADD COLUMN IF NOT EXISTS source_section_id BIGINT
            REFERENCES play_import_source_sections(id) ON DELETE SET NULL;

        CREATE INDEX IF NOT EXISTS idx_play_import_source_sections_batch
            ON play_import_source_sections (
                organization_id, import_batch_id, section_type, source_table_index
            );
        """
    ),

    (
        "013_source_stat_observation_column_identity.inline",
        r"""
        ALTER TABLE play_import_stat_observations
            ADD COLUMN IF NOT EXISTS source_column_index INTEGER;

        ALTER TABLE play_import_stat_observations
            DROP CONSTRAINT IF EXISTS play_import_stat_observation_unique;

        CREATE UNIQUE INDEX IF NOT EXISTS
            idx_play_import_stat_observations_source_cell
        ON play_import_stat_observations (
            import_batch_id,
            COALESCE(source_table_index, -1),
            source_row_index,
            source_column_index,
            source_stat_label
        );
        """
    ),

    (
        "014_source_stat_credit_provenance_identity.inline",
        r"""
        ALTER TABLE player_stat_credits
            ADD COLUMN IF NOT EXISTS source_document_id BIGINT
                REFERENCES source_documents(id) ON DELETE SET NULL;
        ALTER TABLE player_stat_credits
            ADD COLUMN IF NOT EXISTS source_table_index INTEGER NOT NULL DEFAULT -1;
        ALTER TABLE player_stat_credits
            ADD COLUMN IF NOT EXISTS source_row_index INTEGER NOT NULL DEFAULT -1;
        ALTER TABLE player_stat_credits
            ADD COLUMN IF NOT EXISTS source_column_index INTEGER NOT NULL DEFAULT -1;

        ALTER TABLE team_game_stat_records
            ADD COLUMN IF NOT EXISTS source_document_id BIGINT
                REFERENCES source_documents(id) ON DELETE SET NULL;
        ALTER TABLE team_game_stat_records
            ADD COLUMN IF NOT EXISTS source_table_index INTEGER NOT NULL DEFAULT -1;
        ALTER TABLE team_game_stat_records
            ADD COLUMN IF NOT EXISTS source_row_index INTEGER NOT NULL DEFAULT -1;
        ALTER TABLE team_game_stat_records
            ADD COLUMN IF NOT EXISTS source_column_index INTEGER NOT NULL DEFAULT -1;

        UPDATE player_stat_credits c
        SET source_document_id = o.source_document_id,
            source_table_index = COALESCE(o.source_table_index, -1),
            source_row_index = COALESCE(o.source_row_index, -1),
            source_column_index = COALESCE(o.source_column_index, -1)
        FROM play_import_stat_observations o
        WHERE o.accepted_stat_record_id = c.id
          AND o.organization_id = c.organization_id
          AND o.stat_scope = 'player'
          AND o.source_document_id IS NOT NULL;

        UPDATE team_game_stat_records c
        SET source_document_id = o.source_document_id,
            source_table_index = COALESCE(o.source_table_index, -1),
            source_row_index = COALESCE(o.source_row_index, -1),
            source_column_index = COALESCE(o.source_column_index, -1)
        FROM play_import_stat_observations o
        WHERE o.accepted_stat_record_id = c.id
          AND o.organization_id = c.organization_id
          AND o.stat_scope = 'team'
          AND o.source_document_id IS NOT NULL;

        WITH ranked AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY organization_id, game_id, source_document_id,
                                    source_table_index, source_row_index,
                                    source_column_index,
                                    game_player_participation_id,
                                    stat_definition_id, data_origin
                       ORDER BY id DESC
                   ) AS duplicate_rank
            FROM player_stat_credits
            WHERE source_document_id IS NOT NULL
              AND record_status = 'accepted'
        )
        UPDATE player_stat_credits c
        SET record_status = 'superseded',
            updated_at = CURRENT_TIMESTAMP
        FROM ranked r
        WHERE r.id = c.id AND r.duplicate_rank > 1;

        WITH ranked AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY organization_id, game_id, source_document_id,
                                    source_table_index, source_row_index,
                                    source_column_index, team_id,
                                    stat_definition_id, data_origin
                       ORDER BY id DESC
                   ) AS duplicate_rank
            FROM team_game_stat_records
            WHERE source_document_id IS NOT NULL
              AND record_status = 'accepted'
        )
        UPDATE team_game_stat_records c
        SET record_status = 'superseded',
            updated_at = CURRENT_TIMESTAMP
        FROM ranked r
        WHERE r.id = c.id AND r.duplicate_rank > 1;

        CREATE UNIQUE INDEX IF NOT EXISTS
            idx_player_stat_credits_source_cell
        ON player_stat_credits (
            organization_id, game_id, source_document_id,
            source_table_index, source_row_index, source_column_index,
            game_player_participation_id, stat_definition_id, data_origin
        )
        WHERE source_document_id IS NOT NULL
          AND record_status = 'accepted';

        CREATE UNIQUE INDEX IF NOT EXISTS
            idx_team_game_stat_records_source_cell
        ON team_game_stat_records (
            organization_id, game_id, source_document_id,
            source_table_index, source_row_index, source_column_index,
            team_id, stat_definition_id, data_origin
        )
        WHERE source_document_id IS NOT NULL
          AND record_status = 'accepted';
        """
    ),

)

 
def apply_database_migrations(connection_factory=get_connection):
    """Apply each new SQL migration exactly once, refusing changed history."""
    migration_files = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))
    applied = []
    with connection_factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {MIGRATION_TABLE} (
                    version VARCHAR(120) PRIMARY KEY,
                    checksum VARCHAR(64) NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        connection.commit()

        for migration_path in migration_files:
            sql = migration_path.read_text(encoding="utf-8")
            checksum = sha256(sql.encode("utf-8")).hexdigest()
            version = migration_path.name

            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT checksum FROM {MIGRATION_TABLE} WHERE version = %s",
                    (version,),
                )
                row = cursor.fetchone()

            if row is not None:
                if row[0] != checksum:
                    raise RuntimeError(
                        f"Applied migration {version} was modified. "
                        "Add a new migration instead of editing applied SQL."
                    )
                continue

            with connection.transaction():
                with connection.cursor() as cursor:
                    cursor.execute(sql)
                    cursor.execute(
                        f"""
                        INSERT INTO {MIGRATION_TABLE} (version, checksum)
                        VALUES (%s, %s)
                        """,
                        (version, checksum),
                    )
            applied.append(version)


        for version, sql in INLINE_MIGRATIONS:
            checksum = sha256(sql.encode("utf-8")).hexdigest()
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT checksum FROM {MIGRATION_TABLE} WHERE version = %s",
                    (version,),
                )
                row = cursor.fetchone()

            if row is not None:
                if row[0] != checksum:
                    raise RuntimeError(
                        f"Applied migration {version} was modified. "
                        "Add a new migration version instead of editing applied SQL."
                    )
                continue

            with connection.transaction():
                with connection.cursor() as cursor:
                    cursor.execute(sql)
                    cursor.execute(
                        f"INSERT INTO {MIGRATION_TABLE} (version, checksum) VALUES (%s, %s)",
                        (version, checksum),
                    )
            applied.append(version)

    return applied


if __name__ == "__main__":
    migrations = apply_database_migrations()
    if migrations:
        print("Applied migrations:")
        for migration in migrations:
            print(f" - {migration}")
    else:
        print("Database schema is already up to date.")
