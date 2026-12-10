import unittest

from roster_field_normalization import (
    normalize_roster_import_record,
    parse_height_inches,
    parse_weight_lbs,
)


class RosterFieldNormalizationTests(unittest.TestCase):
    def test_height_formats(self):
        self.assertEqual(parse_height_inches("6'2\""), 74)
        self.assertEqual(parse_height_inches("6-2"), 74)
        self.assertEqual(parse_height_inches("6 ft 2 in"), 74)
        self.assertEqual(parse_height_inches("74 in"), 74)
        self.assertEqual(parse_height_inches("74"), 74)
        self.assertIsNone(parse_height_inches("6-12"))

    def test_weight_formats(self):
        self.assertEqual(parse_weight_lbs("215 lbs"), 215)
        self.assertEqual(parse_weight_lbs("215"), 215)
        self.assertIsNone(parse_weight_lbs("1,025 lbs"))

    def test_confirmed_display_labels_become_canonical_fields(self):
        record = normalize_roster_import_record({
            "full_name": "Jordan Example",
            "mapped_custom_fields": {
                "Height": "6'2\"",
                "Weight": "215 lbs",
                "Hometown": "Little Rock, AR",
                "Previous School": "Central College",
                "High School": "Central HS",
            },
        })
        self.assertEqual(record["height_inches"], 74)
        self.assertEqual(record["weight_lbs"], 215)
        self.assertEqual(record["hometown"], "Little Rock, AR")
        self.assertEqual(record["previous_school"], "Central College")
        self.assertEqual(record["high_school"], "Central HS")

    def test_height_and_weight_unit_headers_are_recognized(self):
        record = normalize_roster_import_record({
            "mapped_custom_fields": {
                "Height (in)": "6'1\"",
                "Weight (lbs)": "225",
                "Position": "QB",
            },
        })
        self.assertEqual(record["height_inches"], 73)
        self.assertEqual(record["weight_lbs"], 225)
        self.assertEqual(record["position"], "QB")

    def test_explicit_custom_mapping_is_not_promoted_to_standard_field(self):
        record = normalize_roster_import_record({
            "mapped_custom_fields": {"Height (in)": "6'1\""},
            "force_custom_fields": ["Height (in)"],
        })
        self.assertIsNone(record.get("height_inches"))
        self.assertEqual(record["mapped_custom_fields"]["Height (in)"], "6'1\"")

    def test_common_abbreviated_roster_headers_are_recognized(self):
        record = normalize_roster_import_record({
            "source_values": {
                "Pos.": "RB",
                "Hgt.": "6'2\"",
                "Wt.": "220",
                "Cl.": "Sr.",
            },
        })
        self.assertEqual(record["position"], "RB")
        self.assertEqual(record["height_inches"], 74)
        self.assertEqual(record["weight_lbs"], 220)
        self.assertEqual(record["classification"], "Sr.")

    def test_forced_custom_field_is_not_promoted_from_any_source_bucket(self):
        record = normalize_roster_import_record({
            "custom_fields": {"Height": "6'2\""},
            "source_values": {"Height": "6'2\""},
            "force_custom_fields": ["Height"],
        })
        self.assertIsNone(record.get("height"))
        self.assertIsNone(record.get("height_inches"))

    def test_source_labels_are_used_when_canonical_field_is_missing(self):
        record = normalize_roster_import_record({
            "source_values": {
                "Ht.": "6-1",
                "Wt.": "205",
                "Home Town": "Pine Bluff, AR",
                "Prev. School": "State University",
            },
        })
        self.assertEqual(record["height_inches"], 73)
        self.assertEqual(record["weight_lbs"], 205)
        self.assertEqual(record["hometown"], "Pine Bluff, AR")
        self.assertEqual(record["previous_school"], "State University")


if __name__ == "__main__":
    unittest.main()
