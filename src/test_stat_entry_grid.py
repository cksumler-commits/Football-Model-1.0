import unittest

from stat_entry_grid import GridStat, StatEntryGrid


class StatEntryGridValidationTests(unittest.TestCase):
    def test_negative_yardage_is_valid(self):
        stat = GridStat("rush_yards", "Rushing Yards", "", "yards")
        self.assertEqual(StatEntryGrid._validate_value(stat, "-3"), -3)

    def test_negative_yardage_rate_is_valid(self):
        stat = GridStat(
            "yards_per_attempt", "Yards per Attempt", "", "yards_per_attempt"
        )
        self.assertEqual(StatEntryGrid._validate_value(stat, "-0.5"), -0.5)

    def test_negative_non_signed_yardage_is_rejected(self):
        stat = GridStat("sack_yards_lost", "Sack Yards Lost", "", "yards")
        with self.assertRaisesRegex(ValueError, "cannot be negative"):
            StatEntryGrid._validate_value(stat, "-3")

    def test_non_finite_values_are_rejected(self):
        stat = GridStat("rush_yards", "Rushing Yards", "", "yards")
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "finite"):
                    StatEntryGrid._validate_value(stat, value)

    def test_negative_count_is_rejected(self):
        stat = GridStat("tackles", "Tackles", "", "count")
        with self.assertRaisesRegex(ValueError, "cannot be negative"):
            StatEntryGrid._validate_value(stat, "-1")


if __name__ == "__main__":
    unittest.main()
