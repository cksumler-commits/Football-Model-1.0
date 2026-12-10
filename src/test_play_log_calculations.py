import unittest

from play_log_calculations import (
    advance_yardline,
    calculate_next_down_distance,
    calculate_play_log_updates,
    calculate_yards_gained,
    find_yardline_gain_conflicts,
    yardline_progress,
)


class YardlineCalculationTests(unittest.TestCase):
    def test_same_half_gain(self):
        self.assertEqual(calculate_yards_gained(40, 34), 6)

    def test_crossing_midfield_uses_signed_coordinate(self):
        self.assertEqual(calculate_yards_gained(-49, 49), 2)
        self.assertEqual(calculate_yards_gained(-40, -45), 5)
        self.assertEqual(yardline_progress(-40), 40)
        self.assertEqual(yardline_progress(40), 60)

    def test_invalid_or_unknown_yardlines_stay_unknown(self):
        self.assertIsNone(yardline_progress(0))
        self.assertIsNone(calculate_yards_gained(None, 40))
        self.assertIsNone(calculate_yards_gained(40, 60))

    def test_advance_yardline_same_side_and_across_midfield(self):
        self.assertEqual(advance_yardline(-40, 7), -47)
        self.assertEqual(advance_yardline(-49, 7), 44)
        self.assertEqual(advance_yardline(44, -7), -49)

    def test_advance_yardline_does_not_guess_outside_field(self):
        self.assertIsNone(advance_yardline(-1, -2))
        self.assertIsNone(advance_yardline(1, 100))
        self.assertIsNone(advance_yardline(None, 7))

    def test_goal_to_go_distance_is_capped_by_yards_to_goal(self):
        self.assertEqual(calculate_next_down_distance(1, 10, 10, 2), (1, 2))

    def test_first_down_resets_distance(self):
        self.assertEqual(calculate_next_down_distance(2, 7, 7, 35), (1, 10))

    def test_negative_gain_increases_distance(self):
        self.assertEqual(calculate_next_down_distance(2, 6, -4), (3, 10))

    def test_failed_fourth_down_is_not_guessed(self):
        self.assertIsNone(calculate_next_down_distance(4, 2, 1))


