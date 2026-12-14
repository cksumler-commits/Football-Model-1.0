"""Opt-in live regression checks against representative NCAA PBP sources.

Run with FOOTBALL_MODEL_LIVE_PBP_TESTS=1. These tests intentionally use the
same static HTML/PDF parsing functions as the production importer; they do not
depend on browser automation or a Football Model database.
"""
import os
import unittest

import requests

from play_by_play_import import parse_website_html, parse_pdf_bytes
from play_by_play_core import normalize_event


@unittest.skipUnless(
    os.environ.get("FOOTBALL_MODEL_LIVE_PBP_TESTS") == "1",
    "Set FOOTBALL_MODEL_LIVE_PBP_TESTS=1 to run external live-source checks.",
)
class LiveNcaPbpSourceTests(unittest.TestCase):
    USER_AGENT = "FootballModel/1.0 live-source-regression"

    def _assert_meaningful_pbp(self, records, url):
        """Require meaningful, traceable event rows rather than extraction volume."""
        event_records = [
            record for record in records
            if record.get("record_kind") != "source_page_context"
        ]
        descriptions = [
            str(record.get("description") or "").strip()
            for record in event_records
            if str(record.get("description") or "").strip()
        ]
        self.assertGreaterEqual(
            len(set(descriptions)), 8,
            f"Expected at least eight distinct play descriptions from {url}",
        )

        normalized = [
            normalize_event(record, source_order=index)
            for index, record in enumerate(event_records, start=1)
        ]
        recognized_events = [
            event for event in normalized if event.event_type != "unknown"
        ]
        self.assertGreaterEqual(
            len(recognized_events), 5,
            f"Too few rows normalized into recognizable football events from {url}",
        )

        methods = {
            str(record.get("source_extraction_method") or "").strip()
            for record in event_records
        }
        self.assertNotIn(
            "", methods,
            f"One or more PBP records have no extraction-method provenance: {url}",
        )
        coverage = records[0].get("source_coverage") or {}
        method_counts = coverage.get("pbp_extraction_sources") or {}
        self.assertEqual(
            sum(int(value or 0) for value in method_counts.values()),
            len(event_records),
            f"Extraction-method counts do not reconcile to event rows for {url}",
        )
        self.assertEqual(
            int(method_counts.get("other") or 0), 0,
            f"Some event rows have an unclassified extraction method for {url}",
        )

        located_records = [
            record for record in event_records
            if (
                record.get("source_table_index") is not None
                or record.get("source_json_locator")
                or record.get("source_line_start") is not None
                or record.get("source_page") is not None
            )
        ]
        minimum_located = max(5, int(len(event_records) * 0.8))
        self.assertGreaterEqual(
            len(located_records), minimum_located,
            f"Too many PBP rows lack an original source locator for {url}",
        )

        table_coverage = coverage.get("table_coverage") or {}
        self.assertEqual(
            int(table_coverage.get("tables_discovered") or 0),
            int(coverage.get("tables_discovered") or 0),
            f"Table coverage inventory does not reconcile for {url}",
        )
        self.assertLessEqual(
            int(coverage.get("tables_recognized") or 0),
            int(coverage.get("tables_discovered") or 0),
            f"Recognized-table count exceeds discovered tables for {url}",
        )
        self.assertLessEqual(
            int(coverage.get("pbp_tables_recognized") or 0),
            int(coverage.get("tables_discovered") or 0),
            f"PBP-table count exceeds discovered tables for {url}",
        )

        sections = records[0].get("source_sections") or []
        meaningful_sections = [
            section for section in sections
            if section.get("section_type") not in {
                "unknown", "unclassified_embedded_data",
            }
            and (section.get("headers") or section.get("rows"))
        ]
        self.assertTrue(
            meaningful_sections,
            f"No classified non-play source section was retained for {url}",
        )

    def _assert_meaningful_pdf_pbp(self, records, url):
        """Require actual, page-located football events from a gamebook PDF."""
        event_records = [
            record for record in records
            if record.get("record_kind") != "source_page_context"
        ]
        descriptions = [
            str(record.get("description") or record.get("source_text") or "").strip()
            for record in event_records
        ]
        descriptions = [value for value in descriptions if value]
        self.assertGreaterEqual(
            len(set(descriptions)), 8,
            f"Expected at least eight distinct PDF play descriptions from {url}",
        )
        normalized = [
            normalize_event(record, source_order=index)
            for index, record in enumerate(event_records, start=1)
        ]
        self.assertGreaterEqual(
            sum(event.event_type != "unknown" for event in normalized), 5,
            f"Too few PDF rows normalized into recognizable football events from {url}",
        )
        self.assertTrue(
            all(record.get("source_page") is not None for record in event_records),
            f"PDF play rows are missing page-level provenance for {url}",
        )
        coverage = records[0].get("source_coverage") or {}
        self.assertGreaterEqual(
            int(coverage.get("page_count") or 0),
            int(coverage.get("readable_page_count") or 0),
            f"PDF page coverage counts are inconsistent for {url}",
        )
        self.assertIn("ocr_pages", coverage)
        self.assertIn("unreadable_pages", coverage)

    def _check_provider(self, url, expected_provider):
        try:
            response = requests.get(
                url, timeout=25, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live source unavailable from this runner: {error}")

        records = parse_website_html(response.text, source_url=url)
        self.assertTrue(records, f"No records extracted from {url}")
        coverage = records[0].get("source_coverage") or {}
        self.assertEqual(
            coverage.get("provider_family"), expected_provider,
            f"Provider classification mismatch for {url}; coverage={coverage}",
        )
        self.assertGreaterEqual(
            coverage.get("pbp_rows_extracted", 0), 10,
            f"Expected chronological PBP rows from {url}; coverage={coverage}",
        )
        extraction_mode = (
            coverage.get("source_extraction_mode")
            or coverage.get("extraction_mode")
            or ""
        )
        if extraction_mode == "html_visible_pbp_with_structured_sections":
            self.assertTrue(
                coverage.get("page_section_identified"),
                f"The PBP section heading was not identified: {url}",
            )
            self.assertEqual(
                coverage.get("page_section_boundary_status"),
                "start_heading_identified_end_unbounded",
                f"Unexpected PBP section boundary diagnostics: {url}",
            )
            self.assertFalse(
                coverage.get("page_section_coverage_complete"),
                f"A heading alone must not imply complete section coverage: {url}",
            )
        self.assertTrue(
            records[0].get("source_sections"),
            f"Expected the non-play statistical tables to be retained: {url}",
        )
        self._assert_meaningful_pbp(records, url)
        return records

    def _check_sidearm(self, url):
        return self._check_provider(url, "sidearm")

    def test_uapb_sidearm_boxscore(self):
        self._check_sidearm(
            "https://uapblionsroar.com/sports/football/stats/2026/florida-am/boxscore/7145"
        )

    def test_coastal_carolina_sidearm_tabbed_pbp(self):
        self._check_sidearm(
            "https://goccusports.com/sports/football/stats/2026/louisiana/boxscore/24171"
        )

    def test_florida_am_sidearm_boxscore_hosted_on_famu_site(self):
        # This is a required acceptance source, not an optional sample. Do not
        # silently skip it when the official site is unreachable from CI.
        url = (
            "https://famuathletics.com/sports/football/stats/2026/"
            "arkansas-pine-bluff/boxscore/5491"
        )
        response = requests.get(
            url, timeout=35, headers={"User-Agent": self.USER_AGENT}
        )
        response.raise_for_status()
        records = parse_website_html(response.text, source_url=url)
        self.assertTrue(records, f"No records extracted from {url}")
        coverage = records[0].get("source_coverage") or {}
        self.assertEqual(coverage.get("provider_family"), "sidearm")
        self.assertGreaterEqual(coverage.get("pbp_rows_extracted", 0), 120)
        extraction_mode = (
            coverage.get("source_extraction_mode")
            or coverage.get("extraction_mode")
            or ""
        )
        if extraction_mode == "html_visible_pbp_with_structured_sections":
            self.assertTrue(coverage.get("page_section_identified"))
            self.assertFalse(coverage.get("page_section_coverage_complete"))
            self.assertEqual(
                coverage.get("page_section_boundary_status"),
                "start_heading_identified_end_unbounded",
            )
        self.assertTrue(records[0].get("source_sections"))
        sections = records[0].get("source_sections") or []
        section_types = {section.get("section_type") for section in sections}
        self.assertIn("drive_summary", section_types)
        self.assertIn("scoring_summary", section_types)
        self.assertIn("team_statistics", section_types)
        self.assertIn("player_statistics", section_types)
        coverage = records[0].get("source_coverage") or {}
        self.assertGreaterEqual(coverage.get("pbp_rows_extracted", 0), 120)
        quarters = {
            normalize_event(record, source_order=index).quarter
            for index, record in enumerate(records, start=1)
            if record.get("record_kind") != "source_page_context"
        }
        if not {1, 2, 3, 4}.issubset(quarters):
            record_samples = [
                {
                    "line": record.get("source_line_start"),
                    "quarter": record.get("quarter"),
                    "description": str(record.get("description") or "")[:120],
                    "table_index": record.get("source_table_index"),
                    "table_heading": record.get("source_table_heading"),
                    "table_caption": record.get("source_table_caption"),
                    "table_id": record.get("source_table_id"),
                    "table_classes": record.get("source_table_classes"),
                }
                for record in records[:12]
            ]
            page_heading_counts = {
                token: response.text.casefold().count(token)
                for token in (
                    "start of quarter", "1st quarter", "2nd quarter",
                    "3rd quarter", "4th quarter", "play-by-play",
                )
            }
        else:
            record_samples = []
            page_heading_counts = {}
        self.assertTrue(
            {1, 2, 3, 4}.issubset(quarters),
            "Normalized quarter values extracted from FAMU PBP: "
            f"{sorted(quarters, key=str)}; sample records={record_samples}; "
            f"raw HTML heading counts={page_heading_counts}",
        )
        drive_rows = sum(
            len(section.get("rows") or [])
            for section in sections
            if section.get("section_type") == "drive_summary"
        )
        self.assertGreaterEqual(drive_rows, 20)
        descriptions = " ".join(
            str(record.get("description") or record.get("source_text") or "")
            for record in records
        ).casefold()
        for evidence in ("punt", "kickoff", "touchdown", "penalty", "field goal"):
            self.assertIn(evidence, descriptions)

    def test_washington_sidearm_tabbed_boxscore(self):
        self._check_sidearm(
            "https://gohuskies.com/sports/football/stats/2026/utah-state/boxscore/25199"
        )

    def test_indiana_power_four_statbroadcast_boxscore_and_drive_chart(self):
        url = (
            "https://iuhoosiers.com/sports/football/stats/2026/"
            "howard/boxscore/28504"
        )
        try:
            response = requests.get(
                url, timeout=25, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live source unavailable from this runner: {error}")
        records = parse_website_html(response.text, source_url=url)
        self.assertTrue(records, f"No records extracted from {url}")
        coverage = records[0].get("source_coverage") or {}
        self.assertEqual(coverage.get("provider_family"), "statbroadcast")
        self.assertGreaterEqual(coverage.get("pbp_rows_extracted", 0), 10)
        section_types = {
            section.get("section_type")
            for section in records[0].get("source_sections") or []
        }
        self.assertIn("drive_summary", section_types)

    def test_fvsu_sidearm_boxscore(self):
        self._check_sidearm(
            "https://fvsusports.com/sports/football/stats/2026/tuskegee-university/boxscore/4369"
        )

    def test_harding_sidearm_boxscore(self):
        self._check_sidearm(
            "https://hardingsports.com/sports/football/stats/2026/arkansas-tech/boxscore/15205"
        )

    def test_linfield_sidearm_boxscore(self):
        self._check_sidearm(
            "https://golinfieldwildcats.com/sports/football/stats/2026/wartburg/boxscore/16126"
        )

    def test_uab_sidearm_boxscore(self):
        self._check_sidearm(
            "https://uabsports.com/sports/football/stats/2026/ulm/boxscore/22394"
        )

    def test_boise_state_group_of_six_sidearm_pbp_and_return_touchdown(self):
        url = (
            "https://broncosports.com/sports/football/stats/2026/"
            "memphis/boxscore/21270"
        )
        try:
            response = requests.get(
                url, timeout=25, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live source unavailable from this runner: {error}")

        records = parse_website_html(response.text, source_url=url)
        self.assertTrue(records, f"No records extracted from {url}")
        coverage = records[0].get("source_coverage") or {}
        self.assertEqual(coverage.get("provider_family"), "sidearm")
        self.assertGreaterEqual(coverage.get("pbp_rows_extracted", 0), 10)
        descriptions = " ".join(
            str(record.get("description") or record.get("source_text") or "")
            for record in records
        ).casefold()
        self.assertIn("tuck,harrison punt 43 yards", descriptions)
        self.assertIn("bates,cam return 72 yards", descriptions)
        self.assertTrue(records[0].get("source_sections"))

    def test_montana_state_fcs_sidearm_pbp_and_drive_chart(self):
        records = self._check_sidearm(
            "https://msubobcats.com/sports/football/stats/2026/"
            "montana/boxscore/6242"
        )
        section_types = {
            section.get("section_type")
            for section in records[0].get("source_sections") or []
        }
        self.assertIn("drive_summary", section_types)

    def test_unc_pembroke_division_two_drive_chart_and_special_teams(self):
        url = (
            "https://uncpbraves.com/sports/football/stats/2026/"
            "-1-ferris-state/boxscore/16113"
        )
        try:
            response = requests.get(
                url, timeout=25, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live source unavailable from this runner: {error}")

        records = parse_website_html(response.text, source_url=url)
        self.assertTrue(records, f"No records extracted from {url}")
        coverage = records[0].get("source_coverage") or {}
        self.assertGreaterEqual(coverage.get("pbp_rows_extracted", 0), 10)
        section_types = {
            section.get("section_type")
            for section in records[0].get("source_sections") or []
        }
        self.assertIn("drive_summary", section_types)
        descriptions = " ".join(
            str(record.get("description") or record.get("source_text") or "")
            for record in records
        ).casefold()
        self.assertIn("punt", descriptions)
        self.assertIn("kickoff", descriptions)
        self.assertIn("turnover on downs", descriptions)
        drive_rows = sum(
            len(section.get("rows") or [])
            for section in records[0].get("source_sections") or []
            if section.get("section_type") == "drive_summary"
        )
        self.assertGreaterEqual(drive_rows, 10)
        normalized_types = {
            normalize_event(record, source_order=index).event_type
            for index, record in enumerate(records, start=1)
            if record.get("record_kind") != "source_page_context"
        }
        self.assertIn("punt", normalized_types)
        self.assertIn("kickoff", normalized_types)

    def test_clemson_wmt_gamebook_pdf(self):
        url = "https://data.clemsontigers.com/pdf/football/2026-27/BoxScores/CU261003.pdf"
        try:
            response = requests.get(
                url, timeout=35, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live gamebook unavailable from this runner: {error}")

        records = parse_pdf_bytes(response.content)
        self.assertGreaterEqual(len(records), 20)
        self._assert_meaningful_pdf_pbp(records, url)
        sections = records[0].get("source_sections") or []
        section_types = {item.get("section_type") for item in sections}
        self.assertIn("player_statistics", section_types)
        self.assertIn("team_statistics", section_types)
        self.assertTrue(any(
            record.get("record_kind") != "source_page_context"
            for record in records
        ))


    # Additional official Division I game sources discovered during the
    # independent coverage review. These intentionally exercise distinct
    # school sites and game pages, not just repeated fixtures from one host.
    def test_ut_martin_sidearm_boxscore(self):
        self._check_sidearm(
            "https://utmsports.com/sports/football/stats/2026/west-virginia/boxscore/13541"
        )

    def test_hawaii_sidearm_boxscore(self):
        self._check_sidearm(
            "https://hawaiiathletics.com/sports/football/stats/2026/new-mexico-state/boxscore/31550"
        )

    def test_montana_state_sidearm_second_game(self):
        self._check_sidearm(
            "https://msubobcats.com/sports/football/stats/2026/mercer/boxscore/8112"
        )

    def test_boston_college_sidearm_boxscore(self):
        self._check_sidearm(
            "https://bceagles.com/sports/football/stats/2026/rutgers/boxscore/26779"
        )

    def test_alabama_sidearm_boxscore(self):
        self._check_sidearm(
            "https://rolltide.com/sports/football/stats/2026/kentucky/boxscore/21639"
        )

    def test_michigan_sidearm_boxscore(self):
        self._check_sidearm(
            "https://mgoblue.com/sports/football/stats/2026/oklahoma/boxscore/30375"
        )

    def test_georgia_sidearm_boxscore(self):
        self._check_sidearm(
            "https://georgiadogs.com/sports/football/stats/2026/western-ky-/boxscore/26388"
        )

    def test_minnesota_sidearm_boxscore(self):
        self._check_sidearm(
            "https://gophersports.com/sports/football/stats/2026/mississippi-state/boxscore/18633"
        )

    def test_ohio_state_sidearm_boxscore(self):
        self._check_sidearm(
            "https://ohiostatebuckeyes.com/sports/football/stats/2026/texas/boxscore/22215"
        )


    # Broader 2026 Division I source coverage. Each URL is an official
    # game-specific box-score page exposing play-by-play and drive-chart data.
    def test_illinois_sidearm_boxscore(self):
        self._check_sidearm(
            "https://fightingillini.com/sports/football/stats/2026/duke/boxscore/29207"
        )

    def test_arizona_sidearm_boxscore(self):
        self._check_sidearm(
            "https://d11rxijfksshz7.cloudfront.net/sports/football/stats/2026/byu/boxscore/31650"
        )

    def test_colorado_sidearm_boxscore(self):
        self._check_sidearm(
            "https://cubuffs.com/sports/football/stats/2026/houston/boxscore/17950"
        )

    def test_usc_sidearm_boxscore(self):
        self._check_sidearm(
            "https://d3jycsk0m72ya7.cloudfront.net/sports/football/stats/2026/ohio-state/boxscore/35255"
        )

    def test_florida_state_sidearm_boxscore(self):
        self._check_sidearm(
            "https://seminoles.com/sports/football/stats/2026/-10-alabama/boxscore/16675"
        )

    def test_texas_sidearm_boxscore(self):
        self._check_sidearm(
            "https://texaslonghorns.com/sports/football/stats/2026/georgia/boxscore/24006"
        )

    def test_tennessee_sidearm_boxscore(self):
        self._check_sidearm(
            "https://utsports.com/sports/football/stats/2026/lsu/boxscore/29985"
        )

    def test_uni_sidearm_fcs_boxscore(self):
        self._check_sidearm(
            "https://unipanthers.com/sports/football/stats/2026/drake/boxscore/8400"
        )

    def test_texas_at_texas_am_sidearm_boxscore(self):
        self._check_sidearm(
            "https://texaslonghorns.com/sports/football/stats/2026/texas-am/boxscore/22505"
        )



    def test_jacksonville_state_sidearm_overtime_boxscore(self):
        self._check_sidearm(
            "https://jaxstatesports.com/sports/football/stats/2026/ohio/boxscore/8710"
        )

    def test_oregon_state_sidearm_boxscore(self):
        self._check_sidearm(
            "https://d3164imkzcru7c.cloudfront.net/sports/football/stats/2026/texas-tech/boxscore/22710"
        )

    def test_ball_state_sidearm_boxscore(self):
        self._check_sidearm(
            "https://ballstatesports.com/sports/football/stats/2026/ohio-state/boxscore/14486"
        )

    def test_grambling_state_sidearm_boxscore(self):
        self._check_sidearm(
            "https://gsutigers.com/sports/football/stats/2026/texas-christian-university/boxscore/7145"
        )


    def test_oklahoma_sidearm_boxscore(self):
        self._check_sidearm(
            "https://soonersports.com/sports/football/stats/2026/michigan/boxscore/10719"
        )

    def test_oregon_sidearm_boxscore(self):
        self._check_sidearm(
            "https://goducks.com/sports/football/stats/2026/oklahoma-state/boxscore/24378"
        )


    def test_wake_forest_sidearm_double_overtime_boxscore(self):
        self._check_sidearm(
            "https://godeacs.com/sports/football/stats/2026/purdue/boxscore/14640"
        )

    def test_texas_am_pdf_play_by_play_report(self):
        url = (
            "https://storage.googleapis.com/12thman-com-prod/2026/09/06/"
            "gxHGOZxT9I1ciOEhT2lcPptDvXseZnXgNFaAZNbF.pdf"
        )
        try:
            response = requests.get(
                url, timeout=35, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live gamebook unavailable from this runner: {error}")

        records = parse_pdf_bytes(response.content)
        self.assertGreaterEqual(len(records), 20)
        self._assert_meaningful_pdf_pbp(records, url)
        self.assertTrue(
            any(record.get("record_kind") != "source_page_context" for record in records),
            "Expected extracted play-by-play records from the official Texas A&M PDF",
        )
        descriptions = " ".join(
            str(record.get("description") or record.get("source_text") or "")
            for record in records
        ).casefold()
        self.assertIn("touchdown", descriptions)
        self.assertIn("kickoff", descriptions)


    def test_utah_sidearm_boxscore(self):
        self._check_sidearm(
            "https://utahutes.com/sports/football/stats/2026/arkansas/boxscore/23182"
        )

    def test_rutgers_sidearm_boxscore(self):
        self._check_sidearm(
            "https://scarletknights.com/sports/football/stats/2026/boston-college/boxscore/16274"
        )

    def test_app_state_sidearm_review_overturn_boxscore(self):
        self._check_sidearm(
            "https://appstatesports.com/sports/football/stats/2026/nc-state/boxscore/9899"
        )

    def test_smu_sidearm_boxscore(self):
        self._check_sidearm(
            "https://smumustangs.com/sports/football/stats/2026/wake-forest/boxscore/14456"
        )

    def test_north_texas_sidearm_boxscore(self):
        self._check_sidearm(
            "https://meangreensports.com/sports/football/stats/2026/tulane/boxscore/7208"
        )

    def test_umass_sidearm_boxscore(self):
        self._check_sidearm(
            "https://umassathletics.com/sports/football/stats/2026/toledo/boxscore/16723"
        )

    def test_louisiana_tech_sidearm_boxscore(self):
        self._check_sidearm(
            "https://latechsports.com/sports/football/stats/2026/georgia-southern/boxscore/15456"
        )

    def test_iowa_state_sidearm_boxscore(self):
        self._check_sidearm(
            "https://d1tacpi2k4cwvj.cloudfront.net/sports/football/stats/2026/iowa/boxscore/15210"
        )


    def test_maryland_sidearm_boxscore(self):
        self._check_sidearm(
            "https://umterps.com/sports/football/stats/2026/uconn/boxscore/19899"
        )

    def test_duke_sidearm_boxscore(self):
        self._check_sidearm(
            "https://goduke.com/sports/football/stats/2026/illinois/boxscore/24823"
        )

    def test_penn_state_pdf_play_by_play_report(self):
        url = (
            "https://storage.googleapis.com/gopsusports-prod/2026/09/12/"
            "PIZD0S5BZptkqwbBAA6QvpRCC66abNkc04oJSWU5.pdf"
        )
        try:
            response = requests.get(
                url, timeout=35, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live gamebook unavailable from this runner: {error}")

        records = parse_pdf_bytes(response.content)
        self.assertGreaterEqual(len(records), 20)
        self._assert_meaningful_pdf_pbp(records, url)
        descriptions = " ".join(
            str(record.get("description") or record.get("source_text") or "")
            for record in records
        ).casefold()
        self.assertIn("touchdown", descriptions)
        self.assertIn("kickoff", descriptions)

    def test_virginia_tech_pdf_play_by_play_report(self):
        url = (
            "https://storage.googleapis.com/virginiatech-prod/2026/09/06/"
            "GH6PjQUG4tYRzmvQjuak28K0plNfRa5OWu9Y3GKv.pdf"
        )
        try:
            response = requests.get(
                url, timeout=35, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live gamebook unavailable from this runner: {error}")

        records = parse_pdf_bytes(response.content)
        self.assertGreaterEqual(len(records), 20)
        self._assert_meaningful_pdf_pbp(records, url)
        descriptions = " ".join(
            str(record.get("description") or record.get("source_text") or "")
            for record in records
        ).casefold()
        self.assertIn("touchdown", descriptions)
        self.assertIn("no play", descriptions)


    def test_louisville_sidearm_boxscore(self):
        self._check_sidearm(
            "https://d36uvayrreleya.cloudfront.net/sports/football/stats/2026/kentucky/boxscore/26209"
        )

    def test_west_virginia_sidearm_boxscore(self):
        self._check_sidearm(
            "https://wvusports.com/sports/football/stats/2026/ut-martin/boxscore/18494"
        )

    def test_california_sidearm_boxscore(self):
        self._check_sidearm(
            "https://d195hqvwre713v.cloudfront.net/sports/football/stats/2026/stanford/boxscore/38601"
        )

    def test_kansas_sidearm_boxscore(self):
        self._check_sidearm(
            "https://kuathletics.com/sports/football/stats/2026/missouri/boxscore/20530"
        )

    def test_ole_miss_sidearm_boxscore(self):
        self._check_sidearm(
            "https://olemisssports.com/sports/football/stats/2026/louisville/boxscore/14810"
        )


    def _check_game_page_provider_agnostic(self, url):
        """Validate a real game page without assuming its vendor from its URL."""
        try:
            response = requests.get(
                url, timeout=35, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live source unavailable from this runner: {error}")

        records = parse_website_html(response.text, source_url=url)
        self.assertTrue(records, f"No records extracted from {url}")
        coverage = records[0].get("source_coverage") or {}
        self.assertGreaterEqual(
            coverage.get("pbp_rows_extracted", 0), 10,
            f"Expected chronological PBP rows from {url}; coverage={coverage}",
        )
        self.assertTrue(
            records[0].get("source_sections"),
            f"Expected source statistics/sections to be retained: {url}",
        )
        extraction_mode = (
            coverage.get("source_extraction_mode")
            or coverage.get("extraction_mode")
            or ""
        )
        if extraction_mode == "html_visible_pbp_with_structured_sections":
            self.assertTrue(
                coverage.get("page_section_identified"),
                f"The PBP section heading was not identified: {url}; coverage={coverage}",
            )
            self.assertFalse(
                coverage.get("page_section_coverage_complete"),
                f"A heading alone must not imply complete section coverage: {url}; coverage={coverage}",
            )
            self.assertEqual(
                coverage.get("page_section_boundary_status"),
                "start_heading_identified_end_unbounded",
            )
        self._assert_meaningful_pbp(records, url)
        return records

    # Additional official 2026 game pages from programs not yet represented
    # above. These use provider-agnostic assertions so a school/domain name
    # does not become a false assumption about the underlying stats vendor.
    def test_north_dakota_fcs_playoff_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://fightinghawks.com/sports/football/stats/2026/"
            "mercer-second-round-/boxscore/14872"
        )

    def test_tulane_overtime_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://tulanegreenwave.com/sports/football/stats/2026/"
            "charlotte/boxscore/23456"
        )

    def test_baylor_big_12_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://baylorbears.com/sports/football/stats/2026/"
            "ucf/boxscore/29751"
        )

    def test_tcu_big_12_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gofrogs.com/sports/football/stats/2026/"
            "texas-tech/boxscore/20105"
        )

    def test_east_carolina_american_conference_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://ecupirates.com/sports/football/stats/2026/"
            "temple/boxscore/14233"
        )

    def test_northwestern_state_fcs_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://nsudemons.com/sports/football/stats/2026/"
            "louisiana-tech/boxscore/14611"
        )

    def test_florida_sec_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://floridagators.com/sports/football/stats/2026/"
            "kentucky/boxscore/27912"
        )

    def test_unlv_mountain_west_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://unlvrebels.com/sports/football/stats/2026/"
            "new-mexico/boxscore/17834"
        )


    # Expanded 2026 live matrix: additional official programs and matchups.
    # These use provider-agnostic semantic assertions so the test verifies
    # extraction behavior rather than assuming a particular vendor from URL.
    def test_michigan_state_eastern_michigan_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://msuspartans.com/sports/football/stats/2026/eastern-michigan/boxscore/20503"
        )

    def test_pitt_ucf_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://pittsburghpanthers.com/sports/football/stats/2026/ucf/boxscore/15188"
        )

    def test_syracuse_california_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://d3d4f9a2nwdz4m.cloudfront.net/sports/football/stats/2026/cal/boxscore/18832"
        )

    def test_nc_state_virginia_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/virginia/boxscore/24537"
        )

    def test_nc_state_richmond_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/richmond/boxscore/24538"
        )

    def test_nc_state_vanderbilt_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/vanderbilt/boxscore/24539"
        )

    def test_nc_state_app_state_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/app-state/boxscore/24540"
        )

    def test_nc_state_louisville_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/louisville/boxscore/24541"
        )

    def test_nc_state_wake_forest_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/wake-forest/boxscore/24542"
        )

    def test_nc_state_stanford_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/stanford/boxscore/24543"
        )

    def test_nc_state_california_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/california/boxscore/24544"
        )

    def test_nc_state_duke_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/duke/boxscore/24545"
        )

    def test_nc_state_florida_state_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://seminoles.com/sports/football/stats/2026/nc-state/boxscore/16683"
        )

    def test_nc_state_north_carolina_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/north-carolina/boxscore/24548"
        )

    def test_nc_state_syracuse_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gopack.com/sports/football/stats/2026/syracuse/boxscore/24546"
        )

    def test_uab_ulm_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://uabsports.com/sports/football/stats/2026/ulm/boxscore/22394"
        )

    def test_ulm_uab_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://ulmwarhawks.com/sports/football/stats/2026/uab/boxscore/16556"
        )

    def test_navy_army_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://navysports.com/sports/football/stats/2026/army/boxscore/27704?path=me"
        )

    def test_army_navy_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://d14ordba5neen9.cloudfront.net/sports/football/stats/2026/navy/boxscore/20144"
        )

    def test_army_rice_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://d14ordba5neen9.cloudfront.net/sports/football/stats/2026/rice/boxscore/20777"
        )

    def test_usf_army_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gousfbulls.com/sports/football/stats/2026/army/boxscore/14389"
        )

    def test_fresno_state_sacramento_state_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gobulldogs.com/sports/football/stats/2026/sacramento-state/boxscore/19126"
        )

    def test_coastal_carolina_fordham_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://goccusports.com/sports/football/stats/2026/fordham/boxscore/23612"
        )

    def test_wyoming_northern_colorado_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gowyo.com/sports/football/stats/2026/northern-colo-/boxscore/6922"
        )

    def test_northern_colorado_wyoming_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://uncbears.com/sports/football/stats/2026/wyoming/boxscore/14674"
        )

    def test_colorado_state_southern_utah_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://d1fmzvntz7ls3z.cloudfront.net/sports/football/stats/2026/southern-utah/boxscore/21955"
        )

    def test_wyoming_uconn_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://d26erm6jy2o8yz.cloudfront.net/sports/football/stats/2026/wyoming/boxscore/25438"
        )

    def test_uconn_wyoming_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gowyo.com/sports/football/stats/2026/uconn/boxscore/6932"
        )

    def test_wyoming_colorado_state_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://gowyo.com/sports/football/stats/2026/colorado-state/boxscore/6921"
        )

    def test_rice_notre_dame_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://riceowls.com/sports/football/stats/2026/notre-dame/boxscore/28805"
        )

    def test_unlv_new_mexico_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://unlvrebels.com/sports/football/stats/2026/new-mexico/boxscore/17834"
        )

    def test_texas_utsa_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://texaslonghorns.com/sports/football/stats/2026/utsa/boxscore/22496"
        )

    def test_north_texas_utsa_game_page(self):
        self._check_game_page_provider_agnostic(
            "https://meangreensports.com/sports/football/stats/2026/utsa/boxscore/7552"
        )


    # Fifty additional programs, each represented by a previously unused
    # official source host. Opponents may recur, but the PBP source website
    # and the school represented by that source are new to this matrix.
    def test_new_source_south_dakota(self):
        self._check_game_page_provider_agnostic(
            "https://goyotes.com/sports/football/stats/2026/south-dakota-state/boxscore/9523"
        )

    def test_new_source_eastern_washington(self):
        self._check_game_page_provider_agnostic(
            "https://goeags.com/sports/football/stats/2026/washington/boxscore/6133"
        )

    def test_new_source_north_dakota_state(self):
        self._check_game_page_provider_agnostic(
            "https://stats.gobison.com/custompages/fb/2026/ndsu3.htm"
        )

    def test_new_source_idaho(self):
        self._check_game_page_provider_agnostic(
            "https://govandals.com/sports/football/stats/2026/idaho-state/boxscore/10656?path=scholarshipfund"
        )

    def test_new_source_southern_illinois(self):
        self._check_game_page_provider_agnostic(
            "https://siusalukis.com/sports/football/stats/2026/south-dakota-st-/boxscore/13421"
        )

    def test_new_source_youngstown_state(self):
        self._check_game_page_provider_agnostic(
            "https://ysusports.com/sports/football/stats/2026/indiana-st-/boxscore/9067"
        )

    def test_new_source_northern_arizona(self):
        self._check_game_page_provider_agnostic(
            "https://nauathletics.com/sports/football/stats/2026/uiw/boxscore/5111"
        )

    def test_new_source_weber_state(self):
        self._check_game_page_provider_agnostic(
            "https://weberstatesports.com/sports/football/stats/2026/utah-tech/boxscore/9894"
        )

    def test_new_source_uc_davis(self):
        self._check_game_page_provider_agnostic(
            "https://ucdavisaggies.com/sports/football/stats/2026/smu/boxscore/28164"
        )

    def test_new_source_east_texas_am(self):
        self._check_game_page_provider_agnostic(
            "https://lionathletics.com/sports/football/stats/2026/sfa/boxscore/10737"
        )

    def test_new_source_mcneese(self):
        self._check_game_page_provider_agnostic(
            "https://mcneesesports.com/sports/football/stats/2026/lsu/boxscore/13058"
        )

    def test_new_source_texas_state(self):
        self._check_game_page_provider_agnostic(
            "https://txst.com/sports/football/stats/2026/utsa/boxscore/9558"
        )

    def test_new_source_incarnate_word(self):
        self._check_game_page_provider_agnostic(
            "https://uiwcardinals.com/sports/football/stats/2026/northern-arizona-university/boxscore/7634"
        )

    def test_new_source_tarleton_state(self):
        self._check_game_page_provider_agnostic(
            "https://tarletonsports.com/sports/football/stats/2026/bowling-green/boxscore/7457"
        )

    def test_new_source_nicholls(self):
        self._check_game_page_provider_agnostic(
            "https://geauxcolonels.com/sports/football/stats/2026/uiw/boxscore/11292"
        )

    def test_new_source_houston_christian(self):
        self._check_game_page_provider_agnostic(
            "https://hcuhuskies.com/sports/football/stats/2026/arkansas-baptist/boxscore/6601"
        )

    def test_new_source_mercer(self):
        self._check_game_page_provider_agnostic(
            "https://mercerbears.com/sports/football/stats/2026/furman/boxscore/18753"
        )

    def test_new_source_rhode_island(self):
        self._check_game_page_provider_agnostic(
            "https://gorhody.com/sports/football/stats/2026/elon/boxscore/11749"
        )

    def test_new_source_vmi(self):
        self._check_game_page_provider_agnostic(
            "https://vmikeydets.com/sports/football/stats/2026/the-citadel/boxscore/11717"
        )

    def test_new_source_wofford(self):
        self._check_game_page_provider_agnostic(
            "https://woffordterriers.com/sports/football/stats/2026/the-citadel/boxscore/12021"
        )

    def test_new_source_the_citadel(self):
        self._check_game_page_provider_agnostic(
            "https://citadelsports.com/sports/football/stats/2026/charlotte/boxscore/12022"
        )

    def test_new_source_new_hampshire(self):
        self._check_game_page_provider_agnostic(
            "https://unhwildcats.com/sports/football/stats/2026/harvard/boxscore/9483"
        )

    def test_new_source_villanova(self):
        self._check_game_page_provider_agnostic(
            "https://villanova.com/sports/football/stats/2026/colgate/boxscore/17565"
        )

    def test_new_source_albany(self):
        self._check_game_page_provider_agnostic(
            "https://ualbanysports.com/sports/football/stats/2026/buffalo/boxscore/9940"
        )

    def test_new_source_monmouth(self):
        self._check_game_page_provider_agnostic(
            "https://monmouthhawks.com/sports/football/stats/2026/merrimack/boxscore/31619"
        )

    def test_new_source_stony_brook(self):
        self._check_game_page_provider_agnostic(
            "https://stonybrookathletics.com/sports/football/stats/2026/bryant/boxscore/12488"
        )

    def test_new_source_hampton(self):
        self._check_game_page_provider_agnostic(
            "https://hamptonpirates.com/sports/football/stats/2026/n-c-a-t/boxscore/9927"
        )

    def test_new_source_towson(self):
        self._check_game_page_provider_agnostic(
            "https://towsontigers.com/sports/football/stats/2026/morgan-state/boxscore/29554"
        )

    def test_new_source_colgate(self):
        self._check_game_page_provider_agnostic(
            "https://colgateathletics.com/sports/football/stats/2026/lafayette/boxscore/14789"
        )

    def test_new_source_lehigh(self):
        self._check_game_page_provider_agnostic(
            "https://lehighsports.com/sports/football/stats/2026/sfa/boxscore/16393"
        )

    def test_new_source_william_and_mary(self):
        self._check_game_page_provider_agnostic(
            "https://tribeathletics.com/sports/football/stats/2026/lehigh/boxscore/27905"
        )

    def test_new_source_maine(self):
        self._check_game_page_provider_agnostic(
            "https://goblackbears.com/sports/football/stats/2026/appalachian-state-university/boxscore/16418"
        )

    def test_new_source_stonehill(self):
        self._check_game_page_provider_agnostic(
            "https://stonehillskyhawks.com/sports/football/stats/2026/bryant/boxscore/10655"
        )

    def test_new_source_charleston_southern(self):
        self._check_game_page_provider_agnostic(
            "https://csusports.com/sports/football/stats/2026/rv-rv-the-citadel/boxscore/15032"
        )

    def test_new_source_duquesne(self):
        self._check_game_page_provider_agnostic(
            "https://goduquesne.com/sports/football/stats/2026/wagner/boxscore/22915"
        )

    def test_new_source_saint_francis(self):
        self._check_game_page_provider_agnostic(
            "https://sfuathletics.com/sports/football/stats/2026/bethany-college/boxscore/13751"
        )

    def test_new_source_presbyterian(self):
        self._check_game_page_provider_agnostic(
            "https://gobluehose.com/sports/football/stats/2026/morehead-state/boxscore/14316"
        )

    def test_new_source_tennessee_tech(self):
        self._check_game_page_provider_agnostic(
            "https://ttusports.com/sports/football/stats/2026/chattanooga/boxscore/5989"
        )

    def test_new_source_southeast_missouri_state(self):
        self._check_game_page_provider_agnostic(
            "https://semoredhawks.com/sports/football/stats/2026/central-arkansas/boxscore/18869"
        )

    def test_new_source_illinois_state(self):
        self._check_game_page_provider_agnostic(
            "https://goredbirds.com/sports/football/stats/2026/northern-iowa/boxscore/23595"
        )

    def test_new_source_gardner_webb(self):
        self._check_game_page_provider_agnostic(
            "https://gwusports.com/sports/football/stats/2026/liberty/boxscore/9101"
        )

    def test_new_source_robert_morris(self):
        self._check_game_page_provider_agnostic(
            "https://rmucolonials.com/sports/football/stats/2026/buffalo/boxscore/15192"
        )

    def test_new_source_columbia_pdf(self):
        url = "https://gocolumbialions.com/documents/download/2026/11/21/FB_vs._Cornell_Game_Book__11.20.26_.PDF"
        try:
            response = requests.get(
                url, timeout=35, headers={"User-Agent": self.USER_AGENT}
            )
            response.raise_for_status()
        except requests.RequestException as error:
            self.skipTest(f"Live PDF source unavailable from this runner: {error}")
        self.assertTrue(response.content.startswith(b"%PDF"), f"Not a PDF: {url}")
        records = parse_pdf_bytes(response.content)
        self.assertTrue(records, f"No records extracted from PDF {url}")
        self._assert_meaningful_pdf_pbp(records, url)

    def test_new_source_penn(self):
        self._check_game_page_provider_agnostic(
            "https://pennathletics.com/sports/football/stats/2026/bucknell/boxscore/30334"
        )

    def test_new_source_harvard(self):
        self._check_game_page_provider_agnostic(
            "https://gocrimson.com/sports/football/stats/2026/holy-cross/boxscore/33141"
        )

    def test_new_source_brown(self):
        self._check_game_page_provider_agnostic(
            "https://brownbears.com/sports/football/stats/2026/columbia/boxscore/12741"
        )

    def test_new_source_dartmouth(self):
        self._check_game_page_provider_agnostic(
            "https://dartmouthsports.com/sports/football/stats/2026/brown/boxscore/31429"
        )

    def test_new_source_yale(self):
        self._check_game_page_provider_agnostic(
            "https://yalebulldogs.com/sports/football/stats/2026/cornell/boxscore/20198"
        )

    def test_new_source_princeton(self):
        self._check_game_page_provider_agnostic(
            "https://goprincetontigers.com/sports/football/stats/2026/dartmouth/boxscore/21602"
        )

    def test_new_source_cornell(self):
        self._check_game_page_provider_agnostic(
            "https://cornellbigred.com/boxscore.aspx?id=63176&path=football"
        )



if __name__ == "__main__":
    unittest.main()
