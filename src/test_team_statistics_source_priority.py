import unittest

from team_statistics_page import _choose_game_stat_values


class TeamStatisticsSourcePriorityTests(unittest.TestCase):
    def test_coach_entered_value_has_highest_priority(self):
        records = [
            (98, "official_box_score", "2026-12-01"),
            (75, "calculated", "2026-12-02"),
            (81, "manual", "2026-12-03"),
        ]
        self.assertEqual(_choose_game_stat_values(records, "manual"), [81])

    def test_calculated_play_value_beats_official_reference(self):
        records = [
            (98, "official_box_score", "2026-12-03"),
            (75, "calculated", "2026-12-02"),
        ]
        self.assertEqual(_choose_game_stat_values(records, "manual"), [75])

    def test_official_reference_is_fallback_when_no_coach_or_calculated_value(self):
        records = [
            (98, "official_box_score", "2026-12-03"),
            (91, "source_reported", "2026-12-02"),
        ]
        self.assertEqual(_choose_game_stat_values(records, "manual"), [98])


if __name__ == "__main__":
    unittest.main()
