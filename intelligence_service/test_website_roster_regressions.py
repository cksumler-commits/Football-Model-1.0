"""Regression tests for website roster extraction evidence and known source failures."""

import sys
import unittest
from pathlib import Path

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import roster_extractor as extractor


class WebsiteRosterRegressionTests(unittest.TestCase):
    def setUp(self):
        self.original_provider = extractor.ROSTER_INTELLIGENCE.hosted_provider
        extractor.ROSTER_INTELLIGENCE.hosted_provider = None
        extractor.ROSTER_INTELLIGENCE._batch_id = "test-batch"
        extractor.ROSTER_INTELLIGENCE._source_url = "https://example.edu/sports/fb/roster"
        extractor.ROSTER_INTELLIGENCE._source_domain = "example.edu"

    def tearDown(self):
        extractor.ROSTER_INTELLIGENCE.hosted_provider = self.original_provider
        extractor.ROSTER_INTELLIGENCE._batch_id = None
        extractor.ROSTER_INTELLIGENCE._source_url = None
        extractor.ROSTER_INTELLIGENCE._source_domain = None

    def test_oregon_yr_and_fifth_year_are_mapped(self):
        player = extractor.empty_player()
        self.assertEqual(extractor.source_field_type("Yr."), "class_year")
        self.assertTrue(extractor.store_source_field(player, "Yr.", "5th"))
        self.assertEqual(player["class_year"], "Fifth Year")
        self.assertEqual(player["raw_fields"]["Yr."], "5th")

    def test_oregon_double_apostrophe_height_is_mapped_and_preserved(self):
        player = extractor.empty_player()
        self.assertTrue(extractor.store_source_field(player, "Ht.", "6' 4''"))
        self.assertEqual(player["height"], '6\'4"')
        self.assertEqual(player["raw_fields"]["Ht."], "6' 4''")
        self.assertEqual(player["source_evidence"][-1]["status"], "accepted")

    def test_staff_profile_path_overrides_roster_card_layout(self):
        html = """
        <div class="roster-player">
            <a class="player-name" href="/staff/ronnell-perkins">Ronnell Perkins</a>
            <div class="position">Senior Defensive Analyst</div>
        </div>
        """
        records = extractor.CardExtractor.extract(
            BeautifulSoup(html, "html.parser")
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["record_type"], "staff")
        self.assertEqual(records[0]["staff_role"], "Senior Defensive Analyst")
        self.assertIn("/staff/", records[0]["profile_url"])

    def test_nested_json_warning_strings_are_flattened(self):
        records = [{
            "name": "Jordan Smith",
            "position": "WR",
            "warnings": ['["Missing class year"]'],
        }]
        validated = extractor.PlayerValidator.validate(records)
        self.assertCountEqual(
            validated[0]["warnings"],
            ["Missing class year", "Missing jersey number"],
        )


if __name__ == "__main__":
    unittest.main()
