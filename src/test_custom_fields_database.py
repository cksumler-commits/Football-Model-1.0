"""PostgreSQL integration tests for organization custom-field values."""

import unittest
from uuid import uuid4

from custom_fields_repository import (
    create_custom_field_definition,
    load_custom_field_values,
    save_custom_field_value,
    set_custom_field_active,
    update_custom_field_definition,
)
from database import get_connection
from database_migrations import apply_database_migrations


class CustomFieldValueDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apply_database_migrations()

    def setUp(self):
        token = uuid4().hex[:10]
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                    (f"custom-fields-{token}",),
                )
                self.organization_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO teams (organization_id, name)
                    VALUES (%s, %s) RETURNING id
                    """,
                    (self.organization_id, "Custom Field Team"),
                )
                self.team_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO players (
                        organization_id, full_name, first_name, last_name
                    )
                    VALUES (%s, %s, %s, %s) RETURNING id
                    """,
                    (self.organization_id, "Test Player", "Test", "Player"),
                )
                self.player_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO staff (organization_id, full_name)
                    VALUES (%s, %s) RETURNING id
                    """,
                    (self.organization_id, "Test Coach"),
                )
                self.staff_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO team_rosters (
                        organization_id, team_id, season, status
                    )
                    VALUES (%s, %s, 2026, 'active') RETURNING id
                    """,
                    (self.organization_id, self.team_id),
                )
                self.roster_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_memberships (
                        organization_id, roster_id, player_id, jersey_number
                    )
                    VALUES (%s, %s, %s, '12') RETURNING id
                    """,
                    (self.organization_id, self.roster_id, self.player_id),
                )
                self.player_membership_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO roster_staff_memberships (
                        organization_id, roster_id, staff_id, role_title
                    )
                    VALUES (%s, %s, %s, 'Assistant Coach') RETURNING id
                    """,
                    (self.organization_id, self.roster_id, self.staff_id),
                )
                self.staff_membership_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO games (
                        organization_id, name, location, scouting_focus
                    )
                    VALUES (%s, %s, 'Home', 'All') RETURNING id
                    """,
                    (self.organization_id, "Custom Field Game"),
                )
                self.game_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO plays (organization_id, game_id, down, distance)
                    VALUES (%s, %s, 1, 10) RETURNING id
                    """,
                    (self.organization_id, self.game_id),
                )
                self.play_id = cursor.fetchone()[0]

        with get_connection() as connection:
            self.fields = {
                "player_identity": create_custom_field_definition(
                    connection, self.organization_id, "recruiting_region",
                    "Recruiting Region", "player_identity", "text",
                ),
                "staff_identity": create_custom_field_definition(
                    connection, self.organization_id, "staff_specialty",
                    "Staff Specialty", "staff_identity", "text",
                ),
                "roster": create_custom_field_definition(
                    connection, self.organization_id, "roster_role",
                    "Roster Role", "both", "dropdown",
                    options=["Captain", "Starter", "Coach"],
                ),
                "team": create_custom_field_definition(
                    connection, self.organization_id, "program_identity",
                    "Program Identity", "team", "long_text",
                ),
                "game": create_custom_field_definition(
                    connection, self.organization_id, "game_date_note",
                    "Game Date Note", "game", "date",
                ),
                "play": create_custom_field_definition(
                    connection, self.organization_id, "assignment_correct",
                    "Assignment Correct", "play", "boolean",
                ),
            }

    def test_values_round_trip_for_all_supported_record_scopes(self):
        with get_connection() as connection:
            save_custom_field_value(
                connection, self.organization_id, "player_identity",
                self.player_id, self.fields["player_identity"], "Southeast",
            )
            save_custom_field_value(
                connection, self.organization_id, "staff_identity",
                self.staff_id, self.fields["staff_identity"], "Linebackers",
            )
            save_custom_field_value(
                connection, self.organization_id, "player",
                self.player_membership_id, self.fields["roster"], "Captain",
            )
            save_custom_field_value(
                connection, self.organization_id, "staff",
                self.staff_membership_id, self.fields["roster"], "Coach",
            )
            save_custom_field_value(
                connection, self.organization_id, "team",
                self.team_id, self.fields["team"], "Multiple-front defense",
            )
            save_custom_field_value(
                connection, self.organization_id, "game",
                self.game_id, self.fields["game"], "2026-11-21",
            )
            save_custom_field_value(
                connection, self.organization_id, "play",
                self.play_id, self.fields["play"], True,
            )

        with get_connection() as connection:
            self.assertEqual(
                load_custom_field_values(
                    connection, self.organization_id, "player_identity", self.player_id
                )[self.fields["player_identity"]],
                "Southeast",
            )
            self.assertEqual(
                load_custom_field_values(
                    connection, self.organization_id, "staff_identity", self.staff_id
                )[self.fields["staff_identity"]],
                "Linebackers",
            )
            self.assertEqual(
                load_custom_field_values(
                    connection, self.organization_id, "player", self.player_membership_id
                )[self.fields["roster"]],
                "Captain",
            )
            self.assertEqual(
                load_custom_field_values(
                    connection, self.organization_id, "staff", self.staff_membership_id
                )[self.fields["roster"]],
                "Coach",
            )
            self.assertEqual(
                load_custom_field_values(
                    connection, self.organization_id, "team", self.team_id
                )[self.fields["team"]],
                "Multiple-front defense",
            )
            self.assertEqual(
                load_custom_field_values(
                    connection, self.organization_id, "game", self.game_id
                )[self.fields["game"]],
                "2026-11-21",
            )
            self.assertIs(
                load_custom_field_values(
                    connection, self.organization_id, "play", self.play_id
                )[self.fields["play"]],
                True,
            )

    def test_scope_and_organization_boundaries_are_enforced(self):
        with get_connection() as connection:
            with self.assertRaisesRegex(ValueError, "applies to team"):
                save_custom_field_value(
                    connection, self.organization_id, "play", self.play_id,
                    self.fields["team"], "Wrong scope",
                )
            cursor = connection.cursor()
            cursor.execute(
                "INSERT INTO organizations (name) VALUES (%s) RETURNING id",
                (f"other-custom-fields-{uuid4().hex[:10]}",),
            )
            other_organization_id = cursor.fetchone()[0]
            with self.assertRaisesRegex(ValueError, "does not belong"):
                save_custom_field_value(
                    connection, other_organization_id, "team", self.team_id,
                    self.fields["team"], "Cross-organization",
                )
            cursor.close()

    def test_choice_option_changes_preserve_historical_values(self):
        with get_connection() as connection:
            save_custom_field_value(
                connection, self.organization_id, "player",
                self.player_membership_id, self.fields["roster"], "Starter",
            )
            update_custom_field_definition(
                connection,
                self.organization_id,
                self.fields["roster"],
                "Roster Role",
                description="Role assigned for this season",
                options=["Captain", "Coach"],
                section_name="Team",
                display_order=2,
            )
            with self.assertRaisesRegex(ValueError, "active option"):
                save_custom_field_value(
                    connection, self.organization_id, "player",
                    self.player_membership_id, self.fields["roster"], "Starter",
                )
            save_custom_field_value(
                connection, self.organization_id, "player",
                self.player_membership_id, self.fields["roster"], "Coach",
            )

        with get_connection() as connection:
            values = load_custom_field_values(
                connection, self.organization_id, "player", self.player_membership_id
            )
            self.assertEqual(values[self.fields["roster"]], "Coach")

    def test_deactivation_preserves_values_and_blocks_new_edits(self):
        with get_connection() as connection:
            save_custom_field_value(
                connection, self.organization_id, "team", self.team_id,
                self.fields["team"], "Defensive identity",
            )
            set_custom_field_active(
                connection, self.organization_id, self.fields["team"], False
            )
            with self.assertRaisesRegex(ValueError, "inactive"):
                save_custom_field_value(
                    connection, self.organization_id, "team", self.team_id,
                    self.fields["team"], "Changed identity",
                )

        with get_connection() as connection:
            values = load_custom_field_values(
                connection, self.organization_id, "team", self.team_id
            )
        self.assertEqual(values[self.fields["team"]], "Defensive identity")


if __name__ == "__main__":
    unittest.main()
