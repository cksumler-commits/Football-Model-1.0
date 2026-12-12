import unittest

from football_play_language import interpret_football_language


class FootballPlayLanguageTests(unittest.TestCase):
    def test_pass_and_defensive_tackle_are_multiple_phases_on_one_play(self):
        result = interpret_football_language("Jones pass complete to Smith for 12 yards, tackled by Brown")
        self.assertEqual(result["active_phases"], ["defense", "offense"])
        self.assertIn("offensive_action", result["active_categories"])
        self.assertIn("defensive_action", result["active_categories"])

    def test_fumble_alone_does_not_confirm_possession(self):
        result = interpret_football_language("Smith rushes for 4 yards and fumbles")
        self.assertEqual(result["possession_status"], "possible_change_unconfirmed")

    def test_interception_with_named_recovery_is_still_not_team_assignment(self):
        result = interpret_football_language("Pass intercepted by John Smith")
        self.assertEqual(result["possession_status"], "change_evidence_with_named_recovery")
        self.assertFalse(any("possession_team" in item for item in result["evidence"]))

    def test_negated_interception_is_not_active_turnover_evidence(self):
        result = interpret_football_language("No interception on the play; pass complete for 8 yards")
        self.assertEqual(result["possession_status"], "no_change_signal_detected")
        interceptions = [item for item in result["evidence"] if item["code"] == "interception"]
        self.assertTrue(interceptions)
        self.assertTrue(all(item["negated"] for item in interceptions))

    def test_pass_breakup_is_defensive_action_not_turnover(self):
        result = interpret_football_language("Pass broken up by the defender")
        self.assertIn("defensive_action", result["active_categories"])
        self.assertEqual(result["possession_status"], "no_change_signal_detected")

    def test_punt_and_return_are_special_teams_evidence(self):
        result = interpret_football_language("Punt 42 yards, returned 9 yards")
        self.assertIn("special_teams", result["active_phases"])
        self.assertEqual(result["possession_status"], "no_change_signal_detected")

    def test_negated_touchdown_is_not_active_scoring_evidence(self):
        result = interpret_football_language("No touchdown; runner stopped at the 2")
        self.assertNotIn("scoring_evidence", result["active_categories"])

    def test_negation_does_not_leak_across_clauses(self):
        result = interpret_football_language("No penalty; touchdown scored")
        self.assertIn("scoring_evidence", result["active_categories"])

    def test_pass_interference_is_not_misclassified_as_an_offensive_pass(self):
        result = interpret_football_language("Defensive pass interference, 15 yards")
        self.assertNotIn("offensive_action", result["active_categories"])
        self.assertIn("penalty", result["active_categories"])


    def test_point_after_touchdown_does_not_create_touchdown_signal(self):
        result = interpret_football_language("Point after touchdown is good")
        self.assertIn("special_teams_action", result["active_categories"])
        touchdown = [item for item in result["evidence"] if item["code"] == "touchdown"]
        self.assertFalse(touchdown)

    def test_safety_blitz_is_not_scoring_evidence(self):
        result = interpret_football_language("Safety blitz pressures the quarterback")
        self.assertNotIn("scoring_evidence", result["active_categories"])

    def test_fumble_does_not_assign_defensive_phase(self):
        result = interpret_football_language("Smith rushes for 4 yards and fumbles")
        self.assertEqual(result["active_phases"], ["offense"])

    def test_interception_return_is_not_assumed_to_be_special_teams(self):
        result = interpret_football_language("Pass intercepted and returned 30 yards")
        # An interception is still an offensive pass attempt plus a defensive action.
        self.assertEqual(result["active_phases"], ["defense", "offense"])
        self.assertNotIn("special_teams", result["active_phases"])


if ( __name__ == "__main__"):
    unittest.main()
