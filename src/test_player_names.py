import unittest

from player_names import (
    build_full_name,
    clean_name_part,
    find_exact_player_duplicates,
    format_player_name,
)


class FakeCursor:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.query = None
        self.params = None

    def execute(self, query, params):
        self.query = query
        self.params = params

    def fetchall(self):
        return self.rows


class PlayerNameTests(unittest.TestCase):

    def test_build_full_name_includes_middle_and_suffix(self):
        self.assertEqual(
            build_full_name("John", "Michael", "Smith", "Jr."),
            "John Michael Smith Jr.",
        )

    def test_clean_name_part_normalizes_whitespace(self):
        self.assertEqual(clean_name_part("  De  La   Cruz "), "De La Cruz")
        self.assertIsNone(clean_name_part("   "))

    def test_preferred_name_is_used_for_roster_display(self):
        self.assertEqual(
            format_player_name(
                "John Michael Smith Jr.",
                "John", "Michael", "Smith", "Jr.", "Mike",
            ),
            "Mike Smith Jr.",
        )

    def test_full_display_preserves_legal_name_without_preferred_name(self):
        self.assertEqual(
            format_player_name(
                "John Michael Smith Jr.",
                "John", "Michael", "Smith", "Jr.", None,
            ),
            "John Michael Smith Jr.",
        )

    def test_middle_initial_format(self):
        self.assertEqual(
            format_player_name(
                "John Michael Smith Jr.",
                "John", "Michael", "Smith", "Jr.", None,
                style="middle_initial",
            ),
            "John M. Smith Jr.",
        )

    def test_initials_format(self):
        self.assertEqual(
            format_player_name(
                "John Michael Smith Jr.",
                "John", "Michael", "Smith", "Jr.", None,
                style="initials",
            ),
            "J. M. Smith Jr.",
        )

    def test_exact_duplicate_query_compares_all_identity_fields(self):
        cursor = FakeCursor([(17, "John Michael Smith Jr.", "Mike")])
        identity = {
            "full_name": "John Michael Smith Jr.",
            "first_name": "John",
            "middle_name": "Michael",
            "last_name": "Smith",
            "suffix": "Jr.",
            "preferred_name": "Mike",
        }

        result = find_exact_player_duplicates(
            cursor, 4, identity, exclude_player_id=22
        )

        self.assertEqual(result, cursor.rows)
        self.assertEqual(len(cursor.params), 8)
        self.assertIn("middle_name", cursor.query)
        self.assertIn("preferred_name", cursor.query)
        self.assertIn("id <> %s", cursor.query)
        self.assertEqual(cursor.params[0], 4)
        self.assertEqual(cursor.params[-1], 22)


if __name__ == "__main__":
    unittest.main()
