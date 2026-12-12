ALTER TABLE play_import_participant_candidates
    ADD COLUMN IF NOT EXISTS action_type VARCHAR(64);

COMMENT ON COLUMN play_import_participant_candidates.action_type IS
    'Source-supported participant action type used to distinguish multiple actions and prevent incorrect stat credits.';
