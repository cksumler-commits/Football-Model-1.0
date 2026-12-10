-- Enforce organization boundaries across the football data graph.
--
-- The original single-column foreign keys guarantee that referenced rows exist,
-- but they do not guarantee that the referenced team/player/game belongs to
-- the same organization as the referencing record. Composite foreign keys add
-- that missing tenant boundary. NOT VALID keeps existing historical rows from
-- blocking rollout while enforcing the rule for all new inserts/updates.

CREATE UNIQUE INDEX IF NOT EXISTS uq_teams_organization_id_id
    ON teams (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_games_organization_id_id
    ON games (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_plays_organization_id_id
    ON plays (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_plays_organization_game_id
    ON plays (organization_id, game_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_players_organization_id_id
    ON players (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_roster_memberships_organization_id_id
    ON roster_memberships (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_game_player_participation_org_id
    ON game_player_participation (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_game_player_participation_org_game_id
    ON game_player_participation (organization_id, game_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_play_import_batches_org_id
    ON play_import_batches (organization_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_play_import_source_records_org_id
    ON play_import_source_records (organization_id, id);

DO $constraints$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'organizations_main_team_same_org_fkey') THEN
        ALTER TABLE organizations
            ADD CONSTRAINT organizations_main_team_same_org_fkey
            FOREIGN KEY (id, main_team_id)
            REFERENCES teams (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'games_home_team_same_org_fkey') THEN
        ALTER TABLE games
            ADD CONSTRAINT games_home_team_same_org_fkey
            FOREIGN KEY (organization_id, home_team_id)
            REFERENCES teams (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'games_away_team_same_org_fkey') THEN
        ALTER TABLE games
            ADD CONSTRAINT games_away_team_same_org_fkey
            FOREIGN KEY (organization_id, away_team_id)
            REFERENCES teams (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'plays_game_same_org_fkey') THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_game_same_org_fkey
            FOREIGN KEY (organization_id, game_id)
            REFERENCES games (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'plays_possession_team_same_org_fkey') THEN
        ALTER TABLE plays
            ADD CONSTRAINT plays_possession_team_same_org_fkey
            FOREIGN KEY (organization_id, possession_team_id)
            REFERENCES teams (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'game_player_participation_game_same_org_fkey') THEN
        ALTER TABLE game_player_participation
            ADD CONSTRAINT game_player_participation_game_same_org_fkey
            FOREIGN KEY (organization_id, game_id)
            REFERENCES games (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'game_player_participation_team_same_org_fkey') THEN
        ALTER TABLE game_player_participation
            ADD CONSTRAINT game_player_participation_team_same_org_fkey
            FOREIGN KEY (organization_id, team_id)
            REFERENCES teams (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'game_player_participation_player_same_org_fkey') THEN
        ALTER TABLE game_player_participation
            ADD CONSTRAINT game_player_participation_player_same_org_fkey
            FOREIGN KEY (organization_id, player_id)
            REFERENCES players (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'game_player_participation_roster_same_org_fkey') THEN
        ALTER TABLE game_player_participation
            ADD CONSTRAINT game_player_participation_roster_same_org_fkey
            FOREIGN KEY (organization_id, roster_membership_id)
            REFERENCES roster_memberships (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'player_identity_aliases_player_same_org_fkey') THEN
        ALTER TABLE player_identity_aliases
            ADD CONSTRAINT player_identity_aliases_player_same_org_fkey
            FOREIGN KEY (organization_id, player_id)
            REFERENCES players (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_participants_play_same_org_fkey') THEN
        ALTER TABLE play_participants
            ADD CONSTRAINT play_participants_play_same_org_fkey
            FOREIGN KEY (organization_id, game_id, play_id)
            REFERENCES plays (organization_id, game_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_participants_participation_same_org_fkey') THEN
        ALTER TABLE play_participants
            ADD CONSTRAINT play_participants_participation_same_org_fkey
            FOREIGN KEY (organization_id, game_id, game_player_participation_id)
            REFERENCES game_player_participation (organization_id, game_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'player_stat_credits_participation_same_game_fkey') THEN
        ALTER TABLE player_stat_credits
            ADD CONSTRAINT player_stat_credits_participation_same_game_fkey
            FOREIGN KEY (organization_id, game_id, game_player_participation_id)
            REFERENCES game_player_participation (organization_id, game_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'player_stat_credits_play_same_org_fkey') THEN
        ALTER TABLE player_stat_credits
            ADD CONSTRAINT player_stat_credits_play_same_org_fkey
            FOREIGN KEY (organization_id, game_id, play_id)
            REFERENCES plays (organization_id, game_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'team_game_stats_game_same_org_fkey') THEN
        ALTER TABLE team_game_stat_records
            ADD CONSTRAINT team_game_stats_game_same_org_fkey
            FOREIGN KEY (organization_id, game_id)
            REFERENCES games (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'team_game_stats_team_same_org_fkey') THEN
        ALTER TABLE team_game_stat_records
            ADD CONSTRAINT team_game_stats_team_same_org_fkey
            FOREIGN KEY (organization_id, team_id)
            REFERENCES teams (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_batches_game_same_org_fkey') THEN
        ALTER TABLE play_import_batches
            ADD CONSTRAINT play_import_batches_game_same_org_fkey
            FOREIGN KEY (organization_id, game_id)
            REFERENCES games (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_source_records_batch_same_org_fkey') THEN
        ALTER TABLE play_import_source_records
            ADD CONSTRAINT play_import_source_records_batch_same_org_fkey
            FOREIGN KEY (organization_id, import_batch_id)
            REFERENCES play_import_batches (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_source_records_matched_play_same_org_fkey') THEN
        ALTER TABLE play_import_source_records
            ADD CONSTRAINT play_import_source_records_matched_play_same_org_fkey
            FOREIGN KEY (organization_id, matched_play_id)
            REFERENCES plays (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_candidates_game_same_org_fkey') THEN
        ALTER TABLE play_import_participant_candidates
            ADD CONSTRAINT play_import_candidates_game_same_org_fkey
            FOREIGN KEY (organization_id, game_id)
            REFERENCES games (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_candidates_source_same_org_fkey') THEN
        ALTER TABLE play_import_participant_candidates
            ADD CONSTRAINT play_import_candidates_source_same_org_fkey
            FOREIGN KEY (organization_id, source_record_id)
            REFERENCES play_import_source_records (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_candidates_play_same_org_fkey') THEN
        ALTER TABLE play_import_participant_candidates
            ADD CONSTRAINT play_import_candidates_play_same_org_fkey
            FOREIGN KEY (organization_id, game_id, play_id)
            REFERENCES plays (organization_id, game_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_candidates_participation_same_org_fkey') THEN
        ALTER TABLE play_import_participant_candidates
            ADD CONSTRAINT play_import_candidates_participation_same_org_fkey
            FOREIGN KEY (organization_id, game_id, game_player_participation_id)
            REFERENCES game_player_participation (organization_id, game_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_candidates_player_same_org_fkey') THEN
        ALTER TABLE play_import_participant_candidates
            ADD CONSTRAINT play_import_candidates_player_same_org_fkey
            FOREIGN KEY (organization_id, player_id)
            REFERENCES players (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_candidates_team_same_org_fkey') THEN
        ALTER TABLE play_import_participant_candidates
            ADD CONSTRAINT play_import_candidates_team_same_org_fkey
            FOREIGN KEY (organization_id, team_id)
            REFERENCES teams (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_links_source_same_org_fkey') THEN
        ALTER TABLE play_import_record_play_links
            ADD CONSTRAINT play_import_links_source_same_org_fkey
            FOREIGN KEY (organization_id, source_record_id)
            REFERENCES play_import_source_records (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_links_play_same_org_fkey') THEN
        ALTER TABLE play_import_record_play_links
            ADD CONSTRAINT play_import_links_play_same_org_fkey
            FOREIGN KEY (organization_id, play_id)
            REFERENCES plays (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_reconciliations_batch_same_org_fkey') THEN
        ALTER TABLE play_import_reconciliations
            ADD CONSTRAINT play_import_reconciliations_batch_same_org_fkey
            FOREIGN KEY (organization_id, import_batch_id)
            REFERENCES play_import_batches (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_reconciliations_source_same_org_fkey') THEN
        ALTER TABLE play_import_reconciliations
            ADD CONSTRAINT play_import_reconciliations_source_same_org_fkey
            FOREIGN KEY (organization_id, source_record_id)
            REFERENCES play_import_source_records (organization_id, id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'play_import_reconciliations_play_same_org_fkey') THEN
        ALTER TABLE play_import_reconciliations
            ADD CONSTRAINT play_import_reconciliations_play_same_org_fkey
            FOREIGN KEY (organization_id, existing_play_id)
            REFERENCES plays (organization_id, id)
            NOT VALID;
    END IF;
END
$constraints$;
