import unittest

from bs4 import BeautifulSoup

from roster_page_intelligence import RosterPageAnalyzer
from roster_intelligence import RosterIntelligence
from roster_extractor import CardExtractor, initialize_extracted_player, split_name, store_source_field


class RosterPageAnalyzerTests(unittest.TestCase):
    def test_detects_table_roster(self):
        soup = BeautifulSoup(
            """
            <table><thead><tr><th>#</th><th>Name</th>
            <th>Position</th><th>Height</th></tr></thead>
            <tbody><tr><td>0</td><td>Jordan Smith</td>
            <td>WR</td><td>6-1</td></tr></tbody></table>
            """,
            "html.parser",
        )
        result = RosterPageAnalyzer.analyze(soup)
        self.assertIn("table", result["layouts"])
        self.assertIn("HTML Table", result["recommended_strategy_order"])

    def test_detects_card_roster_and_staff_cue(self):
        soup = BeautifulSoup(
            """
            <div class="roster-player"><h3 class="player-name">Jordan Smith</h3>
            <span>WR</span></div>
            <div class="staff-card"><h3 class="staff-name">Taylor Jones</h3>
            <span>Head Coach</span></div>
            """,
            "html.parser",
        )
        result = RosterPageAnalyzer.analyze(soup)
        self.assertIn("cards", result["layouts"])
        self.assertGreaterEqual(result["card_count"], 1)
        self.assertGreaterEqual(result["staff_card_cues"], 1)

    def test_cl_abbreviation_uses_class_value_evidence(self):
        intelligence = RosterIntelligence(lambda label: "")
        result = intelligence.interpret_field("Cl.", ["Sr."])
        self.assertEqual(result.canonical_field, "class_year")
        self.assertEqual(result.source, "contextual_rules")

    def test_year_at_school_is_not_guessed_as_class_year(self):
        intelligence = RosterIntelligence(lambda label: "")
        result = intelligence.interpret_field("Year at UT", ["4th"])
        self.assertNotEqual(result.canonical_field, "class_year")

    def test_new_extraction_batch_rechecks_saved_website_mappings(self):
        class ChangingProvider:
            def __init__(self):
                self.calls = 0

            def interpret_field(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "status": "unrecognized",
                        "canonical_field": None,
                        "confidence": 0.0,
                        "source": "intelligence_service",
                        "knowledge_version": "test",
                        "alternatives": [],
                        "explanation": "No mapping existed during the first upload.",
                    }
                return {
                    "status": "recognized",
                    "canonical_field": "hometown",
                    "confidence": 0.99,
                    "source": "website_mapping",
                    "knowledge_version": "test",
                    "alternatives": [],
                    "explanation": "Applied the saved website mapping.",
                }

        provider = ChangingProvider()
        intelligence = RosterIntelligence(lambda label: "", hosted_provider=provider)

        intelligence.begin_extraction_batch("https://example.edu/sports/football/roster")
        first = intelligence.interpret_field("From", ["Baton Rouge, La."])
        self.assertEqual(first.status, "unrecognized")

        # Simulate the user saving a website mapping between uploads.
        intelligence.begin_extraction_batch("https://example.edu/sports/football/roster")
        second = intelligence.interpret_field("From", ["Baton Rouge, La."])

        self.assertEqual(second.status, "recognized")
        self.assertEqual(second.canonical_field, "hometown")
        self.assertEqual(provider.calls, 2)

    def test_saved_website_custom_mapping_precedes_local_field_inference(self):
        class WebsiteMappingProvider:
            organization_id = "org-123"

            def resolve_website_mapping(self, **kwargs):
                self.request = kwargs
                return {
                    "mapped": True,
                    "custom_field_name": "Recruiting Region",
                    "knowledge_key": None,
                }

        provider = WebsiteMappingProvider()
        intelligence = RosterIntelligence(
            lambda label: "hometown",
            hosted_provider=provider,
        )
        intelligence.begin_extraction_batch(
            "https://example.edu/sports/football/roster"
        )

        result = intelligence.interpret_field(
            "From",
            ["Baton Rouge, La."],
        )

        self.assertEqual(result.status, "recognized")
        self.assertEqual(result.source, "website_field_mapping")
        self.assertEqual(result.canonical_field, "custom_field:Recruiting Region")
        self.assertEqual(
            provider.request["organization_id"],
            "org-123",
        )

    def test_staff_card_is_not_emitted_as_player(self):
        soup = BeautifulSoup(
            """
            <div class="sidearm-roster-player">
              <h3 class="sidearm-roster-player-name">Taylor Jones</h3>
              <span class="position">Head Coach</span>
            </div>
            """,
            "html.parser",
        )
        self.assertEqual(CardExtractor.extract(soup), [])

    def test_composite_header_is_preserved_as_custom_data(self):
        player = initialize_extracted_player("Jordan Smith")
        accepted = store_source_field(
            player, "Hometown/Previous School",
            "New Orleans, La. / Carver HS",
        )
        self.assertTrue(accepted)
        self.assertEqual(
            player["custom_fields"]["Hometown/Previous School"],
            "New Orleans, La. / Carver HS",
        )


class RosterNameParsingTests(unittest.TestCase):
    def test_first_token_is_first_name_and_suffix_stays_with_last_name(self):
        self.assertEqual(
            split_name("John Michael Smith Jr."),
            ("John", "Michael Smith Jr."),
        )
        self.assertEqual(
            split_name("Jean-Luc Picard III"),
            ("Jean-Luc", "Picard III"),
        )

    def test_single_token_name_has_no_last_name(self):
        self.assertEqual(split_name("Madonna"), ("Madonna", ""))

if __name__ == "__main__":
    unittest.main()
