import unittest

from play_by_play_core import (
    EVENT_ADMIN,
    EVENT_FIELD_GOAL,
    EVENT_KICKOFF,
    EVENT_PENALTY_ONLY,
    EVENT_NO_PLAY,
    EVENT_PUNT,
    EVENT_QUARTER_BREAK,
    EVENT_REPLAY,
    EVENT_SCRIMMAGE,
    EVENT_TIMEOUT,
    EVENT_TRY,
    EVENT_UNKNOWN,
    classify_event,
    normalize_event,
    normalize_events,
)


class PlayByPlayCoreTests(unittest.TestCase):
    def test_classifies_common_event_types_before_scrimmage_words(self):
        cases = [
            ("Team Timeout", EVENT_TIMEOUT),
            ("Replay review: call stands", EVENT_REPLAY),
            ("End of the 1st Quarter", EVENT_QUARTER_BREAK),
            ("Field goal attempt is good", EVENT_FIELD_GOAL),
            ("Kickoff 65 yards", EVENT_KICKOFF),
            ("Punt 42 yards", EVENT_PUNT),
            ("Two-point conversion attempt", EVENT_TRY),
            ("Penalty on the play", EVENT_PENALTY_ONLY),
            ("No Play - False Start", EVENT_NO_PLAY),
            ("Media timeout", EVENT_ADMIN),
            ("No huddle shotgun rush middle for 4 yards", EVENT_SCRIMMAGE),
            ("Pass incomplete", EVENT_SCRIMMAGE),
            ("", EVENT_UNKNOWN),
        ]
        for description, expected in cases:
            with self.subTest(description=description):
                self.assertEqual(classify_event(description), expected)

    def test_explicit_provider_type_takes_precedence(self):
        self.assertEqual(
            classify_event("Timeout after pass", "timeout"),
            EVENT_TIMEOUT,
        )

    def test_possession_requires_explicit_source_team_and_scrimmage(self):
        attributed = normalize_event({
            "description": "QB rush middle for 5 yards",
            "offense_team_external_id": "TEAM-A",
        })
        self.assertEqual(attributed.event_type, EVENT_SCRIMMAGE)
        self.assertEqual(attributed.possession_team_external_id, "TEAM-A")
        self.assertEqual(attributed.possession_confidence, "source_explicit")

        for record in (
            {"description": "QB rush middle for 5 yards"},
            {
                "description": "Punt 42 yards",
                "offense_team_external_id": "TEAM-A",
            },
            {
                "description": "Kickoff 65 yards",
                "possession_team_name": "Team A",
            },
        ):
            with self.subTest(record=record):
                event = normalize_event(record)
                self.assertIsNone(event.possession_team_external_id)
                self.assertIsNone(event.possession_team_name)
                self.assertEqual(event.possession_confidence, "unassigned")

    def test_preserves_raw_payload_and_unknown_records(self):
        raw = {"description": "Officials conference", "provider_extra": {"x": 1}}
        event = normalize_event(raw)
        self.assertEqual(event.event_type, EVENT_UNKNOWN)
        self.assertEqual(event.raw_payload, raw)

    def test_nullable_values_remain_unknown_not_zero(self):
        event = normalize_event({"description": "Rush for 0 yards", "yards_gained": 0})
        self.assertIsNone(event.quarter)
        self.assertIsNone(event.down)
        self.assertEqual(event.yards_gained, 0)
        zero = normalize_event({"description": "Rush", "yards_gained": 0, "yards": 7})
        self.assertEqual(zero.yards_gained, 0)

    def test_invalid_numeric_values_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Down"):
            normalize_event({"description": "Run for 2 yards", "down": "second"})

    def test_fingerprint_is_stable_and_sensitive_to_material_change(self):
        first = normalize_event({
            "sequence": 4,
            "description": "QB rush middle for 5 yards",
            "quarter": 1,
            "yards": 5,
        })
        same = normalize_event({
            "sequence": 4,
            "description": " QB   RUSH middle for 5 yards ",
            "quarter": 1,
            "yards": 5,
        })
        changed = normalize_event({
            "sequence": 4,
            "description": "QB rush middle for 6 yards",
            "quarter": 1,
            "yards": 6,
        })
        self.assertEqual(first.fingerprint, same.fingerprint)
        self.assertNotEqual(first.fingerprint, changed.fingerprint)

    def test_normalize_collection_preserves_source_order(self):
        events = normalize_events([
            {"description": "First rush for 2 yards"},
            {"description": "Second pass incomplete"},
        ])
        self.assertEqual([event.source_order for event in events], [0, 1])


if __name__ == "__main__":
    unittest.main()
import unittest

