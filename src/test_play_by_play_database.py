"""Database-backed play-by-play staging regressions; run against the CI test DB."""

import unittest

from database import get_connection
from game_participation import sync_game_roster_participants
from play_by_play_import import _insert_imported_play, create_import_batch


class PlayByPlayDatabaseTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
