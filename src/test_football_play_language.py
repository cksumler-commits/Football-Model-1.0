import unittest

from football_play_language import interpret_football_language


class FootballPlayLanguageTests(unittest.TestCase):
    def test_pass_and_defensive_tackle_are_multiple_phases_on_one_play(self):
        result = interpret_football_language(
            "Jones pass complete to Smith for 12 yards, tackled by Brown"
        )
        self.assertEqual(result["active_phases"], ["defense", "offense"])
        self.assertIn("offensive_action", result["active_categories"])
        self.assertIn("defensive_action", result["active_categories"])

    def test_fumble_alone_does_not_confirm_possession(self):
        result = interpret_football_language("Smith rushes for 4 yards and fumbles")
        self.assertEqual(result["possession_status"], "possible_change_unconfirmed")
        self.assertIsNone(result["possession_assignment"])

    def test_named_interception_actor_is_not_a_possession_assignment(self):
        result = interpret_football_language("Pass intercepted by John Smith")
        self.assertEqual(result["possession_status"], "change_evidence_with_named_actor")
        self.assertIsNone(result["possession_assignment"])

    def test_named_fumble_recovery_is_not_a_team_assignment(self):
        result = interpret_football_language("Fumble recovered by Team A")
        self.assertEqual(result["possession_status"], "change_evidence_with_named_actor")
        self.assertIsNone(result["possession_assignment"])

    def test_negated_interception_is_not_active_turnover_evidence(self):
        result = interpret_football_language(
            "No interception on the play; pass complete for 8 yards"
        )
        self.assertEqual(result["possession_status"], "no_change_signal_detected")
        interceptions = [item for item in result["evidence"] if item["code"] == "interception"]
        self.assertTrue(interceptions)
        self.assertTrue(all(item["negated"] for item in interceptions))

    def test_completion_and_incompletion_are_explicit_pass_outcomes(self):
        complete = interpret_football_language("Pass complete to Smith for 8 yards")
        incomplete = interpret_football_language("Pass incomplete, intended for Jones")
        self.assertIn("pass_outcome", complete["active_categories"])
        self.assertIn("completion", [item["code"] for item in complete["evidence"]])
        self.assertIn("incompletion", [item["code"] for item in incomplete["evidence"]])

    def test_overturned_interception_is_retained_but_not_active_turnover_evidence(self):
        result = interpret_football_language("Interception overturned after review")
        evidence = [item for item in result["evidence"] if item["code"] == "interception"]
        self.assertTrue(evidence)
        self.assertTrue(evidence[0]["negated"])
        self.assertEqual(result["possession_status"], "no_change_signal_detected")

    def test_pass_breakup_is_defensive_action_not_turnover(self):
        result = interpret_football_language("Pass broken up by the defender")
        self.assertIn("defensive_action", result["active_categories"])
        self.assertEqual(result["possession_status"], "no_change_signal_detected")

    def test_pass_interference_is_not_misclassified_as_offensive_pass(self):
        result = interpret_football_language("Defensive pass interference, 15 yards")
        self.assertNotIn("offensive_action", result["active_categories"])
        self.assertIn("penalty", result["active_categories"])

    def test_punt_and_return_are_special_teams_evidence(self):
        result = interpret_football_language("Punt 42 yards, returned 9 yards")
        self.assertIn("special_teams", result["active_phases"])
        self.assertIn("return_action", result["active_categories"])
        self.assertEqual(result["possession_status"], "no_change_signal_detected")

    def test_interception_return_is_not_assumed_to_be_special_teams(self):
        result = interpret_football_language("Pass intercepted and returned 30 yards")
        self.assertEqual(result["active_phases"], ["defense", "offense"])
        self.assertNotIn("special_teams", result["active_phases"])

    def test_negated_touchdown_is_not_active_scoring_evidence(self):
        result = interpret_football_language("No touchdown; runner stopped at the 2")
        self.assertNotIn("scoring_evidence", result["active_categories"])

    def test_negation_does_not_leak_across_clauses(self):
        result = interpret_football_language("No penalty; touchdown scored")
        self.assertIn("scoring_evidence", result["active_categories"])

    def test_point_after_touchdown_does_not_create_touchdown_signal(self):
        result = interpret_football_language("Point after touchdown is good")
        self.assertIn("special_teams_action", result["active_categories"])
        self.assertFalse(any(
            item["code"] == "touchdown" for item in result["evidence"]
        ))

    def test_safety_blitz_is_not_scoring_evidence(self):
        result = interpret_football_language("Safety blitz pressures the quarterback")
        self.assertNotIn("scoring_evidence", result["active_categories"])

    def test_fumble_does_not_assign_defensive_phase(self):
        result = interpret_football_language("Smith rushes for 4 yards and fumbles")
        self.assertEqual(result["active_phases"], ["offense"])

    def test_sack_is_defensive_evidence_not_an_offensive_rush(self):
        result = interpret_football_language("Quarterback sacked for a loss of 7 yards")
        self.assertIn("defensive_action", result["active_categories"])
        self.assertNotIn("offensive_action", result["active_categories"])

    def test_admin_and_no_play_signals_are_separate_from_scrimmage_actions(self):
        result = interpret_football_language("Timeout. No play due to a false start.")
        self.assertIn("administrative_event", result["active_categories"])
        self.assertIn("no_play_evidence", result["active_categories"])
        self.assertIn("penalty", result["active_categories"])

    def test_evidence_spans_reproduce_exact_source_text(self):
        description = "Smith fumbles; no touchdown."
        result = interpret_football_language(description)
        for item in result["evidence"]:
            self.assertEqual(
                description[item["start"]:item["end"]],
                item["matched_text"],
            )


if __name__ == "__main__":
    unittest.main()