from play_by_play_core import (
    EVENT_ADMIN,
    EVENT_FIELD_GOAL,
    EVENT_KICKOFF,
    EVENT_PENALTY_ONLY,
    EVENT_NO_PLAY,
    EVENT_PUNT,
    EVENT_QUARTER_BREAK,
    EVENT_REPLAY,
    EVENT_SCRIMMAGE,
    EVENT_TIMEOUT,
    EVENT_TRY,
    EVENT_UNKNOWN,
    classify_event,
    normalize_event,
    normalize_events,
)


class PlayByPlayCoreTests(unittest.TestCase):
    def test_classifies_common_event_types_before_scrimmage_words(self):
        cases = [
            ("Team Timeout", EVENT_TIMEOUT),
            ("Replay review: call stands", EVENT_REPLAY),
            ("End of the 1st Quarter", EVENT_QUARTER_BREAK),
            ("Field goal attempt is good", EVENT_FIELD_GOAL),
            ("Kickoff 65 yards", EVENT_KICKOFF),
            ("Punt 42 yards", EVENT_PUNT),
            ("Two-point conversion attempt", EVENT_TRY),
            ("Penalty on the play", EVENT_PENALTY_ONLY),
            ("No Play - False Start", EVENT_NO_PLAY),
            ("Media timeout", EVENT_ADMIN),
            ("No huddle shotgun rush middle for 4 yards", EVENT_SCRIMMAGE),
            ("Pass incomplete", EVENT_SCRIMMAGE),
            ("", EVENT_UNKNOWN),
        ]
        for description, expected in cases:
            with self.subTest(description=description):
                self.assertEqual(classify_event(description), expected)

    def test_explicit_provider_type_takes_precedence(self):
        self.assertEqual(
            classify_event("Timeout after pass", "timeout"),
            EVENT_TIMEOUT,
        )

    def test_possession_requires_explicit_source_team_and_scrimmage(self):
        attributed = normalize_event({
            "description": "QB rush middle for 5 yards",
            "offense_team_external_id": "TEAM-A",
        })
        self.assertEqual(attributed.event_type, EVENT_SCRIMMAGE)
        self.assertEqual(attributed.possession_team_external_id, "TEAM-A")
        self.assertEqual(attributed.possession_confidence, "source_explicit")

        for record in (
            {"description": "QB rush middle for 5 yards"},
            {
                "description": "Punt 42 yards",
                "offense_team_external_id": "TEAM-A",
            },
            {
                "description": "Kickoff 65 yards",
                "possession_team_name": "Team A",
            },
        ):
            with self.subTest(record=record):
                event = normalize_event(record)
                self.assertIsNone(event.possession_team_external_id)
                self.assertIsNone(event.possession_team_name)
                self.assertEqual(event.possession_confidence, "unassigned")

    def test_preserves_raw_payload_and_unknown_records(self):
        raw = {"description": "Officials conference", "provider_extra": {"x": 1}}
        event = normalize_event(raw)
        self.assertEqual(event.event_type, EVENT_UNKNOWN)
        self.assertEqual(event.raw_payload, raw)

    def test_nullable_values_remain_unknown_not_zero(self):
        event = normalize_event({"description": "Rush for 0 yards", "yards_gained": 0})
        self.assertIsNone(event.quarter)
        self.assertIsNone(event.down)
        self.assertEqual(event.yards_gained, 0)
        zero = normalize_event({"description": "Rush", "yards_gained": 0, "yards": 7})
        self.assertEqual(zero.yards_gained, 0)

    def test_ordinal_down_and_quarter_values_are_normalized(self):
        event = normalize_event({
            "description": "RB rush for 4 yards",
            "quarter": "2nd",
            "down": "3rd",
            "distance": "7",
        })
        self.assertEqual(event.quarter, 2)
        self.assertEqual(event.down, 3)
        self.assertEqual(event.distance, 7)

    def test_invalid_numeric_values_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Down"):
            normalize_event({"description": "Run for 2 yards", "down": "second"})

    def test_fingerprint_is_stable_and_sensitive_to_material_change(self):
        first = normalize_event({
            "sequence": 4,
            "description": "QB rush middle for 5 yards",
            "quarter": 1,
            "yards": 5,
        })
        same = normalize_event({
            "sequence": 4,
            "description": " QB   RUSH middle for 5 yards ",
            "quarter": 1,
            "yards": 5,
        })
        changed = normalize_event({
            "sequence": 4,
            "description": "QB rush middle for 6 yards",
            "quarter": 1,
            "yards": 6,
        })
        self.assertEqual(first.fingerprint, same.fingerprint)
        self.assertNotEqual(first.fingerprint, changed.fingerprint)

    def test_normalize_collection_preserves_source_order(self):
        events = normalize_events([
            {"description": "First rush for 2 yards"},
            {"description": "Second pass incomplete"},
        ])
        self.assertEqual([event.source_order for event in events], [0, 1])


if __name__ == "__main__":
    unittest.main()
