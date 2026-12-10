import unittest

from football_stat_catalog import (
    ALL_STATS,
    PLAYER_STATS,
    TEAM_STATS,
    categories,
    stats_for_category,
    validate_stat_value,
)


class FootballStatCatalogTests(unittest.TestCase):
    def test_stat_codes_are_unique(self):
        codes = [stat.code for stat in ALL_STATS]
        self.assertEqual(len(codes), len(set(codes)))

    def test_catalog_covers_core_player_groups(self):
        expected = {
            "Passing", "Rushing", "Receiving", "Blocking", "Defense",
            "Coverage", "Kicking", "Punting", "Returns",
            "Ball Security", "Discipline", "Participation", "Scoring",
        }
        self.assertTrue(expected.issubset(set(categories("player"))))

    def test_catalog_has_player_and_team_scopes(self):
        self.assertGreater(len(PLAYER_STATS), 80)
        self.assertGreater(len(TEAM_STATS), 20)
        self.assertTrue(all(stat.scope == "player" for stat in PLAYER_STATS))
        self.assertTrue(all(stat.scope == "team" for stat in TEAM_STATS))

    def test_derived_stats_are_not_manual_entry_fields_by_default(self):
        rushing = stats_for_category("Rushing")
        self.assertNotIn("yards_per_rush", {stat.code for stat in rushing})
        all_rushing = stats_for_category("Rushing", include_derived=True)
        self.assertIn("yards_per_rush", {stat.code for stat in all_rushing})

    def test_blank_is_unknown_and_zero_is_valid(self):
        self.assertIsNone(validate_stat_value("rush_yards", ""))
        self.assertEqual(validate_stat_value("rush_yards", "0"), 0)

    def test_non_finite_values_are_rejected(self):
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "finite"):
                    validate_stat_value("rush_yards", value)

    def test_count_stats_require_whole_numbers(self):
        with self.assertRaisesRegex(ValueError, "whole number"):
            validate_stat_value("rush_attempts", "1.5")

    def test_signed_yardage_is_allowed_but_non_signed_yardage_is_rejected(self):
        self.assertEqual(validate_stat_value("rush_yards", -1), -1)
        with self.assertRaisesRegex(ValueError, "negative"):
            validate_stat_value("sack_yards_lost", -1)
        with self.assertRaises(KeyError):
            validate_stat_value("made_up_stat", 1)


if __name__ == "__main__":
    unittest.main()
