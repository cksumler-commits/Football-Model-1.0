"""Database-backed play-by-play staging regressions; run against the CI test DB."""

import json
import unittest

from database import get_connection
from football_participant_roles import save_play_participant
from game_participation import sync_game_roster_participants
from statistics_repository import (
    create_custom_stat_definition,
    load_stat_definitions,
    set_custom_stat_active,
)
from player_identity import resolve_team, save_team_alias
from game_source_reconstruction import build_game_source_document
from play_by_play_import import (
    _insert_imported_play,
    _load_game_team_context,
    _source_document_review_item_key,
    _source_document_review_item_snapshot,
    normalize_import_event_records,
    apply_reconciliation_decision,
    apply_source_stat_observation_decision,
    backfill_legacy_source_documents,
    create_import_batch,
    resolve_existing_player_candidate,
    correct_participant_candidate_role,
    decode_source_document,
    load_source_document,
    map_source_stat_observations,
    parse_website_html,
    parse_website_html_with_report,
    purge_expired_source_documents,
    set_source_document_intelligence_status,
)


class PlayByPlayDatabaseTests(unittest.TestCase):
    def test_custom_stat_definitions_are_organization_scoped_and_toggleable(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("custom-stat-org-one",),
                )
                organization_one = cursor.fetchone()[0]
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("custom-stat-org-two",),
                )
                organization_two = cursor.fetchone()[0]
            stat_id = create_custom_stat_definition(
                connection,
                organization_one,
                "explosive_plays",
                "Explosive Plays",
                "Offense",
                "player",
                unit="count",
                aggregation_method="sum",
            )
            self.assertGreater(stat_id, 0)
            create_custom_stat_definition(
                connection,
                organization_two,
                "explosive_plays",
                "Explosive Plays Allowed",
                "Defense",
                "team",
                unit="count",
                aggregation_method="sum",
            )
            active_stats = load_stat_definitions(
                connection, organization_one, "player"
            )
            self.assertIn("explosive_plays", {row[2] for row in active_stats})
            set_custom_stat_active(
                connection, organization_one, "explosive_plays", False
            )
            inactive_hidden = load_stat_definitions(
                connection, organization_one, "player"
            )
            self.assertNotIn(
                "explosive_plays", {row[2] for row in inactive_hidden}
            )
            inactive_visible = load_stat_definitions(
                connection,
                organization_one,
                "player",
                include_inactive=True,
            )
            self.assertIn(
                "explosive_plays", {row[2] for row in inactive_visible}
            )

    def test_archived_season_roster_still_populates_historical_game(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("archived-season-roster-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    "INSERT INTO teams (organization_id, name) VALUES (%s, %s) RETURNING id",
                    (organization_id, "Historical Team"),
                )
                team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    )
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Historic Player", "Historic", "Player"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    )
                    VALUES (%s, %s, 2024, 'archived')
                    RETURNING id
                    """,
                    (organization_id, team_id),
                )
                roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id,
                        jersey_number, archived_at
                    )
                    VALUES (%s, %s, %s, '44', CURRENT_TIMESTAMP)
                    """,
                    (organization_id, roster_id, player_id),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id
                    )
                    VALUES (%s, %s, 2024, 'Home', 'All', %s)
                    RETURNING id
                    """,
                    (organization_id, "Historical roster game", team_id),
                )
                game_id = cursor.fetchone()[0]

        with get_connection() as connection:
            with connection.cursor() as cursor:
                inserted = sync_game_roster_participants(
                    cursor, organization_id, game_id
                )
        self.assertEqual(inserted, 1)

    def test_game_roster_sync_includes_players_imported_after_game_creation(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("late-roster-sync-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name)
                    VALUES (%s, %s), (%s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Home", organization_id, "Away"),
                )
                home_team_id, away_team_id = [
                    row[0] for row in cursor.fetchall()
                ]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    )
                    VALUES (%s, %s, %s, %s), (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Home Player", "Home", "Player",
                        organization_id, "Away Player", "Away", "Player",
                    ),
                )
                home_player_id, away_player_id = [
                    row[0] for row in cursor.fetchall()
                ]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    )
                    VALUES (%s, %s, 2026, 'active'),
                           (%s, %s, 2026, 'active')
                    RETURNING id
                    """,
                    (
                        organization_id, home_team_id,
                        organization_id, away_team_id,
                    ),
                )
                home_roster_id, away_roster_id = [
                    row[0] for row in cursor.fetchall()
                ]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    )
                    VALUES (%s, %s, %s, '11'), (%s, %s, %s, '22')
                    """,
                    (
                        organization_id, home_roster_id, home_player_id,
                        organization_id, away_roster_id, away_player_id,
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    )
                    VALUES (%s, %s, 2026, 'Neutral', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Late roster sync game",
                        home_team_id, away_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        with get_connection() as connection:
            with connection.cursor() as cursor:
                inserted = sync_game_roster_participants(
                    cursor, organization_id, game_id
                )
        self.assertEqual(inserted, 2)
        with get_connection() as connection:
            with connection.cursor() as cursor:
                inserted_again = sync_game_roster_participants(
                    cursor, organization_id, game_id
                )
        self.assertEqual(inserted_again, 0)

        # A later roster transfer must not rewrite this game's historical team.
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE team_rosters SET status = 'archived' WHERE id = %s",
                    (home_roster_id,),
                )
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    )
                    VALUES (%s, %s, %s, '11')
                    """,
                    (organization_id, away_roster_id, home_player_id),
                )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                inserted_after_transfer = sync_game_roster_participants(
                    cursor, organization_id, game_id
                )
        self.assertEqual(inserted_after_transfer, 0)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT team_id
                    FROM game_player_participation
                    WHERE organization_id = %s
                      AND game_id = %s
                      AND player_id = %s
                    """,
                    (organization_id, game_id, home_player_id),
                )
                self.assertEqual(cursor.fetchone()[0], home_team_id)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM game_player_participation
                    WHERE organization_id = %s AND game_id = %s
                    """,
                    (organization_id, game_id),
                )
                self.assertEqual(cursor.fetchone()[0], 2)

    def test_reimport_replaces_old_pbp_credits_without_double_counting(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-reimport-idempotence-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Role Test Team", "RTT"),
                )
                team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    )
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Taylor Runner", "Taylor", "Runner"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    )
                    VALUES (%s, %s, 2026, 'active')
                    RETURNING id
                    """,
                    (organization_id, team_id),
                )
                roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    )
                    VALUES (%s, %s, %s, '21')
                    """,
                    (organization_id, roster_id, player_id),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All', %s)
                    RETURNING id
                    """,
                    (organization_id, "PBP reimport game", team_id),
                )
                game_id = cursor.fetchone()[0]

        source_records = [{
            "description": "#21 T.Runner rush middle for 5 yards",
            "quarter": 1,
            "game_time": "12:00",
            "down": 1,
            "distance": 10,
            "possession_team_name": "Role Test Team",
            "source_document_text": "A large provider document repeated on every extracted event.",
            "source_url": "https://school.example/sports/football/stats",
            "source_frame_url": "https://prestolivestats.com/game/123",
            "source_frame_kind": "embedded_frame",
            "source_parent_page_url": "https://school.example/sports/football/stats",
            "source_provider_family": "prestosports",
            "source_provider_label": "PrestoSports",
            "source_provider_kind": "website_platform",
            "source_extraction_mode": "rendered_html_tables",
        }]
        batch_ids = []
        for _ in range(2):
            batch_id = create_import_batch(
                get_connection,
                organization_id,
                game_id,
                "clipboard",
                source_records,
                source_document_content=(
                    "Original clipboard source for the PBP archive regression. " * 100
                ),
            )
            batch_ids.append(batch_id)
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT source_document_id
                        FROM play_import_batches
                        WHERE organization_id = %s AND id = %s
                        """,
                        (organization_id, batch_id),
                    )
                    source_document_id = cursor.fetchone()[0]
                    self.assertIsNotNone(source_document_id)
                    cursor.execute(
                        """
                        SELECT raw_payload, normalized_payload, source_document_id,
                               source_locator
                        FROM play_import_source_records
                        WHERE organization_id = %s AND import_batch_id = %s
                        ORDER BY source_sequence
                        LIMIT 1
                        """,
                        (organization_id, batch_id),
                    )
                    raw_payload, normalized_payload, record_document_id, source_locator = cursor.fetchone()
                    self.assertEqual(record_document_id, source_document_id)
                    self.assertEqual(source_locator["source_url"], "https://school.example/sports/football/stats")
                    self.assertEqual(source_locator["source_frame_url"], "https://prestolivestats.com/game/123")
                    self.assertEqual(source_locator["source_frame_kind"], "embedded_frame")
                    self.assertEqual(source_locator["source_parent_page_url"], "https://school.example/sports/football/stats")
                    self.assertEqual(source_locator["source_provider_family"], "prestosports")
                    self.assertEqual(source_locator["source_extraction_mode"], "rendered_html_tables")
                    self.assertNotIn("raw_payload", normalized_payload)
                    self.assertNotIn("source_document_text", raw_payload)
                    cursor.execute(
                        """
                        SELECT content_sha256, content_encoding, content_bytes,
                               original_size_bytes, compressed_size_bytes
                        FROM source_documents
                        WHERE organization_id = %s AND id = %s
                        """,
                        (organization_id, source_document_id),
                    )
                    digest, encoding, stored_bytes, original_size, compressed_size = cursor.fetchone()
                    restored = decode_source_document(stored_bytes, encoding, digest)
                    self.assertEqual(
                        restored,
                        b"Original clipboard source for the PBP archive regression. " * 100,
                    )
                    self.assertEqual(original_size, len(restored))
                    self.assertLess(compressed_size, original_size)
                    if len(batch_ids) == 1:
                        cursor.execute(
                            """
                            UPDATE source_documents
                            SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 day'
                            WHERE organization_id = %s AND id = %s
                            """,
                            (organization_id, source_document_id),
                        )
            if len(batch_ids) == 1:
                shared_document_id = source_document_id
                self.assertTrue(set_source_document_intelligence_status(
                    get_connection, organization_id, shared_document_id, "preserved"
                ))
                self.assertEqual(
                    purge_expired_source_documents(get_connection, limit=10),
                    0,
                    "A pending reconciliation must protect its source document.",
                )
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT id
                        FROM play_import_reconciliations
                        WHERE organization_id = %s
                          AND import_batch_id = %s
                          AND decision_status = 'pending'
                        """,
                        (organization_id, batch_id),
                    )
                    reconciliation_id = cursor.fetchone()[0]
            apply_reconciliation_decision(
                get_connection,
                organization_id,
                reconciliation_id,
                "accepted",
                apply_participants=True,
            )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(DISTINCT source_document_id)
                    FROM play_import_batches
                    WHERE organization_id = %s AND id = ANY(%s)
                    """,
                    (organization_id, batch_ids),
                )
                self.assertEqual(cursor.fetchone()[0], 1)
                cursor.execute(
                    """
                    UPDATE play_import_batches
                    SET source_document_id = NULL
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, batch_ids[1]),
                )
                cursor.execute(
                    """
                    UPDATE play_import_source_records
                    SET source_document_id = NULL,
                        raw_payload = raw_payload
                            || '{"source_document_text":"legacy provider page snapshot"}'::jsonb,
                        normalized_payload = normalized_payload
                            || jsonb_build_object(
                                'raw_payload',
                                raw_payload
                                    || '{"source_document_text":"legacy provider page snapshot"}'::jsonb
                            )
                    WHERE organization_id = %s AND import_batch_id = %s
                    """,
                    (organization_id, batch_ids[1]),
                )
                cursor.execute(
                    """
                    UPDATE play_import_reconciliations r
                    SET proposed_payload = r.proposed_payload
                        || jsonb_build_object(
                            'raw_payload',
                            sr.raw_payload
                        )
                    FROM play_import_source_records sr
                    WHERE r.source_record_id = sr.id
                      AND sr.organization_id = %s
                      AND sr.import_batch_id = %s
                    """,
                    (organization_id, batch_ids[1]),
                )
        backfill_result = backfill_legacy_source_documents(
            get_connection,
            batch_limit=1,
            record_page_size=10,
            organization_id=organization_id,
        )
        self.assertEqual(backfill_result["batches_processed"], 1)
        self.assertEqual(backfill_result["records_compacted"], 1)
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT b.source_document_id, sr.raw_payload,
                           sr.normalized_payload, r.proposed_payload
                    FROM play_import_batches b
                    JOIN play_import_source_records sr
                      ON sr.import_batch_id = b.id
                    JOIN play_import_reconciliations r
                      ON r.source_record_id = sr.id
                    WHERE b.organization_id = %s AND b.id = %s
                    LIMIT 1
                    """,
                    (organization_id, batch_ids[1]),
                )
                legacy_document_id, legacy_raw, legacy_normalized, legacy_proposed = cursor.fetchone()
                self.assertIsNotNone(legacy_document_id)
                self.assertNotIn("source_document_text", legacy_raw)
                self.assertNotIn("raw_payload", legacy_normalized)
                self.assertNotIn("raw_payload", legacy_proposed)
                cursor.execute(
                    """
                    UPDATE source_documents
                    SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 day'
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, shared_document_id),
                )
        self.assertEqual(
            purge_expired_source_documents(get_connection, limit=10),
            1,
            "An expired source can be removed after intelligence and review are complete.",
        )
        archived_after_expiration = load_source_document(
            get_connection, organization_id, shared_document_id
        )
        self.assertIsNotNone(archived_after_expiration)
        self.assertIsNone(archived_after_expiration["content"])
        self.assertIsNotNone(archived_after_expiration["deleted_at"])

        # Reimporting identical content after expiration must restore the
        # archived bytes instead of linking the new batch to an empty tombstone.
        reimport_batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            source_records,
            source_document_content=(
                "Original clipboard source for the PBP archive regression. " * 100
            ),
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT b.source_document_id, sd.deleted_at,
                           octet_length(sd.content_bytes)
                    FROM play_import_batches b
                    JOIN source_documents sd
                      ON sd.id = b.source_document_id
                    WHERE b.organization_id = %s AND b.id = %s
                    """,
                    (organization_id, reimport_batch_id),
                )
                restored_document_id, restored_deleted_at, restored_bytes = cursor.fetchone()
        self.assertEqual(restored_document_id, shared_document_id)
        self.assertIsNone(restored_deleted_at)
        self.assertGreater(restored_bytes, 0)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id
                    FROM plays
                    WHERE organization_id = %s AND game_id = %s
                    """,
                    (organization_id, game_id),
                )
                play_ids = [row[0] for row in cursor.fetchall()]
                self.assertEqual(len(play_ids), 1)
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM player_stat_credits
                    WHERE organization_id = %s
                      AND game_id = %s
                      AND play_id = %s
                      AND data_origin = 'play_by_play_import'
                    """,
                    (organization_id, game_id, play_ids[0]),
                )
                self.assertEqual(cursor.fetchone()[0], 2)
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM play_participants
                    WHERE organization_id = %s
                      AND game_id = %s
                      AND play_id = %s
                      AND data_origin = 'play_by_play_import'
                    """,
                    (organization_id, game_id, play_ids[0]),
                )
                self.assertEqual(cursor.fetchone()[0], 1)
                cursor.execute(
                    """
                    SELECT COUNT(*), MIN(action_type)
                    FROM play_actions
                    WHERE organization_id = %s AND game_id = %s
                      AND play_id = %s
                      AND data_origin = 'play_by_play_import'
                    """,
                    (organization_id, game_id, play_ids[0]),
                )
                action_count, action_type = cursor.fetchone()
                self.assertEqual(action_count, 1)
                self.assertEqual(action_type, "rush_or_ball_advance")
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM play_action_participants
                    WHERE organization_id = %s AND game_id = %s
                      AND play_id = %s
                    """,
                    (organization_id, game_id, play_ids[0]),
                )
                self.assertEqual(cursor.fetchone()[0], 1)


    def test_legacy_backfill_finds_document_snapshot_after_first_event(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-late-source-snapshot-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location, scouting_focus
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All')
                    RETURNING id
                    """,
                    (organization_id, "Late source snapshot game"),
                )
                game_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [
                {
                    "description": "Timeout",
                    "event_type": "timeout",
                    "record_kind": "timeline",
                },
                {
                    "description": "End of quarter",
                    "event_type": "quarter_break",
                    "record_kind": "timeline",
                },
            ],
        )
        legacy_snapshot = "Legacy provider document only attached to a later event."
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE play_import_source_records
                    SET raw_payload = raw_payload
                        || jsonb_build_object('source_document_text', %s::text)
                    WHERE organization_id = %s
                      AND import_batch_id = %s
                      AND source_sequence = 2
                    """,
                    (legacy_snapshot, organization_id, batch_id),
                )

        result = backfill_legacy_source_documents(
            get_connection,
            batch_limit=1,
            record_page_size=1,
            organization_id=organization_id,
        )
        self.assertEqual(result["batches_processed"], 1)
        self.assertEqual(result["documents_archived"], 1)
        self.assertEqual(result["records_compacted"], 2)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT b.source_document_id, sd.content_sha256,
                           sd.content_encoding, sd.content_bytes,
                           sd.original_size_bytes, sd.compressed_size_bytes
                    FROM play_import_batches b
                    JOIN source_documents sd
                      ON sd.id = b.source_document_id
                     AND sd.organization_id = b.organization_id
                    WHERE b.organization_id = %s AND b.id = %s
                    """,
                    (organization_id, batch_id),
                )
                row = cursor.fetchone()
                self.assertIsNotNone(row)
                document_id, digest, encoding, stored, original_size, compressed_size = row
                self.assertIsNotNone(document_id)
                restored = decode_source_document(stored, encoding, digest)
                restored_snapshot = json.loads(restored.decode("utf-8"))
                self.assertEqual(
                    restored_snapshot["source_document_text"],
                    legacy_snapshot,
                )
                self.assertEqual(original_size, len(restored))
                self.assertEqual(compressed_size, len(stored))
                cursor.execute(
                    """
                    SELECT raw_payload
                    FROM play_import_source_records
                    WHERE organization_id = %s AND import_batch_id = %s
                    ORDER BY source_sequence
                    """,
                    (organization_id, batch_id),
                )
                compacted_payloads = [row[0] for row in cursor.fetchall()]
        self.assertTrue(all("source_document_text" not in payload for payload in compacted_payloads))

    def test_legacy_backfill_skips_without_deleting_unarchived_evidence(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-missing-source-snapshot-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location, scouting_focus
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All')
                    RETURNING id
                    """,
                    (organization_id, "Missing source snapshot game"),
                )
                game_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{
                "description": "Timeout",
                "event_type": "timeout",
                "record_kind": "timeline",
                "source_text": "This event-level evidence must remain.",
            }],
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT raw_payload
                    FROM play_import_source_records
                    WHERE organization_id = %s AND import_batch_id = %s
                    """,
                    (organization_id, batch_id),
                )
                original_payload = cursor.fetchone()[0]

        result = backfill_legacy_source_documents(
            get_connection,
            batch_limit=1,
            record_page_size=1,
            organization_id=organization_id,
        )
        self.assertEqual(result["batches_processed"], 1)
        self.assertEqual(result["records_compacted"], 0)
        self.assertEqual(result["documents_archived"], 0)
        self.assertEqual(result["batches_skipped_no_source_document"], 1)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT b.source_document_id, b.source_metadata, sr.raw_payload
                    FROM play_import_batches b
                    JOIN play_import_source_records sr
                      ON sr.import_batch_id = b.id
                     AND sr.organization_id = b.organization_id
                    WHERE b.organization_id = %s AND b.id = %s
                    """,
                    (organization_id, batch_id),
                )
                source_document_id, metadata, preserved_payload = cursor.fetchone()
        self.assertIsNone(source_document_id)
        self.assertEqual(preserved_payload, original_payload)
        self.assertEqual(
            metadata.get("legacy_source_archive_status"),
            "no_document_snapshot_found",
        )

    def test_source_box_score_statistics_are_staged_and_accepted_as_reference_only(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-source-stat-observation-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "UAPB", "UAPB"),
                )
                team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    ) VALUES (%s, %s, %s, %s) RETURNING id
                    """,
                    (organization_id, "John Smith", "John", "Smith"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    ) VALUES (%s, %s, 2026, 'active') RETURNING id
                    """,
                    (organization_id, team_id),
                )
                roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    ) VALUES (%s, %s, %s, '21')
                    """,
                    (organization_id, roster_id, player_id),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id
                    ) VALUES (%s, %s, 2026, 'Home', 'All', %s)
                    RETURNING id
                    """,
                    (organization_id, "Source stat observation game", team_id),
                )
                game_id = cursor.fetchone()[0]

        sections = [
            {
                "section_type": "team_statistics",
                "stat_group": None,
                "source_table_index": 4,
                "source_table_heading": "Team Statistics",
                "headers": ["Statistic", "UAPB"],
                "rows": [
                    {"source_row_index": 1, "values": ["First Downs", "18"]},
                ],
            },
            {
                "section_type": "player_statistics",
                "stat_group": "rushing",
                "source_table_index": 7,
                "source_table_heading": "UAPB Rushing",
                "headers": ["Player", "#", "Att", "Yds", "TD"],
                "rows": [
                    {"source_row_index": 1, "values": ["John Smith", "21", "10", "55", "1"]},
                    {"source_row_index": 2, "values": ["Alex New", "99", "3", "12", "0"]},
                ],
            },
        ]
        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            [{
                "description": "Box-score statistical sections; no chronological PBP.",
                "event_type": "unknown",
                "record_kind": "source_page_context",
                "source_sections": sections,
            }],
            source_url="https://athletics.example.edu/football/boxscore",
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, stat_scope, stat_code, numeric_value,
                           team_id, game_player_participation_id,
                           mapping_status, identity_status, source_section_id
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                    ORDER BY id
                    """,
                    (organization_id, batch_id),
                )
                observations = cursor.fetchall()

        self.assertEqual(len(observations), 7)
        team_observation = next(
            row for row in observations
            if row[1] == "team" and row[2] == "team_first_downs"
        )
        player_observation = next(
            row for row in observations
            if row[1] == "player" and row[2] == "rush_yards"
        )
        self.assertEqual(team_observation[3], 18)
        self.assertEqual(team_observation[4], team_id)
        self.assertEqual(team_observation[6], "mapped")
        self.assertEqual(player_observation[3], 55)
        self.assertIsNotNone(player_observation[5])
        self.assertEqual(player_observation[6], "mapped")
        self.assertEqual(player_observation[7], "matched")
        self.assertIsNotNone(team_observation[8])
        self.assertIsNotNone(player_observation[8])
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT section_type, COUNT(*)
                    FROM play_import_source_sections
                    WHERE organization_id = %s AND import_batch_id = %s
                    GROUP BY section_type
                    """,
                    (organization_id, batch_id),
                )
                stored_sections = dict(cursor.fetchall())
        self.assertEqual(stored_sections, {
            "team_statistics": 1, "player_statistics": 1,
        })
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT p.id, p.needs_identity_review, rm.jersey_number,
                           gp.id
                    FROM players p
                    JOIN roster_memberships rm
                      ON rm.player_id = p.id AND rm.organization_id = p.organization_id
                    JOIN team_rosters tr
                      ON tr.id = rm.roster_id AND tr.organization_id = rm.organization_id
                    JOIN game_player_participation gp
                      ON gp.player_id = p.id AND gp.organization_id = p.organization_id
                     AND gp.game_id = %s
                    WHERE p.organization_id = %s AND p.full_name = 'Alex New'
                    """,
                    (game_id, organization_id),
                )
                created_player = cursor.fetchone()
        self.assertIsNotNone(created_player)
        self.assertTrue(created_player[1])
        self.assertEqual(created_player[2], "99")

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND stat_scope = 'team' AND stat_code = 'team_first_downs'
                    """,
                    (organization_id, batch_id),
                )
                team_observation_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT id FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND stat_scope = 'player' AND stat_code = 'rush_yards'
                    """,
                    (organization_id, batch_id),
                )
                player_observation_id = cursor.fetchone()[0]

        apply_source_stat_observation_decision(
            get_connection, organization_id, team_observation_id, "accepted"
        )
        apply_source_stat_observation_decision(
            get_connection, organization_id, player_observation_id, "accepted"
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND review_status = 'pending'
                    """,
                    (organization_id, batch_id),
                )
                remaining_observations = [row[0] for row in cursor.fetchall()]
        for observation_id in remaining_observations:
            apply_source_stat_observation_decision(
                get_connection, organization_id, observation_id, "rejected"
            )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT b.import_status, sd.intelligence_status
                    FROM play_import_batches b
                    JOIN source_documents sd
                      ON sd.id = b.source_document_id
                     AND sd.organization_id = b.organization_id
                    WHERE b.organization_id = %s AND b.id = %s
                    """,
                    (organization_id, batch_id),
                )
                batch_status, archive_status = cursor.fetchone()
        self.assertEqual(batch_status, "accepted")
        self.assertEqual(archive_status, "preserved")

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT sd.stat_code, c.stat_value, c.data_origin, c.record_status
                    FROM player_stat_credits c
                    JOIN stat_definitions sd ON sd.id = c.stat_definition_id
                    WHERE c.organization_id = %s AND c.game_id = %s
                      AND c.game_player_participation_id = %s
                      AND sd.stat_code = 'rush_yards'
                    """,
                    (
                        organization_id, game_id,
                        player_observation[5],
                    ),
                )
                player_credit = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT sd.stat_code, r.stat_value, r.data_origin, r.record_status
                    FROM team_game_stat_records r
                    JOIN stat_definitions sd ON sd.id = r.stat_definition_id
                    WHERE r.organization_id = %s AND r.game_id = %s
                      AND r.team_id = %s AND sd.stat_code = 'team_first_downs'
                    """,
                    (organization_id, game_id, team_id),
                )
                team_record = cursor.fetchone()

        self.assertEqual(player_credit, ("rush_yards", 55, "official_box_score", "accepted"))
        self.assertEqual(team_record, ("team_first_downs", 18, "official_box_score", "accepted"))

    def test_source_archive_is_marked_preserved_when_no_review_is_needed(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-source-auto-preserve-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location, scouting_focus
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All')
                    RETURNING id
                    """,
                    (organization_id, "Timeline-only source game"),
                )
                game_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{
                "description": "Timeout",
                "event_type": "timeout",
                "record_kind": "timeline",
            }],
            source_document_content="Original timeline-only source",
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT b.import_status, sd.intelligence_status
                    FROM play_import_batches b
                    JOIN source_documents sd
                      ON sd.id = b.source_document_id
                     AND sd.organization_id = b.organization_id
                    WHERE b.organization_id = %s AND b.id = %s
                    """,
                    (organization_id, batch_id),
                )
                import_status, intelligence_status = cursor.fetchone()
        self.assertEqual(import_status, "accepted")
        self.assertEqual(intelligence_status, "preserved")

    def test_swac_multi_action_import_persists_one_play_and_possession_transition(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("swac-action-sequence-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Prairie View A&M", "PVU"),
                )
                pvu_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Alabama A&M", "AMU"),
                )
                amu_team_id = cursor.fetchone()[0]

                roster_ids = {}
                for team_id, season in ((pvu_team_id, 2026), (amu_team_id, 2026)):
                    cursor.execute(
                        """
                        INSERT INTO team_rosters (
                            organization_id, team_id, season, status
                        ) VALUES (%s, %s, %s, 'active') RETURNING id
                        """,
                        (organization_id, team_id, season),
                    )
                    roster_ids[team_id] = cursor.fetchone()[0]

                players = [
                    (pvu_team_id, "Trey Carter", "Trey", "Carter", "21"),
                    (amu_team_id, "Deon Williams", "Deon", "Williams", "54"),
                    (amu_team_id, "Jordan Robinson", "Jordan", "Robinson", "53"),
                    (amu_team_id, "Paul Clendenin", "Paul", "Clendenin", "13"),
                ]
                for team_id, full_name, first_name, last_name, jersey in players:
                    cursor.execute(
                        """
                        INSERT INTO players (
                            organization_id, full_name, first_name, last_name
                        ) VALUES (%s, %s, %s, %s) RETURNING id
                        """,
                        (organization_id, full_name, first_name, last_name),
                    )
                    player_id = cursor.fetchone()[0]
                    cursor.execute(
                        """
                        INSERT INTO roster_memberships (
                            organization_id, roster_id, player_id, jersey_number
                        ) VALUES (%s, %s, %s, %s)
                        """,
                        (organization_id, roster_ids[team_id], player_id, jersey),
                    )

                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Neutral', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "SWAC action sequence game",
                        pvu_team_id, amu_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        description = (
            "No Huddle-Shotgun #21 T.Carter rush middle for 1 yard gain to the AMU02 "
            "fumbled by #21 T.Carter at AMU02 forced by #54 D.Williams "
            "recovered by AMU #53 J.Robinson at AMU02 #53 J.Robinson return "
            "61 yards to the PVU37 lateral to #13 P.Clendenin for 35 yards "
            "gain to the PVU02 (#19 D.McDaniel)"
        )
        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{
                "description": description,
                "quarter": 4,
                "game_time": "00:42",
                "down": 1,
                "distance": 10,
                "possession_team_name": "Prairie View A&M",
            }],
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id
                    FROM play_import_reconciliations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND decision_status = 'pending'
                    """,
                    (organization_id, batch_id),
                )
                reconciliation_id = cursor.fetchone()[0]

        apply_reconciliation_decision(
            get_connection,
            organization_id,
            reconciliation_id,
            "accepted",
            apply_participants=True,
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, possession_team_id
                    FROM plays
                    WHERE organization_id = %s AND game_id = %s
                    """,
                    (organization_id, game_id),
                )
                plays = cursor.fetchall()
                self.assertEqual(len(plays), 1)
                play_id, initial_possession_team_id = plays[0]
                self.assertEqual(initial_possession_team_id, pvu_team_id)

                cursor.execute(
                    """
                    SELECT action_sequence, action_type,
                           possession_team_before_id, possession_team_after_id,
                           possession_transition_reason, field_position_after
                    FROM play_actions
                    WHERE organization_id = %s AND game_id = %s AND play_id = %s
                    ORDER BY action_sequence
                    """,
                    (organization_id, game_id, play_id),
                )
                actions = cursor.fetchall()

                self.assertEqual(
                    [row[1] for row in actions],
                    [
                        "rush_or_ball_advance",
                        "fumble",
                        "forced_fumble",
                        "fumble_recovery",
                        "fumble_or_interception_return",
                        "lateral",
                        "lateral_reception",
                        "tackle",
                    ],
                )
                self.assertEqual(
                    [row[0] for row in actions],
                    list(range(1, 9)),
                )
                recovery = actions[3]
                self.assertEqual(recovery[2], pvu_team_id)
                self.assertEqual(recovery[3], amu_team_id)
                self.assertEqual(recovery[4], "fumble_recovery")
                self.assertEqual(actions[4][5], "PVU37")
                self.assertEqual(actions[6][5], "PVU02")

                cursor.execute(
                    """
                    SELECT source_player_name, participant_role, match_status,
                           team_id, player_id, notes
                    FROM play_action_participants
                    WHERE organization_id = %s AND game_id = %s AND play_id = %s
                    ORDER BY action_id, id
                    """,
                    (organization_id, game_id, play_id),
                )
                action_participants = cursor.fetchall()
                matched_action_participants = [
                    item for item in action_participants
                    if item[2] in {"matched", "confirmed"}
                ]
                self.assertEqual(
                    len(matched_action_participants), 8,
                    msg=f"Action participant resolution: {action_participants!r}",
                )
                terminal_tackler = next(
                    item for item in action_participants
                    if item[0] == "D.McDaniel" and item[1] == "tackler"
                )
                cursor.execute(
                    """
                    SELECT p.needs_identity_review, gp.participation_status
                    FROM players p
                    JOIN game_player_participation gp
                      ON gp.player_id = p.id
                     AND gp.organization_id = p.organization_id
                    WHERE p.organization_id = %s AND p.id = %s
                      AND gp.game_id = %s
                    """,
                    (organization_id, terminal_tackler[4], game_id),
                )
                terminal_identity = cursor.fetchone()
                self.assertEqual(terminal_identity, (True, "played"))
                self.assertIn(
                    "role inferred from trailing parenthetical defender group",
                    terminal_tackler[5].casefold(),
                )

                cursor.execute(
                    """
                    SELECT p.full_name, d.stat_code, c.stat_value
                    FROM player_stat_credits c
                    JOIN game_player_participation gp
                      ON gp.id = c.game_player_participation_id
                     AND gp.organization_id = c.organization_id
                    JOIN players p
                      ON p.id = gp.player_id
                     AND p.organization_id = gp.organization_id
                    JOIN stat_definitions d
                      ON d.id = c.stat_definition_id
                     AND (d.organization_id = c.organization_id OR d.organization_id IS NULL)
                    WHERE c.organization_id = %s AND c.game_id = %s
                      AND c.play_id = %s
                      AND c.data_origin = 'play_by_play_import'
                    ORDER BY p.full_name, d.stat_code
                    """,
                    (organization_id, game_id, play_id),
                )
                actual_credits = {
                    (row[0], row[1]): float(row[2])
                    for row in cursor.fetchall()
                }
                expected_credits = {
                    ("Trey Carter", "rush_attempts"): 1.0,
                    ("Trey Carter", "rush_yards"): 1.0,
                    ("Trey Carter", "rush_fumbles"): 1.0,
                    ("Deon Williams", "forced_fumbles"): 1.0,
                    ("Jordan Robinson", "fumble_recoveries"): 1.0,
                    ("Jordan Robinson", "fumble_return_yards"): 61.0,
                    ("Paul Clendenin", "lateral_advances"): 1.0,
                    ("Paul Clendenin", "lateral_advancement_yards"): 35.0,
                }
                for credit, value in expected_credits.items():
                    self.assertEqual(
                        actual_credits.get(credit), value,
                        msg=f"Missing or incorrect stat credit: {credit}",
                    )
                self.assertNotIn(("Paul Clendenin", "receptions"), actual_credits)
                self.assertNotIn(("Paul Clendenin", "receiving_yards"), actual_credits)
                self.assertFalse(
                    any(code == "tackles_solo" for _player, code in actual_credits),
                    "The unverified #19 parenthetical must not create a tackle credit.",
                )


    def test_pbp_role_import_does_not_overwrite_coach_owned_role(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("participant-origin-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    "INSERT INTO teams (organization_id, name) VALUES (%s, %s) RETURNING id",
                    (organization_id, "Role Test Team"),
                )
                team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    )
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Taylor Runner", "Taylor", "Runner"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All', %s)
                    RETURNING id
                    """,
                    (organization_id, "Participant origin game", team_id),
                )
                game_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO game_player_participation (
                        organization_id, game_id, team_id, player_id,
                        participation_status, jersey_number_snapshot
                    )
                    VALUES (%s, %s, %s, %s, 'unknown', '21')
                    RETURNING id
                    """,
                    (organization_id, game_id, team_id, player_id),
                )
                participation_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO plays (
                        organization_id, game_id, game_name, play_number,
                        event_type, result_reason
                    )
                    VALUES (%s, %s, %s, 1, 'scrimmage', 'Rush middle')
                    RETURNING id
                    """,
                    (organization_id, game_id, "Participant origin game"),
                )
                play_id = cursor.fetchone()[0]

        with get_connection() as connection:
            with connection.cursor() as cursor:
                save_play_participant(
                    cursor, organization_id, game_id, play_id,
                    participation_id, "ball_carrier",
                    side_of_ball="offense", notes="Coach-owned role",
                )
                save_play_participant(
                    cursor, organization_id, game_id, play_id,
                    participation_id, "ball_carrier",
                    side_of_ball="offense", notes="Imported role",
                    data_origin="play_by_play_import",
                )
                save_play_participant(
                    cursor, organization_id, game_id, play_id,
                    participation_id, "tackler",
                    side_of_ball="defense", notes="Imported tackler",
                    data_origin="play_by_play_import",
                )
                cursor.execute(
                    """
                    SELECT participation_role, data_origin, notes
                    FROM play_participants
                    WHERE organization_id = %s AND game_id = %s AND play_id = %s
                    ORDER BY participation_role
                    """,
                    (organization_id, game_id, play_id),
                )
                records = cursor.fetchall()

        by_role = {role: (origin, notes) for role, origin, notes in records}
        self.assertEqual(by_role["ball_carrier"], ("manual", "Coach-owned role"))
        self.assertEqual(
            by_role["tackler"],
            ("play_by_play_import", "Imported tackler"),
        )

    def test_imported_missing_fields_remain_eligible_for_auto_calculation(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-origin-provenance-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location, scouting_focus
                    )
                    VALUES (%s, %s, 2026, 'Neutral', 'All')
                    RETURNING id
                    """,
                    (organization_id, "Imported origin provenance test"),
                )
                game_id = cursor.fetchone()[0]

                reported_play_id = _insert_imported_play(
                    cursor,
                    organization_id,
                    game_id,
                    "Imported origin provenance test",
                    {
                        "event_type": "scrimmage",
                        "description": "First down rush",
                        "quarter": 1,
                        "down": 1,
                        "distance": 10,
                        "yards_gained": None,
                        "play_type": "run",
                    },
                    1,
                    series_number=1,
                )
                missing_play_id = _insert_imported_play(
                    cursor,
                    organization_id,
                    game_id,
                    "Imported origin provenance test",
                    {
                        "event_type": "scrimmage",
                        "description": "Rush with no reported situation or gain",
                        "quarter": 1,
                        "down": None,
                        "distance": None,
                        "yards_gained": None,
                        "play_type": "run",
                    },
                    2,
                    series_number=1,
                )
                cursor.execute(
                    """
                    SELECT id, down_origin, distance_origin, yards_gained_origin
                    FROM plays
                    WHERE organization_id = %s
                      AND id IN (%s, %s)
                    ORDER BY play_number
                    """,
                    (organization_id, reported_play_id, missing_play_id),
                )
                origins = cursor.fetchall()

        self.assertEqual(
            origins,
            [
                (reported_play_id, "source", "source", "unset"),
                (missing_play_id, "unset", "unset", "unset"),
            ],
        )

    def test_reviewed_source_replaces_auto_values_without_overwriting_manual_values(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-auto-source-precedence-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Precedence Team", "PCT"),
                )
                team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All', %s)
                    RETURNING id
                    """,
                    (organization_id, "Source precedence game", team_id),
                )
                game_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO plays (
                        organization_id, game_id, game_name, series_number,
                        play_number, quarter, game_time, down, distance,
                        rpn, yards_gained, result_reason, event_type,
                        possession_team_id, down_origin, distance_origin,
                        yards_gained_origin
                    )
                    VALUES (
                        %s, %s, %s, 1, 1, 1, '12:00', 1, 10,
                        'R', 4, 'Rush middle', 'scrimmage', %s,
                        'auto', 'auto', 'auto'
                    )
                    RETURNING id
                    """,
                    (organization_id, game_id, "Source precedence game", team_id),
                )
                play_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{
                "source_sequence": "1",
                "description": "Rush middle",
                "quarter": 1,
                "game_time": "12:00",
                "down": 1,
                "distance": 10,
                "yards_gained": 6,
                "play_type": "run",
                "possession_team_name": "Precedence Team",
            }],
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, existing_play_id
                    FROM play_import_reconciliations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND decision_status = 'pending'
                    """,
                    (organization_id, batch_id),
                )
                reconciliation = cursor.fetchone()
        self.assertIsNotNone(reconciliation)
        reconciliation_id, existing_play_id = reconciliation
        self.assertEqual(existing_play_id, play_id)

        apply_reconciliation_decision(
            get_connection, organization_id, reconciliation_id, "accepted"
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT down, distance, yards_gained,
                           down_origin, distance_origin, yards_gained_origin
                    FROM plays
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, play_id),
                )
                values = cursor.fetchone()
        self.assertEqual(
            values,
            (1, 10, 6, "source", "source", "source"),
        )

    def test_reviewed_source_does_not_fill_a_manually_cleared_field(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-manual-blank-precedence-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Manual Blank Team", "MBT"),
                )
                team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All', %s)
                    RETURNING id
                    """,
                    (organization_id, "Manual blank precedence game", team_id),
                )
                game_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO plays (
                        organization_id, game_id, game_name, series_number,
                        play_number, quarter, game_time, down, distance,
                        rpn, yards_gained, result_reason, event_type,
                        possession_team_id, down_origin, distance_origin,
                        yards_gained_origin
                    )
                    VALUES (
                        %s, %s, %s, 1, 1, 1, '12:00', 1, 10,
                        'R', NULL, 'Rush middle', 'scrimmage', %s,
                        'manual', 'manual', 'manual'
                    )
                    RETURNING id
                    """,
                    (organization_id, game_id, "Manual blank precedence game", team_id),
                )
                play_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{
                "source_sequence": "1",
                "description": "Rush middle",
                "quarter": 1,
                "game_time": "12:00",
                "down": 1,
                "distance": 10,
                "yards_gained": 6,
                "play_type": "run",
                "possession_team_name": "Manual Blank Team",
            }],
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, existing_play_id
                    FROM play_import_reconciliations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND decision_status = 'pending'
                    """,
                    (organization_id, batch_id),
                )
                reconciliation = cursor.fetchone()
        self.assertIsNotNone(reconciliation)
        reconciliation_id, existing_play_id = reconciliation
        self.assertEqual(existing_play_id, play_id)

        apply_reconciliation_decision(
            get_connection, organization_id, reconciliation_id, "accepted"
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT down, distance, yards_gained,
                           down_origin, distance_origin, yards_gained_origin
                    FROM plays
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, play_id),
                )
                values = cursor.fetchone()
        self.assertEqual(
            values,
            (1, 10, None, "manual", "manual", "manual"),
        )

    def test_timeline_only_batch_is_completed_without_manual_review(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-timeline-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, opponent, season,
                        location, scouting_focus, general_notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Timeline-only import test",
                        "Opponent", 2026, "Neutral", "All", "",
                    ),
                )
                game_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{"description": "Team timeout"}],
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT import_status, completed_at
                    FROM play_import_batches
                    WHERE id = %s AND organization_id = %s
                    """,
                    (batch_id, organization_id),
                )
                status, completed_at = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT record_status
                    FROM play_import_source_records
                    WHERE import_batch_id = %s
                    """,
                    (batch_id,),
                )
                source_status = cursor.fetchone()[0]

        self.assertEqual(status, "accepted")
        self.assertIsNotNone(completed_at)
        self.assertEqual(source_status, "ignored")


    def test_pre_sto_center_label_and_compound_team_stats_are_staged(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-presto-team-stat-layout-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "UAPB", "UAPB"),
                )
                home_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Prairie View A&M", "PVU"),
                )
                away_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_aliases (
                        organization_id, team_id, alias, alias_key
                    )
                    VALUES (%s, %s, %s, %s)
                    """,
                    (organization_id, away_team_id, "PVU", "pvu"),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Home', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Presto center-label stats",
                        home_team_id, away_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        # Diagnose team identity before exercising the full import pipeline.
        with get_connection() as connection:
            with connection.cursor() as cursor:
                game_teams = _load_game_team_context(
                    cursor, organization_id, game_id
                )
                game_team_ids = [team["id"] for team in game_teams]
                self.assertEqual(game_team_ids, [home_team_id, away_team_id])
                for source_label, expected_team_id in (
                    ("UAPB", home_team_id), ("PVU", away_team_id),
                ):
                    resolution = resolve_team(
                        cursor, organization_id, source_label,
                        allowed_team_ids=game_team_ids,
                    )
                    self.assertEqual(
                        resolution.get("team_id"), expected_team_id,
                        f"Could not resolve source team label {source_label!r}: {resolution}",
                    )

        sections = [{
            "section_type": "team_statistics",
            "stat_group": None,
            "source_table_index": 2,
            "source_table_heading": "Team Statistics",
            "headers": ["UAPB", "", "PVU"],
            "rows": [
                {"source_row_index": 1, "values": ["18", "FIRST DOWNS", "17"]},
                {
                    "source_row_index": 2,
                    "values": ["6-58", "PENALTIES: NUMBER-YARDS", "8-91"],
                },
                {
                    "source_row_index": 3,
                    "values": ["4-11", "THIRD-DOWN CONVERSIONS", "3-12"],
                },
            ],
        }]
        records = [{
            "description": "Presto-style team statistics table.",
            "event_type": "unknown",
            "record_kind": "source_page_context",
            "source_sections": sections,
        }]
        source_url = "https://stats.example.edu/football/boxscore"
        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            records,
            source_url=source_url,
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT team_id, stat_code, numeric_value, raw_value,
                           mapping_status
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                    ORDER BY team_id, stat_code
                    """,
                    (organization_id, batch_id),
                )
                rows = cursor.fetchall()

        actual = {
            (team_id, stat_code): (numeric_value, raw_value, mapping_status)
            for team_id, stat_code, numeric_value, raw_value, mapping_status in rows
        }
        self.assertEqual(len(rows), 10, f"Staged rows: {rows!r}")
        self.assertEqual(
            actual[(home_team_id, "team_first_downs")],
            (18.0, "18", "mapped"),
        )
        self.assertEqual(
            actual[(away_team_id, "team_first_downs")],
            (17.0, "17", "mapped"),
        )
        self.assertEqual(
            actual[(home_team_id, "penalties_team")],
            (6.0, "6-58", "mapped"),
        )
        self.assertEqual(
            actual[(home_team_id, "penalty_yards_team")],
            (58.0, "6-58", "mapped"),
        )
        self.assertEqual(
            actual[(away_team_id, "third_down_conversions")],
            (3.0, "3-12", "mapped"),
        )
        self.assertEqual(
            actual[(away_team_id, "third_down_attempts")],
            (12.0, "3-12", "mapped"),
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND team_id = %s AND stat_code = 'team_first_downs'
                    """,
                    (organization_id, batch_id, home_team_id),
                )
                home_first_down_observation_id = cursor.fetchone()[0]
        apply_source_stat_observation_decision(
            get_connection,
            organization_id,
            home_first_down_observation_id,
            "accepted",
        )
        reimported_batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            records,
            source_url=source_url,
        )
        self.assertNotEqual(reimported_batch_id, batch_id)
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(DISTINCT source_document_id)
                    FROM play_import_batches
                    WHERE organization_id = %s AND id = ANY(%s)
                    """,
                    (organization_id, [batch_id, reimported_batch_id]),
                )
                self.assertEqual(cursor.fetchone()[0], 1)
                cursor.execute(
                    """
                    SELECT id FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND team_id = %s AND stat_code = 'team_first_downs'
                    """,
                    (organization_id, reimported_batch_id, home_team_id),
                )
                reimported_observation_id = cursor.fetchone()[0]
        apply_source_stat_observation_decision(
            get_connection,
            organization_id,
            reimported_observation_id,
            "accepted",
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM team_game_stat_records t
                    JOIN stat_definitions d ON d.id = t.stat_definition_id
                    WHERE t.organization_id = %s
                      AND t.game_id = %s
                      AND t.team_id = %s
                      AND d.stat_code = 'team_first_downs'
                      AND t.data_origin = 'official_box_score'
                    """,
                    (organization_id, game_id, home_team_id),
                )
                accepted_credit_count = cursor.fetchone()[0]
        self.assertEqual(accepted_credit_count, 1)


    def test_uab_grouped_sidearm_team_stats_stage_by_category_context(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-uab-grouped-team-stat-layout-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Louisiana-Monroe", "ULM"),
                )
                ulm_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "UAB", "UAB"),
                )
                uab_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Home', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "UAB vs ULM grouped statistics",
                        uab_team_id, ulm_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        rows = [
            ["First Downs", "", ""],
            ["Total", "19", "23"],
            ["Rushing", "12", "17"],
            ["Passing", "4", "6"],
            ["Penalty", "3", "0"],
            ["Rushing", "", ""],
            ["Total (Net)", "201", "266"],
            ["Attempts", "43", "52"],
            ["Passing", "", ""],
            ["Total (Net)", "56", "115"],
            ["Comp.-Att.-Int.", "10 - 20 - 1", "8 - 16 - 1"],
            ["Total Offense", "", ""],
            ["Yards", "257", "381"],
            ["Plays", "63", "68"],
            ["Avg. / Play", "4.1", "5.6"],
            ["Penalties - Yds.", "1-5", "8-67"],
            ["Punting", "", ""],
            ["Punts - Yds.", "3-112", "0-0"],
            ["Kickoffs", "", ""],
            ["Total - Yds.", "4-258", "7-436"],
            ["Returns", "", ""],
            ["Punt: Total - Yds. - TDs", "0-0-0", "3-13-0"],
            ["Kickoff: Total - Yds. - TDs", "2-40-0", "1-15-0"],
            ["INT: Total - Yds. - TDs", "1-16-0", "1-3-0"],
            ["Fumble: Total - Yds. - TDs", "0-0-0", "0-0-0"],
            ["Miscellaneous", "", ""],
            ["Poss. Time", "28:07", "31:53"],
            ["3rd. Down Conv.", "3 of 12", "10 of 15"],
            ["4th. Down Conversions", "1 of 3", "0 of 1"],
            ["Red-Zone: Scores - Chances", "4-4", "1-1"],
            ["Sacks: Total - Yds.", "3-12", "2-5"],
            ["PAT: Total - Made", "2-2", "2-2"],
            ["2PT Conversion: Total - Made", "0 - 0", "0 - 0"],
            ["Field Goals: Total - Made", "2-2", "4-4"],
        ]
        sections = [{
            "section_type": "team_statistics",
            "stat_group": None,
            "source_table_index": 0,
            "source_table_heading": "Team Statistics",
            "headers": ["-", "ULM", "UAB"],
            "rows": [
                {"source_row_index": index, "values": values}
                for index, values in enumerate(rows, start=1)
            ],
        }]
        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            [{
                "description": "UAB grouped SIDEARM team statistics.",
                "event_type": "unknown",
                "record_kind": "source_page_context",
                "source_sections": sections,
            }],
            source_url=(
                "https://uabsports.com/sports/football/stats/2026/ulm/boxscore/22394"
            ),
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT team_id, stat_code, numeric_value, raw_value, mapping_status
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                    """,
                    (organization_id, batch_id),
                )
                observations = cursor.fetchall()

        actual = {
            (team_id, stat_code): (numeric_value, raw_value, mapping_status)
            for team_id, stat_code, numeric_value, raw_value, mapping_status
            in observations
            if stat_code
        }
        expected_uab = {
            "team_first_downs": 23.0,
            "team_rush_first_downs": 17.0,
            "team_pass_first_downs": 6.0,
            "team_rush_yards": 266.0,
            "team_rush_attempts": 52.0,
            "team_pass_yards": 115.0,
            "team_pass_completions": 8.0,
            "team_pass_attempts": 16.0,
            "team_interceptions_thrown": 1.0,
            "team_total_yards": 381.0,
            "team_plays": 68.0,
            "team_yards_per_play": 5.6,
            "penalties_team": 8.0,
            "penalty_yards_team": 67.0,
            "punts_team": 0.0,
            "gross_punt_yards_team": 0.0,
            "kickoffs_team": 7.0,
            "kickoff_yards_team": 436.0,
            "punt_returns_team": 3.0,
            "punt_return_yards_team": 13.0,
            "punt_return_touchdowns_team": 0.0,
            "kickoff_returns_team": 1.0,
            "kickoff_return_yards_team": 15.0,
            "kickoff_return_touchdowns_team": 0.0,
            "interceptions_team": 1.0,
            "interception_return_yards_team": 3.0,
            "interception_return_touchdowns_team": 0.0,
            "fumble_returns_team": 0.0,
            "fumble_return_yards_team": 0.0,
            "fumble_return_touchdowns_team": 0.0,
            "time_of_possession_seconds": 1913.0,
            "third_down_conversions": 10.0,
            "third_down_attempts": 15.0,
            "fourth_down_conversions": 0.0,
            "fourth_down_attempts": 1.0,
            "red_zone_scores": 1.0,
            "red_zone_attempts": 1.0,
            "sacks_team": 2.0,
            "sack_yards_team": 5.0,
            "extra_point_attempts_team": 2.0,
            "extra_points_made_team": 2.0,
            "two_point_attempts_team": 0.0,
            "two_point_conversions_team": 0.0,
            "field_goal_attempts_team": 4.0,
            "field_goals_made_team": 4.0,
        }
        for stat_code, expected_value in expected_uab.items():
            with self.subTest(stat_code=stat_code):
                numeric_value, _raw_value, mapping_status = actual[
                    (uab_team_id, stat_code)
                ]
                self.assertEqual(float(numeric_value), expected_value)
                self.assertEqual(mapping_status, "mapped")

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND stat_scope = 'team'
                      AND stat_code IS NULL
                      AND numeric_value IS NOT NULL
                      AND mapping_status = 'unmapped'
                    """,
                    (organization_id, batch_id),
                )
                reviewable_unknown_count = cursor.fetchone()[0]
        self.assertGreaterEqual(reviewable_unknown_count, 2)

        self.assertEqual(
            actual[(ulm_team_id, "team_first_downs")][0],
            19.0,
        )
        self.assertEqual(
            actual[(ulm_team_id, "team_rush_yards")][0],
            201.0,
        )
        self.assertEqual(
            actual[(ulm_team_id, "team_pass_yards")][0],
            56.0,
        )


    def test_linfield_diii_sidearm_statistics_stage_and_persist_for_both_teams(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-linfield-diii-sidearm-statistics-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Wartburg", "WAR"),
                )
                wartburg_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Linfield", "LIN"),
                )
                linfield_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Home', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Wartburg at Linfield DIII box score",
                        wartburg_id, linfield_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        # Real Linfield/Wartburg SIDEARM box-score shape: Statistic is the
        # first column, followed by both teams. Group headings change the
        # meaning of later labels such as Total (Net) and Attempts.
        rows = [
            ["First Downs", "", ""],
            ["Total", "18", "24"],
            ["Rushing", "", ""],
            ["Total (Net)", "65", "96"],
            ["Attempts", "25", "34"],
            ["Passing", "", ""],
            ["Total (Net)", "244", "289"],
            ["Comp.-Att.-Int.", "21-33-1", "31-40-0"],
            ["Total Offense", "", ""],
            ["Yards", "309", "385"],
            ["Plays", "58", "74"],
            ["Penalties - Yds.", "7-30", "9-91"],
            ["Red-Zone: Scores - Chances", "3-4", "4-4"],
            ["Sacks: Total - Yds.", "4-20", "1-8"],
        ]
        sections = [{
            "section_type": "team_statistics",
            "stat_group": None,
            "source_table_index": 0,
            "source_table_heading": "Team Statistics",
            "headers": ["Statistic", "WAR", "LIN"],
            "rows": [
                {"source_row_index": index, "values": values}
                for index, values in enumerate(rows, start=1)
            ],
        }]
        sections.extend([
            {
                "section_type": "player_statistics",
                "stat_group": "passing",
                "source_table_index": 1,
                "source_table_heading": "WAR - Passing",
                "headers": ["Player", "Cmp", "Att", "Yds", "TD", "Int", "Long", "Sack"],
                "rows": [{
                    "source_row_index": 1,
                    "values": ["Josh Papesh", "21", "33", "244", "1", "1", "35", "2"],
                }],
            },
            {
                "section_type": "player_statistics",
                "stat_group": "passing",
                "source_table_index": 2,
                "source_table_heading": "LIN - Passing",
                "headers": ["Player", "Cmp", "Att", "Yds", "TD", "Int", "Long", "Sack"],
                "rows": [{
                    "source_row_index": 1,
                    "values": ["Luke McNabb", "31", "40", "289", "2", "0", "25", "4"],
                }],
            },
        ])
        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            [{
                "description": "Linfield DIII SIDEARM team and player statistics.",
                "event_type": "unknown",
                "record_kind": "source_page_context",
                "source_sections": sections,
            }],
            source_url=(
                "https://golinfieldwildcats.com/sports/football/stats/2026/"
                "wartburg/boxscore/16126"
            ),
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, team_id, stat_code, numeric_value,
                           raw_value, mapping_status, review_status
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                    ORDER BY team_id, stat_code
                    """,
                    (organization_id, batch_id),
                )
                observations = cursor.fetchall()

        self.assertEqual(len(observations), 44, observations)
        self.assertTrue(all(row[5] == "mapped" for row in observations), observations)
        self.assertTrue(all(row[6] == "pending" for row in observations), observations)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT team_id, source_player_name, stat_code, numeric_value,
                           identity_status, player_id, game_player_participation_id
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND stat_scope = 'player'
                    ORDER BY team_id, stat_code
                    """,
                    (organization_id, batch_id),
                )
                player_observations = cursor.fetchall()
        self.assertEqual(len(player_observations), 14, player_observations)
        self.assertTrue(
            all(
                row[4] == "matched" and row[5] is not None and row[6] is not None
                for row in player_observations
            ),
            player_observations,
        )

        actual = {
            (team_id, stat_code): (float(value), raw_value)
            for _observation_id, team_id, stat_code, value, raw_value, _mapping, _review
            in observations
        }
        expected = {
            "team_first_downs": (18.0, "18"),
            "team_rush_yards": (65.0, "65"),
            "team_rush_attempts": (25.0, "25"),
            "team_pass_yards": (244.0, "244"),
            "team_pass_completions": (21.0, "21-33-1"),
            "team_pass_attempts": (33.0, "21-33-1"),
            "team_interceptions_thrown": (1.0, "21-33-1"),
            "team_total_yards": (309.0, "309"),
            "team_plays": (58.0, "58"),
            "penalties_team": (7.0, "7-30"),
            "penalty_yards_team": (30.0, "7-30"),
            "red_zone_scores": (3.0, "3-4"),
            "red_zone_attempts": (4.0, "3-4"),
            "sacks_team": (4.0, "4-20"),
            "sack_yards_team": (20.0, "4-20"),
        }
        for stat_code, expected_value in expected.items():
            with self.subTest(team="Wartburg", stat_code=stat_code):
                self.assertEqual(actual[(wartburg_id, stat_code)], expected_value)
        linfield_expected = {
            "team_first_downs": (24.0, "24"),
            "team_rush_yards": (96.0, "96"),
            "team_rush_attempts": (34.0, "34"),
            "team_pass_yards": (289.0, "289"),
            "team_pass_completions": (31.0, "31-40-0"),
            "team_pass_attempts": (40.0, "31-40-0"),
            "team_interceptions_thrown": (0.0, "31-40-0"),
            "team_total_yards": (385.0, "385"),
            "team_plays": (74.0, "74"),
            "penalties_team": (9.0, "9-91"),
            "penalty_yards_team": (91.0, "9-91"),
            "red_zone_scores": (4.0, "4-4"),
            "red_zone_attempts": (4.0, "4-4"),
            "sacks_team": (1.0, "1-8"),
            "sack_yards_team": (8.0, "1-8"),
        }
        for stat_code, expected_value in linfield_expected.items():
            with self.subTest(team="Linfield", stat_code=stat_code):
                self.assertEqual(actual[(linfield_id, stat_code)], expected_value)

        # Accept every staged source observation and verify that the canonical
        # team-game stat records are created for both teams.
        for observation_id, *_rest in observations:
            apply_source_stat_observation_decision(
                get_connection, organization_id, observation_id, "accepted"
            )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT t.team_id, d.stat_code, t.stat_value, t.data_origin,
                           t.record_status
                    FROM team_game_stat_records t
                    JOIN stat_definitions d ON d.id = t.stat_definition_id
                    WHERE t.organization_id = %s AND t.game_id = %s
                      AND t.data_origin = 'official_box_score'
                    """,
                    (organization_id, game_id),
                )
                persisted = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT import_status
                    FROM play_import_batches
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, batch_id),
                )
                batch_status = cursor.fetchone()[0]

        self.assertEqual(len(persisted), 30, persisted)
        self.assertTrue(all(row[3:] == ("official_box_score", "accepted") for row in persisted))
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT p.full_name, gp.team_id, d.stat_code, c.stat_value,
                           c.data_origin, c.record_status
                    FROM player_stat_credits c
                    JOIN stat_definitions d ON d.id = c.stat_definition_id
                    JOIN game_player_participation gp
                      ON gp.id = c.game_player_participation_id
                     AND gp.organization_id = c.organization_id
                    JOIN players p
                      ON p.id = gp.player_id AND p.organization_id = gp.organization_id
                    WHERE c.organization_id = %s AND c.game_id = %s
                      AND c.data_origin = 'official_box_score'
                    """,
                    (organization_id, game_id),
                )
                player_credits = cursor.fetchall()
        self.assertEqual(len(player_credits), 14, player_credits)
        self.assertTrue(
            all(row[4:] == ("official_box_score", "accepted") for row in player_credits),
            player_credits,
        )
        player_values = {
            (team_id, player_name, stat_code): float(value)
            for player_name, team_id, stat_code, value, _origin, _status
            in player_credits
        }
        for stat_code, expected_value in {
            "pass_completions": 21.0,
            "pass_attempts": 33.0,
            "pass_yards": 244.0,
            "pass_touchdowns": 1.0,
            "interceptions_thrown": 1.0,
            "pass_long": 35.0,
            "sacks_taken": 2.0,
        }.items():
            self.assertEqual(
                player_values[(wartburg_id, "Josh Papesh", stat_code)],
                expected_value,
            )
        for stat_code, expected_value in {
            "pass_completions": 31.0,
            "pass_attempts": 40.0,
            "pass_yards": 289.0,
            "pass_touchdowns": 2.0,
            "interceptions_thrown": 0.0,
            "pass_long": 25.0,
            "sacks_taken": 4.0,
        }.items():
            self.assertEqual(
                player_values[(linfield_id, "Luke McNabb", stat_code)],
                expected_value,
            )
        persisted_values = {
            (team_id, stat_code): float(value)
            for team_id, stat_code, value, _origin, _status in persisted
        }
        self.assertEqual(
            persisted_values[(wartburg_id, "team_first_downs")], 18.0
        )
        self.assertEqual(
            persisted_values[(linfield_id, "team_first_downs")], 24.0
        )
        self.assertEqual(
            persisted_values[(wartburg_id, "team_pass_completions")], 21.0
        )
        self.assertEqual(
            persisted_values[(linfield_id, "team_pass_completions")], 31.0
        )
        self.assertEqual(batch_status, "accepted")


    def test_staged_batch_preserves_standalone_identity_and_team_review_history(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("source-review-handoff-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "UAPB", "UAPB"),
                )
                home_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Prairie View A&M", "PVU"),
                )
                away_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    ) VALUES (%s, %s, 2026, 'active') RETURNING id
                    """,
                    (organization_id, away_team_id),
                )
                roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    ) VALUES (%s, %s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Trey Carter", "Trey", "Carter"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    ) VALUES (%s, %s, %s, '21')
                    """,
                    (organization_id, roster_id, player_id),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Neutral', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Source review handoff game",
                        home_team_id, away_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        records = [{
            "record_kind": "event",
            "source_order": 1,
            "description": "Trey Carter rushes left for 5 yards",
            "possession_team_name": "Prairie View A&M",
            "quarter": 1,
            "clock": "12:00",
            "down": 1,
            "distance": 10,
            "yards_gained": 5,
        }]
        participants = [{
            "player_id": player_id,
            "full_name": "Trey Carter",
            "team_id": away_team_id,
            "team_name": "Prairie View A&M",
            "jersey_number_snapshot": "21",
        }]
        teams = [
            {"id": home_team_id, "name": "UAPB", "abbreviation": "UAPB", "aliases": []},
            {
                "id": away_team_id,
                "name": "Prairie View A&M",
                "abbreviation": "PVU",
                "aliases": ["PVU"],
            },
        ]
        source_document = build_game_source_document(
            records,
            normalize_import_event_records(records),
            teams=teams,
            participants=participants,
            source_kind="website",
        )
        identity = next(
            item for item in source_document["player_identities"]
            if item["source_name"] == "Trey Carter"
        )
        identity_after = {
            "selected_player_id": player_id,
            "resolved_player_name": "Trey Carter",
            "identity_resolution_status": "accepted",
            "identity_review_status": "accepted",
            "review_status": "accepted",
        }
        identity.update(identity_after)
        attribution = next(
            item for item in source_document["team_attributions"]
            if item["attribution_type"] == "possession_team"
        )
        team_after = {
            "selected_team_id": away_team_id,
            "selected_team_name": "Prairie View A&M",
            "team_assignment_status": "resolved",
            "review_status": "corrected",
        }
        attribution.update(team_after)
        source_document["review_history"] = [
            {
                "item_type": "player_identity",
                "item_key": _source_document_review_item_key("player_identity", identity),
                "action": "accepted",
                "reviewer_user_id": 9001,
                "source_snapshot": _source_document_review_item_snapshot(
                    "player_identity", identity
                ),
                "after_payload": identity_after,
            },
            {
                "item_type": "team_attribution",
                "item_key": _source_document_review_item_key("team_attribution", attribution),
                "action": "corrected",
                "reviewer_user_id": 9001,
                "source_snapshot": _source_document_review_item_snapshot(
                    "team_attribution", attribution
                ),
                "after_payload": team_after,
            },
        ]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            records,
            source_intelligence_metadata={"game_source_document": source_document},
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT source_metadata -> 'game_source_document',
                           source_metadata -> 'source_intelligence'
                    FROM play_import_batches
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, batch_id),
                )
                staged_document, source_intelligence = cursor.fetchone()
                cursor.execute(
                    "SELECT COUNT(*) FROM plays WHERE organization_id = %s AND game_id = %s",
                    (organization_id, game_id),
                )
                canonical_play_count = cursor.fetchone()[0]
        self.assertEqual(len(staged_document["review_history"]), 2)
        staged_identity = next(
            item for item in staged_document["player_identities"]
            if item["source_name"] == "Trey Carter"
        )
        staged_attribution = next(
            item for item in staged_document["team_attributions"]
            if item["attribution_type"] == "possession_team"
        )
        self.assertEqual(staged_identity["identity_review_status"], "accepted")
        self.assertEqual(staged_identity["selected_player_id"], player_id)
        self.assertEqual(staged_attribution["review_status"], "corrected")
        self.assertEqual(staged_attribution["selected_team_id"], away_team_id)
        self.assertEqual(
            staged_document["coverage"]["team_attribution_coverage_statuses"]["resolved"],
            1,
        )
        self.assertEqual(
            len(source_intelligence["game_source_document"]["review_history"]), 2
        )
        self.assertEqual(canonical_play_count, 0)

    def test_prestosports_html_flows_through_sections_and_stat_observations(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-prestosports-html-database-integration-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "UAPB", "UAPB"),
                )
                uapb_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Prairie View A&M", "PVU"),
                )
                pvu_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_aliases (
                        organization_id, team_id, alias, alias_key
                    ) VALUES (%s, %s, %s, %s)
                    """,
                    (organization_id, pvu_id, "PVU", "pvu"),
                )
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    ) VALUES (%s, %s, 2026, 'active') RETURNING id
                    """,
                    (organization_id, pvu_id),
                )
                roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    ) VALUES (%s, %s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Trey Carter", "Trey", "Carter"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    ) VALUES (%s, %s, %s, '21')
                    """,
                    (organization_id, roster_id, player_id),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Neutral', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "PrestoSports HTML integration game",
                        uapb_id, pvu_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        html = """
        <html><head><title>Football Box Score</title></head><body>
          <h2>Play-by-Play</h2>
          <table id="pbp">
            <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th>
                <th>Yards</th><th>Team</th><th>Play</th></tr>
            <tr><td>1</td><td>12:34</td><td>1</td><td>10</td><td>5</td>
                <td>Prairie View A&amp;M</td>
                <td>Shotgun #21 Trey Carter rush middle for 5 yard gain</td></tr>
          </table>
          <h2>Team Statistics</h2>
          <table id="team-stats">
            <tr><th>Statistic</th><th>UAPB</th><th>PVU</th></tr>
            <tr><td>FIRST DOWNS</td><td>18</td><td>17</td></tr>
            <tr><td>PENALTIES: NUMBER-YARDS</td><td>6-58</td><td>8-91</td></tr>
            <tr><td>THIRD-DOWN CONVERSIONS</td><td>4-11</td><td>3-12</td></tr>
          </table>
          <h2>Individual Statistics</h2>
          <table id="player-passing">
            <tr><th>Team</th><th>Player</th><th>Comp</th><th>Att</th>
                <th>YDS</th><th>TD</th><th>INT</th></tr>
            <tr><td>Prairie View A&amp;M</td><td>Trey Carter</td>
                <td>2</td><td>3</td><td>35</td><td>1</td><td>0</td></tr>
          </table>
          <footer><a href="https://www.prestosports.com/">Powered by PrestoSports</a></footer>
        </body></html>
        """
        source_url = (
            "https://prestolivestats.com/trsxf0cbff3yjwgx/"
            "wc44999hn4kqia3y"
        )
        report = parse_website_html_with_report(html, source_url=source_url)
        self.assertEqual(report["provider"]["provider_family"], "prestosports")
        self.assertIn(
            "team_statistics",
            {section["section_type"] for section in report["source_sections"]},
        )
        self.assertIn(
            "player_statistics",
            {section["section_type"] for section in report["source_sections"]},
        )
        player_section = next(
            section for section in report["source_sections"]
            if section["section_type"] == "player_statistics"
        )
        self.assertEqual(player_section["stat_group"], "passing")

        records = parse_website_html(html, source_url=source_url)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source_provider_family"], "prestosports")
        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            records,
            source_url=source_url,
            source_document_content=html,
            source_intelligence_metadata={
                "recognized_mappings": [{
                    "source_label": "Down",
                    "canonical_field": "down",
                    "source": "local_rules",
                    "confidence": 0.99,
                }],
                "stat_intelligence": {
                    "recognized_mappings": [{
                        "source_label": "YDS",
                        "stat_scope": "player",
                        "stat_group": "passing",
                        "source_table_index": player_section.get("source_table_index"),
                        "canonical_stat_code": "pass_yards",
                        "source": "local_stat_catalog",
                        "confidence": 0.99,
                    }],
                    "review_labels": [],
                },
            },
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT section_type, COUNT(*)
                    FROM play_import_source_sections
                    WHERE organization_id = %s AND import_batch_id = %s
                    GROUP BY section_type
                    """,
                    (organization_id, batch_id),
                )
                stored_sections = dict(cursor.fetchall())
                cursor.execute(
                    """
                    SELECT stat_scope, stat_code, numeric_value, raw_value,
                           team_id, player_id, mapping_status, identity_status
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND import_batch_id = %s
                    """,
                    (organization_id, batch_id),
                )
                observations = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM play_import_reconciliations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND decision_status = 'pending'
                    """,
                    (organization_id, batch_id),
                )
                pending_plays = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT source_metadata
                    FROM play_import_batches
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, batch_id),
                )
                batch_metadata = cursor.fetchone()[0]
        if isinstance(batch_metadata, str):
            batch_metadata = json.loads(batch_metadata)

        self.assertEqual(
            stored_sections,
            {"team_statistics": 1, "player_statistics": 1},
        )
        self.assertEqual(pending_plays, 1)
        reconstructed = batch_metadata["game_source_document"]
        self.assertEqual(reconstructed["source_kind"], "website")
        self.assertGreater(reconstructed["section_count"], 0)
        self.assertGreater(reconstructed["fact_count"], 0)
        self.assertTrue(reconstructed["team_attributions"])
        self.assertTrue(reconstructed["player_identities"])
        self.assertGreaterEqual(
            reconstructed["coverage"]["coverage_statuses"]["mapped"], 1
        )
        self.assertNotIn("facts", reconstructed)
        self.assertNotIn("sections", reconstructed)
        by_stat = {
            (scope, code, team, player): (float(value), raw, mapping, identity)
            for scope, code, value, raw, team, player, mapping, identity in observations
        }
        self.assertEqual(
            by_stat[("team", "team_first_downs", uapb_id, None)],
            (18.0, "18", "mapped", "matched"),
        )
        self.assertEqual(
            by_stat[("team", "team_first_downs", pvu_id, None)],
            (17.0, "17", "mapped", "matched"),
        )
        self.assertEqual(
            by_stat[("player", "pass_yards", pvu_id, player_id)],
            (35.0, "35", "mapped", "matched"),
        )
        self.assertEqual(
            by_stat[("player", "pass_completions", pvu_id, player_id)][0],
            2.0,
        )
        self.assertEqual(
            by_stat[("player", "pass_attempts", pvu_id, player_id)][0],
            3.0,
        )

    def test_sidearm_website_html_flows_through_reconciliation_and_player_credits(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-sidearm-html-database-integration-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Prairie View A&M", "PVU"),
                )
                pvu_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Alabama A&M", "AMU"),
                )
                amu_team_id = cursor.fetchone()[0]
                roster_ids = {}
                for team_id in (pvu_team_id, amu_team_id):
                    cursor.execute(
                        """
                        INSERT INTO team_rosters (
                            organization_id, team_id, season, status
                        ) VALUES (%s, %s, 2026, 'active') RETURNING id
                        """,
                        (organization_id, team_id),
                    )
                    roster_ids[team_id] = cursor.fetchone()[0]
                player_ids = {}
                for team_id, full_name, first_name, last_name, jersey in (
                    (pvu_team_id, "Trey Carter", "Trey", "Carter", "21"),
                    (amu_team_id, "Deon Williams", "Deon", "Williams", "54"),
                ):
                    cursor.execute(
                        """
                        INSERT INTO players (
                            organization_id, full_name, first_name, last_name
                        ) VALUES (%s, %s, %s, %s) RETURNING id
                        """,
                        (organization_id, full_name, first_name, last_name),
                    )
                    player_id = cursor.fetchone()[0]
                    player_ids[full_name] = player_id
                    cursor.execute(
                        """
                        INSERT INTO roster_memberships (
                            organization_id, roster_id, player_id, jersey_number
                        ) VALUES (%s, %s, %s, %s)
                        """,
                        (organization_id, roster_ids[team_id], player_id, jersey),
                    )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Neutral', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "SIDEARM HTML integration game",
                        pvu_team_id, amu_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        html = """
        <html><head>
          <script src="https://assets.sidearmsports.com/responsive/js/main.js"></script>
        </head><body>
          <h2>Play-by-Play</h2>
          <table class="sidearm-table" id="pbp">
            <tr>
              <th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Yards</th>
              <th>Team</th><th>Play</th>
            </tr>
            <tr>
              <td>4</td><td>00:42</td><td>1</td><td>10</td><td>1</td>
              <td>Prairie View A&amp;M</td>
              <td>No Huddle-Shotgun #21 T.Carter rush middle for 1 yard gain to the AMU02</td>
            </tr>
          </table>
        </body></html>
        """
        source_url = "https://example.edu/sports/football/stats/2026/game/boxscore"
        report = parse_website_html_with_report(html, source_url=source_url)
        self.assertEqual(report["provider"]["provider_family"], "sidearm")
        self.assertEqual(report["table_inventory"][0]["section_type"], "play_by_play")
        records = parse_website_html(html, source_url=source_url)
        self.assertTrue(records)
        self.assertTrue(records[0].get("source_table_inventory"))

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "website",
            records,
            source_url=source_url,
            source_document_content=html,
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id
                    FROM play_import_reconciliations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND decision_status = 'pending'
                    """,
                    (organization_id, batch_id),
                )
                reconciliation_ids = [row[0] for row in cursor.fetchall()]
                cursor.execute(
                    """
                    SELECT section_type, COUNT(*)
                    FROM play_import_source_sections
                    WHERE organization_id = %s AND import_batch_id = %s
                    GROUP BY section_type
                    """,
                    (organization_id, batch_id),
                )
                stored_sections = dict(cursor.fetchall())
        self.assertEqual(len(reconciliation_ids), 1, reconciliation_ids)
        self.assertEqual(stored_sections, {})

        apply_reconciliation_decision(
            get_connection,
            organization_id,
            reconciliation_ids[0],
            "accepted",
            apply_participants=True,
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, possession_team_id, quarter, game_time, down,
                           distance, yards_gained
                    FROM plays
                    WHERE organization_id = %s AND game_id = %s
                    """,
                    (organization_id, game_id),
                )
                play = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT source_player_name, participant_role, match_status,
                           team_id, player_id
                    FROM play_action_participants
                    WHERE organization_id = %s AND game_id = %s
                    ORDER BY id
                    """,
                    (organization_id, game_id),
                )
                participants = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT d.stat_code, c.stat_value, c.data_origin,
                           c.record_status, c.play_id
                    FROM player_stat_credits c
                    JOIN stat_definitions d ON d.id = c.stat_definition_id
                    WHERE c.organization_id = %s AND c.game_id = %s
                    ORDER BY d.stat_code
                    """,
                    (organization_id, game_id),
                )
                credits = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT b.import_status, sd.intelligence_status,
                           sd.content_bytes, sd.content_encoding,
                           b.source_metadata
                    FROM play_import_batches b
                    JOIN source_documents sd
                      ON sd.id = b.source_document_id
                     AND sd.organization_id = b.organization_id
                    WHERE b.organization_id = %s AND b.id = %s
                    """,
                    (organization_id, batch_id),
                )
                (
                    batch_status, archive_status, archived_bytes,
                    encoding, batch_metadata,
                ) = cursor.fetchone()

        if isinstance(batch_metadata, str):
            batch_metadata = json.loads(batch_metadata)
        reconciliation_history = batch_metadata.get("reconciliation_review_history") or []
        self.assertTrue(any(
            item.get("reconciliation_id") == reconciliation_ids[0]
            and item.get("decision") == "accepted"
            for item in reconciliation_history
        ), reconciliation_history)
        self.assertIsNotNone(play)
        play_id, possession_team_id, quarter, clock, down, distance, yards = play
        self.assertEqual(possession_team_id, pvu_team_id)
        self.assertEqual((quarter, clock, down, distance), (4, "00:42", 1, 10))
        self.assertEqual(yards, 1)
        self.assertEqual(len(participants), 1, participants)
        self.assertTrue(
            any(
                row[2] in {"matched", "confirmed"}
                and row[3] == pvu_team_id and row[4] == player_ids["Trey Carter"]
                for row in participants
            ),
            participants,
        )
        self.assertTrue(
            any(
                code == "rush_yards" and value == 1
                and origin == "play_by_play_import" and status == "accepted"
                and credited_play_id == play_id
                for code, value, origin, status, credited_play_id in credits
            ),
            credits,
        )
        self.assertEqual(batch_status, "accepted")
        self.assertEqual(archive_status, "preserved")
        self.assertEqual(decode_source_document(archived_bytes, encoding), html.encode("utf-8"))

    def test_import_auto_creates_unmatched_player_and_adds_detected_team_roster(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-auto-player-team-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "University of Arkansas at Pine Bluff", "UAPB"),
                )
                uapb_team_id = cursor.fetchone()[0]
                save_team_alias(
                    cursor, organization_id, uapb_team_id, "Golden Lions", "nickname"
                )
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Alcorn State", "ALCN"),
                )
                opponent_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "PBP automatic identity test",
                        uapb_team_id, opponent_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{
                "description": "#21 T.Carter rush middle for 5 yards",
                "quarter": 1,
                "clock": "12:00",
                "down": 1,
                "distance": 10,
                "possession_team_name": "Golden Lions",
            }],
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT source_metadata -> 'detected_team_names'
                    FROM play_import_batches
                    WHERE id = %s AND organization_id = %s
                    """,
                    (batch_id, organization_id),
                )
                detected_team_names = cursor.fetchone()[0]
                self.assertIn("University of Arkansas at Pine Bluff", detected_team_names)

                cursor.execute(
                    """
                    SELECT c.match_status, c.player_id, c.team_id,
                           c.game_player_participation_id, p.full_name,
                           p.needs_identity_review, gp.participation_status,
                           c.action_type
                    FROM play_import_participant_candidates c
                    JOIN players p
                      ON p.id = c.player_id
                     AND p.organization_id = c.organization_id
                    JOIN game_player_participation gp
                      ON gp.id = c.game_player_participation_id
                     AND gp.organization_id = c.organization_id
                    WHERE c.organization_id = %s
                      AND c.game_id = %s
                    """,
                    (organization_id, game_id),
                )
                candidate = cursor.fetchone()
                self.assertIsNotNone(candidate)
                self.assertEqual(candidate[0], "confirmed")
                self.assertEqual(candidate[2], uapb_team_id)
                self.assertEqual(candidate[4], "T.Carter")
                self.assertTrue(candidate[5])
                self.assertEqual(candidate[6], "unknown")
                self.assertEqual(candidate[7], "rush_or_ball_advance")

                cursor.execute(
                    """
                    SELECT tr.id, rm.jersey_number
                    FROM team_rosters tr
                    JOIN roster_memberships rm
                      ON rm.organization_id = tr.organization_id
                     AND rm.roster_id = tr.id
                    WHERE tr.organization_id = %s
                      AND tr.team_id = %s
                      AND tr.season = 2026
                      AND rm.player_id = %s
                    """,
                    (organization_id, uapb_team_id, candidate[1]),
                )
                membership = cursor.fetchone()
                self.assertIsNotNone(membership)
                self.assertEqual(membership[1], "21")

                cursor.execute(
                    """
                    SELECT id
                    FROM play_import_reconciliations
                    WHERE organization_id = %s AND import_batch_id = %s
                      AND decision_status = 'pending'
                    """,
                    (organization_id, batch_id),
                )
                reconciliation_id = cursor.fetchone()[0]

        apply_reconciliation_decision(
            get_connection,
            organization_id,
            reconciliation_id,
            "accepted",
            apply_participants=True,
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT gp.participation_status, COUNT(pp.id),
                           COUNT(credits.id)
                    FROM game_player_participation gp
                    LEFT JOIN play_participants pp
                      ON pp.organization_id = gp.organization_id
                     AND pp.game_id = gp.game_id
                     AND pp.game_player_participation_id = gp.id
                    LEFT JOIN player_stat_credits credits
                      ON credits.organization_id = gp.organization_id
                     AND credits.game_id = gp.game_id
                     AND credits.game_player_participation_id = gp.id
                     AND credits.data_origin = 'play_by_play_import'
                    WHERE gp.organization_id = %s
                      AND gp.game_id = %s
                    GROUP BY gp.id, gp.participation_status
                    """,
                    (organization_id, game_id),
                )
                result = cursor.fetchone()
                self.assertEqual(result[0], "played")
                self.assertGreaterEqual(result[1], 1)
                self.assertGreaterEqual(result[2], 1)


    def test_source_possession_conflict_does_not_credit_player_to_wrong_team(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-player-team-conflict-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name)
                    VALUES (%s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Home Team"),
                )
                home_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name)
                    VALUES (%s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Away Team"),
                )
                away_team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    )
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Taylor Carter", "Taylor", "Carter"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    )
                    VALUES (%s, %s, 2026, 'active')
                    RETURNING id
                    """,
                    (organization_id, away_team_id),
                )
                roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    )
                    VALUES (%s, %s, %s, '21')
                    """,
                    (organization_id, roster_id, player_id),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "PBP team conflict game",
                        home_team_id, away_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            [{
                "description": "#21 T.Carter rush middle for 5 yards",
                "quarter": 1,
                "clock": "12:00",
                "down": 1,
                "distance": 10,
                "possession_team_name": "Home Team",
            }],
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT match_status, player_id, team_id, notes
                    FROM play_import_participant_candidates
                    WHERE organization_id = %s AND game_id = %s
                    """,
                    (organization_id, game_id),
                )
                candidate = cursor.fetchone()
                self.assertEqual(candidate[0], "ambiguous")
                self.assertEqual(candidate[1], player_id)
                self.assertEqual(candidate[2], away_team_id)
                self.assertIn("conflicts", candidate[3])
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM players
                    WHERE organization_id = %s
                    """,
                    (organization_id,),
                )
                self.assertEqual(cursor.fetchone()[0], 1)


    def test_manual_resolution_binds_ambiguous_candidate_to_existing_player(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("manual-pbp-player-resolution-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name)
                    VALUES (%s, %s), (%s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Manual Resolution Home",
                        organization_id, "Manual Resolution Away",
                    ),
                )
                home_team_id, away_team_id = [row[0] for row in cursor.fetchall()]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    )
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (organization_id, "Thomas Carter", "Thomas", "Carter"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    )
                    VALUES (%s, %s, 2026, 'Home', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "Manual player resolution game",
                        home_team_id, away_team_id,
                    ),
                )
                game_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO play_import_batches (
                        organization_id, game_id, source_type, import_status
                    )
                    VALUES (%s, %s, 'clipboard', 'parsed')
                    RETURNING id
                    """,
                    (organization_id, game_id),
                )
                batch_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO play_import_source_records (
                        organization_id, import_batch_id, source_sequence,
                        source_text, normalized_event_type
                    )
                    VALUES (%s, %s, 1, %s, 'scrimmage')
                    RETURNING id
                    """,
                    (organization_id, batch_id, "#21 T.Carter rush middle"),
                )
                source_record_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO play_import_participant_candidates (
                        organization_id, game_id, source_record_id,
                        source_jersey_number, source_player_name, role_guess,
                        side_of_ball, match_status, confidence, notes
                    )
                    VALUES (
                        %s, %s, %s, '21', 'Thomas Carter', 'fumble_recovery',
                        'defense', 'ambiguous', 0.5, 'Duplicate roster identity.'
                    )
                    RETURNING id
                    """,
                    (organization_id, game_id, source_record_id),
                )
                candidate_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO plays (
                        organization_id, game_id, game_name, play_number,
                        event_type, possession_team_id, result_reason
                    )
                    VALUES (%s, %s, %s, 1, 'scrimmage', %s, 'Fumble recovery')
                    RETURNING id
                    """,
                    (
                        organization_id, game_id,
                        "Manual player resolution game", home_team_id,
                    ),
                )
                play_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO play_actions (
                        organization_id, game_id, play_id, source_record_id,
                        action_sequence, action_type,
                        possession_team_before_id, possession_team_after_id
                    )
                    VALUES (%s, %s, %s, %s, 1, 'interception', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, game_id, play_id, source_record_id,
                        home_team_id, home_team_id,
                    ),
                )
                action_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO play_action_participants (
                        organization_id, game_id, play_id, action_id,
                        source_record_id, participant_candidate_id,
                        source_player_name, source_jersey_number,
                        participant_role, side_of_ball, match_status, confidence
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, 'Thomas Carter', '21',
                            'fumble_recovery', 'defense', 'ambiguous', 0.5)
                    """,
                    (
                        organization_id, game_id, play_id, action_id,
                        source_record_id, candidate_id,
                    ),
                )

        result = resolve_existing_player_candidate(
            get_connection,
            organization_id,
            candidate_id,
            player_id,
            away_team_id,
        )
        # A coach-owned manual role must survive a later source-role correction.
        with get_connection() as connection:
            with connection.cursor() as cursor:
                manual_role_id = save_play_participant(
                    cursor,
                    organization_id,
                    game_id,
                    play_id,
                    result["participation_id"],
                    "tackler",
                    side_of_ball="defense",
                    data_origin="manual",
                    notes="Coach-owned role must not be overwritten.",
                )

        role_result = correct_participant_candidate_role(
            get_connection,
            organization_id,
            candidate_id,
            "interceptor",
            reviewer_user_id=None,
        )
        self.assertTrue(role_result["changed"])
        self.assertEqual(role_result["previous_role"], "fumble_recovery")
        self.assertEqual(role_result["role"], "interceptor")
        self.assertEqual(role_result["side_of_ball"], "defense")

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT match_status, player_id, team_id,
                           game_player_participation_id, confidence,
                           role_guess, side_of_ball
                    FROM play_import_participant_candidates
                    WHERE id = %s AND organization_id = %s
                    """,
                    (candidate_id, organization_id),
                )
                candidate = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM players
                    WHERE organization_id = %s
                      AND full_name = 'Thomas Carter'
                    """,
                    (organization_id,),
                )
                identity_count = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT player_id, team_id, match_status, confidence,
                           participant_role, side_of_ball
                    FROM play_action_participants
                    WHERE organization_id = %s AND participant_candidate_id = %s
                    """,
                    (organization_id, candidate_id),
                )
                action_participant = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT possession_team_before_id, possession_team_after_id,
                           possession_transition_reason
                    FROM play_actions
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, action_id),
                )
                possession_transition = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT id, participation_role, data_origin, notes
                    FROM play_participants
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, manual_role_id),
                )
                manual_role = cursor.fetchone()

        self.assertEqual(candidate[0], "confirmed")
        self.assertEqual(candidate[1], player_id)
        self.assertEqual(candidate[2], away_team_id)
        self.assertIsNotNone(candidate[3])
        self.assertEqual(float(candidate[4]), 1.0)
        self.assertEqual(candidate[5], "interceptor")
        self.assertEqual(candidate[6], "defense")
        self.assertEqual(identity_count, 1)
        self.assertEqual(action_participant[0], player_id)
        self.assertEqual(action_participant[1], away_team_id)
        self.assertEqual(action_participant[2], "confirmed")
        self.assertEqual(float(action_participant[3]), 1.0)
        self.assertEqual(action_participant[4], "interceptor")
        self.assertEqual(action_participant[5], "defense")
        self.assertEqual(possession_transition[0], home_team_id)
        self.assertEqual(possession_transition[1], away_team_id)
        self.assertEqual(possession_transition[2], "interception")

        # A corrected role alone must not contradict the underlying action.
        # If the source action says fumble recovery, an interceptor label
        # cannot manufacture an interception turnover.
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE play_actions
                    SET action_type = 'fumble_recovery'
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, action_id),
                )
        correct_participant_candidate_role(
            get_connection, organization_id, candidate_id, "fumble_recovery"
        )
        correct_participant_candidate_role(
            get_connection, organization_id, candidate_id, "interceptor"
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT possession_team_before_id, possession_team_after_id,
                           possession_transition_reason
                    FROM play_actions
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, action_id),
                )
                contradictory_transition = cursor.fetchone()
        self.assertEqual(
            contradictory_transition,
            (home_team_id, home_team_id, None),
        )

        # A role correction cannot manufacture a turnover when the resolved
        # player's assigned team is the same team that already has possession.
        # This is the exact side-of-ball/team mismatch risk: the role says
        # defense, but the identity belongs to the current offense.
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE play_import_participant_candidates
                    SET team_id = %s
                    WHERE organization_id = %s AND id = %s
                    """,
                    (home_team_id, organization_id, candidate_id),
                )
                cursor.execute(
                    """
                    UPDATE play_action_participants
                    SET team_id = %s
                    WHERE organization_id = %s AND participant_candidate_id = %s
                    """,
                    (home_team_id, organization_id, candidate_id),
                )
                cursor.execute(
                    """
                    UPDATE play_actions
                    SET action_type = 'interception'
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, action_id),
                )
        # Force a real role transition so the production recalculation runs
        # against the deliberately conflicting team assignment.
        correct_participant_candidate_role(
            get_connection, organization_id, candidate_id, "fumble_recovery"
        )
        correct_participant_candidate_role(
            get_connection, organization_id, candidate_id, "interceptor"
        )
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT possession_team_before_id, possession_team_after_id,
                           possession_transition_reason
                    FROM play_actions
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, action_id),
                )
                same_team_transition = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT team_id, participant_role, side_of_ball
                    FROM play_action_participants
                    WHERE organization_id = %s AND participant_candidate_id = %s
                    """,
                    (organization_id, candidate_id),
                )
                same_team_participant = cursor.fetchone()
        self.assertEqual(same_team_participant, (home_team_id, "interceptor", "defense"))
        self.assertEqual(
            same_team_transition,
            (home_team_id, home_team_id, None),
            "An interceptor assigned to the possessing team must not flip possession.",
        )
        self.assertEqual(manual_role[0], manual_role_id)
        self.assertEqual(manual_role[1], "tackler")
        self.assertEqual(manual_role[2], "manual")
        self.assertIn("Coach-owned role", manual_role[3])
        self.assertTrue(result["manually_resolved"])



    def test_intelligence_stat_mapping_is_persisted_as_canonical_player_stat(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    ("pbp-intelligence-stat-mapping-test",),
                )
                organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Prairie View A&M", "PVU"),
                )
                team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Alabama A&M", "AMU"),
                )
                opponent_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    ) VALUES (%s, %s, 2026, 'active') RETURNING id
                    """,
                    (organization_id, team_id),
                )
                roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    ) VALUES (%s, %s, %s, %s) RETURNING id
                    """,
                    (organization_id, "Trey Carter", "Trey", "Carter"),
                )
                player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    ) VALUES (%s, %s, %s, %s)
                    """,
                    (organization_id, roster_id, player_id, "21"),
                )
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, season, location,
                        scouting_focus, home_team_id, away_team_id
                    ) VALUES (%s, %s, 2026, 'Neutral', 'All', %s, %s)
                    RETURNING id
                    """,
                    (
                        organization_id, "PBP intelligence stat mapping game",
                        team_id, opponent_id,
                    ),
                )
                game_id = cursor.fetchone()[0]

        intelligence_metadata = {
            "stat_intelligence": {
                "context": "college_football_pbp",
                "recognized_mappings": [{
                    "source_label": "Total Passing Yards",
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "canonical_stat_code": "pass_yards",
                    "source_table_index": 1,
                    "confidence": 0.99,
                    "source": "shared_intelligence",
                    "explanation": "Contextual passing-yard mapping.",
                }],
            },
        }
        records = [{
            "description": "Q1 15:00, 1st and 10, Trey Carter pass for 35 yards",
            "quarter": 1,
            "game_time": "15:00",
            "down": 1,
            "distance": 10,
            "possession_team_name": "Prairie View A&M",
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "passing",
                "source_table_index": 1,
                "source_table_heading": "Prairie View A&M Passing",
                "source_table_caption": "Player passing statistics",
                "headers": ["Player", "Total Passing Yards", "Net Passing Yardage"],
                "rows": [{
                    "source_row_index": 1,
                    "values": ["Trey Carter", "35", "30"],
                }],
            }],
        }]
        batch_id = create_import_batch(
            get_connection,
            organization_id,
            game_id,
            "clipboard",
            records,
            source_document_content="Original PBP source-stat evidence",
            source_intelligence_metadata=intelligence_metadata,
        )

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT source_stat_label, stat_code, numeric_value,
                           mapping_status, identity_status, player_id, team_id
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND game_id = %s
                      AND import_batch_id = %s
                    """,
                    (organization_id, game_id, batch_id),
                )
                observation = cursor.fetchone()

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT source_metadata -> 'source_intelligence'
                    FROM play_import_batches
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, batch_id),
                )
                stored_intelligence = cursor.fetchone()[0]
        self.assertEqual(stored_intelligence, intelligence_metadata)

        self.assertIsNotNone(observation)
        self.assertEqual(observation[0], "Total Passing Yards")
        self.assertEqual(observation[1], "pass_yards")
        self.assertEqual(float(observation[2]), 35.0)
        self.assertEqual(observation[3], "mapped")
        self.assertEqual(observation[4], "matched")
        self.assertEqual(observation[5], player_id)
        self.assertEqual(observation[6], team_id)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, stat_code, mapping_status, review_status
                    FROM play_import_stat_observations
                    WHERE organization_id = %s AND game_id = %s
                      AND import_batch_id = %s
                      AND source_stat_label = 'Net Passing Yardage'
                    """,
                    (organization_id, game_id, batch_id),
                )
                unknown_observation = cursor.fetchone()

        self.assertIsNotNone(unknown_observation)
        self.assertIsNone(unknown_observation[1])
        self.assertEqual(unknown_observation[2], "unmapped")
        self.assertEqual(unknown_observation[3], "pending")

        with self.assertRaisesRegex(ValueError, "does not match"):
            map_source_stat_observations(
                get_connection, organization_id, batch_id,
                "Net Passing Yardage", "player", "passing", "rush_yards",
                header_signature="player|total passing yards|net passing yardage",
                source_table_index=1,
            )
        with self.assertRaisesRegex(ValueError, "not a player-scope"):
            map_source_stat_observations(
                get_connection, organization_id, batch_id,
                "Net Passing Yardage", "player", "passing", "team_pass_yards",
                header_signature="player|total passing yards|net passing yardage",
                source_table_index=1,
            )

        with self.assertRaisesRegex(ValueError, "No matching source-stat observations"):
            map_source_stat_observations(
                get_connection,
                organization_id,
                batch_id,
                "Net Passing Yardage",
                "player",
                "passing",
                "pass_yards",
                header_signature="player|att|yards|rush|td",
                source_table_index=1,
            )

        with self.assertRaisesRegex(ValueError, "source table could not be uniquely identified"):
            map_source_stat_observations(
                get_connection,
                organization_id,
                batch_id,
                "Net Passing Yardage",
                "player",
                "passing",
                "pass_yards",
                header_signature="player|total passing yards|net passing yardage",
            )

        mapping_result = map_source_stat_observations(
            get_connection,
            organization_id,
            batch_id,
            "Net Passing Yardage",
            "player",
            "passing",
            "pass_yards",
            header_signature="player|total passing yards|net passing yardage",
            source_table_index=1,
        )
        self.assertEqual(mapping_result["mapped_count"], 1)
        self.assertEqual(mapping_result["stat_code"], "pass_yards")
        self.assertEqual(mapping_result["observation_ids"], [unknown_observation[0]])

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT stat_code, mapping_status, stat_definition_id
                    FROM play_import_stat_observations
                    WHERE id = %s AND organization_id = %s
                    """,
                    (unknown_observation[0], organization_id),
                )
                mapped_observation = cursor.fetchone()
        self.assertEqual(mapped_observation[0], "pass_yards")
        self.assertEqual(mapped_observation[1], "mapped")
        self.assertIsNotNone(mapped_observation[2])

        stat_record_id = apply_source_stat_observation_decision(
            get_connection, organization_id, unknown_observation[0], "accepted"
        )
        self.assertIsNotNone(stat_record_id)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT stat_value, data_origin, record_status
                    FROM player_stat_credits
                    WHERE id = %s AND organization_id = %s
                    """,
                    (stat_record_id, organization_id),
                )
                accepted_credit = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT source_metadata -> 'review_history',
                           source_metadata -> 'game_source_document'
                    FROM play_import_batches
                    WHERE id = %s AND organization_id = %s
                    """,
                    (batch_id, organization_id),
                )
                review_history, reconstructed_metadata = cursor.fetchone()
        self.assertEqual(float(accepted_credit[0]), 30.0)
        self.assertEqual(accepted_credit[1], "official_box_score")
        self.assertEqual(accepted_credit[2], "accepted")
        self.assertGreaterEqual(
            reconstructed_metadata["coverage"]["coverage_statuses"]["mapped"], 1
        )
        self.assertTrue(any(
            item.get("action") == "mapping_applied"
            and unknown_observation[0] in (
                (item.get("after_payload") or {}).get("mapped_observation_ids") or []
            )
            for item in review_history
        ), review_history)
        self.assertTrue(any(
            item.get("item_type") == "source_stat_observation"
            and item.get("item_id") == unknown_observation[0]
            and item.get("action") == "accepted"
            for item in review_history
        ), review_history)


if __name__ == "__main__":
    unittest.main()