class PlaySequenceCalculationTests(unittest.TestCase):
    def make_play(self, play_id, series, down=None, distance=None,
                  yardline=None, yards=None, possession=1, **extra):
        result = {
            "id": play_id,
            "series_number": series,
            "down": down,
            "distance": distance,
            "yardline": yardline,
            "yardline_origin": "manual" if yardline is not None else "unset",
            "yards_gained": yards,
            "possession_team_id": possession,
            "event_type": None,
            "rpn": "R",
            "drive_ended": False,
            "down_origin": "unset",
            "distance_origin": "unset",
            "yards_gained_origin": "unset",
        }
        result.update(extra)
        return result

    def test_derives_gain_and_next_down_distance(self):
        plays = [
            self.make_play(1, 1, 1, 10, 40),
            self.make_play(2, 1, yardline=34),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertEqual(updates[1]["yards_gained"], 6)
        self.assertEqual(updates[1]["yards_gained_origin"], "auto")
        self.assertEqual(updates[2]["down"], 2)
        self.assertEqual(updates[2]["distance"], 4)

    def test_manual_gain_derives_next_down_and_distance_without_next_yardline(self):
        plays = [
            self.make_play(1, 1, 2, 5, 40, yards=5),
            self.make_play(2, 1),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertEqual(updates[2]["down"], 1)
        self.assertEqual(updates[2]["distance"], 10)

    def test_source_reported_gain_is_not_replaced(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=7,
                yards_gained_origin="source"
            ),
            self.make_play(2, 1, yardline=46),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertNotIn("yards_gained", updates.get(1, {}))

    def test_does_not_overwrite_manual_values(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=7,
                yards_gained_origin="manual",
            ),
            self.make_play(
                2, 1, down=2, distance=3, yardline=34,
                down_origin="manual", distance_origin="manual",
            ),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertNotIn("yards_gained", updates.get(1, {}))
        self.assertNotIn("down", updates.get(2, {}))
        self.assertNotIn("distance", updates.get(2, {}))

    def test_manually_cleared_fields_are_not_repopulated(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, -40,
                yards_gained=None, yards_gained_origin="manual",
            ),
            self.make_play(
                2, 1, down=None, distance=None, yardline=-34,
                down_origin="manual", distance_origin="manual",
            ),
        ]
        self.assertEqual(calculate_play_log_updates(plays), {})

    def test_manual_gain_populates_next_yardline(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=7,
                yards_gained_origin="manual",
            ),
            self.make_play(2, 1),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertEqual(updates[2]["yardline"], 33)
        self.assertEqual(updates[2]["yardline_origin"], "auto")

    def test_manual_gain_change_recalculates_auto_yardlines_downstream(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=12,
                yards_gained_origin="manual",
            ),
            self.make_play(
                2, 1, yardline=30, yards=5,
                yardline_origin="auto", yards_gained_origin="manual",
            ),
            self.make_play(3, 1, yardline=None),
        ]
        updates = calculate_play_log_updates(
            plays, edited_fields_by_play={1: {"yards_gained"}}
        )
        self.assertEqual(updates[2]["yardline"], 28)
        self.assertEqual(updates[3]["yardline"], 23)

    def test_fixed_manual_gain_and_yardline_mismatch_is_reported(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=7,
                yards_gained_origin="manual",
            ),
            self.make_play(
                2, 1, yardline=35, yardline_origin="manual",
            ),
        ]
        conflicts = find_yardline_gain_conflicts(plays)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["entered_gain"], 7)
        self.assertEqual(conflicts[0]["yardline_gain"], 5)

    def test_manual_or_source_yardline_is_never_overwritten(self):
        for origin in ("manual", "source"):
            plays = [
                self.make_play(
                    1, 1, 1, 10, 40, yards=7,
                    yards_gained_origin="manual",
                ),
                self.make_play(
                    2, 1, yardline=35, yardline_origin=origin,
                ),
            ]
            updates = calculate_play_log_updates(plays)
            self.assertNotIn("yardline", updates.get(2, {}))

    def test_explicit_gain_edit_recalculates_manual_next_yardline_and_situation(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=7,
                yards_gained_origin="manual",
            ),
            self.make_play(
                2, 1, down=3, distance=8, yardline=35,
                down_origin="manual", distance_origin="manual",
                yardline_origin="manual",
            ),
        ]
        updates = calculate_play_log_updates(
            plays, edited_fields_by_play={1: {"yards_gained"}}
        )
        self.assertEqual(updates[2]["yardline"], 33)
        self.assertEqual(updates[2]["down"], 2)
        self.assertEqual(updates[2]["distance"], 3)
        self.assertEqual(updates[2]["yardline_origin"], "auto")

    def test_explicit_gain_wins_when_gain_and_next_yardline_are_both_edited(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=7,
                yards_gained_origin="manual",
            ),
            self.make_play(2, 1, yardline=35, yardline_origin="manual"),
        ]
        updates = calculate_play_log_updates(
            plays,
            edited_fields_by_play={
                1: {"yards_gained"},
                2: {"yardline"},
            },
        )
        self.assertEqual(updates[2]["yardline"], 33)

    def test_explicit_gain_edit_propagates_yardlines_through_the_drive(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=7,
                yards_gained_origin="manual",
            ),
            self.make_play(
                2, 1, 2, 3, 35, yards=5,
                yards_gained_origin="manual", yardline_origin="manual",
            ),
            self.make_play(
                3, 1, 1, 10, 30,
                yardline_origin="manual",
            ),
        ]
        updates = calculate_play_log_updates(
            plays, edited_fields_by_play={1: {"yards_gained"}}
        )
        self.assertEqual(updates[2]["yardline"], 33)
        self.assertEqual(updates[3]["yardline"], 28)

    def test_explicit_yardline_edit_recalculates_previous_gain(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=5,
                yards_gained_origin="manual",
            ),
            self.make_play(
                2, 1, down=3, distance=5, yardline=34,
                down_origin="manual", distance_origin="manual",
                yardline_origin="manual",
            ),
        ]
        updates = calculate_play_log_updates(
            plays, edited_fields_by_play={2: {"yardline"}}
        )
        self.assertEqual(updates[1]["yards_gained"], 6)
        self.assertEqual(updates[2]["down"], 2)
        self.assertEqual(updates[2]["distance"], 4)

    def test_clears_auto_yardline_when_previous_play_becomes_ineligible(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, rpn="N",
            ),
            self.make_play(
                2, 1, yardline=33, yardline_origin="auto",
            ),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertIsNone(updates[2]["yardline"])
        self.assertEqual(updates[2]["yardline_origin"], "auto")

    def test_does_not_calculate_across_drives_or_possessions(self):
        plays = [
            self.make_play(1, 1, 1, 10, 40, drive_ended=True),
            self.make_play(2, 2, yardline=46),
        ]
        self.assertEqual(calculate_play_log_updates(plays), {})

        plays = [
            self.make_play(1, 1, 1, 10, 40, possession=1),
            self.make_play(2, 1, yardline=46, possession=2),
        ]
        self.assertEqual(calculate_play_log_updates(plays), {})

    def test_penalty_and_turnover_results_are_not_guessed_from_yardlines(self):
        for reason in ("Holding penalty enforced", "Fumble recovered by defense", "Interception"):
            plays = [
                self.make_play(1, 1, 1, 10, 40, result_reason=reason),
                self.make_play(2, 1, yardline=46),
            ]
            self.assertEqual(calculate_play_log_updates(plays), {})

    def test_non_scrimmage_next_record_does_not_supply_gain_position(self):
        plays = [
            self.make_play(1, 1, 1, 10, 40),
            self.make_play(2, 1, yardline=46, event_type="kickoff"),
        ]
        self.assertEqual(calculate_play_log_updates(plays), {})

    def test_no_play_does_not_advance_situation(self):
        plays = [
            self.make_play(1, 1, 1, 10, 40, rpn="N"),
            self.make_play(2, 1, yardline=40),
        ]
        self.assertEqual(calculate_play_log_updates(plays), {})

    def test_clears_auto_down_distance_when_drive_boundary_is_added(self):
        plays = [
            self.make_play(1, 1, 1, 10, 40, drive_ended=True),
            self.make_play(
                2, 2, down=2, distance=4,
                down_origin="auto", distance_origin="auto",
            ),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertIsNone(updates[2]["down"])
        self.assertIsNone(updates[2]["distance"])

    def test_clears_auto_situation_after_possession_changes(self):
        plays = [
            self.make_play(1, 1, 1, 10, 40, possession=1),
            self.make_play(
                2, 1, down=2, distance=4, yardline=34, possession=2,
                down_origin="auto", distance_origin="auto",
            ),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertIsNone(updates[2]["down"])
        self.assertIsNone(updates[2]["distance"])

    def test_recalculates_auto_fields_but_not_manual_fields(self):
        plays = [
            self.make_play(
                1, 1, 1, 10, 40, yards=6,
                yards_gained_origin="auto"
            ),
            self.make_play(
                2, 1, yardline=35, down=2, distance=4,
                down_origin="auto", distance_origin="auto"
            ),
        ]
        updates = calculate_play_log_updates(plays)
        self.assertEqual(updates[1]["yards_gained"], 5)
        self.assertEqual(updates[2]["distance"], 5)


if __name__ == "__main__":
    unittest.main()