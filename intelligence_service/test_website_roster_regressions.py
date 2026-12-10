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

    def test_url_variants_try_table_list_and_card_without_losing_query(self):
        variants = extractor.RosterEngine.build_url_variants(
            "https://example.edu/roster?season=2026&view=list#players"
        )
        self.assertEqual(len(variants), 3)
        self.assertEqual(variants[0], "https://example.edu/roster?season=2026&view=list#players")
        self.assertTrue(any("view=table" in value and "season=2026" in value for value in variants))
        self.assertTrue(any("view=card" in value and "season=2026" in value for value in variants))
        self.assertEqual(len(set(variants)), len(variants))

    def test_cross_strategy_merge_uses_name_and_number_when_profile_missing(self):
        candidates = [
            {
                "method": "HTML Table",
                "candidate_id": "0:0:HTML Table",
                "page_index": 0,
                "players": [{
                    "name": "Jordan O'Neal",
                    "jersey_number": "12",
                    "position": "WR",
                    "record_type": "player",
                    "raw_fields": {"Source": "table"},
                }],
            },
            {
                "method": "Roster Cards",
                "candidate_id": "0:1:Roster Cards",
                "page_index": 0,
                "players": [{
                    "name": "Jordan O'Neal",
                    "jersey_number": "12",
                    "height": "6'1",
                    "record_type": "player",
                    "raw_fields": {"Source": "card"},
                }],
            },
        ]
        merged = extractor.RosterEngine.merge_candidates(candidates)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["position"], "WR")
        self.assertEqual(merged[0]["height"], "6'1")
        self.assertCountEqual(
            merged[0]["extraction_methods"],
            ["HTML Table", "Roster Cards"],
        )

    def test_no_profile_merge_does_not_use_name_only_or_cross_page_identity(self):
        candidates = [
            {
                "method": "HTML Table",
                "candidate_id": "0:0:HTML Table",
                "page_index": 0,
                "players": [
                    {"name": "Jordan Smith", "position": "WR", "record_type": "player"},
                    {"name": "Jordan Smith", "jersey_number": "12", "record_type": "player"},
                ],
            },
            {
                "method": "Roster Cards",
                "candidate_id": "1:0:Roster Cards",
                "page_index": 1,
                "players": [
                    {"name": "Jordan Smith", "jersey_number": "12", "height": "6'1", "record_type": "player"},
                ],
            },
        ]
        merged = extractor.RosterEngine.merge_candidates(candidates)
        self.assertEqual(len(merged), 3)

    def test_browser_fallback_requires_evidence_of_partial_http_yield(self):
        page = {
            "page_structure": {
                "evidence": [
                    {"type": "card_collection", "card_count": 20},
                ],
            },
        }
        partial = [{"players": [{"name": f"Player {i}"} for i in range(8)]}]
        complete_enough = [{"players": [{"name": f"Player {i}"} for i in range(12)]}]
        self.assertTrue(
            extractor.RosterEngine.needs_browser_fallback(page, partial)
        )
        self.assertFalse(
            extractor.RosterEngine.needs_browser_fallback(page, complete_enough)
        )
        self.assertFalse(
            extractor.RosterEngine.needs_browser_fallback(
                {"page_structure": {"evidence": [{"type": "card_collection", "card_count": 3}]}},
                [{"players": [{"name": "One"}]}],
            )
        )

    def test_no_profile_merge_recognizes_view_variants_of_same_page(self):
        candidates = [
            {
                "method": "HTML Table",
                "candidate_id": "0:0:HTML Table",
                "page_index": 0,
                "players": [{
                    "name": "Jordan Smith",
                    "jersey_number": "12",
                    "record_type": "player",
                    "_source_page_key": extractor.RosterEngine._source_page_key(
                        "https://example.edu/roster?season=2026&view=table"
                    ),
                }],
            },
            {
                "method": "Roster Cards",
                "candidate_id": "1:0:Roster Cards",
                "page_index": 1,
                "players": [{
                    "name": "Jordan Smith",
                    "jersey_number": "12",
                    "record_type": "player",
                    "_source_page_key": extractor.RosterEngine._source_page_key(
                        "https://example.edu/roster?season=2026&view=card"
                    ),
                }],
            },
        ]
        merged = extractor.RosterEngine.merge_candidates(candidates)
        self.assertEqual(len(merged), 1)


if __name__ == "__main__":
    unittest.main()
