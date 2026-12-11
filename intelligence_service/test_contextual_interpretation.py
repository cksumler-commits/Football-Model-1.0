import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from roster_intelligence import RosterIntelligence
from intelligence_service.app import (
    _contextual_match_evidence,
    _sample_supports_field,
)


class ContextualInterpretationTests(unittest.TestCase):
    def test_jersey_number_requires_numeric_value(self):
        supported, reason = _sample_supports_field(
            "jersey_number", ["87"]
        )
        self.assertTrue(supported)

        supported, reason = _sample_supports_field(
            "jersey_number", ["QB"]
        )
        self.assertFalse(supported)

    def test_class_year_values_support_class_year(self):
        supported, _ = _sample_supports_field(
            "class_year", ["SR"]
        )
        self.assertTrue(supported)

    def test_double_apostrophe_roster_height_is_valid(self):
        supported, _ = _sample_supports_field(
            "height", ["6' 4''"]
        )
        self.assertTrue(supported)

    def test_fifth_year_classification_is_valid(self):
        supported, _ = _sample_supports_field(
            "class_year", ["5th"]
        )
        self.assertTrue(supported)

        supported, _ = _sample_supports_field(
            "class_year", ["5th year"]
        )
        self.assertTrue(supported)

    def test_first_and_last_name_destinations_validate_independently(self):
        supported, _ = _sample_supports_field(
            "first_name", ["Jordan"]
        )
        self.assertTrue(supported)

        supported, _ = _sample_supports_field(
            "last_name", ["Smith"]
        )
        self.assertTrue(supported)

    def test_unusual_position_values_are_not_discarded(self):
        supported, _ = _sample_supports_field(
            "position", ["STAR"]
        )
        self.assertTrue(supported)

    def test_roster_context_alone_does_not_authorize_mapping(self):
        supported, confidence, _ = _contextual_match_evidence(
            "staff_role",
            "STAR",
            "college_roster",
            ["STAR"],
            [],
            {"record_type": "roster_record", "source_kind": "college_roster_page"},
        )
        # staff_role is explicitly incompatible with player-roster context.
        # False means the proposed mapping is rejected, not merely uncertain.
        self.assertIs(supported, False)
        self.assertEqual(confidence, 0.0)

    def test_sample_and_record_context_support_mapping(self):
        supported, confidence, _ = _contextual_match_evidence(
            "jersey_number",
            "Number",
            "college_roster",
            ["Position", "Height", "Weight"],
            ["87"],
            {"record_type": "roster_record", "source_kind": "college_roster_page"},
        )
        self.assertTrue(supported)
        self.assertGreaterEqual(confidence, 0.90)

    def test_local_alias_is_checked_against_sample_value(self):
        resolver = lambda label: (
            "jersey_number"
            if label.casefold() in {"number", "jersey"}
            else None
        )
        intelligence = RosterIntelligence(resolver)

        valid = intelligence.interpret_field(
            "Number",
            sample_values=["27"],
        )
        invalid = intelligence.interpret_field(
            "Number",
            sample_values=["QB"],
        )

        self.assertEqual(valid.status, "recognized")
        self.assertEqual(valid.canonical_field, "jersey_number")
        self.assertEqual(invalid.status, "ambiguous")
        self.assertIsNone(invalid.canonical_field)

    def test_cache_does_not_reuse_mapping_across_different_values(self):
        resolver = lambda label: "jersey_number"
        intelligence = RosterIntelligence(resolver)

        first = intelligence.interpret_field(
            "Number",
            sample_values=["12"],
        )
        second = intelligence.interpret_field(
            "Number",
            sample_values=["WR"],
        )

        self.assertEqual(first.status, "recognized")
        self.assertEqual(second.status, "ambiguous")

    def test_pbp_context_accepts_only_canonical_pbp_fields(self):
        supported, confidence, _ = _contextual_match_evidence(
            "clock", "Game Time", "college_football_pbp", [], ["12:34"],
            {"record_type": "play_by_play_record", "source_kind": "college_football_pbp"},
        )
        self.assertTrue(supported)
        self.assertGreaterEqual(confidence, 0.90)

        supported, confidence, reason = _contextual_match_evidence(
            "height", "Ht.", "college_football_pbp", [], ["6-2"],
            {"record_type": "play_by_play_record", "source_kind": "college_football_pbp"},
        )
        self.assertIs(supported, False)
        self.assertEqual(confidence, 0.0)
        self.assertIn("canonical play-by-play", reason)

    def test_pbp_mapping_requires_pbp_source_structure(self):
        supported, _, _ = _contextual_match_evidence(
            "clock", "Time", "college_football_pbp", [], ["12:34"],
            {"record_type": "roster_record", "source_kind": "college_roster_page"},
        )
        self.assertIsNone(supported)

    def test_conflicting_sample_rejects_alias_match(self):
        supported, confidence, reason = _contextual_match_evidence(
            "height",
            "Height",
            "college_roster",
            ["Position", "Weight"],
            ["QB"],
            {"record_type": "roster_record"},
        )
        self.assertFalse(supported)
        self.assertEqual(confidence, 0.0)
        self.assertIn("conflict", reason)


if __name__ == "__main__":
    unittest.main()
