"""Database-backed play-by-play staging regressions; run against the CI test DB."""

import unittest

from database import get_connection
from play_by_play_import import create_import_batch


class PlayByPlayDatabaseTests(unittest.TestCase):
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
