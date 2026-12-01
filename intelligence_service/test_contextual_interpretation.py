import unittest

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
            "class_year", ["RS-SR"]
        )
        self.assertTrue(supported)

    def test_unusual_position_values_are_not_discarded(self):
        supported, _ = _sample_supports_field(
            "position", ["STAR"]
        )
        self.assertTrue(supported)

    def test_roster_context_alone_does_not_authorize_mapping(self):
        supported, confidence, _ = _contextual_match_evidence(
            "position",
            "STAR",
            "college_roster",
            ["STAR"],
            [],
            {"record_type": "roster_record", "source_kind": "college_roster_page"},
        )
        self.assertIsNone(supported)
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
