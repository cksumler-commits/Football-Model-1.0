import json
import tempfile
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from bs4 import BeautifulSoup

from play_by_play_core import (
    EVENT_ADMIN,
    EVENT_PENALTY_ONLY,
    EVENT_NO_PLAY,
    EVENT_SCRIMMAGE,
    EVENT_TIMEOUT,
    classify_event,
    normalize_events,
)
from play_by_play_import import (
    _participant_candidates,
    _capture_interactive_page_documents,
    _apply_source_document_review_history,
    _source_document_review_item_key,
    _source_document_review_item_snapshot,
    _append_batch_review_event,
    _append_reconciliation_review_history,
    _name_matches,
    _attach_drive_context_to_records,
    normalize_import_event_records,
    stage_reviewed_pbp_preview,
    _stat_values_for_participant,
    build_reconciliation_plan,
    parse_clipboard_text,
    parse_clipboard_text_with_report,
    parse_website_html,
    parse_website_html_with_report,
    detect_website_provider,
    parse_pdf_file,
    parse_pdf_bytes,
    fetch_website_records,
    _detect_source_team_prefix,
    _source_names_compatible,
    _aggregate_website_source_coverage,
    _merge_website_record_sets,
    _prepare_source_document,
    _website_record_origin,
    _extract_action_sequence,
    _persist_play_action_sequence,
    _resolve_candidate_team_context,
    _event_payload,
    _event_to_play_values,
    _prepare_source_document,
    _compact_repeated_source_payloads,
    _strip_source_document_fields,
    _verify_source_document_archive,
    _source_locator,
    _source_stat_header_code,
    _source_stat_components,
    _team_stat_label_column,
    _source_stat_numeric_value,
    _source_section_player_identity,
    _classify_embedded_json_section,
    _extract_pdf_source_sections,
    _extract_website_source_sections,
    _build_pdf_table_inventory,
    _extract_pdf_text_layout_sections,
    _classify_pdf_page_section,
    _classify_website_table_section,
    _extract_pdf_team_statistics_layout,
    decode_source_document,
    preview_legacy_source_document_compaction,
    backfill_legacy_source_documents,
    reclaim_compacted_source_storage,
)
from player_identity import detect_team_mentions, normalize_team_name, resolve_player
from play_by_play_intelligence import interpret_pbp_source_fields
from game_source_reconstruction import build_game_source_document
from play_by_play_standalone import (
    _aggregate_football_signals,
    _reconstruct_explicit_possession_drives,
)




class _WeakIdentityCursor:
    def __init__(self, rows, canonical_rows=None):
        self.rows = rows
        self.canonical_rows = canonical_rows or []
        self.last_query = ""
        self.inserted_player = False

    def execute(self, query, params=None):
        self.last_query = query
        if "INSERT INTO players" in query:
            self.inserted_player = True

    def fetchall(self):
        if "SELECT id, full_name, first_name, last_name, archived_at" in self.last_query:
            return self.canonical_rows
        if (
            "SELECT id, full_name, first_name, last_name" in self.last_query
            and "archived_at IS NULL" in self.last_query
        ):
            return self.rows
        return []

    def fetchone(self):
        return None


class _ReviewHistoryCursor:
    def __init__(self):
        self.query = None
        self.params = None
        self.rowcount = 1

    def execute(self, query, params=None):
        self.query = query
        self.params = params


class PlayByPlayParsingTests(unittest.TestCase):
    def test_review_history_helpers_append_to_existing_batch_json_metadata(self):
        cursor = _ReviewHistoryCursor()
        _append_reconciliation_review_history(
            cursor, 1, 20, 30, 40, 50, "corrected", 7,
            {"yards_gained": 4}, {"yards_gained": 9},
        )
        self.assertIn("jsonb_set", cursor.query)
        self.assertIn("reconciliation_review_history", cursor.query)
        self.assertIn("jsonb_build_array", cursor.query)
        self.assertEqual(cursor.params[0:5], (30, 40, 50, "corrected", 7))
        self.assertEqual(cursor.params[-2:], (20, 1))

        _append_batch_review_event(
            cursor, 1, 20, "source_stat_observation", 60,
            "identity_resolved", 7,
            {"identity_status": "unmatched"},
            {"identity_status": "matched"},
        )
        self.assertIn("review_history", cursor.query)
        self.assertIn("jsonb_set", cursor.query)
        self.assertEqual(cursor.params[0:4], (
            "source_stat_observation", 60, "identity_resolved", 7,
        ))
        self.assertEqual(cursor.params[-2:], (20, 1))

    def test_verified_player_aliases_match_across_play_and_stat_context(self):
        participant = {
            "player_id": 71,
            "full_name": "Michael J Smith Jr.",
            "first_name": "Michael",
            "middle_name": "J",
            "last_name": "Smith",
            "suffix": "Jr.",
            "preferred_name": "Mike Smith",
            "aliases": ["M. Smith"],
            "team_id": 11,
            "team_name": "UAB",
            "jersey_number_snapshot": "7",
        }
        self.assertTrue(_name_matches("Mike Smith", participant))
        self.assertTrue(_name_matches("M. Smith", participant))
        candidates = _participant_candidates(
            "Mike Smith rushes left for 5 yards",
            [participant],
            team_labels=["UAB"],
        )
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["player_id"], 71)
        self.assertEqual(candidates[0]["match_status"], "matched")

    def test_standalone_drive_candidates_use_only_explicit_possession_labels(self):
        events = [
            {
                "source_order": 1, "event_type": "scrimmage",
                "possession_team_name": "Team A", "yards_gained": 5,
                "yardline": "A35",
            },
            {
                "source_order": 2, "event_type": "scrimmage",
                "possession_team_name": "Team A", "yards_gained": 3,
                "yardline": "A40",
            },
            {
                "source_order": 3, "event_type": "scrimmage",
                "possession_team_name": "Team B", "yards_gained": -2,
                "yardline": "B20",
            },
            {
                "source_order": 4, "event_type": "scrimmage",
                "possession_team_name": None, "yards_gained": 7,
                "yardline": "B18",
            },
            {
                "source_order": 5, "event_type": "scrimmage",
                "possession_team_name": "Team B", "yards_gained": 4,
                "yardline": "B25",
            },
        ]
        drives = _reconstruct_explicit_possession_drives(events)
        self.assertEqual(
            [drive["possession_team_name"] for drive in drives],
            ["Team A", "Team B", "Team B"],
        )
        self.assertEqual(drives[0]["play_count"], 2)
        self.assertEqual(drives[0]["yards_gained"], 8)
        self.assertTrue(all(
            drive["review_status"] == "candidate_requires_drive_review"
            for drive in drives
        ))
        self.assertNotIn("reconstructed_drive_number", events[3])
        self.assertEqual(events[0]["reconstructed_drive_number"], 1)

    def test_standalone_signal_aggregation_counts_list_evidence(self):
        totals = _aggregate_football_signals([
            {"football_signals": {
                "tackle": ["tackled", "brought down"],
                "turnover": ["intercepted"],
                "numeric_signal": 3,
            }},
            {"football_signals": {
                "tackle": ["stopped"],
                "turnover": [],
                "numeric_signal": 2,
                "single_signal": "confirmed",
            }},
        ])
        self.assertEqual(totals["tackle"], 3)
        self.assertEqual(totals["turnover"], 1)
        self.assertEqual(totals["numeric_signal"], 5)
        self.assertEqual(totals["single_signal"], 1)

    def test_storage_reclamation_refuses_to_run_before_logical_compaction(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = (1,)
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        connection_factory = MagicMock()
        connection_factory.return_value.__enter__.return_value = connection

        with self.assertRaisesRegex(
            RuntimeError, "still need source compaction"
        ):
            reclaim_compacted_source_storage(
                connection_factory, organization_id=7
            )

        executed_sql = [
            str(call.args[0]) for call in cursor.execute.call_args_list
        ]
        self.assertFalse(
            any("VACUUM" in statement for statement in executed_sql)
        )

    def test_stage_reviewed_preview_passes_reviewed_records_to_existing_importer(self):
        records = [
            {"record_kind": "source_page_context", "source_sections": []},
            {
                "record_kind": "event",
                "description": "Corrected rush description",
                "distance": 7,
                "preview_review_status": "corrected_in_preview",
            },
        ]
        payload = {
            "mode": "preview_only",
            "database_writes": False,
            "source_type": "clipboard",
            "source_record_count": 2,
            "reviewed_source_records": records,
            "source_reference": "clipboard paste",
            "source_url": None,
            "source_file_name": None,
            "source_document_content": "original clipboard content",
            "source_intelligence_metadata": {"stat_intelligence": {}},
        }
        connection_factory = object()
        with patch("play_by_play_import.create_import_batch", return_value=81) as create_batch:
            batch_id = stage_reviewed_pbp_preview(
                connection_factory, 4, 9, payload, created_by_user_id=12
            )
        self.assertEqual(batch_id, 81)
        args, kwargs = create_batch.call_args
        self.assertEqual(args[:4], (connection_factory, 4, 9, "clipboard"))
        self.assertIs(args[4], records)
        self.assertEqual(kwargs["source_document_content"], "original clipboard content")
        self.assertEqual(kwargs["source_intelligence_metadata"], {"stat_intelligence": {}})
        self.assertEqual(kwargs["created_by_user_id"], 12)

    def test_stage_reviewed_preview_rejects_payload_that_claims_database_writes(self):
        payload = {
            "mode": "preview_only",
            "database_writes": True,
            "source_type": "clipboard",
            "source_record_count": 1,
            "reviewed_source_records": [{"description": "A play"}],
        }
        with self.assertRaises(ValueError):
            stage_reviewed_pbp_preview(object(), 4, 9, payload)

    def test_source_page_context_is_not_normalized_as_a_play(self):
        records = [
            {
                "record_kind": "source_page_context",
                "source_sections": [{
                    "section_type": "drive_summary",
                    "headers": ["Team", "Plays-Yds."],
                    "rows": [{"values": ["Team A", "4-30"]}],
                }],
            },
            {
                "record_kind": "event",
                "description": "Smith rushes left for 5 yards",
                "quarter": 1,
            },
            {
                "record_kind": "event",
                "description": "Jones pass complete for 12 yards",
                "quarter": 1,
            },
        ]
        events = normalize_import_event_records(records)
        self.assertEqual(len(events), 3)
        self.assertEqual([event.source_order for event in events], [1, 2, 3])
        self.assertEqual(events[0].event_type, "unknown")
        self.assertTrue(all(event.event_type != "unknown" for event in events[1:]))

    def test_context_only_source_keeps_aligned_unknown_envelope(self):
        events = normalize_import_event_records([{
            "record_kind": "source_page_context",
            "source_sections": [{"section_type": "team_statistics", "rows": []}],
        }])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "unknown")
        self.assertEqual(events[0].source_order, 1)

    def test_embedded_json_website_extracts_plays_and_non_play_sections(self):
        html = """
        <html><head>
          <script id="__NEXT_DATA__" type="application/json">
          {
            "game": {
              "plays": [{
                "id": "play-1",
                "sequence": 1,
                "quarter": 1,
                "clock": "12:00",
                "down": 1,
                "distance": 10,
                "yardline": "A35",
                "description": "#7 J.Smith pass incomplete intended for #21 A.Brown",
                "possessionTeam": {"name": "Alpha"}
              }],
              "driveSummaries": [{
                "driveNumber": 1, "offense": "Alpha",
                "playCount": 1, "yards": 0, "result": "Punt"
              }],
              "teamStats": [{
                "team": "Alpha", "firstDowns": 4, "totalYards": 12
              }],
              "coachInsights": [{
                "category": "Personnel",
                "note": "Boundary adjustment",
                "confidence": 0.82
              }, {
                "category": "Coverage",
                "note": "Late rotation"
              }],
              "events": [{
                "type": "timeout",
                "quarter": 1,
                "clock": "08:00",
                "description": "Timeout Alpha"
              }]
            }
          }
          </script>
        </head><body></body></html>
        """
        report = parse_website_html_with_report(
            html, source_url="https://example.edu/game/1"
        )
        self.assertEqual(len(report["records"]), 1)
        event = report["records"][0]
        self.assertEqual(event["description"], "#7 J.Smith pass incomplete intended for #21 A.Brown")
        self.assertEqual(event["possession_team_name"], "Alpha")
        self.assertEqual(event["source_extraction_method"], "embedded_json")
        self.assertEqual(event["source_provider_family"], "unknown")
        self.assertEqual(
            {section["section_type"] for section in event["source_sections"]},
            {"drive_summary", "team_statistics", "game_events", "unclassified_embedded_data"},
        )
        unknown = next(
            section for section in event["source_sections"]
            if section["section_type"] == "unclassified_embedded_data"
        )
        self.assertEqual(unknown["title"], "coachInsights")
        self.assertEqual(unknown["row_count"], 2)
        self.assertEqual(unknown["headers"], ["category", "note", "confidence"])
        self.assertEqual(unknown["rows"][0]["values"][1], "Boundary adjustment")
        unknown_inventory = next(
            item for item in report["embedded_data_inventory"]
            if item.get("status") == "structured_section_unclassified"
        )
        self.assertEqual(unknown_inventory["source_json_path"][-1], "coachInsights")
        self.assertEqual(unknown_inventory["sample_rows"][0]["values"][1], "Boundary adjustment")
        self.assertEqual(
            event["source_embedded_data_inventory"],
            report["embedded_data_inventory"],
        )
        self.assertEqual(report["embedded_json_play_rows_extracted"], 1)
        self.assertEqual(report["embedded_data_inventory"][0]["status"], "json_parsed")

    def test_generic_events_classifier_handles_scalar_and_mixed_payloads(self):
        # Some Sidearm pages expose "events" as a numeric count or another
        # scalar. These are not iterable play rows and must remain game events.
        for payload in (0, 1, 24, "24", {"count": 24}, None):
            self.assertEqual(
                _classify_embedded_json_section("events", payload),
                "game_events",
            )

        self.assertEqual(
            _classify_embedded_json_section("events", [{
                "description": "Smith rushes for 5 yards",
                "quarter": 1,
                "clock": "10:00",
                "down": 1,
                "distance": 10,
            }]),
            "play_by_play",
        )
        self.assertEqual(
            _classify_embedded_json_section("events", [{
                "description": "Timeout Team A",
                "quarter": 1,
                "clock": "10:00",
            }]),
            "game_events",
        )

    def test_clipboard_stats_only_tables_preserve_multiple_sections_and_line_locators(self):
        source = (
            "Team Statistics\n"
            "Statistic\tUAPB\tFAMU\n"
            "First Downs\t19\t18\n"
            "Penalties - Yds.\t6-55\t8-55\n"
            "\n"
            "UAPB Passing\n"
            "Player\tCmp\tAtt\tYds.\tTD\tINT\n"
            "Parker,Armond\t23\t39\t319\t3\t0\n"
            "Team\t0\t0\t0\t0\t0\n"
            "Totals\t23\t39\t319\t3\t0\n"
        )
        report = parse_clipboard_text_with_report(source)
        self.assertTrue(report["coverage_complete"])
        # Coverage counts non-empty source lines; blank separators are not
        # source records, while row locators preserve physical line numbers.
        self.assertEqual(report["source_line_count"], 9)
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(
            report["records"][0]["record_kind"], "source_page_context"
        )
        sections = report["records"][0]["source_sections"]
        self.assertEqual(
            [section["section_type"] for section in sections],
            ["team_statistics", "player_statistics"],
        )
        self.assertEqual(sections[0]["source_locator"]["source_line_start"], 1)
        self.assertEqual(sections[0]["rows"][0]["source_line_start"], 3)
        self.assertEqual(sections[1]["rows"][1]["values"][0], "Team")
        self.assertEqual(sections[1]["rows"][2]["values"][0], "Totals")
        self.assertEqual(
            report["records"][0]["source_document_text"], source
        )

    def test_clipboard_mixed_statistics_and_play_table_does_not_turn_stats_into_plays(self):
        source = (
            "Team Statistics\n"
            "Statistic\tUAPB\tFAMU\n"
            "First Downs\t19\t18\n"
            "\n"
            "Play-by-Play\n"
            "Quarter\tTime\tDown\tDistance\tPlay\n"
            "1\t12:34\t1st\t10\tParker,Armond rush left for 5 yards\n"
        )
        report = parse_clipboard_text_with_report(source)
        self.assertTrue(report["coverage_complete"])
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["records"][0]["record_kind"], "event")
        self.assertIn("Parker,Armond rush left", report["records"][0]["description"])
        self.assertNotIn("First Downs", report["records"][0]["description"])
        self.assertEqual(
            report["records"][0]["source_sections"][0]["section_type"],
            "team_statistics",
        )
        self.assertEqual(
            [item["section_type"] for item in report["table_inventory"]],
            ["team_statistics", "play_by_play"],
        )

    def test_clipboard_presto_transposed_table_is_classified_without_heading(self):
        source = (
            "Indiana Wesleyan (IN)\tStatistic\tCollege of Idaho\n"
            "31\tFIRST DOWNS\t22\n"
            "7-134\tPENALTIES: NUMBER-YARDS\t3-36\n"
            "9 of 14\tTHIRD-DOWN CONVERSIONS\t8 of 17\n"
        )
        report = parse_clipboard_text_with_report(source)
        self.assertTrue(report["coverage_complete"])
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["records"][0]["record_kind"], "source_page_context")
        self.assertEqual(len(report["records"][0]["source_sections"]), 1)
        section = report["records"][0]["source_sections"][0]
        self.assertEqual(section["section_type"], "team_statistics")
        self.assertEqual(section["headers"][1], "Statistic")
        self.assertEqual(section["rows"][1]["values"][1], "PENALTIES: NUMBER-YARDS")

    def test_quarter_headings_propagate_to_records_with_source_line_locations(self):
        records = [
            {"description": "Unlocated page context"},
            {"source_line_start": 2, "description": "First-quarter rush"},
            {"source_line_start": 4, "description": "Second-quarter pass"},
            {"source_line_start": 6, "description": "Preserve explicit quarter", "quarter": 4},
        ]
        raw_lines = [
            "Start of 1st quarter",
            "1st and 10 at A25 | Team A rush for 4 yards",
            "Start of Quarter #2",
            "1st and 10 at A30 | Team A pass complete to Smith for 8 yards",
            "Start of Quarter #3",
            "1st and 10 at A38 | Team A rush for 3 yards",
        ]
        _attach_drive_context_to_records(records, raw_lines)
        self.assertNotIn("quarter", records[0])
        self.assertEqual(records[1]["quarter"], "1")
        self.assertEqual(records[2]["quarter"], "2")
        self.assertEqual(records[3]["quarter"], 4)

    def test_clipboard_drive_chart_merges_multilevel_headers(self):
        source = (
            "Drive Chart\n"
            "Team - Yardline - Time\tTeam\tQtr.\tDrive Started\t\t\tDrive Ended\t\t\tConsumed\t\n"
            "\t\t\tSpot\tTime\tObtained\tSpot\tTime\tHow Lost\tPlays-Yds.\tTOP\n"
            "UAPB35\tUAPB\t1\tUAPB35\t15:00\tKickoff\tFAMU20\t12:01\tPunt\t6-45\t2:59\n"
        )
        report = parse_clipboard_text_with_report(source)
        self.assertTrue(report["coverage_complete"])
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["records"][0]["record_kind"], "source_page_context")
        section = report["records"][0]["source_sections"][0]
        self.assertEqual(section["section_type"], "drive_summary")
        self.assertIn("Drive Started Spot", section["headers"])
        self.assertIn("Drive Ended Spot", section["headers"])
        self.assertIn("Consumed Plays-Yds.", section["headers"])
        self.assertEqual(section["rows"][0]["source_line_start"], 4)

    def test_clipboard_adjacent_tables_split_even_without_blank_lines(self):
        source = (
            "Team Statistics\n"
            "Statistic\tUAPB\tFAMU\n"
            "First Downs\t19\t18\n"
            "UAPB Passing\n"
            "Player\tCmp\tAtt\tYds\n"
            "Parker,Armond\t23\t39\t319\n"
        )
        report = parse_clipboard_text_with_report(source)
        self.assertEqual(
            [section["section_type"] for section in report["records"][0]["source_sections"]],
            ["team_statistics", "player_statistics"],
        )
        self.assertEqual(report["source_line_count"], 6)
        self.assertTrue(report["coverage_complete"])

    def test_clipboard_pipe_table_skips_markdown_separator_rows(self):
        source = (
            "Team Statistics\n"
            "| Statistic | UAPB | FAMU |\n"
            "|---|---:|---:|\n"
            "| First Downs | 19 | 18 |\n"
            "| Penalties - Yds. | 6-55 | 8-55 |\n"
        )
        report = parse_clipboard_text_with_report(source)
        section = report["records"][0]["source_sections"][0]
        self.assertEqual(section["section_type"], "team_statistics")
        self.assertEqual(len(section["rows"]), 2)
        self.assertEqual(section["rows"][0]["values"], ["First Downs", "19", "18"])
        self.assertTrue(report["coverage_complete"])

    def test_transposed_team_stat_label_detection_accepts_compound_only_tables(self):
        headers = ["TUS", "Statistic", "FVS"]
        rows = [
            {"values": ["6-54", "Penalties - Yds.", "0-0"]},
            {"values": ["1 of 8", "3rd. Down Conv.", "7 of 12"]},
        ]
        team_columns = [(0, "TUS", 1), (2, "FVS", 2)]
        self.assertEqual(
            _team_stat_label_column(headers, rows, team_columns),
            1,
        )

    def test_compound_box_score_values_expand_only_with_contextual_headers(self):
        self.assertEqual(
            _source_stat_components("passing", "player", "C-A-I", "18-27-0"),
            [
                ("pass_completions", 18.0, "C-A-I — Completions"),
                ("pass_attempts", 27.0, "C-A-I — Attempts"),
                ("interceptions_thrown", 0.0, "C-A-I — Interceptions"),
            ],
        )
        self.assertEqual(
            _source_stat_components("defense", "player", "Sacks-Yds", "1.0-5"),
            [
                ("sacks", 1.0, "Sacks-Yds — Sacks"),
                ("sack_yards", 5.0, "Sacks-Yds — Sack Yards"),
            ],
        )
        self.assertEqual(
            _source_stat_components(None, "team", "Penalties: Number-Yards", "6-58"),
            [
                ("penalties_team", 6.0, "Penalties: Number-Yards — Penalties"),
                ("penalty_yards_team", 58.0, "Penalties: Number-Yards — Penalty Yards"),
            ],
        )
        self.assertEqual(
            _source_stat_components(None, "team", "Third-Down Conversions", "4-11"),
            [
                ("third_down_conversions", 4.0, "Third-Down Conversions — Third Down Conversions"),
                ("third_down_attempts", 11.0, "Third-Down Conversions — Third Down Attempts"),
            ],
        )
        # Real Linfield/Harding SIDEARM box scores label this compound
        # "Comp.-Att.-Int." and use "Red-Zone: Scores - Chances".
        self.assertEqual(
            _source_stat_components(None, "team", "Comp.-Att.-Int.", "21-33-1"),
            [
                ("team_pass_completions", 21.0, "Comp.-Att.-Int. — Completions"),
                ("team_pass_attempts", 33.0, "Comp.-Att.-Int. — Attempts"),
                ("team_interceptions_thrown", 1.0, "Comp.-Att.-Int. — Interceptions"),
            ],
        )
        self.assertEqual(
            _source_stat_components(None, "team", "Red-Zone: Scores - Chances", "3-4"),
            [
                ("red_zone_scores", 3.0, "Red-Zone: Scores - Chances — Red Zone Scores"),
                ("red_zone_attempts", 4.0, "Red-Zone: Scores - Chances — Red Zone Chances"),
            ],
        )

    def test_compound_box_score_dash_and_malformed_values_are_not_zero(self):
        self.assertEqual(
            _source_stat_components("passing", "player", "C-A-I", "-"),
            [
                ("pass_completions", None, "C-A-I — Completions"),
                ("pass_attempts", None, "C-A-I — Attempts"),
                ("interceptions_thrown", None, "C-A-I — Interceptions"),
            ],
        )
        self.assertEqual(
            _source_stat_components("passing", "player", "C-A-I", "18-27"),
            [
                ("pass_completions", None, "C-A-I — Completions"),
                ("pass_attempts", None, "C-A-I — Attempts"),
                ("interceptions_thrown", None, "C-A-I — Interceptions"),
            ],
        )
        self.assertEqual(
            _source_stat_components(None, "team", "Third-Down Conversions", "4 of 11 (36%)"),
            [
                ("third_down_conversions", 4.0, "Third-Down Conversions — Third Down Conversions"),
                ("third_down_attempts", 11.0, "Third-Down Conversions — Third Down Attempts"),
            ],
        )
        self.assertEqual(
            _source_stat_components(None, "team", "Time of Possession", "32:29"),
            [("time_of_possession_seconds", 1949.0, "Time of Possession")],
        )

    def test_source_stat_header_mapping_is_context_specific(self):
        self.assertEqual(_source_stat_header_code("passing", "YDS", "player"), "pass_yards")
        self.assertEqual(_source_stat_header_code("rushing", "YDS", "player"), "rush_yards")
        self.assertEqual(_source_stat_header_code("receiving", "YDS", "player"), "receiving_yards")
        self.assertEqual(_source_stat_header_code("defense", "INT", "player"), "interceptions")
        self.assertEqual(_source_stat_header_code(None, "First Downs", "team"), "team_first_downs")
        self.assertIsNone(_source_stat_header_code("rushing", "YDS", "team"))

    def test_pre_sto_team_stat_label_can_be_between_team_columns(self):
        headers = ["Indiana Wesleyan (IN)", "", "College of Idaho"]
        rows = [
            {"values": ["31", "FIRST DOWNS", "22"]},
            {"values": ["192", "NET YARDS RUSHING", "55"]},
            {"values": ["6-58", "PENALTIES: NUMBER-YARDS", "10-91"]},
        ]
        team_columns = [(0, headers[0], 1), (2, headers[2], 2)]
        self.assertEqual(
            _team_stat_label_column(headers, rows, team_columns),
            1,
        )

    def test_rushing_no_column_is_attempts_not_player_jersey(self):
        participants = [{
            "participation_id": 101,
            "player_id": 201,
            "team_id": 301,
            "jersey_number_snapshot": "4",
            "full_name": "Mark Fletcher Jr.",
            "player_name": "Mark Fletcher Jr.",
        }]
        name, jersey, match, status = _source_section_player_identity(
            {"stat_group": "rushing"},
            ["Mark Fletcher Jr.", "16", "77", "0", "77"],
            ["Player", "No.", "Gain", "Loss", "Net"],
            participants,
            301,
        )
        self.assertEqual(name, "Mark Fletcher Jr.")
        self.assertIsNone(jersey)
        self.assertEqual(match["player_id"], 201)
        self.assertEqual(status, "matched")
        self.assertEqual(
            _source_stat_header_code("rushing", "No.", "player"),
            "rush_attempts",
        )
        self.assertEqual(
            _source_stat_header_code("receiving", "No.", "player"),
            "receptions",
        )
        self.assertEqual(
            _source_stat_header_code("punting", "No.", "player"),
            "punt_attempts",
        )

    def test_team_rushing_attempts_are_not_total_offensive_plays(self):
        self.assertIsNone(_source_stat_header_code(None, "Rush Att", "team"))
        self.assertEqual(
            _source_stat_header_code(None, "Rushing Attempts", "team"),
            "team_rush_attempts",
        )
        self.assertNotEqual(
            _source_stat_header_code(None, "Rushing Attempts", "team"),
            "team_plays",
        )

    def test_summary_rows_with_trailing_punctuation_are_not_players(self):
        for label in ("Totals:", "Totals", "Team:", "Team Totals:", "Opponents:"):
            with self.subTest(label=label):
                result = _source_section_player_identity(
                    {}, [label, "18"], ["Player", "YDS"], [], None
                )
                self.assertEqual(result[3], "not_applicable")
                self.assertIsNone(result[1])
                self.assertIsNone(result[2])

    def test_pdf_inventory_retains_unclassified_table_headers_and_samples(self):
        table = SimpleNamespace(
            bbox=(10, 100, 500, 220),
            extract=lambda: [
                ["Coach Note", "Tracking Code"],
                ["Boundary adjustment", "A-17"],
                ["Personnel alert", "B-04"],
            ],
        )
        page = SimpleNamespace(
            find_tables=lambda: SimpleNamespace(tables=[table]),
            get_text=lambda mode: [
                (10, 20, 500, 40, "Sideline Notes"),
            ] if mode == "blocks" else [],
        )
        inventory = _build_pdf_table_inventory(
            page, "Sideline Notes", 6
        )
        self.assertEqual(len(inventory), 1)
        item = inventory[0]
        self.assertEqual(item["section_type"], "unknown")
        self.assertEqual(item["source_page"], 6)
        self.assertEqual(item["unclassified_headers"], ["Coach Note", "Tracking Code"])
        self.assertEqual(
            item["unclassified_sample_rows"],
            [["Boundary adjustment", "A-17"], ["Personnel alert", "B-04"]],
        )
        self.assertEqual(item["source_locator"]["kind"], "pdf_table")

    def test_pdf_table_extraction_preserves_typed_player_rows_and_locators(self):
        table = SimpleNamespace(
            bbox=(10, 100, 500, 300),
            extract=lambda: [
                ["Player", "Att", "Yds", "TD"],
                ["John Smith", "12", "85", "1"],
                ["Totals:", "24", "140", "2"],
            ],
        )
        page = SimpleNamespace(
            find_tables=lambda: SimpleNamespace(tables=[table]),
            get_text=lambda mode: [
                (10, 20, 500, 40, "Rushing Statistics"),
            ],
        )
        sections = _extract_pdf_source_sections(
            page, "Rushing Statistics", 3, table_index_start=7
        )
        self.assertEqual(len(sections), 1)
        section = sections[0]
        self.assertEqual(section["section_type"], "player_statistics")
        self.assertEqual(section["stat_group"], "rushing")
        self.assertEqual(section["source_page"], 3)
        self.assertEqual(section["source_table_index"], 7)
        self.assertEqual(section["headers"], ["Player", "Att", "Yds", "TD"])
        self.assertEqual(section["rows"][0]["values"][0], "John Smith")
        self.assertEqual(section["rows"][1]["values"][0], "Totals:")
        self.assertEqual(section["source_locator"]["kind"], "pdf_table")
        self.assertEqual(section["extraction_status"], "pdf_table_extracted")

    def test_pdf_player_tables_can_use_section_heading_instead_of_player_header(self):
        table = SimpleNamespace(
            bbox=(10, 100, 500, 300),
            extract=lambda: [
                ["RUSHING", "No.", "Gain", "Loss", "Net", "TD", "Lg", "Avg"],
                ["Mark Fletcher Jr.", "4", "77", "0", "77", "2", "18", "4.8"],
                ["Totals:", "35", "199", "7", "192", "3", "34", "5.5"],
            ],
        )
        page = SimpleNamespace(
            find_tables=lambda: SimpleNamespace(tables=[table]),
            get_text=lambda mode: [(10, 20, 500, 40, "FULL GAME MIAMI (FL)")],
        )
        sections = _extract_pdf_source_sections(
            page, "RUSHING No. Gain Loss Net TD Lg Avg", 2,
            table_index_start=2000,
        )
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["section_type"], "player_statistics")
        self.assertEqual(sections[0]["stat_group"], "rushing")
        self.assertEqual(sections[0]["headers"][0], "Player")
        self.assertEqual(
            sections[0]["rows"][0]["values"][0], "Mark Fletcher Jr."
        )

    def test_pdf_team_statistics_layout_extracts_two_team_columns(self):
        words = [
            (50, 100, 90, 112, "FULL"),
            (100, 100, 140, 112, "GAME"),
            (650, 100, 690, 112, "MIA"),
            (900, 100, 930, 112, "CLE"),
            (50, 130, 110, 142, "FIRST"),
            (115, 130, 160, 142, "DOWNS"),
            (650, 130, 670, 142, "25"),
            (900, 130, 920, 142, "22"),
            (50, 160, 130, 172, "TOTAL"),
            (135, 160, 190, 172, "OFFENSE"),
            (650, 160, 680, 172, "419"),
            (900, 160, 930, 172, "350"),
        ]
        page = SimpleNamespace(get_text=lambda mode: words)
        section = _extract_pdf_team_statistics_layout(page, 2, 2000)
        self.assertIsNotNone(section)
        self.assertEqual(section["section_type"], "team_statistics")
        self.assertEqual(section["headers"], ["Statistic", "MIA", "CLE"])
        self.assertEqual(
            section["rows"][0]["values"], ["FIRST DOWNS", "25", "22"]
        )
        self.assertEqual(
            section["rows"][1]["values"], ["TOTAL OFFENSE", "419", "350"]
        )
        self.assertEqual(section["source_locator"]["kind"], "pdf_text_layout")

    def test_compact_pdf_team_statistics_report_is_not_misclassified_as_player_stats(self):
        section_type, stat_group = _classify_pdf_page_section(
            "FULL GAME MIA CLE\\n"
            "FIRST DOWNS 25 22\\n"
            "TOTAL OFFENSE PLAYS 62 75\\n"
            "PENALTIES: NUMBER-YARDS 6-58 10-91\\n"
            "TEAM STATISTICS report"
        )
        self.assertEqual(section_type, "team_statistics")
        self.assertIsNone(stat_group)

    def test_pdf_text_layout_fallback_extracts_unruled_stat_rows(self):
        words = [
            (50, 100, 90, 112, "Player"),
            (200, 100, 225, 112, "Att"),
            (270, 100, 295, 112, "Yds"),
            (50, 125, 78, 137, "John"),
            (82, 125, 112, 137, "Smith"),
            (200, 125, 215, 137, "12"),
            (270, 125, 285, 137, "85"),
        ]
        page = SimpleNamespace(get_text=lambda mode: words)
        sections = _extract_pdf_text_layout_sections(
            page, "Rushing Statistics", 4, table_index_start=4000
        )
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["section_type"], "player_statistics")
        self.assertEqual(sections[0]["stat_group"], "rushing")
        self.assertEqual(sections[0]["headers"], ["Player", "Att", "Yds"])
        self.assertEqual(
            sections[0]["rows"][0]["values"],
            ["John Smith", "12", "85"],
        )
        self.assertEqual(
            sections[0]["source_locator"]["kind"], "pdf_text_layout"
        )

    def test_website_and_pdf_adapters_share_reconstruction_contract(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("PyMuPDF is not installed")

        html = """
        <html><body>
          <h2>Rushing Statistics</h2>
          <table id="rushing">
            <tr><th>Player</th><th>Att</th><th>Yds</th><th>TD</th></tr>
            <tr><td>John Smith</td><td>12</td><td>85</td><td>1</td></tr>
          </table>
        </body></html>
        """
        website_records = parse_website_html(html, source_url="https://school.example/game")
        self.assertTrue(website_records)
        website_document = build_game_source_document(
            website_records, [], source_kind="website"
        )

        pdf = fitz.open()
        page = pdf.new_page()
        page.insert_text((50, 90), "Rushing Statistics")
        x_positions = (50, 190, 270, 350, 430)
        y_positions = (120, 150, 180)
        for x in x_positions:
            page.draw_line((x, y_positions[0]), (x, y_positions[-1]))
        for y in y_positions:
            page.draw_line((x_positions[0], y), (x_positions[-1], y))
        cells = [
            ("Player", "Att", "Yds", "TD"),
            ("John Smith", "12", "85", "1"),
        ]
        for row_index, row in enumerate(cells):
            for column_index, value in enumerate(row):
                page.insert_text(
                    (x_positions[column_index] + 5, y_positions[row_index] + 20),
                    value,
                )
        pdf_bytes = pdf.tobytes()
        pdf.close()

        pdf_records = parse_pdf_bytes(pdf_bytes)
        self.assertTrue(pdf_records)
        pdf_document = build_game_source_document(pdf_records, [], source_kind="pdf")

        def semantic_sections(document):
            return [
                {
                    "section_type": section["section_type"],
                    "stat_group": section.get("stat_group"),
                    "headers": section["headers"],
                    "rows": [
                        [cell["source_value"] for cell in row["values"]]
                        for row in section["rows"]
                    ],
                }
                for section in document["sections"]
                if section["section_type"] == "player_statistics"
            ]

        website_sections = semantic_sections(website_document)
        pdf_sections = semantic_sections(pdf_document)
        self.assertTrue(website_sections)
        self.assertTrue(pdf_sections)
        self.assertEqual(website_sections[0]["section_type"], pdf_sections[0]["section_type"])
        self.assertEqual(website_sections[0]["stat_group"], pdf_sections[0]["stat_group"])
        self.assertEqual(website_sections[0]["headers"], pdf_sections[0]["headers"])
        self.assertEqual(website_sections[0]["rows"], pdf_sections[0]["rows"])

    def test_pdf_bytes_pipeline_attaches_extracted_gamebook_stat_rows(self):
        import fitz

        document = fitz.open()
        page = document.new_page()
        page.insert_text((50, 90), "Rushing Statistics")
        x_positions = (50, 190, 270, 350)
        y_positions = (120, 150, 180, 210)
        for x in x_positions:
            page.draw_line((x, y_positions[0]), (x, y_positions[-1]))
        for y in y_positions:
            page.draw_line((x_positions[0], y), (x_positions[-1], y))
        cells = [
            ("Player", "Att", "Yds", "TD"),
            ("John Smith", "12", "85", "1"),
            ("Totals:", "24", "140", "2"),
        ]
        for row_index, row in enumerate(cells):
            for column_index, value in enumerate(row):
                page.insert_text(
                    (x_positions[column_index] + 5, y_positions[row_index] + 20),
                    value,
                )
        pdf_bytes = document.tobytes()
        document.close()

        records = parse_pdf_bytes(pdf_bytes)
        self.assertTrue(records)
        sections = records[0].get("source_sections") or []
        self.assertTrue(sections)
        rushing = next(
            section for section in sections
            if section["section_type"] == "player_statistics"
        )
        self.assertEqual(rushing["stat_group"], "rushing")
        self.assertEqual(rushing["source_page"], 1)
        self.assertTrue(rushing["rows"])
        self.assertIn(
            rushing["extraction_status"],
            {"pdf_table_extracted", "pdf_text_layout_extracted"},
        )
        self.assertIn("source_table_inventory", records[0])
        self.assertEqual(
            records[0]["source_coverage"]["tables_discovered"],
            len(records[0]["source_table_inventory"]),
        )

    def test_pdf_drive_chart_and_participation_reports_are_not_play_streams(self):
        self.assertEqual(
            _classify_pdf_page_section(
                "Drive Started Drive Ended Consumed\nTeam Qtr Spot Time Obtained Spot Time How lost"
            ),
            ("drive_summary", None),
        )
        self.assertEqual(
            _classify_pdf_page_section("Participation report\nMiami (FL)"),
            ("participation", None),
        )

    def test_website_metadata_table_is_classified_from_headers_without_heading(self):
        self.assertEqual(
            _classify_website_table_section(
                ["Date", "Kickoff Time", "Venue", "Attendance", "Weather"]
            ),
            "game_metadata",
        )

    def test_website_play_tables_inherit_quarter_from_table_headings(self):
        html = """
        <html><body>
          <h2>Quarter #1 Plays</h2>
          <table>
            <thead><tr><th>Down &amp; Distance</th><th>Play Description</th></tr></thead>
            <tbody>
              <tr><td>1st and 10</td><td>Smith rushes left for 4 yards</td></tr>
              <tr><td>2nd and 6</td><td>Jones pass complete to Brown for 8 yards</td></tr>
            </tbody>
          </table>
          <h2>Quarter #2 Plays</h2>
          <table>
            <thead><tr><th>Down &amp; Distance</th><th>Play Description</th></tr></thead>
            <tbody>
              <tr><td>1st and 10</td><td>Smith rushes right for 5 yards</td></tr>
              <tr><td>2nd and 5</td><td>Jones pass incomplete</td></tr>
            </tbody>
          </table>
          <h2>Quarter #3 Plays</h2>
          <table>
            <thead><tr><th>Down &amp; Distance</th><th>Play Description</th></tr></thead>
            <tbody>
              <tr><td>1st and 10</td><td>Smith rushes middle for 3 yards</td></tr>
            </tbody>
          </table>
          <h2>Quarter #4 Plays</h2>
          <table>
            <thead><tr><th>Down &amp; Distance</th><th>Play Description</th></tr></thead>
            <tbody>
              <tr><td>1st and 10</td><td>Jones pass complete to Brown for 11 yards</td></tr>
            </tbody>
          </table>
        </body></html>
        """
        records = parse_website_html(
            html,
            source_url="https://famuathletics.com/sports/football/stats/2026/game/boxscore/1",
        )
        self.assertEqual(
            [normalize_events([record])[0].quarter for record in records],
            [1, 1, 2, 2, 3, 4],
        )

    def test_website_drive_and_participation_tables_use_consistent_section_types(self):
        self.assertEqual(
            _classify_website_table_section(
                ["Team", "Qtr", "Drive Started", "Drive Ended", "Consumed"],
                heading="Drive Chart",
            ),
            "drive_summary",
        )
        self.assertEqual(
            _classify_website_table_section(
                ["Player", "Participation"],
                heading="Participation Report",
            ),
            "participation",
        )

    def test_pdf_drive_chart_header_and_participation_report_are_classified(self):
        self.assertEqual(
            _classify_pdf_page_section(
                "Drive Started Drive Ended Consumed\n"
                "Team Qtr Spot Time Obtained Spot Time How lost"
            ),
            ("drive_summary", None),
        )
        self.assertEqual(
            _classify_pdf_page_section("Participation report\nMiami (FL)"),
            ("participation", None),
        )

    def test_source_page_context_is_not_proposed_as_a_play(self):
        records = [
            {
                "record_kind": "source_page_context",
                "description": "Statistical sections were extracted from this page.",
            },
            {
                "record_kind": "event",
                "description": "Quarterback rush for 5 yards",
                "event_type": "scrimmage",
            },
        ]
        events = normalize_import_event_records(records)
        plan = build_reconciliation_plan(
            events, [], non_play_source_indices=[0]
        )
        self.assertEqual(
            [item["source_index"] for item in plan["proposals"]],
            [1],
        )
        self.assertEqual(plan["proposals"][0]["proposed_action"], "insert")

    def test_source_stat_values_keep_dash_and_compound_values_unknown(self):
        self.assertEqual(_source_stat_numeric_value("1,245"), 1245.0)
        self.assertEqual(_source_stat_numeric_value("42 yds"), 42.0)
        self.assertEqual(_source_stat_numeric_value("25.5%"), 25.5)
        self.assertIsNone(_source_stat_numeric_value("-"))
        self.assertIsNone(_source_stat_numeric_value("2-3"))
        self.assertIsNone(_source_stat_numeric_value("5 of 8"))


    def test_website_parser_extracts_typed_non_play_sections_without_creating_events(self):
        html = """
        <html><body>
          <h2>Scoring Summary</h2>
          <table id="scoring">
            <tr><th>Quarter</th><th>Time</th><th>Team</th><th>Play</th><th>Score</th></tr>
            <tr><td>1</td><td>10:20</td><td>UAPB</td><td>Smith 12 yd pass</td><td>7-0</td></tr>
          </table>
          <h2>Team Statistics</h2>
          <table id="team-stats">
            <tr><th>Team</th><th>First Downs</th><th>Total Offense</th><th>Turnovers</th></tr>
            <tr><td>UAPB</td><td>18</td><td>342</td><td>1</td></tr>
          </table>
          <h2>Passing</h2>
          <table id="passing">
            <tr><th>Player</th><th>C-A</th><th>YDS</th><th>TD</th></tr>
            <tr><td>John Smith</td><td>12-20</td><td>180</td><td>2</td></tr>
          </table>
          <h2>All Drives</h2>
          <table id="drives">
            <tr><th>Drive</th><th>Plays</th><th>Yards</th><th>Result</th></tr>
            <tr><td>1</td><td>6</td><td>65</td><td>Touchdown</td></tr>
          </table>
          <h2>Play-by-Play</h2>
          <table id="pbp">
            <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
            <tr><td>1</td><td>10:20</td><td>1</td><td>10</td><td>QB pass complete for 12 yards</td></tr>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(html)
        sections = {item["section_type"]: item for item in report["source_sections"]}
        self.assertEqual(
            set(sections),
            {"scoring_summary", "team_statistics", "player_statistics", "drive_summary"},
        )
        self.assertEqual(sections["scoring_summary"]["rows"][0]["values"][2], "UAPB")
        self.assertEqual(sections["team_statistics"]["rows"][0]["values"][2], "342")
        self.assertEqual(sections["player_statistics"]["rows"][0]["values"][0], "John Smith")
        self.assertEqual(sections["player_statistics"]["stat_group"], "passing")
        self.assertEqual(sections["drive_summary"]["rows"][0]["values"][3], "Touchdown")
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["records"][0]["description"], "QB pass complete for 12 yards")
        self.assertEqual(
            report["table_inventory"][0]["section_type"], "scoring_summary"
        )

        staged_records = parse_website_html(html)
        self.assertIn("source_sections", staged_records[0])
        archive_bytes, _digest, archive_metadata = _prepare_source_document(
            staged_records, "website"
        )
        self.assertIn("extracted_sections", archive_metadata["representations"])
        archived_payload = json.loads(archive_bytes.decode("utf-8"))
        archived_sections = json.loads(archived_payload["extracted_sections"])
        self.assertEqual(
            {section["section_type"] for section in archived_sections},
            {"scoring_summary", "team_statistics", "player_statistics", "drive_summary"},
        )
        event_payload = _strip_source_document_fields(staged_records[0])
        self.assertNotIn("source_sections", event_payload)
        self.assertNotIn("source_table_inventory", event_payload)

    def test_kicking_outcomes_distinguish_no_good_blocked_and_unknown(self):
        no_good = _stat_values_for_participant(
            {"event_type": "field_goal", "description": "Field goal no good"},
            "kicker",
        )
        self.assertEqual(no_good["field_goal_attempts"], 1)
        self.assertEqual(no_good["field_goals_missed"], 1)
        self.assertNotIn("field_goals_made", no_good)

        blocked = _stat_values_for_participant(
            {"event_type": "field_goal", "description": "Field goal blocked"},
            "kicker",
        )
        self.assertEqual(blocked["field_goals_blocked"], 1)
        self.assertNotIn("field_goals_missed", blocked)

        unknown = _stat_values_for_participant(
            {"event_type": "field_goal", "description": "Field goal attempt"},
            "kicker",
        )
        self.assertEqual(unknown, {"field_goal_attempts": 1})

        pat_no_good = _stat_values_for_participant(
            {"event_type": "try", "description": "Extra point no good"},
            "kicker",
        )
        self.assertEqual(pat_no_good["extra_points_missed"], 1)
        self.assertNotIn("extra_points_made", pat_no_good)

    def test_sack_yardage_uses_defensive_stat_code(self):
        values = _stat_values_for_participant(
            {
                "event_type": "scrimmage",
                "description": "Sacked by #54 D.Williams for 7 yards",
                "yards_gained": -7,
            },
            "sack_player",
        )
        self.assertEqual(values["sacks"], 1)
        self.assertEqual(values["sack_yards"], 7)
        self.assertNotIn("sack_yards_lost", values)

    def test_document_source_is_archived_once_not_copied_into_event_payloads(self):
        html = "<html><body>provider play-by-play source</body></html>"
        records = [
            {
                "description": "QB rush for 4 yards",
                "source_text": "QB rush for 4 yards",
                "source_html": html,
                "source_document_text": "provider play-by-play source",
                "source_line_start": 4,
            },
            {
                "description": "Pass incomplete",
                "source_text": "Pass incomplete",
                "source_html": html,
                "source_document_text": "provider play-by-play source",
                "source_line_start": 5,
            },
        ]
        content, fingerprint, metadata = _prepare_source_document(records, "website")
        self.assertIsNotNone(content)
        self.assertEqual(len(fingerprint), 64)
        self.assertEqual(metadata["capture_method"], "document_level_extraction_snapshot")
        self.assertEqual(content.count(html.encode("utf-8")), 1)
        repeated_content, repeated_fingerprint, repeated_metadata = (
            _prepare_source_document(records, "website")
        )
        self.assertEqual(repeated_content, content)
        self.assertEqual(repeated_fingerprint, fingerprint)
        self.assertEqual(repeated_metadata, metadata)

        compact = _strip_source_document_fields(records[0])
        self.assertNotIn("source_html", compact)
        self.assertNotIn("source_document_text", compact)
        self.assertEqual(compact["source_text"], "QB rush for 4 yards")
        self.assertEqual(compact["source_line_start"], 4)

    def test_repeated_source_document_payloads_are_compacted_without_losing_pages(self):
        records = [
            {
                "description": "Play one",
                "source_document_text": "complete document text",
                "source_page_text": "page one text",
                "source_html": "<html>same source</html>",
            },
            {
                "description": "Play two",
                "source_document_text": "complete document text",
                "source_page_text": "page one text",
                "source_html": "<html>same source</html>",
            },
            {
                "description": "Play three",
                "source_document_text": "complete document text",
                "source_page_text": "page two text",
                "source_html": "<html>same source</html>",
            },
        ]
        compacted = _compact_repeated_source_payloads(records)
        self.assertIs(compacted, records)
        self.assertEqual(records[0]["source_document_text"], "complete document text")
        self.assertNotIn("source_document_text", records[1])
        self.assertNotIn("source_document_text", records[2])
        self.assertEqual(records[0]["source_page_text"], "page one text")
        self.assertNotIn("source_page_text", records[1])
        self.assertEqual(records[2]["source_page_text"], "page two text")
        self.assertEqual(records[0]["source_html"], "<html>same source</html>")
        self.assertNotIn("source_html", records[1])
        self.assertNotIn("source_html", records[2])
        self.assertEqual([row["description"] for row in records], [
            "Play one", "Play two", "Play three",
        ])
        archive, _digest, metadata = _prepare_source_document(compacted, "website")
        archived_representations = json.loads(archive.decode("utf-8"))
        self.assertEqual(
            archived_representations["source_document_text"],
            "complete document text",
        )
        self.assertEqual(
            archived_representations["source_page_text"],
            ["page one text", "page two text"],
        )
        self.assertIn("source_html", archived_representations)
        self.assertEqual(metadata["capture_method"], "document_level_extraction_snapshot")

    def test_source_archive_decompression_verifies_fingerprint(self):
        import hashlib
        import zlib

        original = b"source evidence must remain byte-for-byte recoverable"
        compressed = zlib.compress(original, level=9)
        digest = hashlib.sha256(original).hexdigest()
        self.assertEqual(
            decode_source_document(compressed, "zlib", digest),
            original,
        )
        with self.assertRaises(ValueError):
            decode_source_document(compressed, "zlib", "0" * 64)

    def test_source_archive_verification_checks_encoding_size_and_hash(self):
        import hashlib
        import zlib

        original = b"complete source document bytes"
        compressed = zlib.compress(original, level=9)
        digest = hashlib.sha256(original).hexdigest()
        self.assertEqual(
            _verify_source_document_archive(
                compressed, "zlib", digest, len(original), len(compressed)
            ),
            original,
        )
        invalid_cases = [
            (compressed, "gzip", digest, len(original), len(compressed)),
            (compressed, "zlib", digest, len(original) + 1, len(compressed)),
            (compressed, "zlib", "0" * 64, len(original), len(compressed)),
            (compressed + b"x", "zlib", digest, len(original), len(compressed)),
            (b"not-zlib", "zlib", digest, len(original), len(b"not-zlib")),
        ]
        for arguments in invalid_cases:
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    _verify_source_document_archive(*arguments)

    def test_source_document_cleanup_covers_all_document_level_fields(self):
        from play_by_play_import import _SOURCE_DOCUMENT_RECORD_FIELDS

        payload = {
            field: "large document evidence"
            for field in _SOURCE_DOCUMENT_RECORD_FIELDS
        }
        payload.update({
            "description": "QB rush for 4 yards",
            "source_text": "QB rush for 4 yards",
            "source_line_start": 12,
        })
        compact = _strip_source_document_fields(payload)
        self.assertEqual(
            set(compact),
            {"description", "source_text", "source_line_start"},
        )

    def test_source_document_cleanup_recursively_flattens_legacy_wrappers(self):
        payload = {
            "description": "QB rush for 4 yards",
            "source_text": '{"drive": 1}',
            "raw_payload": json.dumps({
                "source_html": "<html>large page</html>",
                "down": 2,
                "nested": {
                    "source_document_text": "large nested document",
                    "yards": 4,
                },
                "raw_payload": {
                    "source_visible_text": "another duplicate",
                    "player": "Quarterback",
                },
            }),
            "actions": [
                {"action": "rush", "source_static_html": "<html>duplicate</html>"}
            ],
        }

        compact = _strip_source_document_fields(payload)

        self.assertNotIn("raw_payload", compact)
        self.assertNotIn("source_html", compact)
        self.assertNotIn("source_document_text", compact["nested"])
        self.assertNotIn("source_visible_text", compact)
        self.assertNotIn("source_static_html", compact["actions"][0])
        self.assertEqual(compact["description"], "QB rush for 4 yards")
        self.assertEqual(compact["source_text"], '{"drive": 1}')
        self.assertEqual(compact["nested"]["yards"], 4)
        self.assertEqual(compact["player"], "Quarterback")
        self.assertEqual(compact["actions"][0]["action"], "rush")

    def test_source_archive_preserves_structured_indexes_from_later_records(self):
        records = [
            {"source_document_text": "source page text"},
            {
                "source_sections": [{"page": 1, "section_type": "play_by_play"}],
                "source_table_inventory": [{"source_table_index": 0, "row_count": 12}],
                "source_embedded_data_inventory": [{
                    "script_index": 0,
                    "status": "structured_section_unclassified",
                    "source_json_path": ["__NEXT_DATA__", "game", "coachInsights"],
                }],
                "source_document_page_count": 1,
            },
        ]
        content, _digest, metadata = _prepare_source_document(records, "website")
        archived = json.loads(content.decode("utf-8"))
        self.assertIn("extracted_sections", archived)
        self.assertIn("table_inventory", archived)
        self.assertIn("embedded_data_inventory", archived)
        self.assertIn("extracted_sections", metadata.get("representations", []))
        self.assertIn("embedded_data_inventory", metadata.get("representations", []))
        self.assertEqual(
            json.loads(archived["embedded_data_inventory"])[0]["status"],
            "structured_section_unclassified",
        )

    def test_normalized_event_payload_does_not_embed_raw_source_document(self):
        event = normalize_events([{
            "description": "QB rush for 4 yards",
            "source_html": "<html>" + ("x" * 10000) + "</html>",
        }])[0]
        payload = _event_payload(event)
        self.assertNotIn("raw_payload", payload)
        self.assertNotIn("source_html", payload)
        self.assertEqual(payload["description"], "QB rush for 4 yards")

    def test_supplied_pdf_and_clipboard_sources_are_preserved_exactly(self):
        pdf_bytes = b"%PDF-1.7\noriginal-pdf-bytes"
        content, fingerprint, metadata = _prepare_source_document(
            [{"description": "Pass complete"}], "pdf", pdf_bytes
        )
        self.assertEqual(content, pdf_bytes)
        self.assertEqual(metadata["capture_method"], "original_file_bytes")
        self.assertEqual(len(fingerprint), 64)

        clipboard = "Qtr\tTime\tPlay\n1\t12:00\tQB rush"
        content, _fingerprint, metadata = _prepare_source_document(
            [{"description": "QB rush"}], "clipboard", clipboard
        )
        self.assertEqual(content, clipboard.encode("utf-8"))
        self.assertEqual(metadata["capture_method"], "original_clipboard_text")

    def test_sidearm_grouped_team_stat_labels_map_with_row_context(self):
        cases = [
            ("first downs", "Total", "23", [("team_first_downs", 23.0)]),
            ("first downs", "Rushing", "17", [("team_rush_first_downs", 17.0)]),
            ("first downs", "Passing", "6", [("team_pass_first_downs", 6.0)]),
            ("rushing", "Total (Net)", "266", [("team_rush_yards", 266.0)]),
            ("rushing", "Attempts", "52", [("team_rush_attempts", 52.0)]),
            ("passing", "Total (Net)", "115", [("team_pass_yards", 115.0)]),
            ("total offense", "Yards", "381", [("team_total_yards", 381.0)]),
            ("total offense", "Plays", "68", [("team_plays", 68.0)]),
            ("total offense", "Avg. / Play", "5.6", [("team_yards_per_play", 5.6)]),
            ("miscellaneous", "Poss. Time", "31:53", [("time_of_possession_seconds", 1913.0)]),
        ]
        for group, label, raw, expected in cases:
            with self.subTest(group=group, label=label):
                actual = _source_stat_components(group, "team", label, raw)
                self.assertEqual(
                    [(code, value) for code, value, _component in actual],
                    expected,
                )

        compound_cases = [
            ("penalties", "Total - Yds.", "8-67", [
                ("penalties_team", 8.0), ("penalty_yards_team", 67.0),
            ]),
            (None, "Punt: Total - Yds. - TDs", "3-13-0", [
                ("punt_returns_team", 3.0),
                ("punt_return_yards_team", 13.0),
                ("punt_return_touchdowns_team", 0.0),
            ]),
            (None, "Kickoff: Total - Yds. - TDs", "1-15-0", [
                ("kickoff_returns_team", 1.0),
                ("kickoff_return_yards_team", 15.0),
                ("kickoff_return_touchdowns_team", 0.0),
            ]),
            (None, "INT: Total - Yds. - TDs", "1-3-0", [
                ("interceptions_team", 1.0),
                ("interception_return_yards_team", 3.0),
                ("interception_return_touchdowns_team", 0.0),
            ]),
            (None, "Fumble: Total - Yds. - TDs", "0-0-0", [
                ("fumble_returns_team", 0.0),
                ("fumble_return_yards_team", 0.0),
                ("fumble_return_touchdowns_team", 0.0),
            ]),
        ]
        for group, label, raw, expected in compound_cases:
            with self.subTest(group=group, label=label):
                actual = _source_stat_components(group, "team", label, raw)
                self.assertEqual(
                    [(code, value) for code, value, _component in actual],
                    expected,
                )

    def test_real_college_box_score_compound_labels_cover_fcs_g5_and_dii_variants(self):
        # Label/value variants are taken from official UAPB (FCS), Coastal
        # Carolina (Group of Five), and Fort Valley State (Division II) pages.
        cases = [
            ("Penalties - Yds.", "6-54", [
                ("penalties_team", 6.0), ("penalty_yards_team", 54.0),
            ]),
            ("3rd. Down Conv.", "7 of 12", [
                ("third_down_conversions", 7.0), ("third_down_attempts", 12.0),
            ]),
            ("Sacks: Total - Yds.", "1-5", [
                ("sacks_team", 1.0), ("sack_yards_team", 5.0),
            ]),
            ("Red-Zone: Scores - Chances", "5-5", [
                ("red_zone_scores", 5.0), ("red_zone_attempts", 5.0),
            ]),
            ("Comp.-Att.-Int.", "18-22-0", [
                ("team_pass_completions", 18.0),
                ("team_pass_attempts", 22.0),
                ("team_interceptions_thrown", 0.0),
            ]),
            ("Att-Comp-Int", "359-212-9", [
                ("team_pass_attempts", 359.0),
                ("team_pass_completions", 212.0),
                ("team_interceptions_thrown", 9.0),
            ]),
            ("PAT: Total - Made", "3-3", [
                ("extra_point_attempts_team", 3.0),
                ("extra_points_made_team", 3.0),
            ]),
        ]
        for label, raw, expected in cases:
            with self.subTest(label=label):
                actual = _source_stat_components(None, "team", label, raw)
                self.assertEqual(
                    [(code, value) for code, value, _component in actual],
                    expected,
                )

    def test_free_text_line_extracts_context(self):
        records = parse_clipboard_text(
            "1st and 10 at PVU35 Q1 12:00 #21 T.Carter rush middle for 5 yards"
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["down"], "1")
        self.assertEqual(records[0]["distance"], "10")
        self.assertEqual(records[0]["quarter"], "1")
        self.assertEqual(records[0]["clock"], "12:00")
        self.assertEqual(records[0]["yards_gained"], "5")

    def test_sacks_and_spikes_are_not_misclassified_as_runs(self):
        sack = parse_clipboard_text(
            "1st and 10 at UAPB35 Q1 12:00 Sacked by #54 D.Williams for loss of 7 yards"
        )[0]
        spike = parse_clipboard_text(
            "2nd and 17 at UAPB28 Q1 11:20 QB spikes the ball"
        )[0]
        self.assertEqual(sack["play_type"], "pass")
        self.assertEqual(spike["play_type"], "pass")
        self.assertEqual(
            _event_to_play_values({
                "event_type": EVENT_SCRIMMAGE,
                "description": sack["description"],
                "play_type": sack.get("play_type"),
            }, "Test Game")["rpn"],
            "P",
        )

    def test_explicit_rpn_values_are_respected_and_ambiguous_scrimmage_stays_unknown(self):
        explicit_pass = _event_to_play_values({
            "event_type": EVENT_SCRIMMAGE,
            "description": "Sack for loss of 7 yards",
            "play_type": "P",
        }, "Test Game")
        explicit_run = _event_to_play_values({
            "event_type": EVENT_SCRIMMAGE,
            "description": "Fumble after rush",
            "play_type": "R",
        }, "Test Game")
        ambiguous = _event_to_play_values({
            "event_type": EVENT_SCRIMMAGE,
            "description": "Ball loose after the snap; recovered by defense",
        }, "Test Game")
        self.assertEqual(explicit_pass["rpn"], "P")
        self.assertEqual(explicit_run["rpn"], "R")
        self.assertIsNone(ambiguous["rpn"])

    def test_wrapped_multi_action_play_stays_one_source_record(self):
        records = parse_clipboard_text(
            "1st and 10 at PVU35 Q1 12:00 #21 T.Carter rush middle\n"
            "for 1 yard gain to AMU02 fumbled by #21 T.Carter\n"
            "at AMU02 forced by #54 D.Williams recovered by AMU #53 J.Robinson\n"
            "#53 J.Robinson return 61 yards to PVU37 lateral to #13 P.Clendenin\n"
            "2nd and 9 at PVU38 Q1 11:15 #10 J.Smith pass incomplete"
        )
        self.assertEqual(len(records), 2)
        self.assertIn("lateral to #13 P.Clendenin", records[0]["description"])
        self.assertEqual(records[0]["yards_gained"], "1")
        self.assertEqual(records[1]["down"], "2")

    def test_tabular_clipboard_retains_column_evidence_for_pbp_intelligence(self):
        records = parse_clipboard_text(
            "Qtr\tTime\tDown\tBall On\tPlay\n"
            "1\t12:34\t1st\tOWN 20\tQuarterback rushes for 4 yards"
        )
        evidence = records[0]["source_field_evidence"]
        by_label = {item["source_label"]: item for item in evidence}
        self.assertEqual(by_label["Time"]["sample_values"], ["12:34"])
        self.assertIn("Qtr", by_label["Time"]["nearby_headers"])
        self.assertEqual(by_label["Ball On"]["sample_values"], ["OWN 20"])

    def test_tabular_clipboard_uses_headers(self):
        records = parse_clipboard_text(
            "Qtr\tTime\tDown\tDistance\tPlay\n"
            "1\t12:00\t1\t10\tQB pass complete for 8 yards"
        )
        self.assertEqual(records[0]["quarter"], "1")
        self.assertEqual(records[0]["clock"], "12:00")
        self.assertEqual(records[0]["description"], "QB pass complete for 8 yards")

    def test_pipe_separated_free_text_plays_are_not_mistaken_for_tables(self):
        report = parse_clipboard_text_with_report(
            "1st and 10 at PVU35 | QB rush for 5 yards\n"
            "2nd and 5 at PVU40 | QB pass complete for 8 yards"
        )
        self.assertEqual(len(report["records"]), 2)
        self.assertFalse(report.get("source_sections"))
        self.assertIn("QB rush", report["records"][0]["description"])
        self.assertIn("QB pass", report["records"][1]["description"])

    def test_clipboard_import_extracts_multiple_typed_sections_and_play_rows(self):
        source = (
            "Team Statistics\n"
            "Statistic\tUAPB\tFAM\n"
            "First Downs\t19\t18\n"
            "Penalties - Yds.\t6-55\t8-55\n"
            "\n"
            "Passing\n"
            "Player\tC-A-I\tYDS\tTD\n"
            "Parker,Armond\t23-39-0\t319\t2\n"
            "\n"
            "Play-by-Play\n"
            "Quarter\tTime\tDown\tDistance\tPlay\n"
            "1\t12:00\t1\t10\tParker,Armond pass complete for 12 yards\n"
        )
        report = parse_clipboard_text_with_report(source)
        self.assertEqual(
            {section["section_type"] for section in report["source_sections"]},
            {"team_statistics", "player_statistics"},
        )
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(
            report["records"][0]["description"],
            "Parker,Armond pass complete for 12 yards",
        )
        self.assertEqual(report["records"][0]["quarter"], "1")
        self.assertEqual(report["records"][0]["record_kind"], "event")
        self.assertEqual(
            report["records"][0]["source_sections"][0]["rows"][1]["values"],
            ["Penalties - Yds.", "6-55", "8-55"],
        )
        self.assertTrue(report["coverage_complete"])
        self.assertEqual(report["source_line_count"], 10)

    def test_clipboard_statistics_only_do_not_become_play_events(self):
        source = (
            "Team Statistics\n"
            "Statistic\tFVS\tOPP\n"
            "First Downs\t18\t8\n"
            "Penalties - Yds.\t0-0\t6-54\n"
        )
        report = parse_clipboard_text_with_report(source)
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["records"][0]["record_kind"], "source_page_context")
        self.assertEqual(
            {section["section_type"] for section in report["source_sections"]},
            {"team_statistics"},
        )
        self.assertEqual(report["records"][0]["event_type"], "unknown")
        self.assertTrue(report["coverage_complete"])

    def test_website_provider_detection_recognizes_three_website_platforms(self):
        cases = [
            (
                "https://uapblionsroar.com/sports/football/stats/2026/game/boxscore/1",
                '<script src="https://dbukjj6eu5tsf.cloudfront.net/assets.sidearmsports.com/responsive/js/bundle.js"></script>',
                "sidearm",
            ),
            (
                "https://athletics.example.edu/football",
                '<html><body><footer><a href="https://www.prestosports.com/">Powered by PrestoSports</a></footer></body></html>',
                "prestosports",
            ),
            (
                "https://clemsontigers.com/sports/football/stats",
                '<html><body><footer><a href="https://wmt.digital/">Powered by WMT Digital</a></footer></body></html>',
                "wmt_digital",
            ),
        ]
        for url, html, expected in cases:
            with self.subTest(provider=expected):
                result = detect_website_provider(html, url)
                self.assertEqual(result["provider_family"], expected)
                self.assertEqual(result["provider_kind"], "website_platform")
                self.assertGreaterEqual(result["confidence"], 0.55)
                self.assertTrue(result["evidence"])

    def test_real_school_source_matrix_spans_fcs_g5_dii_and_power_four(self):
        cases = [
            (
                "FCS SIDEARM — UAPB",
                "https://uapblionsroar.com/sports/football/stats/2026/florida-am/boxscore/7145",
                '<script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>',
                "sidearm",
            ),
            (
                "Group of Five SIDEARM — Coastal Carolina",
                "https://goccusports.com/sports/football/stats/2026/louisiana/boxscore/24171",
                '<script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>',
                "sidearm",
            ),
            (
                "Division II SIDEARM — Fort Valley State",
                "https://fvsusports.com/sports/football/stats/2026/tuskegee-university/boxscore/4369",
                '<script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>',
                "sidearm",
            ),
            (
                "Division II SIDEARM — Harding",
                "https://hardingsports.com/sports/football/stats/2026/arkansas-tech/boxscore/15205",
                '<script src="https://dbukjj6eu5tsf.cloudfront.net/assets.sidearmsports.com/responsive/js/bundle.js"></script>',
                "sidearm",
            ),
            (
                "Division III SIDEARM — Linfield",
                "https://golinfieldwildcats.com/sports/football/stats/2026/wartburg/boxscore/16126",
                '<script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>',
                "sidearm",
            ),
            (
                "Lower-budget FBS / Group of Five SIDEARM — UAB",
                "https://uabsports.com/sports/football/stats/2026/ulm/boxscore/22394",
                '<script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>',
                "sidearm",
            ),
            (
                "Power Four WMT Digital — Clemson",
                "https://clemsontigers.com/sports/football/",
                '<footer><a href="https://wmt.digital/">Powered by WMT Digital</a></footer>',
                "wmt_digital",
            ),
            (
                "Power Four WMT game-book PDF — Clemson",
                "https://data.clemsontigers.com/pdf/football/2026-27/BoxScores/CU261003.pdf",
                "",
                "wmt_digital",
            ),
            (
                "PrestoSports StatView",
                "https://prestolivestats.com/trsxf0cbff3yjwgx/wc44999hn4kqia3y",
                "",
                "prestosports",
            ),
        ]
        for label, url, html, expected in cases:
            with self.subTest(source=label):
                result = detect_website_provider(html, url)
                self.assertEqual(result["provider_family"], expected)
                self.assertTrue(result["evidence"])

    def test_uapb_fcs_sidearm_extracts_drive_chart_and_compound_fumble_play(self):
        # FCS UAPB vs FAMU box-score structure: Sidearm team stats, a
        # multi-row drive chart, and a compound play with a fumble/recovery.
        html = """
        <html><head>
          <script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>
        </head><body>
          <h2>Team Statistics</h2>
          <table id="team-stats">
            <tr><th>Statistic</th><th>UAPB</th><th>FAMU</th></tr>
            <tr><td>First Downs</td><td>19</td><td>18</td></tr>
            <tr><td>Rushing Net</td><td>211</td><td>75</td></tr>
            <tr><td>Pass Net</td><td>140</td><td>319</td></tr>
            <tr><td>Plays</td><td>65</td><td>62</td></tr>
            <tr><td>Penalties - Yds.</td><td>6-55</td><td>8-55</td></tr>
            <tr><td>Punts - Yds.</td><td>5-176</td><td>3-116</td></tr>
            <tr><td>3rd Down Conv.</td><td>8 of 14</td><td>3 of 12</td></tr>
            <tr><td>Sacks: Total - Yds.</td><td>3-25</td><td>0-0</td></tr>
          </table>
          <h2>Drive Chart</h2>
          <table id="drive-chart">
            <tr>
              <th rowspan="2">Team - Yardline - Time</th>
              <th rowspan="2">Team</th>
              <th rowspan="2">Qtr.</th>
              <th colspan="3">Drive Started</th>
              <th colspan="3">Drive Ended</th>
              <th colspan="2">Consumed</th>
            </tr>
            <tr>
              <th>Spot</th><th>Time</th><th>Obtained</th>
              <th>Spot</th><th>Time</th><th>How Lost</th>
              <th>Plays-Yds.</th><th>TOP</th>
            </tr>
            <tr>
              <td>UAPB35</td><td>UAPB</td><td>1</td>
              <td>UAPB35</td><td>15:00</td><td>Kickoff</td>
              <td>FAMU20</td><td>12:01</td><td>Punt</td>
              <td>6-45</td><td>2:59</td>
            </tr>
          </table>
          <h2>Play-by-Play</h2>
          <table id="pbp">
            <tr>
              <th>Quarter</th><th>Time</th><th>Down</th>
              <th>Distance</th><th>Field Position</th><th>Play</th>
            </tr>
            <tr>
              <td>2</td><td>12:34</td><td>2nd</td><td>5</td><td>UAP5</td>
              <td>No Huddle-Shotgun Parker,Armond pass complete short middle to Young,Tamez caught at UAPB05, for 1 yard loss to the UAPB06 fumbled by Young,Tamez at UAPB06 forced by Jackson,Camare recovered by FAMU Young,Tamez at UAPB06, End Of Play.</td>
            </tr>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(
            html,
            source_url="https://uapblionsroar.com/sports/football/stats/2026/florida-am/boxscore/7145",
        )
        self.assertEqual(report["provider"]["provider_family"], "sidearm")
        section_types = {section["section_type"] for section in report["source_sections"]}
        self.assertIn("team_statistics", section_types)
        self.assertIn("drive_summary", section_types)
        self.assertEqual(len(report["records"]), 1)
        description = report["records"][0]["description"]
        self.assertIn("fumbled by Young,Tamez", description)
        self.assertIn("forced by Jackson,Camare", description)
        self.assertIn("recovered by FAMU Young,Tamez", description)

    def test_uab_lower_fbs_sidearm_box_score_extracts_grouped_stats_players_and_plays(self):
        # Captured structure and values from the official UAB vs ULM 2026
        # SIDEARM box score: grouped team rows, separate player tables,
        # aggregate Team/Totals rows, and chronological play descriptions.
        html = """
        <html><head>
          <script src="https://assets.sidearmsports.com/responsive/js/main.js"></script>
        </head><body>
          <h2>Team Statistics</h2>
          <table id="team-stats">
            <tr><th>-</th><th>ULM</th><th>UAB</th></tr>
            <tr><td>First Downs</td><td></td><td></td></tr>
            <tr><td>Total</td><td>19</td><td>23</td></tr>
            <tr><td>Rushing</td><td>12</td><td>17</td></tr>
            <tr><td>Passing</td><td>4</td><td>6</td></tr>
            <tr><td>Penalty</td><td>3</td><td>0</td></tr>
            <tr><td>Rushing</td><td></td><td></td></tr>
            <tr><td>Total (Net)</td><td>201</td><td>266</td></tr>
            <tr><td>Attempts</td><td>43</td><td>52</td></tr>
            <tr><td>Avg. Per Rush</td><td>4.7</td><td>5.1</td></tr>
            <tr><td>Rushing TDs</td><td>2</td><td>1</td></tr>
            <tr><td>Yds. Gained</td><td>208</td><td>287</td></tr>
            <tr><td>Yds. Lost</td><td>7</td><td>21</td></tr>
            <tr><td>Passing</td><td></td><td></td></tr>
            <tr><td>Total (Net)</td><td>56</td><td>115</td></tr>
            <tr><td>Comp.-Att.-Int.</td><td>10 - 20 - 1</td><td>8 - 16 - 1</td></tr>
            <tr><td>Avg / Att</td><td>2.8</td><td>7.2</td></tr>
            <tr><td>Avg / Comp.</td><td>5.6</td><td>14.4</td></tr>
            <tr><td>TDs</td><td>0</td><td>1</td></tr>
            <tr><td>Total Offense</td><td></td><td></td></tr>
            <tr><td>Yards</td><td>257</td><td>381</td></tr>
            <tr><td>Plays</td><td>63</td><td>68</td></tr>
            <tr><td>Avg. / Play</td><td>4.1</td><td>5.6</td></tr>
            <tr><td>Fumbles - Lost</td><td>0-0</td><td>1-1</td></tr>
            <tr><td>Penalties - Yds.</td><td>1-5</td><td>8-67</td></tr>
            <tr><td>Punting</td><td></td><td></td></tr>
            <tr><td>Punts - Yds.</td><td>3-112</td><td>0-0</td></tr>
            <tr><td>Kickoffs</td><td></td><td></td></tr>
            <tr><td>Total - Yds.</td><td>4-258</td><td>7-436</td></tr>
            <tr><td>Returns</td><td></td><td></td></tr>
            <tr><td>Punt: Total - Yds. - TDs</td><td>0-0-0</td><td>3-13-0</td></tr>
            <tr><td>Kickoff: Total - Yds. - TDs</td><td>2-40-0</td><td>1-15-0</td></tr>
            <tr><td>INT: Total - Yds. - TDs</td><td>1-16-0</td><td>1-3-0</td></tr>
            <tr><td>Fumble: Total - Yds. - TDs</td><td>0-0-0</td><td>0-0-0</td></tr>
            <tr><td>Miscellaneous</td><td></td><td></td></tr>
            <tr><td>Poss. Time</td><td>28:07</td><td>31:53</td></tr>
            <tr><td>3rd. Down Conv.</td><td>3 of 12</td><td>10 of 15</td></tr>
            <tr><td>4th. Down Conversions</td><td>1 of 3</td><td>0 of 1</td></tr>
            <tr><td>Red-Zone: Scores - Chances</td><td>4-4</td><td>1-1</td></tr>
            <tr><td>Sacks: Total - Yds.</td><td>3-12</td><td>2-5</td></tr>
            <tr><td>PAT: Total - Made</td><td>2-2</td><td>2-2</td></tr>
            <tr><td>2PT Conversion: Total - Made</td><td>0 - 0</td><td>0 - 0</td></tr>
            <tr><td>Field Goals: Total - Made</td><td>2-2</td><td>4-4</td></tr>
          </table>
          <h2>Offensive</h2>
          <h3>ULM Passing</h3>
          <table id="ulm-passing">
            <tr><th>Player</th><th>Cmp</th><th>Att</th><th>Yds.</th><th>TD</th><th>INT</th><th>Long</th><th>Sack</th></tr>
            <tr><td>Carlisle, Austin</td><td>10</td><td>19</td><td>56</td><td>0</td><td>1</td><td>10</td><td>2</td></tr>
            <tr><td>Team</td><td>0</td><td>1</td><td>0</td><td>0</td><td>0</td><td>0</td><td>0</td></tr>
            <tr><td>Totals</td><td>10</td><td>20</td><td>56</td><td>0</td><td>1</td><td>10</td><td>2</td></tr>
          </table>
          <h3>UAB Passing</h3>
          <table id="uab-passing">
            <tr><th>Player</th><th>Cmp</th><th>Att</th><th>Yds.</th><th>TD</th><th>INT</th><th>Long</th><th>Sack</th></tr>
            <tr><td>Burton, Ryder</td><td>8</td><td>16</td><td>115</td><td>1</td><td>1</td><td>43</td><td>3</td></tr>
            <tr><td>Totals</td><td>8</td><td>16</td><td>115</td><td>1</td><td>1</td><td>43</td><td>3</td></tr>
          </table>
          <h2>Play-by-Play</h2>
          <table id="pbp">
            <tr><th>Quarter</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
            <tr><td>2</td><td>10:58</td><td>1</td><td>10</td><td>1st and 10 at UAB25 - (10:58) Shotgun Burton,Ryder pass complete short middle to Mims,Ty caught at UAB36, for 11 yards to the UAB36 (Jackson,Zy), 1ST DOWN.</td></tr>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(
            html,
            source_url="https://uabsports.com/sports/football/stats/2026/ulm/boxscore/22394",
        )
        self.assertEqual(report["provider"]["provider_family"], "sidearm")
        team_section = next(
            item for item in report["source_sections"]
            if item["section_type"] == "team_statistics"
        )
        compound_row = next(
            row for row in team_section["rows"]
            if row["values"][0] == "Comp.-Att.-Int."
        )
        self.assertEqual(
            compound_row["values"],
            ["Comp.-Att.-Int.", "10 - 20 - 1", "8 - 16 - 1"],
        )
        player_sections = [
            item for item in report["source_sections"]
            if item["section_type"] == "player_statistics"
        ]
        self.assertEqual(len(player_sections), 2)
        self.assertEqual(player_sections[0]["rows"][1]["values"][0], "Team")
        self.assertEqual(player_sections[0]["rows"][2]["values"][0], "Totals")
        self.assertEqual(len(report["records"]), 1)
        self.assertIn("Burton,Ryder pass complete", report["records"][0]["description"])

    def test_sidearm_div_pbp_is_extracted_alongside_html_statistics_tables(self):
        # Representative of live SIDEARM pages: box-score stats are HTML
        # tables, while chronological plays are rendered in separate divs.
        html = """
        <html><head>
          <script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>
        </head><body>
          <h2>Team Statistics</h2>
          <table id="team-stats">
            <tr><th>Statistic</th><th>UAP</th><th>FAM</th></tr>
            <tr><td>First Downs</td><td>19</td><td>18</td></tr>
            <tr><td>Rushing Net</td><td>211</td><td>75</td></tr>
          </table>
          <h2>Play By Play</h2>
          <div>Start of 1st quarter, clock 15:00.</div>
          <div>1st and 10 at UAP25 - Jennings,Jaylen rush right for 6 yards gain to the UAP31 (Bostic,Justin).</div>
          <div>2nd and 4 at UAP31 - Schierholz,Jack pass complete short middle to Whitlock Jr.,Demetric for 12 yards to the UAP43 (Cole,Tylan), 1ST DOWN.</div>
          <div>1st 13:05 UAP - #18 C.Barkate 61 yd pass from #10 D.Mensah (#22 J.Weinberg kick), 1-76, 00:14 7-0</div>
        </body></html>
        """
        report = parse_website_html_with_report(
            html,
            source_url="https://uapblionsroar.com/sports/football/stats/2026/florida-am/boxscore/7145",
        )
        self.assertEqual(report["provider"]["provider_family"], "sidearm")
        self.assertEqual(report["extraction_mode"], "html_visible_pbp_with_structured_sections")
        self.assertTrue(report["page_section_identified"])
        self.assertEqual(
            report["page_section_boundary_status"],
            "start_heading_identified_end_unbounded",
        )
        self.assertFalse(report["page_section_coverage_complete"])
        self.assertEqual(report["non_play_sections_extracted"], 1)
        self.assertGreaterEqual(report["pbp_rows_extracted"], 2)
        self.assertTrue(any(
            section["section_type"] == "team_statistics"
            for section in report["source_sections"]
        ))
        descriptions = [record.get("description", "") for record in report["records"]]
        self.assertTrue(any("Jennings,Jaylen rush" in value for value in descriptions))
        self.assertTrue(any("Schierholz,Jack pass complete" in value for value in descriptions))
        first_play = next(
            record for record in report["records"]
            if "Jennings,Jaylen rush" in record.get("description", "")
        )
        second_play = next(
            record for record in report["records"]
            if "Schierholz,Jack pass complete" in record.get("description", "")
        )
        self.assertEqual(first_play.get("down"), "1")
        self.assertEqual(first_play.get("distance"), "10")
        self.assertEqual(first_play.get("yardline"), "UAP25")
        self.assertEqual(first_play.get("yards_gained"), "6")
        normalized_first_play = normalize_events([first_play])[0]
        self.assertEqual(normalized_first_play.quarter, 1)
        self.assertEqual(normalized_first_play.event_type, "scrimmage")
        self.assertLess(
            report["records"].index(first_play),
            report["records"].index(second_play),
        )
        self.assertFalse(any(
            "First Downs" in value or "Rushing Net" in value
            or "13:05 UAP" in value
            for value in descriptions
        ))
        parsed_records = parse_website_html(
            html,
            source_url="https://uapblionsroar.com/sports/football/stats/2026/florida-am/boxscore/7145",
        )
        self.assertEqual(parsed_records[0]["source_sections"], report["source_sections"])

    def test_sidearm_combined_navigation_pbp_is_found_without_standalone_heading(self):
        # Coastal/UAB-style pages can expose PBP as a tab and render the rows
        # in page content without a standalone "Play By Play" heading.
        html = """
        <html><head>
          <script src="https://assets.sidearmsports.com/responsive/js/bundle.js"></script>
        </head><body>
          <nav>Box Score Play-by-play Drive Chart Team Stats Individual Participation</nav>
          <h2>Team Statistics</h2>
          <table id="team-stats">
            <tr><th>Statistic</th><th>UL</th><th>CCU</th></tr>
            <tr><td>First Downs</td><td>18</td><td>14</td></tr>
          </table>
          <div>1st and 10 at CCU25 14:56 1st Quarter - 00:04</div>
          <div>Bailey,Deuce pass complete short right to Coppock,Clayton for 12 yards to the CCU37.</div>
          <div>2nd and 8 at CCU37 14:10 1st Quarter - 00:04</div>
          <div>Edwards,Kente rush middle for 4 yards gain to the CCU41 (Ashe,Priest).</div>
        </body></html>
        """
        report = parse_website_html_with_report(
            html,
            source_url="https://goccusports.com/sports/football/stats/2026/louisiana/boxscore/24171",
        )
        self.assertEqual(report["provider"]["provider_family"], "sidearm")
        self.assertEqual(report["extraction_mode"], "html_visible_pbp_sequence_fallback")
        self.assertFalse(report["page_section_identified"])
        self.assertEqual(
            report["page_section_boundary_status"],
            "sequence_start_inferred_end_unbounded",
        )
        self.assertFalse(report["page_section_coverage_complete"])
        self.assertGreaterEqual(report["pbp_rows_extracted"], 2)
        descriptions = [record.get("description", "") for record in report["records"]]
        self.assertTrue(any("Bailey,Deuce pass complete" in value for value in descriptions))
        self.assertTrue(any("Edwards,Kente rush middle" in value for value in descriptions))
        self.assertEqual(len(report["source_sections"]), 1)

    def test_clemson_wmt_pdf_url_keeps_provider_identity_through_website_import(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.content = b"%PDF-1.7 test game book"
        response.headers = {"Content-Type": "application/pdf"}
        with patch("play_by_play_import.requests.get", return_value=response):
            with patch(
                "play_by_play_import.parse_pdf_bytes",
                return_value=[{"description": "Clemson game-book page"}],
            ):
                records = fetch_website_records(
                    "https://data.clemsontigers.com/pdf/football/2026-27/BoxScores/CU261003.pdf"
                )
        self.assertEqual(records[0]["source_provider_family"], "wmt_digital")
        self.assertEqual(records[0]["source_delivery_format"], "pdf")
        self.assertEqual(records[0]["source_extraction_mode"], "website_pdf")

    def test_fvsu_division_two_style_box_score_tables_are_retained_as_sections(self):
        # Table labels and values reflect the official Fort Valley State vs.
        # Tuskegee 2026 box score; the source uses a SIDEARM school domain.
        html = """
        <html><head>
          <script src="https://assets.sidearmsports.com/responsive/js/main.js"></script>
        </head><body>
          <h2>Scoring Summary</h2>
          <table id="scoring">
            <tr><th>Qtr. - Time</th><th>Qtr</th><th>Time</th><th>Scoring Play</th><th>TUS</th><th>FVS</th></tr>
            <tr><td>4th - 00:00</td><td>4th</td><td>00:00</td><td>TUS - Ryans,Lorcan 35 yd field goal</td><td>24</td><td>23</td></tr>
          </table>
          <h2>Team Statistics</h2>
          <table id="team-stats">
            <tr><th>Statistic</th><th>TUS</th><th>FVS</th></tr>
            <tr><td>First Downs</td><td>8</td><td>18</td></tr>
            <tr><td>Comp.-Att.-Int.</td><td>7-12-0</td><td>18-22-0</td></tr>
            <tr><td>Penalties - Yds.</td><td>6-54</td><td>0-0</td></tr>
            <tr><td>3rd. Down Conv.</td><td>1 of 8</td><td>7 of 12</td></tr>
            <tr><td>Sacks: Total - Yds.</td><td>1-5</td><td>0-0</td></tr>
          </table>
          <h2>Play-by-Play</h2>
          <table id="pbp">
            <tr><th>Quarter</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
            <tr><td>1</td><td>15:00</td><td>1</td><td>10</td><td>Ryans,Lorcan kickoff 65 yards to FVS00 Curry,Donte return 5 yards to FVS05 (Johnson,Denard; Morris,Johnny).</td></tr>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(
            html,
            source_url="https://fvsusports.com/sports/football/stats/2026/tuskegee-university/boxscore/4369",
        )
        self.assertEqual(report["provider"]["provider_family"], "sidearm")
        sections = {item["section_type"]: item for item in report["source_sections"]}
        self.assertIn("team_statistics", sections)
        self.assertIn("scoring_summary", sections)
        self.assertEqual(
            sections["team_statistics"]["rows"][1]["values"],
            ["Comp.-Att.-Int.", "7-12-0", "18-22-0"],
        )
        self.assertEqual(len(report["records"]), 1)
        self.assertIn("Ryans,Lorcan kickoff 65 yards", report["records"][0]["description"])
        self.assertIn("Curry,Donte return 5 yards", report["records"][0]["description"])

    def test_prestosports_is_detected_from_embedded_statview_iframe(self):
        result = detect_website_provider(
            '<html><body><iframe src="https://prestolivestats.com/abc123/game456"></iframe></body></html>',
            "https://athletics.example.edu/sports/football/stats/2026/game",
        )
        self.assertEqual(result["provider_family"], "prestosports")
        self.assertEqual(result["provider_kind"], "website_platform")

    def test_statbroadcast_is_classified_as_a_live_stats_feed_not_website_platform(self):
        result = detect_website_provider(
            "<html><body><div>StatBroadcast event feed</div></body></html>",
            "https://www.statbroadcast.com/events/statbroadcast.php?t=1&gid=utah",
        )
        self.assertEqual(result["provider_family"], "statbroadcast")
        self.assertEqual(result["provider_kind"], "live_stats_feed")

    def test_website_provider_detection_does_not_guess_unknown_sites(self):
        result = detect_website_provider(
            "<html><body><h1>Football Statistics</h1></body></html>",
            "https://athletics.example.edu/football/stats",
        )
        self.assertEqual(result["provider_family"], "unknown")
        self.assertEqual(result["confidence"], 0.0)

    def test_provider_domain_matching_rejects_lookalike_hosts(self):
        html = "<html><body><h1>Football Statistics</h1></body></html>"
        for url in (
            "https://not-sidearmsports.com/football/stats",
            "https://sidearmsports.com.attacker.example/football/stats",
            "https://attacker.example/?next=sidearmsports.com",
        ):
            with self.subTest(url=url):
                result = detect_website_provider(html, url)
                self.assertEqual(result["provider_family"], "unknown")

        spoofed_asset = (
            '<script src="https://attacker.example/assets.sidearmsports.com/'
            'responsive/js/bundle.js"></script>'
        )
        result = detect_website_provider(
            spoofed_asset, "https://athletics.example.edu/sports/football"
        )
        self.assertEqual(result["provider_family"], "unknown")

    def test_provider_domain_matching_accepts_legitimate_subdomains(self):
        result = detect_website_provider(
            "<html><body><h1>Football Statistics</h1></body></html>",
            "https://stats.sidearmsports.com/sports/football/stats",
        )
        self.assertEqual(result["provider_family"], "sidearm")
        self.assertGreaterEqual(result["confidence"], 0.95)

    def test_box_score_only_website_does_not_turn_stat_rows_into_plays(self):
        html = """
        <html><body>
          <h2>Scoring Summary</h2>
          <table><tr><th>Qtr</th><th>Time</th><th>Scoring Play</th><th>Score</th></tr>
          <tr><td>1</td><td>02:11</td><td>TD Player 20 yd run</td><td>7-0</td></tr></table>
          <h2>Team Statistics</h2>
          <table><tr><th>Team</th><th>First Downs</th><th>Total Offense</th></tr>
          <tr><td>UAPB</td><td>18</td><td>342</td></tr></table>
          <h2>Defensive Statistics</h2>
          <table><tr><th>#</th><th>Player</th><th>Solo</th><th>Ast</th><th>Tot</th></tr>
          <tr><td>22</td><td>John Smith</td><td>4</td><td>2</td><td>6</td></tr></table>
        </body></html>
        """
        report = parse_website_html_with_report(html)
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["records"][0]["record_kind"], "source_page_context")
        self.assertEqual(
            {section["section_type"] for section in report["source_sections"]},
            {"scoring_summary", "team_statistics", "player_statistics"},
        )
        defense_section = next(
            section for section in report["source_sections"]
            if section["section_type"] == "player_statistics"
        )
        self.assertEqual(defense_section["stat_group"], "defense")
        self.assertEqual(
            report["extraction_mode"], "html_statistical_sections_without_pbp"
        )
        self.assertEqual(len(report["recognized_table_indices"]), 3)
        self.assertEqual(report["unrecognized_table_count"], 0)

        records = parse_website_html(html)
        coverage = records[0]["source_coverage"]
        self.assertEqual(coverage["pbp_rows_extracted"], 0)
        self.assertEqual(coverage["pbp_tables_recognized"], 0)
        self.assertEqual(coverage["non_play_sections_extracted"], 3)

    def test_box_score_only_website_is_retained_without_playwright(self):
        html = """
        <html><body>
          <h2>Team Statistics</h2>
          <table><tr><th>Team</th><th>First Downs</th></tr>
          <tr><td>UAPB</td><td>18</td></tr></table>
        </body></html>
        """
        response = Mock()
        response.raise_for_status.return_value = None
        response.text = html
        response.content = html.encode("utf-8")
        response.headers = {"Content-Type": "text/html; charset=utf-8"}
        with patch("play_by_play_import.requests.get", return_value=response):
            with patch.dict("sys.modules", {"playwright": None}):
                records = fetch_website_records(
                    "https://athletics.example.edu/football/boxscore"
                )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["record_kind"], "source_page_context")
        self.assertTrue(records[0]["source_sections"])
        self.assertIn("Playwright is not installed", records[0]["extraction_warning"])

    def test_sidearm_style_compound_down_distance_and_heading_rows_are_parsed(self):
        html = """
        <html><head>
          <script src="https://assets.sidearmsports.com/responsive/js/main.js"></script>
        </head><body>
          <h2>Florida A&M at 15:00</h2>
          <table id="drive-1" class="sidearm-table">
            <tr><th colspan="2">Florida A&M at 15:00</th></tr>
            <tr><th>Down &amp; Distance</th><th>Play</th></tr>
            <tr><td>1st and 10 at FAM25</td>
                <td>Armond Parker rush for 4 yards</td></tr>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(
            html, source_url="https://uapblionsroar.com/football/boxscore"
        )
        self.assertEqual(len(report["records"]), 1)
        event = report["records"][0]
        self.assertEqual(event["down"], "1")
        self.assertEqual(event["distance"], "10")
        self.assertEqual(event["yardline"], "FAM25")
        self.assertEqual(event["source_provider_family"], "sidearm")
        self.assertEqual(event["source_table_id"], "drive-1")
        self.assertEqual(event["source_row_index"], 1)
        self.assertEqual(event["source_event_id"], "html-table-0-row-1")
        self.assertFalse(report["coverage_complete"])
        self.assertTrue(report["record_coverage_complete"])
        self.assertFalse(report["page_section_coverage_complete"])
        self.assertEqual(report["source_url"], "https://uapblionsroar.com/football/boxscore")
        self.assertEqual(report["tables_discovered"], 1)
        self.assertEqual(report["tables_recognized"], 1)
        self.assertEqual(report["pbp_tables_recognized"], 1)
        self.assertEqual(report["pbp_rows_extracted"], 1)
        self.assertEqual(report["non_play_sections_extracted"], 0)
        self.assertEqual(report["unclassified_table_count"], 0)

    def test_website_coverage_report_counts_unclassified_tables_without_dropping_plays(self):
        html = """
        <html><body>
          <table id="unrecognized">
            <tr><td>Special event notes</td></tr>
            <tr><td>Unmapped content</td></tr>
          </table>
          <table id="pbp">
            <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
            <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>QB rush for 4 yards</td></tr>
          </table>
        </body></html>
        """
        source_url = "https://athletics.example.edu/football/stats"
        report = parse_website_html_with_report(html, source_url=source_url)
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["tables_discovered"], 2)
        self.assertEqual(report["tables_recognized"], 1)
        self.assertEqual(report["pbp_tables_recognized"], 1)
        self.assertEqual(report["pbp_rows_extracted"], 1)
        self.assertEqual(report["unclassified_table_count"], 1)
        self.assertEqual(report["unclassified_table_indices"], [0])

        records = parse_website_html(html, source_url=source_url)
        coverage = records[0]["source_coverage"]
        self.assertEqual(coverage["provider_family"], "unknown")
        self.assertEqual(coverage["source_url"], source_url)
        self.assertEqual(coverage["tables_discovered"], 2)
        self.assertEqual(coverage["unclassified_table_count"], 1)
        self.assertEqual(len(coverage["unclassified_tables"]), 1)
        self.assertEqual(
            coverage["unclassified_tables"][0]["table_id"], "unrecognized"
        )
        self.assertEqual(
            coverage["unclassified_tables"][0]["sample_rows"][0],
            ["Special event notes"],
        )

    def test_website_coverage_separates_table_recognition_from_visible_pbp_extraction(self):
        # A source may expose many recognized statistical tables while its
        # chronological PBP lives in ordinary page elements rather than a table.
        tables = "".join(
            f'<table id="player-stats-{index}">'
            '<tr><th>Player</th><th>ATT</th><th>YDS</th></tr>'
            f'<tr><td>Player {index}</td><td>4</td><td>22</td></tr>'
            '</table>'
            for index in range(30)
        )
        html = (
            "<html><body>"
            + tables
            + "<h2>Play By Play</h2>"
            + "<div>1st and 10 at UAP25 (15:00) - Player One rush for 4 yards.</div>"
            + "<div>2nd and 6 at UAP29 (14:22) - Player Two pass complete for 8 yards.</div>"
            + "</body></html>"
        )
        report = parse_website_html_with_report(html)

        self.assertEqual(report["tables_discovered"], 30)
        self.assertEqual(report["tables_recognized"], 30)
        self.assertEqual(report["pbp_tables_recognized"], 0)
        self.assertGreaterEqual(report["pbp_rows_extracted"], 2)
        self.assertEqual(report["table_coverage"]["tables_discovered"], 30)
        self.assertEqual(report["table_coverage"]["tables_structurally_recognized"], 30)
        self.assertEqual(report["table_coverage"]["tables_classified"], 30)
        self.assertEqual(report["table_coverage"]["pbp_tables_identified"], 0)
        self.assertEqual(report["table_coverage"]["tables_unclassified"], 0)
        self.assertGreaterEqual(
            report["pbp_extraction_sources"]["visible_text"], 2
        )
        self.assertEqual(report["pbp_extraction_sources"]["html_table"], 0)
        self.assertTrue(all(
            record.get("source_extraction_method") == "visible_text"
            for record in report["records"]
        ))

    def test_website_table_inventory_exposes_each_processing_stage(self):
        html = """
        <html><body>
          <table id="pbp">
            <thead>
              <tr><th>Qtr</th><th>Time</th><th>Down</th>
                  <th>Distance</th><th>Play</th></tr>
            </thead>
            <tbody>
              <tr><td>1</td><td>12:00</td><td>1</td><td>10</td>
                  <td>Quarterback rush for 4 yards</td></tr>
            </tbody>
          </table>
          <table id="unknown">
            <tr><td>Special notes</td></tr>
            <tr><td>Unmapped source detail</td></tr>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(html)
        inventory = {
            item["source_table_id"]: item
            for item in report["table_inventory"]
        }

        self.assertEqual(inventory["pbp"]["structural_status"], "header_detected")
        self.assertEqual(inventory["pbp"]["classification_status"], "classified")
        self.assertEqual(inventory["pbp"]["extraction_status"], "play_rows_extracted")
        self.assertEqual(inventory["pbp"]["extracted_record_count"], 1)
        self.assertEqual(inventory["pbp"]["interpretation_status"], "not_evaluated")
        self.assertEqual(inventory["unknown"]["classification_status"], "unclassified")
        self.assertEqual(
            inventory["unknown"]["extraction_status"],
            "unclassified_rows_extracted",
        )
        self.assertEqual(report["pbp_extraction_sources"]["html_table"], 1)

    def test_website_pbp_header_search_uses_thead_beyond_first_fifteen_rows(self):
        note_rows = "".join(
            f"<tr><td>Source note {index}</td></tr>" for index in range(16)
        )
        html = f"""
        <html><body>
          <table id="late-header">
            <tbody>{note_rows}</tbody>
            <thead>
              <tr>
                <th>Qtr</th><th>Time</th><th>Down</th>
                <th>Distance</th><th>Ball On</th><th>Play By Play</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>1</td><td>12:00</td><td>1</td><td>10</td>
                <td>UAPB35</td><td>QB rush for 4 yards</td>
              </tr>
            </tbody>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(html)
        self.assertEqual(len(report["records"]), 1)
        event = report["records"][0]
        self.assertEqual(event["description"], "QB rush for 4 yards")
        self.assertEqual(event["yardline"], "UAPB35")
        self.assertEqual(event["source_table_id"], "late-header")
        self.assertEqual(event["source_row_index"], 1)

    def test_html_table_maps_columns(self):
        html = """
        <table>
          <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
          <tr><td>2</td><td>08:15</td><td>2</td><td>6</td>
              <td>RB rush left for 4 yards</td></tr>
        </table>
        """
        records = parse_website_html(html)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["quarter"], "2")
        self.assertEqual(records[0].get("yards_gained"), None)
        self.assertEqual(records[0]["description"], "RB rush left for 4 yards")

    def test_event_classifier_separates_timeline_and_no_play(self):
        self.assertEqual(classify_event("Team timeout"), EVENT_TIMEOUT)
        self.assertEqual(classify_event("Change of possession"), EVENT_ADMIN)
        self.assertEqual(classify_event("Injury timeout"), EVENT_ADMIN)
        self.assertEqual(
            classify_event("Interception by #2; change of possession"),
            EVENT_SCRIMMAGE,
        )
        self.assertEqual(
            classify_event("RB rush for 5 yards; injury timeout"),
            EVENT_SCRIMMAGE,
        )
        self.assertEqual(
            classify_event("QB rush for 4 yards", "unknown"),
            EVENT_SCRIMMAGE,
        )
        self.assertEqual(classify_event("No play, holding on offense"), EVENT_NO_PLAY)
        self.assertEqual(
            classify_event("False start on offense"),
            EVENT_PENALTY_ONLY,
        )
        self.assertEqual(
            classify_event("Delay of game"),
            EVENT_PENALTY_ONLY,
        )
        self.assertEqual(
            classify_event("No play - holding on the punt", "punt"),
            EVENT_NO_PLAY,
        )
        self.assertEqual(
            classify_event("No play - holding on the punt"),
            EVENT_NO_PLAY,
        )
        self.assertEqual(
            classify_event("No play - false start before kickoff"),
            EVENT_NO_PLAY,
        )
        self.assertEqual(
            classify_event("No play - illegal formation on field goal attempt"),
            EVENT_NO_PLAY,
        )
        self.assertEqual(
            classify_event("QB pass complete for 12 yards"),
            EVENT_SCRIMMAGE,
        )
        self.assertEqual(
            classify_event("Fake punt pass complete for 18 yards"),
            EVENT_SCRIMMAGE,
        )
        self.assertEqual(
            classify_event("Fake field goal keeper rush for 7 yards"),
            EVENT_SCRIMMAGE,
        )
        self.assertEqual(
            classify_event("Fake punt pass complete for 18 yards", "punt"),
            EVENT_SCRIMMAGE,
        )

    def test_reconciliation_flags_extra_and_missing_records(self):
        events = normalize_events([
            {
                "description": "1st and 10 Q1 12:00 RB rush for 5 yards",
                "quarter": 1,
                "clock": "12:00",
                "down": 1,
                "distance": 10,
                "yards_gained": 5,
                "play_type": "run",
            },
            {
                "description": "2nd and 5 Q1 11:20 QB pass complete for 8 yards",
                "quarter": 1,
                "clock": "11:20",
                "down": 2,
                "distance": 5,
                "yards_gained": 8,
                "play_type": "pass",
            },
        ])
        existing = [{
            "id": 41,
            "quarter": 1,
            "game_time": "12:00",
            "down": 1,
            "distance": 10,
            "rpn": "R",
            "yards_gained": 5,
            "result_reason": "RB rush for 5 yards",
        }]
        plan = build_reconciliation_plan(events, existing)
        self.assertEqual(len(plan["proposals"]), 2)
        self.assertTrue(any(p["proposed_action"] == "insert" for p in plan["proposals"]))
        self.assertFalse(plan["missing_existing"])

    def test_reconciliation_flags_clock_and_quarter_chronology_conflicts(self):
        events = normalize_events([
            {
                "source_sequence": "1", "quarter": 1, "clock": "10:00",
                "down": 1, "distance": 10,
                "description": "1st and 10 Q1 10:00 QB rush for 4 yards",
            },
            {
                "source_sequence": "2", "quarter": 1, "clock": "11:00",
                "down": 2, "distance": 6,
                "description": "2nd and 6 Q1 11:00 QB rush for 3 yards",
            },
            {
                "source_sequence": "3", "quarter": 2, "clock": "15:00",
                "down": 1, "distance": 10,
                "description": "1st and 10 Q2 15:00 QB rush for 2 yards",
            },
            {
                "source_sequence": "4", "quarter": 1, "clock": "14:00",
                "down": 1, "distance": 10,
                "description": "1st and 10 Q1 14:00 QB rush for 1 yard",
            },
        ])
        plan = build_reconciliation_plan(events, [])
        anomaly_types = {item["anomaly_type"] for item in plan["sequence_anomalies"]}
        self.assertIn("source_clock_out_of_order", anomaly_types)
        self.assertIn("source_quarter_out_of_order", anomaly_types)

    def test_missing_existing_plays_are_listed_in_game_order(self):
        existing = [
            {"id": 101, "quarter": 1, "game_time": "14:00", "down": 1},
            {"id": 102, "quarter": 1, "game_time": "13:00", "down": 2},
            {"id": 103, "quarter": 1, "game_time": "12:00", "down": 3},
        ]
        plan = build_reconciliation_plan([], existing)
        self.assertEqual(
            [item["existing_play_id"] for item in plan["missing_existing"]],
            [101, 102, 103],
        )

    def test_integrated_reconciliation_keeps_missing_extra_reordered_duplicate_and_combined_rows(self):
        events = normalize_events([
            {
                "source_sequence": "1", "quarter": 1, "clock": "13:00",
                "down": 1, "distance": 10,
                "description": "1st and 10 Q1 13:00 QB rush for 4 yards",
            },
            {
                "source_sequence": "3", "quarter": 1, "clock": "11:30",
                "down": 2, "distance": 6,
                "description": (
                    "2nd and 6 Q1 11:30 QB pass complete for 8 yards; "
                    "3rd and 10 Q1 10:50 RB rush for 2 yards"
                ),
            },
            {
                "source_sequence": "2", "quarter": 1, "clock": "11:00",
                "down": 3, "distance": 2,
                "description": "3rd and 2 Q1 11:00 RB rush for 3 yards",
            },
            {
                "source_sequence": "2", "quarter": 1, "clock": "11:00",
                "down": 3, "distance": 2,
                "description": "3rd and 2 Q1 11:00 RB rush for 3 yards",
            },
            {
                "source_sequence": "4", "quarter": 1, "clock": "10:30",
                "down": 1, "distance": 10,
                "description": "1st and 10 Q1 10:30 QB pass incomplete",
            },
        ])
        existing = [{
            "id": 901, "quarter": 1, "game_time": "11:30",
            "down": 2, "distance": 6, "rpn": "P",
            "yards_gained": 8, "event_type": EVENT_SCRIMMAGE,
            "result_reason": "Pass complete for 8 yards",
        }, {
            "id": 900, "quarter": 4, "game_time": "00:10",
            "down": 4, "distance": 1, "rpn": "R",
            "yards_gained": 0, "event_type": EVENT_SCRIMMAGE,
            "result_reason": "Existing play absent from source",
        }]
        plan = build_reconciliation_plan(events, existing)
        anomaly_types = {item["anomaly_type"] for item in plan["sequence_anomalies"]}
        proposal_types = {item["proposed_action"] for item in plan["proposals"]}
        conflict_types = {item["conflict_type"] for item in plan["proposals"]}
        self.assertEqual(len(plan["missing_existing"]), 1)
        self.assertEqual(plan["missing_existing"][0]["existing_play_id"], 900)
        self.assertIn("insert", proposal_types)
        self.assertIn("split", proposal_types)
        self.assertIn("extra_source_play", conflict_types)
        self.assertIn("combined_play_suspected", conflict_types)
        self.assertIn("source_sequence_out_of_order", anomaly_types)
        self.assertIn("duplicate_source_sequence", anomaly_types)
        self.assertIn("duplicate_source_play_suspected", anomaly_types)
        self.assertEqual(len(plan["proposals"]), len(events))

    def test_reconciliation_reports_duplicate_and_out_of_order_source_sequences(self):
        events = normalize_events([
            {
                "source_sequence": "1", "quarter": 1, "clock": "12:00",
                "description": "QB rush for 4 yards",
            },
            {
                "source_sequence": "3", "quarter": 1, "clock": "11:30",
                "description": "QB pass complete for 8 yards",
            },
            {
                "source_sequence": "2", "quarter": 1, "clock": "11:00",
                "description": "RB rush for 3 yards",
            },
            {
                "source_sequence": "2", "quarter": 1, "clock": "11:00",
                "description": "RB rush for 3 yards",
            },
        ])
        plan = build_reconciliation_plan(events, [])
        anomaly_types = [item["anomaly_type"] for item in plan["sequence_anomalies"]]
        self.assertIn("source_sequence_out_of_order", anomaly_types)
        self.assertIn("duplicate_source_sequence", anomaly_types)
        self.assertIn("duplicate_source_play_suspected", anomaly_types)
        self.assertEqual(len(plan["proposals"]), 4)

    def test_timeline_event_is_not_treated_as_a_play(self):
        events = normalize_events([
            {"description": "Team timeout", "quarter": 1, "clock": "10:00"},
            {"description": "QB pass complete for 8 yards", "quarter": 1},
        ])
        plan = build_reconciliation_plan(events, [])
        timeout = next(
            p for p in plan["proposals"]
            if p["proposed_payload"]["event_type"] == EVENT_TIMEOUT
        )
        self.assertEqual(timeout["proposed_action"], "ignore")
        self.assertEqual(timeout["decision_status"], "accepted")

    def test_website_fetcher_parses_direct_pdf_box_score_and_archives_original_bytes(self):
        import fitz

        document = fitz.open()
        page = document.new_page()
        page.insert_text(
            (72, 72),
            "1-10 CLE25 (12:00) No Huddle #2 T.Reynolds rush for 4 yards",
        )
        pdf_bytes = document.tobytes()
        document.close()

        response = Mock()
        response.content = pdf_bytes
        response.headers = {"Content-Type": "application/pdf"}
        response.raise_for_status.return_value = None

        with patch("play_by_play_import.requests.get", return_value=response):
            records = fetch_website_records(
                "https://data.example.edu/football/boxscore.pdf"
            )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source_delivery_format"], "pdf")
        self.assertEqual(records[0]["source_extraction_mode"], "website_pdf")
        self.assertEqual(records[0]["source_page"], 1)
        self.assertEqual(records[0]["source_pdf_bytes"], pdf_bytes)
        self.assertEqual(records[0]["down"], "1")
        self.assertEqual(records[0]["distance"], "10")

        archived, fingerprint, metadata = _prepare_source_document(records, "website")
        self.assertEqual(archived, pdf_bytes)
        self.assertEqual(len(fingerprint), 64)
        self.assertEqual(metadata["capture_method"], "original_website_pdf_bytes")
        self.assertEqual(
            metadata["section_index"][0]["section_type"], "play_by_play"
        )

    def test_compact_gamebook_pbp_rows_keep_down_distance_yardline_and_quarter(self):
        report = parse_clipboard_text_with_report(
            "FIRST QUARTER MIA CLE\n"
            "1-10 CLE25 (12:00) No Huddle #2 T.Reynolds rush for 4 yards gain to CLE29.\n"
            "2-6 CLE29 (11:30) #2 T.Reynolds pass incomplete deep right."
        )
        self.assertEqual(len(report["records"]), 2)
        first, second = report["records"]
        self.assertEqual(first["quarter"], "1")
        self.assertEqual(first["down"], "1")
        self.assertEqual(first["distance"], "10")
        self.assertEqual(first["yardline"], "CLE25")
        self.assertEqual(first["clock"], "12:00")
        self.assertEqual(second["quarter"], "1")
        self.assertEqual(second["down"], "2")
        self.assertEqual(second["distance"], "6")
        self.assertEqual(second["yardline"], "CLE29")

    def test_parse_pdf_bytes_rejects_non_pdf_responses(self):
        with self.assertRaisesRegex(ValueError, "not a valid PDF"):
            parse_pdf_bytes(b"<html>not a PDF</html>")

    def test_website_fetcher_parses_text_only_html_sources(self):
        html = """
        <html><body>
          <div>1st and 10 at UAPB35 Q1 12:00 #21 T.Carter rush for 5 yards</div>
          <div>2nd and 5 at UAPB40 Q1 11:20 Pass incomplete</div>
        </body></html>
        """
        response = Mock()
        response.text = html
        response.raise_for_status.return_value = None
        with patch("play_by_play_import.requests.get", return_value=response):
            with patch.dict("sys.modules", {"playwright": None}):
                records = fetch_website_records("https://example.test/text-pbp")

        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["source_extraction_mode"], "static_html_fallback")
        self.assertIn("1st and 10", records[0]["source_document_text"])
        self.assertIn("T.Carter", records[0]["description"])

    def test_staged_game_document_replays_only_matching_source_review_decisions(self):
        rebuilt = {
            "player_identities": [{
                "source_name": "Deuce Bailey",
                "candidate_player_ids": [71],
                "name_match_candidate_player_ids": [71],
                "roles": ["ball_carrier"],
                "jersey_numbers": ["7"],
                "evidence_refs": ["event:1/text:0-12"],
                "source_evidence": [],
                "source_evidence_fingerprint": "identity-evidence-hash",
                "selected_player_id": None,
                "identity_review_status": "not_reviewed",
                "status": "matched",
            }],
            "team_attributions": [{
                "attribution_type": "possession_team",
                "source_label": "Possession Team",
                "source_value": "UAB",
                "source_excerpt": "Deuce Bailey rushes for 5 yards",
                "candidate_team_ids": [11],
                "candidate_teams": ["UAB"],
                "evidence_ref": "record:1/field:possession_team/value:0",
                "team_assignment_status": "candidate",
                "review_status": "not_reviewed",
                "status": "source_reported_team_candidate",
            }],
            "coverage": {},
        }
        supplied = json.loads(json.dumps(rebuilt))
        identity = supplied["player_identities"][0]
        identity_after = {
            "selected_player_id": 71,
            "resolved_player_name": "Deuce Bailey",
            "identity_resolution_status": "accepted",
            "identity_review_status": "accepted",
            "review_status": "accepted",
        }
        identity.update(identity_after)
        identity_after_payload = {
            **identity_after,
            "source_name": "Tampered Player",
            "evidence_refs": [],
        }
        team = supplied["team_attributions"][0]
        team_after = {
            "selected_team_id": 11,
            "selected_team_name": "UAB",
            "team_assignment_status": "resolved",
            "review_status": "accepted",
        }
        team.update(team_after)
        team_after_payload = {
            **team_after,
            "source_value": "Tampered Team",
            "evidence_ref": "tampered-evidence",
        }
        supplied["review_history"] = [
            {
                "item_type": "player_identity",
                "item_key": _source_document_review_item_key("player_identity", identity),
                "action": "accepted",
                "reviewer_user_id": 9001,
                "source_snapshot": _source_document_review_item_snapshot(
                    "player_identity", identity
                ),
                "after_payload": identity_after_payload,
            },
            {
                "item_type": "team_attribution",
                "item_key": _source_document_review_item_key("team_attribution", team),
                "action": "accepted",
                "reviewer_user_id": 9001,
                "source_snapshot": _source_document_review_item_snapshot(
                    "team_attribution", team
                ),
                "after_payload": team_after_payload,
            },
        ]

        applied = _apply_source_document_review_history(
            rebuilt, supplied,
            participants=[{"player_id": 71}],
            teams=[{"id": 11}],
        )
        self.assertEqual(applied, 2)
        self.assertEqual(rebuilt["player_identities"][0]["selected_player_id"], 71)
        self.assertEqual(rebuilt["player_identities"][0]["source_name"], "Deuce Bailey")
        self.assertEqual(
            rebuilt["player_identities"][0]["evidence_refs"],
            ["event:1/text:0-12"],
        )
        self.assertEqual(rebuilt["team_attributions"][0]["selected_team_id"], 11)
        self.assertEqual(rebuilt["team_attributions"][0]["source_value"], "UAB")
        self.assertEqual(
            rebuilt["team_attributions"][0]["evidence_ref"],
            "record:1/field:possession_team/value:0",
        )
        self.assertEqual(len(rebuilt["review_history"]), 2)
        self.assertEqual(
            rebuilt["coverage"]["team_attribution_coverage_statuses"]["resolved"],
            1,
        )

        changed = json.loads(json.dumps(rebuilt))
        changed["player_identities"][0]["source_evidence_fingerprint"] = "new-source-content"
        changed["player_identities"][0]["selected_player_id"] = None
        changed["player_identities"][0]["identity_review_status"] = "not_reviewed"
        applied = _apply_source_document_review_history(
            changed, supplied,
            participants=[{"player_id": 71}],
            teams=[{"id": 11}],
        )
        self.assertEqual(applied, 1)
        self.assertIsNone(changed["player_identities"][0]["selected_player_id"])

        changed_team = json.loads(json.dumps(rebuilt))
        changed_team["team_attributions"][0]["candidate_team_ids"] = [11, 22]
        changed_team["team_attributions"][0]["candidate_teams"] = ["UAB", "Florida A&M"]
        changed_team["team_attributions"][0]["selected_team_id"] = None
        changed_team["team_attributions"][0]["selected_team_name"] = None
        changed_team["team_attributions"][0]["team_assignment_status"] = "candidate"
        changed_team["team_attributions"][0]["review_status"] = "not_reviewed"
        applied = _apply_source_document_review_history(
            changed_team, supplied,
            participants=[{"player_id": 71}],
            teams=[{"id": 11}, {"id": 22}],
        )
        self.assertEqual(applied, 1)
        self.assertIsNone(changed_team["team_attributions"][0]["selected_team_id"])
        self.assertEqual(
            changed_team["team_attributions"][0]["review_status"],
            "not_reviewed",
        )
        self.assertEqual(changed["team_attributions"][0]["selected_team_id"], 11)
        self.assertEqual(len(changed["review_history"]), 2)

    def test_interactive_page_capture_expands_tabs_disclosures_and_lazy_content(self):
        class FakeControl:
            def __init__(self, page, label):
                self.page = page
                self.label = label

            def get_attribute(self, name):
                return self.label if name == "aria-label" else None

            def inner_text(self, timeout=None):
                return self.label

            def click(self, timeout=None):
                self.page.state.append(self.label)

        class FakeLocator:
            def __init__(self, controls):
                self.controls = controls

            def count(self):
                return len(self.controls)

            def nth(self, index):
                return self.controls[index]

        class FakePage:
            url = "https://example.test/game"

            def __init__(self):
                self.state = []
                self.scrolls = 0

            def evaluate(self, script):
                self.scrolls += 1
                self.state.append(f"lazy-{self.scrolls}")

            def wait_for_timeout(self, milliseconds):
                return None

            def locator(self, selector):
                if "[role=\"tab\"]" in selector:
                    return FakeLocator([
                        FakeControl(self, "Play-by-Play"),
                        FakeControl(self, "Box Score"),
                    ])
                if "details:not([open])" in selector:
                    return FakeLocator([FakeControl(self, "Drive Chart")])
                if "aria-expanded" in selector:
                    return FakeLocator([FakeControl(self, "Scoring Summary")])
                if selector == "button":
                    return FakeLocator([FakeControl(self, "Load More Plays")])
                return FakeLocator([])

            def content(self):
                return "<html><body>" + "|".join(self.state) + "</body></html>"

        page = FakePage()
        snapshots = _capture_interactive_page_documents(page)
        kinds = [item["kind"] for item in snapshots]
        labels = [item["interaction_label"] for item in snapshots]
        self.assertGreaterEqual(page.scrolls, 2)
        self.assertIn("main_document_lazy_load", kinds)
        self.assertIn("main_document_tab", kinds)
        self.assertIn("main_document_disclosure", kinds)
        self.assertIn("main_document_collapsible", kinds)
        self.assertIn("Play-by-Play", labels)
        self.assertIn("Box Score", labels)
        self.assertIn("Drive Chart", labels)
        self.assertIn("Scoring Summary", labels)
        self.assertIn("Load More Plays", labels)
        self.assertIn("main_document_load_more", kinds)
        self.assertTrue(all(item["url"] == page.url for item in snapshots))

        frame_snapshots = _capture_interactive_page_documents(
            page, kind_prefix="embedded_frame", wait_page=page,
            max_interactions=2,
        )
        self.assertTrue(frame_snapshots)
        self.assertTrue(all(
            item["kind"].startswith("embedded_frame_")
            for item in frame_snapshots
        ))
        self.assertEqual(
            sum(item["kind"] == "embedded_frame_tab" for item in frame_snapshots),
            2,
        )
        self.assertFalse(any(
            item["kind"] == "embedded_frame_disclosure"
            for item in frame_snapshots
        ))

    def test_website_fetcher_uses_rendered_page_to_recover_dynamic_rows(self):
        static_html = """
        <table>
          <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
          <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>QB rush for 4 yards</td></tr>
        </table>
        """
        rendered_html = """
        <table>
          <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
          <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>QB rush for 4 yards</td></tr>
          <tr><td>1</td><td>11:20</td><td>2</td><td>6</td><td>Pass incomplete</td></tr>
        </table>
        """
        response = Mock()
        response.text = static_html
        response.raise_for_status.return_value = None

        class FakePage:
            def goto(self, *args, **kwargs):
                return None

            def wait_for_load_state(self, *_args, **_kwargs):
                return None

            def wait_for_timeout(self, *_args):
                return None

            def content(self):
                return rendered_html

        class FakeBrowser:
            def new_page(self):
                return FakePage()

        class FakePlaywrightContext:
            def __enter__(self):
                return SimpleNamespace(
                    chromium=SimpleNamespace(
                        launch=lambda **_kwargs: FakeBrowser()
                    )
                )

            def __exit__(self, *_args):
                return False

        playwright_module = ModuleType("playwright")
        playwright_module.__path__ = []
        sync_api_module = ModuleType("playwright.sync_api")
        sync_api_module.sync_playwright = FakePlaywrightContext
        playwright_module.sync_api = sync_api_module

        with patch("play_by_play_import.requests.get", return_value=response):
            with patch.dict(
                "sys.modules",
                {
                    "playwright": playwright_module,
                    "playwright.sync_api": sync_api_module,
                },
            ):
                records = fetch_website_records("https://example.test/dynamic-pbp")

        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]["description"], "Pass incomplete")
        self.assertNotIn("extraction_warning", records[0])
        self.assertIn("Pass incomplete", records[0]["source_document_text"])

    def test_website_fetcher_reads_embedded_pre_sto_and_statbroadcast_iframes(self):
        parent_url = "https://school.example/football/stats"
        frame_html = """
        <html><body><table>
          <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
          <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>#12 J.Smith rush for 6 yards</td></tr>
          <tr><td>1</td><td>11:20</td><td>2</td><td>4</td><td>Pass incomplete</td></tr>
        </table></body></html>
        """

        for frame_url, provider_family, provider_kind in (
            (
                "https://prestolivestats.com/game/123",
                "prestosports",
                "website_platform",
            ),
            (
                "https://stats.statbroadcast.com/broadcast/?id=630919&vislive=school",
                "statbroadcast",
                "live_stats_feed",
            ),
        ):
            with self.subTest(provider=provider_family):
                parent_html = (
                    '<html><body><iframe src="' + frame_url
                    + '"></iframe></body></html>'
                )
                response = Mock()
                response.text = parent_html
                response.raise_for_status.return_value = None

                class FakeFrame:
                    def __init__(self, url):
                        self.url = url

                    def content(self):
                        return frame_html

                class FakePage:
                    def __init__(self):
                        self.url = parent_url
                        self.frames = [FakeFrame(frame_url)]

                    def goto(self, *_args, **_kwargs):
                        return None

                    def wait_for_load_state(self, *_args, **_kwargs):
                        return None

                    def wait_for_timeout(self, *_args):
                        return None

                    def content(self):
                        return parent_html

                class FakeBrowser:
                    def new_page(self):
                        return FakePage()

                class FakePlaywrightContext:
                    def __enter__(self):
                        return SimpleNamespace(
                            chromium=SimpleNamespace(
                                launch=lambda **_kwargs: FakeBrowser()
                            )
                        )

                    def __exit__(self, *_args):
                        return False

                playwright_module = ModuleType("playwright")
                playwright_module.__path__ = []
                sync_api_module = ModuleType("playwright.sync_api")
                sync_api_module.sync_playwright = FakePlaywrightContext
                playwright_module.sync_api = sync_api_module

                with patch("play_by_play_import.requests.get", return_value=response):
                    with patch.dict(
                        "sys.modules",
                        {
                            "playwright": playwright_module,
                            "playwright.sync_api": sync_api_module,
                        },
                    ):
                        records = fetch_website_records(parent_url)

                self.assertEqual(len(records), 2)
                self.assertEqual(
                    records[0]["description"], "#12 J.Smith rush for 6 yards"
                )
                self.assertEqual(records[0]["source_frame_url"], frame_url)
                self.assertEqual(records[0]["source_frame_kind"], "embedded_frame")
                self.assertIn(
                    "J.Smith rush for 6 yards",
                    records[0]["source_rendered_html"],
                )
                self.assertEqual(
                    records[0]["source_extraction_mode"],
                    "rendered_html_tables",
                )
                self.assertEqual(
                    records[0]["source_provider_family"], provider_family
                )
                self.assertEqual(
                    records[0]["source_provider_kind"], provider_kind
                )
                coverage = records[0]["source_coverage"]
                self.assertEqual(
                    coverage["source_extraction_mode"], "rendered_html_tables"
                )
                self.assertEqual(coverage["provider_family"], provider_family)
                self.assertEqual(coverage["frame_kind"], "embedded_frame")
                self.assertEqual(coverage["frame_url"], frame_url)
                self.assertEqual(coverage["parent_page_url"], parent_url)
                self.assertEqual(coverage["pbp_rows_extracted"], 2)
                self.assertTrue(coverage["source_retained"])

    def test_website_static_and_rendered_rows_merge_without_duplicates(self):
        static_records = [{
            "quarter": 1,
            "clock": "12:00",
            "down": 1,
            "distance": 10,
            "possession_team_name": "UAPB",
            "description": "QB rush for 4 yards",
            "source_sequence": "1",
            "source_document_text": "static page",
            "source_url": "https://school.example/football/stats",
        }]
        rendered_records = [{
            "quarter": 1,
            "clock": "12:00",
            "down": 1,
            "distance": 10,
            "possession_team_name": "UAPB",
            "description": "QB rush for 4 yards",
            "source_sequence": "1",
            "source_document_text": "rendered full page with complete source context",
            "source_url": "https://school.example/football/stats",
            "source_frame_url": "https://school.example/football/stats",
            "source_frame_kind": "main_document",
            "source_parent_page_url": "https://school.example/football/stats",
        }, {
            "quarter": 1,
            "clock": "11:20",
            "down": 2,
            "distance": 6,
            "possession_team_name": "UAPB",
            "description": "Pass incomplete",
            "source_sequence": "2",
            "source_document_text": "rendered full page with complete source context",
            "source_url": "https://school.example/football/stats",
            "source_frame_url": "https://school.example/football/stats",
            "source_frame_kind": "main_document",
            "source_parent_page_url": "https://school.example/football/stats",
        }]
        merged = _merge_website_record_sets(static_records, rendered_records)
        self.assertEqual(len(merged), 2)
        self.assertEqual(
            [record["description"] for record in merged],
            ["QB rush for 4 yards", "Pass incomplete"],
        )
        self.assertIn("rendered full page", merged[0]["source_document_text"])

    def test_website_merge_aggregates_coverage_across_page_and_frame_sources(self):
        page_url = "https://school.example/football/stats"
        unclassified = [{
            "table_index": 0,
            "table_id": "mystery",
            "heading": "Additional information",
            "row_count": 2,
            "column_count": 1,
            "headers": [],
            "sample_rows": [["Special event notes"]],
        }]
        common_event = {
            "quarter": 1,
            "clock": "12:00",
            "down": 1,
            "distance": 10,
            "description": "QB rush for 4 yards",
            "source_sequence": "1",
            "record_kind": "event",
        }
        static = {
            **common_event,
            "source_url": page_url,
            "source_coverage": {
                "source_url": page_url,
                "provider_family": "prestosports",
                "provider_label": "PrestoSports",
                "source_extraction_mode": "static_html_tables",
                "tables_discovered": 2,
                "tables_recognized": 1,
                "pbp_tables_recognized": 1,
                "pbp_rows_extracted": 1,
                "non_play_sections_extracted": 1,
                "unclassified_table_count": 1,
                "unclassified_tables": unclassified,
                "source_retained": True,
                "record_coverage_complete": True,
                "page_section_coverage_complete": False,
                "coverage_complete": False,
            },
        }
        rendered_main = {
            **common_event,
            "source_url": page_url,
            "source_frame_url": page_url,
            "source_frame_kind": "main_document",
            "source_parent_page_url": page_url,
            "source_coverage": {
                "source_url": page_url,
                "frame_url": page_url,
                "frame_kind": "main_document",
                "parent_page_url": page_url,
                "provider_family": "prestosports",
                "provider_label": "PrestoSports",
                "source_extraction_mode": "rendered_html_tables",
                "tables_discovered": 3,
                "tables_recognized": 2,
                "pbp_tables_recognized": 1,
                "pbp_rows_extracted": 1,
                "non_play_sections_extracted": 2,
                "unclassified_table_count": 1,
                "unclassified_tables": unclassified,
                "source_retained": True,
                "record_coverage_complete": True,
                "page_section_coverage_complete": False,
                "coverage_complete": False,
            },
        }
        embedded = {
            **common_event,
            "source_frame_url": "https://prestolivestats.com/game/123",
            "source_frame_kind": "embedded_frame",
            "source_url": "https://prestolivestats.com/game/123",
            "source_parent_page_url": page_url,
            "source_coverage": {
                "source_url": "https://prestolivestats.com/game/123",
                "frame_url": "https://prestolivestats.com/game/123",
                "frame_kind": "embedded_frame",
                "parent_page_url": page_url,
                "provider_family": "prestosports",
                "provider_label": "PrestoSports",
                "source_extraction_mode": "rendered_html_tables",
                "tables_discovered": 1,
                "tables_recognized": 1,
                "pbp_tables_recognized": 1,
                "pbp_rows_extracted": 1,
                "non_play_sections_extracted": 0,
                "unclassified_table_count": 0,
                "unclassified_tables": [],
                "source_retained": True,
                "record_coverage_complete": True,
                "page_section_coverage_complete": False,
                "coverage_complete": False,
            },
        }
        tab_capture = {
            **common_event,
            "source_url": page_url,
            "source_frame_url": page_url,
            "source_frame_kind": "main_document_tab",
            "source_parent_page_url": page_url,
            "source_interaction_label": "Box Score",
            "source_interaction_kind": "main_document_tab",
            "source_coverage": {
                "source_url": page_url,
                "frame_url": page_url,
                "frame_kind": "main_document",
                "parent_page_url": page_url,
                "interaction_kind": "main_document_tab",
                "interaction_label": "Box Score",
                "provider_family": "prestosports",
                "provider_label": "PrestoSports",
                "source_extraction_mode": "rendered_html_tables",
                "tables_discovered": 4,
                "tables_recognized": 3,
                "pbp_tables_recognized": 2,
                "pbp_rows_extracted": 1,
                "non_play_sections_extracted": 3,
                "unclassified_table_count": 2,
                "unclassified_tables": unclassified,
                "source_retained": True,
                "record_coverage_complete": True,
                "page_section_coverage_complete": False,
                "coverage_complete": False,
            },
        }
        merged = _merge_website_record_sets(
            [static], [rendered_main, tab_capture, embedded]
        )
        self.assertEqual(len(merged), 2)
        coverage = merged[0]["source_coverage"]
        self.assertEqual(coverage["provider_family"], "prestosports")
        self.assertEqual(coverage["source_extraction_mode"], "mixed")
        self.assertEqual(coverage["tables_discovered"], 8)
        self.assertEqual(coverage["tables_recognized"], 6)
        self.assertEqual(coverage["pbp_tables_recognized"], 4)
        self.assertEqual(coverage["pbp_rows_extracted"], 2)
        self.assertEqual(coverage["non_play_sections_extracted"], 5)
        self.assertEqual(coverage["unclassified_table_count"], 3)
        self.assertEqual(len(coverage["unclassified_tables"]), 2)
        self.assertEqual(len(coverage["source_documents"]), 2)
        self.assertEqual(len(coverage["source_frames"]), 2)
        self.assertIn(
            {"kind": "main_document_tab", "label": "Box Score"},
            coverage["source_documents"][0]["interaction_states"],
        )
        self.assertFalse(coverage["coverage_complete"])

    def test_interactive_iframe_snapshots_keep_frame_specific_origin(self):
        record = {
            "source_frame_url": "https://stats.example/frame/pbp",
            "source_frame_kind": "embedded_frame_tab",
            "source_parent_page_url": "https://school.example/game",
            "source_url": "https://stats.example/frame/pbp",
        }
        self.assertEqual(
            _website_record_origin(record),
            "frame:https://stats.example/frame/pbp",
        )

    def test_website_merge_collapses_cross_capture_copies_but_preserves_duplicate_source_rows(self):
        shared = {
            "quarter": 1,
            "clock": "10:15",
            "down": 2,
            "distance": 6,
            "possession_team_name": "UAB",
            "description": "Deuce Bailey rushes left for 4 yards",
            "source_sequence": "2",
            "source_table_index": 0,
            "source_document_text": "game book",
            "source_parent_page_url": "https://school.example/game",
        }
        static_copy = {
            **shared,
            "source_row_index": 2,
            "source_extraction_mode": "static_html_tables",
        }
        rendered_copy = {
            **shared,
            "source_row_index": 2,
            "source_extraction_mode": "rendered_html_tables",
        }
        genuine_duplicate_row = {
            **shared,
            "source_sequence": "3",
            "source_row_index": 3,
            "source_extraction_mode": "rendered_html_tables",
        }
        merged = _merge_website_record_sets(
            [static_copy], [rendered_copy, genuine_duplicate_row]
        )
        self.assertEqual(len(merged), 2)
        self.assertEqual(
            {record["source_row_index"] for record in merged},
            {2, 3},
        )

    def test_website_merge_retains_all_provenance_for_deduplicated_occurrences(self):
        shared = {
            "quarter": 1,
            "clock": "10:15",
            "down": 2,
            "distance": 6,
            "possession_team_name": "UAB",
            "description": "Deuce Bailey rushes left for 4 yards",
            "source_sequence": "2",
            "source_parent_page_url": "https://school.example/game",
        }
        static_copy = {
            **shared,
            "source_url": "https://school.example/game",
            "source_table_index": 0,
            "source_row_index": 2,
            "source_extraction_mode": "static_html_tables",
            "source_static_html": "<html>static</html>",
            "source_sections": [{
                "section_type": "team_statistics",
                "source_table_index": 2,
                "title": "Team Statistics",
                "rows": [{"values": ["First Downs", "12"]}],
            }],
            "source_table_inventory": [{
                "source_table_index": 2,
                "source_table_heading": "Team Statistics",
                "section_type": "team_statistics",
                "row_count": 1,
            }],
        }
        rendered_copy = {
            **shared,
            "source_url": "https://school.example/game",
            "source_table_index": 0,
            "source_row_index": 2,
            "source_extraction_mode": "rendered_html_tables",
            "source_rendered_html": "<html>rendered</html>",
            "source_sections": [{
                "section_type": "play_by_play",
                "source_table_index": 0,
                "title": "Play by Play",
                "rows": [{"values": ["Rush for 4 yards"]}],
            }],
            "source_table_inventory": [{
                "source_table_index": 0,
                "source_table_heading": "Play by Play",
                "section_type": "play_by_play",
                "row_count": 1,
            }],
            "source_coverage": {
                "interaction_kind": "main_document",
                "interaction_label": "initial rendered document",
            },
        }
        merged = _merge_website_record_sets([static_copy], [rendered_copy])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]["source_occurrences"]), 2)
        self.assertEqual(
            {item["source_extraction_mode"] for item in merged[0]["source_occurrences"]},
            {"static_html_tables", "rendered_html_tables"},
        )
        self.assertEqual(len(merged[0]["source_sections"]), 2)
        self.assertEqual(len(merged[0]["source_table_inventory"]), 2)
        self.assertEqual(merged[0]["source_static_html"], "<html>static</html>")
        self.assertEqual(merged[0]["source_rendered_html"], "<html>rendered</html>")

    def test_event_source_locator_carries_all_merged_occurrences(self):
        occurrences = [
            {
                "source_url": "https://school.example/game",
                "interaction_kind": "main_document_tab",
                "interaction_label": "Play by Play",
                "source_table_index": 0,
                "source_row_index": 2,
            },
            {
                "source_url": "https://school.example/game",
                "interaction_kind": "main_document_tab",
                "interaction_label": "Scoring Summary",
                "source_table_index": 1,
                "source_row_index": 4,
            },
        ]
        locator = _source_locator({
            "source_sequence": "2",
            "source_occurrences": occurrences,
        })
        self.assertEqual(locator["source_occurrences"], occurrences)

    def test_source_archive_retains_distinct_interactive_sections_and_representations(self):
        base_section = {
            "section_type": "team_statistics",
            "source_table_index": 1,
            "title": "Team Statistics",
            "headers": ["Statistic", "UAB"],
            "rows": [{"values": ["First Downs", "12"]}],
        }
        tab_section = {
            "section_type": "scoring_summary",
            "source_table_index": 2,
            "title": "Scoring Summary",
            "headers": ["Quarter", "Team", "Score"],
            "rows": [{"values": ["1", "UAB", "7"]}],
        }
        base_table = {
            "source_table_index": 1,
            "source_table_heading": "Team Statistics",
            "section_type": "team_statistics",
            "row_count": 1,
        }
        tab_table = {
            "source_table_index": 2,
            "source_table_heading": "Scoring Summary",
            "section_type": "scoring_summary",
            "row_count": 1,
        }
        records = [
            {
                "source_rendered_html": "<html>base DOM</html>",
                "source_static_html": "<html>static DOM</html>",
                "source_sections": [base_section],
                "source_table_inventory": [base_table],
                "source_coverage": {"interaction_kind": "main_document"},
            },
            {
                "source_rendered_html": "<html>scoring tab</html>",
                "source_sections": [tab_section],
                "source_table_inventory": [tab_table],
                "source_coverage": {
                    "interaction_kind": "main_document_tab",
                    "interaction_label": "Scoring Summary",
                },
            },
        ]
        raw, digest, metadata = _prepare_source_document(records, "website")
        self.assertTrue(raw)
        self.assertTrue(digest)
        representations = json.loads(raw)
        self.assertEqual(
            set(representations["source_rendered_html"]),
            {"<html>base DOM</html>", "<html>scoring tab</html>"},
        )
        self.assertEqual(
            representations["source_static_html"],
            "<html>static DOM</html>",
        )
        archived_sections = json.loads(representations["extracted_sections"])
        archived_tables = json.loads(representations["table_inventory"])
        self.assertEqual(len(archived_sections), 2)
        self.assertEqual(len(archived_tables), 2)
        self.assertEqual(
            {item["source_interaction_kind"] for item in archived_sections},
            {"main_document", "main_document_tab"},
        )
        self.assertEqual(metadata["capture_method"], "document_level_extraction_snapshot")

    def test_interactive_table_coverage_deduplicates_shared_inventory_across_tabs(self):
        page_url = "https://school.example/game"
        play_table = {
            "source_table_index": 0,
            "source_table_id": "play-by-play",
            "source_table_heading": "Play by Play",
            "section_type": "play_by_play",
            "row_count": 10,
            "header_detected": True,
            "classification_status": "classified",
            "extraction_status": "play_rows_extracted",
            "extracted_row_count": 10,
        }
        stats_table = {
            "source_table_index": 1,
            "source_table_id": "team-stats",
            "source_table_heading": "Team Statistics",
            "section_type": "team_statistics",
            "row_count": 5,
            "header_detected": True,
            "classification_status": "classified",
            "extraction_status": "structured_section_extracted",
            "extracted_row_count": 5,
        }
        unknown_table = {
            "source_table_index": 2,
            "source_table_id": "extra",
            "source_table_heading": "Additional Information",
            "section_type": "unknown",
            "row_count": 2,
            "header_detected": True,
            "classification_status": "unclassified",
            "extraction_status": "unclassified_rows_extracted",
            "extracted_row_count": 2,
            "unclassified_headers": ["Notes"],
            "unclassified_sample_rows": [["Special teams note"]],
        }
        base = {
            "source_url": page_url,
            "source_frame_url": page_url,
            "source_frame_kind": "main_document",
            "source_parent_page_url": page_url,
            "source_table_inventory": [play_table, stats_table],
            "source_coverage": {
                "source_url": page_url,
                "frame_url": page_url,
                "frame_kind": "main_document",
                "parent_page_url": page_url,
                "tables_discovered": 2,
                "tables_recognized": 2,
                "pbp_tables_recognized": 1,
                "table_coverage": {
                    "tables_discovered": 2,
                    "tables_structurally_recognized": 2,
                    "tables_classified": 2,
                    "pbp_tables_identified": 1,
                    "tables_with_extracted_rows": 2,
                    "tables_unclassified": 0,
                    "by_extraction_status": {
                        "play_rows_extracted": 1,
                        "structured_section_extracted": 1,
                    },
                },
            },
        }
        tab = {
            **base,
            "source_table_inventory": [
                {**play_table, "row_count": 12, "extracted_row_count": 12},
                stats_table,
                unknown_table,
            ],
            "source_coverage": {
                **base["source_coverage"],
                "interaction_kind": "main_document_tab",
                "interaction_label": "More Stats",
                "tables_discovered": 3,
                "tables_recognized": 2,
                "unclassified_table_count": 1,
                "table_coverage": {
                    "tables_discovered": 3,
                    "tables_structurally_recognized": 3,
                    "tables_classified": 2,
                    "pbp_tables_identified": 1,
                    "tables_with_extracted_rows": 3,
                    "tables_unclassified": 1,
                    "by_extraction_status": {
                        "play_rows_extracted": 1,
                        "structured_section_extracted": 1,
                        "unclassified_rows_extracted": 1,
                    },
                },
            },
        }
        coverage = _aggregate_website_source_coverage(
            [base, tab],
            [
                {"record_kind": "event", "source_extraction_method": "html_table"},
                {"record_kind": "event", "source_extraction_method": "html_table"},
            ],
        )
        self.assertEqual(coverage["tables_discovered"], 3)
        self.assertEqual(coverage["table_coverage"]["tables_discovered"], 3)
        self.assertEqual(coverage["tables_recognized"], 2)
        self.assertEqual(coverage["pbp_tables_recognized"], 1)
        self.assertEqual(coverage["unclassified_table_count"], 1)
        self.assertEqual(len(coverage["unclassified_tables"]), 1)

    def test_website_merge_keeps_same_table_row_locator_separate_between_tabs(self):
        shared = {
            "quarter": 1,
            "clock": "10:15",
            "down": 2,
            "distance": 6,
            "possession_team_name": "UAB",
            "description": "Deuce Bailey rushes left for 4 yards",
            "source_table_index": 0,
            "source_row_index": 2,
            "source_parent_page_url": "https://school.example/game",
        }
        first_tab = {
            **shared,
            "source_coverage": {
                "interaction_kind": "main_document_tab",
                "interaction_label": "Play by Play",
            },
        }
        second_tab = {
            **shared,
            "source_coverage": {
                "interaction_kind": "main_document_tab",
                "interaction_label": "Scoring Summary",
            },
        }
        merged = _merge_website_record_sets([], [first_tab, second_tab])
        self.assertEqual(len(merged), 2)

    def test_website_merge_preserves_repeated_unlocated_event_wording(self):
        repeated = {
            "quarter": 1,
            "clock": "08:00",
            "down": 1,
            "distance": 10,
            "description": "Rush for 5 yards",
            "source_parent_page_url": "https://school.example/game",
        }
        merged = _merge_website_record_sets(
            [{**repeated, "source_extraction_mode": "static_html_text"}],
            [{**repeated, "source_extraction_mode": "rendered_html_text"}],
        )
        self.assertEqual(len(merged), 2)

    def test_website_merge_does_not_deduplicate_identical_rows_from_distinct_frames(self):
        shared = {
            "quarter": 1,
            "clock": "12:00",
            "down": 1,
            "distance": 10,
            "description": "QB rush for 4 yards",
            "source_sequence": "1",
            "source_table_index": 0,
            "source_row_index": 1,
            "source_document_text": "same-looking frame row",
            "source_parent_page_url": "https://school.example/football/stats",
            "source_frame_kind": "embedded_frame",
        }
        first = {
            **shared,
            "source_frame_url": "https://prestolivestats.com/game/one",
            "source_url": "https://prestolivestats.com/game/one",
        }
        second = {
            **shared,
            "source_frame_url": "https://stats.example.edu/game/two",
            "source_url": "https://stats.example.edu/game/two",
        }
        merged = _merge_website_record_sets([], [first, second])
        self.assertEqual(len(merged), 2)
        self.assertEqual(
            {record["source_frame_url"] for record in merged},
            {
                "https://prestolivestats.com/game/one",
                "https://stats.example.edu/game/two",
            },
        )

    def test_source_team_prefix_recognizes_uapb_and_golden_lions_aliases(self):
        teams = [{
            "id": 7,
            "name": "University of Arkansas at Pine Bluff",
            "abbreviation": "UAPB",
            "aliases": ["Golden Lions"],
        }, {
            "id": 8,
            "name": "Alcorn State",
            "abbreviation": "ALCN",
            "aliases": ["Braves"],
        }]
        self.assertEqual(
            _detect_source_team_prefix(
                "UAPB 1st and 10 at UAPB35 Q1 12:00 #21 T.Carter rush",
                teams,
            )["id"],
            7,
        )
        self.assertEqual(
            _detect_source_team_prefix(
                "Golden Lions: #21 T.Carter rush for 4 yards",
                teams,
            )["id"],
            7,
        )
        self.assertIsNone(
            _detect_source_team_prefix(
                "Rush to UAPB35 by #21 T.Carter",
                teams,
            )
        )

    def test_import_identity_reuses_full_name_and_initial_surname_variants(self):
        self.assertTrue(_source_names_compatible("T.Carter", "Thomas Carter"))
        self.assertTrue(_source_names_compatible("Thomas A. Carter", "T.Carter"))
        self.assertFalse(_source_names_compatible("T.Carter", "D.Williams"))

    def test_middle_initials_match_full_roster_identity_with_jersey(self):
        participants = [{
            "participation_id": 1,
            "player_id": 101,
            "team_id": 7,
            "jersey_number_snapshot": "22",
            "full_name": "Thomas Carter",
            "first_name": "Thomas",
            "last_name": "Carter",
            "team_name": "UAPB",
        }]
        candidates = _participant_candidates(
            "#22 Thomas A Carter rush middle for 6 yards",
            participants,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["match_status"], "matched")
        self.assertEqual(candidates[0]["player_id"], 101)

    def test_player_name_match_does_not_override_conflicting_roster_jersey(self):
        participants = [{
            "participation_id": 1,
            "player_id": 101,
            "team_id": 7,
            "jersey_number_snapshot": "22",
            "full_name": "Thomas Carter",
            "first_name": "Thomas",
            "last_name": "Carter",
            "team_name": "UAPB",
        }]
        candidates = _participant_candidates(
            "#21 Thomas Carter rush middle for 6 yards",
            participants,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["match_status"], "ambiguous")
        self.assertEqual(candidates[0]["player_id"], 101)
        self.assertIn("jersey number conflicts", candidates[0]["notes"])

    def test_full_player_names_with_three_tokens_are_extracted(self):
        participants = [{
            "participation_id": 1,
            "player_id": 101,
            "team_id": 7,
            "jersey_number_snapshot": "22",
            "full_name": "Thomas A Carter",
            "first_name": "Thomas",
            "last_name": "Carter",
            "team_name": "UAPB",
        }]
        candidates = _participant_candidates(
            "#22 Thomas A Carter rush middle for 6 yards",
            participants,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["source_player_name"], "Thomas A Carter")
        self.assertEqual(candidates[0]["player_id"], 101)
        self.assertEqual(candidates[0]["match_status"], "matched")

    def test_player_mentions_support_multiple_roles_and_return_yards(self):
        description = (
            "#21 T.Carter rush middle for 1 yard gain to AMU02 "
            "fumbled by #21 T.Carter at AMU02 forced by #54 D.Williams "
            "recovered by AMU #53 J.Robinson at AMU02 "
            "#53 J.Robinson return 61 yards to PVU37 "
            "lateral to #13 P.Clendenin"
        )
        participants = [
            {
                "participation_id": 1, "player_id": 101, "team_id": 1,
                "jersey_number_snapshot": "21", "full_name": "Thomas Carter",
                "first_name": "Thomas", "last_name": "Carter", "team_name": "PVU",
            },
            {
                "participation_id": 2, "player_id": 102, "team_id": 2,
                "jersey_number_snapshot": "54", "full_name": "Daniel Williams",
                "first_name": "Daniel", "last_name": "Williams", "team_name": "AMU",
            },
            {
                "participation_id": 3, "player_id": 103, "team_id": 2,
                "jersey_number_snapshot": "53", "full_name": "John Robinson",
                "first_name": "John", "last_name": "Robinson", "team_name": "AMU",
            },
            {
                "participation_id": 4, "player_id": 104, "team_id": 2,
                "jersey_number_snapshot": "13", "full_name": "Paul Clendenin",
                "first_name": "Paul", "last_name": "Clendenin", "team_name": "AMU",
            },
        ]
        candidates = _participant_candidates(description, participants)
        roles = {(c["source_jersey_number"], c["role_guess"]) for c in candidates}
        self.assertIn(("21", "ball_carrier"), roles)
        self.assertIn(("54", "forced_fumble"), roles)
        self.assertIn(("53", "fumble_recovery"), roles)
        self.assertIn(("53", "defensive_returner"), roles)
        recovery_candidate = next(
            item for item in candidates
            if item["source_jersey_number"] == "53"
            and item["role_guess"] == "fumble_recovery"
        )
        self.assertEqual(recovery_candidate["team_reference"], "AMU")
        self.assertIn(("13", "lateral_receiver"), roles)

        returner = next(
            c for c in candidates
            if c["source_jersey_number"] == "53"
            and c["role_guess"] == "defensive_returner"
        )
        self.assertEqual(returner["participant_yards"], "61")
        credits = _stat_values_for_participant(
            {
                "event_type": EVENT_SCRIMMAGE,
                "description": description,
                "yards_gained": returner["participant_yards"],
                "result": "fumble",
            },
            "defensive_returner",
        )
        self.assertEqual(
            credits["fumble_recovery_advancement_yards"], 61
        )
        defensive_credits = _stat_values_for_participant(
            {
                "event_type": EVENT_SCRIMMAGE,
                "description": description,
                "yards_gained": returner["participant_yards"],
                "result": "fumble",
            },
            "defensive_returner",
            side_of_ball="defense",
        )
        self.assertEqual(defensive_credits["fumble_return_yards"], 61)

    def test_defensive_return_touchdown_does_not_require_yardage(self):
        credits = _stat_values_for_participant(
            {
                "event_type": EVENT_SCRIMMAGE,
                "description": "Fumble recovered and returned for a touchdown",
                "result": "touchdown",
            },
            "defensive_returner",
            side_of_ball="defense",
        )
        self.assertEqual(credits["defensive_touchdowns"], 1)
        self.assertNotIn("fumble_return_yards", credits)

    def test_interception_returner_receives_both_stat_roles(self):
        description = (
            "#7 J.Smith pass intercepted by #12 D.Williams "
            "return 40 yards to PVU45"
        )
        participants = [
            {
                "participation_id": 12, "player_id": 112, "team_id": 2,
                "jersey_number_snapshot": "12", "full_name": "Daniel Williams",
                "first_name": "Daniel", "last_name": "Williams", "team_name": "AMU",
            },
        ]
        candidates = _participant_candidates(description, participants)
        roles = {candidate["role_guess"] for candidate in candidates}
        self.assertIn("interceptor", roles)
        self.assertIn("defensive_returner", roles)
        interception = _stat_values_for_participant(
            {"event_type": EVENT_SCRIMMAGE, "description": description},
            "interceptor",
        )
        return_credits = _stat_values_for_participant(
            {
                "event_type": EVENT_SCRIMMAGE,
                "description": description,
                "yards_gained": 40,
            },
            "defensive_returner",
        )
        self.assertEqual(interception["interceptions"], 1)
        self.assertEqual(return_credits["interception_return_yards"], 40)
        self.assertNotIn("fumble_return_yards", return_credits)

    def test_standard_pass_complete_to_identifies_receiver(self):
        description = (
            "#7 J.Smith pass complete to #21 A.Brown for 12 yards"
        )
        participants = [
            {
                "participation_id": 7, "player_id": 107, "team_id": 1,
                "jersey_number_snapshot": "7", "full_name": "John Smith",
                "first_name": "John", "last_name": "Smith", "team_name": "PVU",
            },
            {
                "participation_id": 21, "player_id": 121, "team_id": 1,
                "jersey_number_snapshot": "21", "full_name": "Aaron Brown",
                "first_name": "Aaron", "last_name": "Brown", "team_name": "PVU",
            },
        ]
        candidates = _participant_candidates(description, participants)
        passer = next(c for c in candidates if c["source_jersey_number"] == "7")
        receiver = next(c for c in candidates if c["source_jersey_number"] == "21")
        self.assertEqual(passer["role_guess"], "passer")
        self.assertEqual(receiver["role_guess"], "receiver")
        self.assertEqual(receiver["participant_yards"], "12")
        credits = _stat_values_for_participant(
            {
                "event_type": EVENT_SCRIMMAGE,
                "description": description,
                "yards_gained": 12,
                "result": "complete",
            },
            receiver["role_guess"],
        )
        self.assertEqual(credits["targets"], 1)
        self.assertEqual(credits["receptions"], 1)
        self.assertEqual(credits["receiving_yards"], 12)

    def test_incomplete_pass_preserves_intended_receiver_as_target(self):
        actions = _extract_action_sequence(
            "#7 J.Smith pass incomplete intended for #21 A.Brown"
        )
        targets = [
            item for item in actions
            if item.get("participant_role") == "target"
        ]
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["source_player_name"], "A.Brown")
        self.assertEqual(targets[0]["action_type"], "intended_target")
        self.assertEqual(targets[0]["role_confidence"], "explicit")

    def test_ambiguous_incomplete_pass_targets_remain_ambiguous(self):
        actions = _extract_action_sequence(
            "#7 J.Smith pass incomplete intended for "
            "#21 A.Brown or #11 C.Green"
        )
        targets = [
            item for item in actions
            if item.get("participant_role") == "target"
        ]
        self.assertEqual(
            {item["source_player_name"] for item in targets},
            {"A.Brown", "C.Green"},
        )
        self.assertTrue(all(item["role_confidence"] == "ambiguous" for item in targets))
        self.assertEqual(len({item["ambiguity_group_id"] for item in targets}), 1)

    def test_completed_pass_can_represent_receiver_and_post_catch_carrier(self):
        actions = _extract_action_sequence(
            "#7 J.Smith pass complete to #21 A.Brown "
            "and runs after the catch for 8 yards"
        )
        brown_actions = [
            item for item in actions
            if item.get("source_player_name") == "A.Brown"
        ]
        self.assertIn("receiver", {item["participant_role"] for item in brown_actions})
        carrier = next(
            item for item in brown_actions
            if item["action_type"] == "post_catch_advance"
        )
        self.assertEqual(carrier["participant_role"], "ball_carrier")
        self.assertIsNone(carrier["yards"])
        self.assertEqual(
            _stat_values_for_participant(
                {
                    "event_type": EVENT_SCRIMMAGE,
                    "description": "#7 J.Smith pass complete to #21 A.Brown and runs after the catch for 8 yards",
                    "yards_gained": 8,
                    "participant_action_type": "post_catch_advance",
                },
                "ball_carrier",
            ),
            {},
            "Post-catch action must not be credited as a rushing attempt or rushing yards.",
        )

    def test_combined_description_is_flagged_for_human_review(self):
        events = normalize_events([{
            "description": (
                "1st and 10 Q1 12:00 rush for 4 yards; "
                "2nd and 6 Q1 11:30 pass for 9 yards"
            )
        }])
        plan = build_reconciliation_plan(events, [])
        self.assertEqual(plan["proposals"][0]["proposed_action"], "split")
        self.assertEqual(
            plan["proposals"][0]["conflict_type"],
            "combined_play_suspected",
        )


    def test_full_clipboard_source_has_auditable_line_coverage(self):
        source = (
            "Play by Play\n"
            "1st and 10 at PVU35 Q1 12:00 #21 T.Carter rush middle\n"
            "for 1 yard gain to AMU02 fumbled by #21 T.Carter\n"
            "at AMU02 forced by #54 D.Williams recovered by AMU #53 J.Robinson\n"
            "#53 J.Robinson return 61 yards to PVU37 lateral to #13 P.Clendenin\n"
            "2nd and 9 at PVU38 Q1 11:15 #10 J.Smith pass incomplete\n"
            "Team timeout\n"
            "Officials conference - ruling confirmed\n"
        )
        report = parse_clipboard_text_with_report(source)
        records = report["records"]
        wrapped_records = parse_clipboard_text(source)

        self.assertTrue(report["coverage_complete"])
        self.assertTrue(all(record["source_document_text"] == source for record in records))
        self.assertEqual(report["source_line_count"], 8)
        self.assertEqual(report["covered_line_count"], 8)
        self.assertEqual(len(records), 4)
        self.assertIn("lateral to #13 P.Clendenin", records[0]["description"])
        self.assertEqual(records[0]["source_line_start"], 2)
        self.assertEqual(records[0]["source_line_end"], 5)
        self.assertEqual(records[1]["down"], "2")
        self.assertEqual(records[2]["record_kind"], "event")
        self.assertIn("Officials conference", records[3]["description"])
        self.assertIn("Officials conference", records[3]["source_text"])
        self.assertTrue(wrapped_records[0]["source_coverage"]["coverage_complete"])
        self.assertEqual(wrapped_records[0]["source_coverage"]["covered_line_count"], 8)

    def test_unknown_source_line_is_preserved_as_its_own_record(self):
        records = parse_clipboard_text(
            "1st and 10 at PVU35 Q1 12:00 QB rush for 4 yards\n"
            "Provider note: possession data unavailable"
        )
        self.assertEqual(len(records), 2)
        self.assertIn("Provider note", records[1]["description"])
        self.assertEqual(records[1]["extraction_status"], "extracted")

    def test_html_parser_extracts_multiple_play_tables_and_retains_document(self):
        html = """
        <html><body>
          <h1>Game Play by Play</h1>
          <table>
            <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
            <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>QB rush for 4 yards</td></tr>
          </table>
          <table>
            <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
            <tr><td>2</td><td>08:15</td><td>2</td><td>6</td><td>Pass incomplete</td></tr>
          </table>
        </body></html>
        """
        report = parse_website_html_with_report(html)
        self.assertEqual(len(report["records"]), 2)
        self.assertEqual(report["records"][0]["quarter"], "1")
        self.assertEqual(report["records"][1]["quarter"], "2")
        self.assertTrue(all(
            "Game Play by Play" in record["source_document_text"]
            for record in report["records"]
        ))
        wrapped = parse_website_html(html)
        self.assertTrue(wrapped[0]["source_coverage"]["source_retained"])
        # Both recognized PBP tables were fully extracted; this does not
        # imply that every other page section was understood.
        self.assertTrue(wrapped[0]["source_coverage"]["record_coverage_complete"])
        self.assertFalse(wrapped[0]["source_coverage"]["page_section_coverage_complete"])

    def test_pdf_parser_reads_every_text_page_and_keeps_page_provenance(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("PyMuPDF is not installed")
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "multi-page-pbp.pdf"
            document = fitz.open()
            for page_text in (
                "1st and 10 at PVU35 Q1 12:00 QB rush for 4 yards",
                "Box Score",
                "TEAM STATISTICS\nFirst Downs 18\nTotal Offense 342",
                "2nd and 6 at PVU39 Q1 11:20 QB pass complete for 8 yards",
            ):
                page = document.new_page()
                page.insert_text((72, 72), page_text)
            document.save(path)
            document.close()

            records = parse_pdf_file(path)
            original_pdf_bytes = path.read_bytes()

        archived_pdf, _pdf_digest, pdf_metadata = _prepare_source_document(
            records, "pdf", supplied_content=original_pdf_bytes
        )
        self.assertEqual(archived_pdf, original_pdf_bytes)
        self.assertEqual(pdf_metadata["section_index"], records[0]["source_pdf_page_sections"])
        self.assertEqual(len(records), 4)
        self.assertEqual([record["source_page"] for record in records], [1, 2, 3, 4])
        self.assertIn("QB rush", records[0]["source_page_text"])
        self.assertEqual(records[1]["event_type"], "unknown")
        self.assertEqual(records[1]["record_kind"], "source_page_context")
        self.assertIn("Box Score", records[1]["source_page_text"])
        self.assertEqual(records[2]["record_kind"], "source_page_context")
        self.assertEqual(records[2]["source_section_type"], "team_statistics")
        self.assertIn("Total Offense 342", records[2]["source_page_text"])
        self.assertIn("QB pass", records[3]["source_page_text"])
        self.assertEqual(records[0]["source_extraction_mode"], "pdf_text")
        self.assertEqual(records[0]["source_document_page_count"], 4)
        self.assertEqual(records[0]["source_pages_without_records"], [2, 3])
        self.assertTrue(records[0]["source_coverage"]["coverage_complete"])
        self.assertEqual(records[0]["source_coverage"]["page_count"], 4)
        self.assertIn("Box Score", records[0]["source_document_text"])
        self.assertEqual(
            records[0]["source_pdf_page_sections"],
            [
                {"source_page": 1, "section_type": "play_by_play", "stat_group": None, "record_kind": "event"},
                {"source_page": 2, "section_type": "unknown", "stat_group": None, "record_kind": "source_page_context"},
                {"source_page": 3, "section_type": "team_statistics", "stat_group": None, "record_kind": "source_page_context"},
                {"source_page": 4, "section_type": "play_by_play", "stat_group": None, "record_kind": "event"},
            ],
        )

    def test_pdf_parser_preserves_readable_pages_and_reports_unreadable_pages(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("PyMuPDF is not installed")
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "partially-scanned-pbp.pdf"
            document = fitz.open()
            document.new_page()
            page = document.new_page()
            page.insert_text((72, 72), "1st and 10 Q1 12:00 QB rush for 4 yards")
            document.save(path)
            pdf_bytes = path.read_bytes()
            document.close()

            file_records = parse_pdf_file(path)
            byte_records = parse_pdf_bytes(pdf_bytes)

        for records in (file_records, byte_records):
            self.assertTrue(records)
            coverage = records[0]["source_coverage"]
            self.assertEqual(coverage["unreadable_pages"], [1])
            self.assertTrue(coverage["partial_extraction"])
            self.assertFalse(coverage["coverage_complete"])
            self.assertTrue(coverage["extraction_warnings"])
            self.assertTrue(any(record.get("source_page") == 2 for record in records))
            self.assertIn("QB rush", records[0]["source_document_text"])



    def test_pdf_parser_uses_ocr_for_image_only_pages(self):
        class FakePixmap:
            def tobytes(self, _format):
                return b"fake-png"

        class FakePage:
            def get_text(self, _kind):
                return ""

            def get_pixmap(self, **_kwargs):
                return FakePixmap()

        class FakeDocument:
            def __iter__(self):
                return iter([FakePage()])

            def close(self):
                return None

        fitz_module = ModuleType("fitz")
        fitz_module.open = lambda _path: FakeDocument()
        fitz_module.Matrix = lambda *_args: object()

        pytesseract_module = ModuleType("pytesseract")
        pytesseract_module.image_to_string = lambda _image: (
            "1st and 10 at UAPB35 Q1 12:00 #21 T.Carter rush for 5 yards"
        )

        pil_module = ModuleType("PIL")
        pil_module.__path__ = []
        image_module = ModuleType("PIL.Image")
        image_module.open = lambda _stream: object()
        pil_module.Image = image_module

        with tempfile.NamedTemporaryFile(suffix=".pdf") as pdf_file:
            with patch.dict(
                "sys.modules",
                {
                    "fitz": fitz_module,
                    "pytesseract": pytesseract_module,
                    "PIL": pil_module,
                    "PIL.Image": image_module,
                },
            ):
                records = parse_pdf_file(pdf_file.name)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source_extraction_mode"], "pdf_ocr")
        self.assertEqual(records[0]["source_page"], 1)
        self.assertIn("T.Carter", records[0]["source_document_text"])

    def test_pdf_parser_ocr_supplements_sparse_selectable_text(self):
        class FakePixmap:
            def tobytes(self, _format):
                return b"fake-png"

        class FakePage:
            def get_text(self, _kind):
                return "Game Book Header"

            def get_images(self, full=True):
                return [(1,)]

            def get_pixmap(self, **_kwargs):
                return FakePixmap()

        class FakeDocument:
            def __iter__(self):
                return iter([FakePage()])

            def close(self):
                return None

        fitz_module = ModuleType("fitz")
        fitz_module.open = lambda _path: FakeDocument()
        fitz_module.Matrix = lambda *_args: object()

        pytesseract_module = ModuleType("pytesseract")
        pytesseract_module.image_to_string = lambda _image: (
            "Game Book Header\n"
            "1st and 10 at UAPB35 Q1 12:00 #21 T.Carter rush for 5 yards"
        )

        pil_module = ModuleType("PIL")
        pil_module.__path__ = []
        image_module = ModuleType("PIL.Image")
        image_module.open = lambda _stream: object()
        pil_module.Image = image_module

        with tempfile.NamedTemporaryFile(suffix=".pdf") as pdf_file:
            with patch.dict(
                "sys.modules",
                {
                    "fitz": fitz_module,
                    "pytesseract": pytesseract_module,
                    "PIL": pil_module,
                    "PIL.Image": image_module,
                },
            ):
                records = parse_pdf_file(pdf_file.name)

        self.assertTrue(records)
        self.assertEqual(records[0]["source_extraction_mode"], "pdf_text_ocr_supplement")
        self.assertIn("Game Book Header", records[0]["source_document_text"])
        self.assertIn("T.Carter", records[0]["source_document_text"])
        diagnostic = records[0]["source_coverage"]["page_extraction_diagnostics"][0]
        self.assertTrue(diagnostic["ocr_attempted"])
        self.assertEqual(diagnostic["ocr_status"], "succeeded")
        self.assertGreater(diagnostic["ocr_added_line_count"], 0)
        self.assertEqual(diagnostic["selectable_text_status"], "present")
        self.assertEqual(records[0]["source_coverage"]["ocr_pages"], [1])
        self.assertEqual(records[0]["source_coverage"]["extraction_mode"], "pdf_text_and_ocr")


    def test_website_fetcher_preserves_network_json_endpoint_redirect_metadata(self):
        page_url = "https://school.example/game"
        endpoint_requested = "https://api.example.test/old-play-feed"
        endpoint_resolved = "https://api.example.test/game/play-by-play"
        json_body = json.dumps({
            "plays": [{
                "description": "QB rush for 4 yards",
                "quarter": 1,
                "clock": "12:00",
                "down": 1,
                "distance": 10,
            }]
        }).encode("utf-8")
        original_request = SimpleNamespace(
            url=endpoint_requested,
            redirected_from=None,
        )
        final_request = SimpleNamespace(
            url=endpoint_resolved,
            redirected_from=original_request,
        )
        json_response = SimpleNamespace(
            url=endpoint_resolved,
            status=200,
            headers={
                "content-type": "application/json",
                "etag": '"feed-42"',
            },
            request=final_request,
            body=lambda: json_body,
        )
        static_response = Mock()
        static_response.text = "<html><body><div id='app'></div></body></html>"
        static_response.content = static_response.text.encode("utf-8")
        static_response.url = page_url
        static_response.status_code = 200
        static_response.headers = {"Content-Type": "text/html"}
        static_response.raise_for_status.return_value = None

        class FakePage:
            url = page_url
            frames = []

            def on(self, event_name, callback):
                if event_name == "response":
                    self.response_callback = callback

            def goto(self, *_args, **_kwargs):
                self.response_callback(json_response)
                return SimpleNamespace(
                    url=page_url, status=200, headers={"content-type": "text/html"}
                )

            def wait_for_load_state(self, *_args, **_kwargs):
                return None

            def wait_for_timeout(self, *_args):
                return None

            def content(self):
                return "<html><body><div id='app'></div></body></html>"

        class FakeBrowser:
            def new_page(self):
                return FakePage()

        class FakePlaywrightContext:
            def __enter__(self):
                return SimpleNamespace(
                    chromium=SimpleNamespace(
                        launch=lambda **_kwargs: FakeBrowser()
                    )
                )

            def __exit__(self, *_args):
                return False

        playwright_module = ModuleType("playwright")
        playwright_module.__path__ = []
        sync_api_module = ModuleType("playwright.sync_api")
        sync_api_module.sync_playwright = FakePlaywrightContext
        playwright_module.sync_api = sync_api_module

        with patch("play_by_play_import.requests.get", return_value=static_response):
            with patch.dict(
                "sys.modules",
                {
                    "playwright": playwright_module,
                    "playwright.sync_api": sync_api_module,
                },
            ):
                records = fetch_website_records(page_url)

        json_records = [
            record for record in records
            if record.get("source_json_response_url") == endpoint_resolved
        ]
        self.assertTrue(json_records)
        self.assertTrue(any(
            record.get("source_extraction_method") == "network_json_endpoint"
            for record in json_records
        ))
        self.assertTrue(any(
            record.get("source_requested_url") == endpoint_requested
            for record in json_records
        ))
        self.assertTrue(any(
            record.get("source_resolved_url") == endpoint_resolved
            for record in json_records
        ))
        retrieval_sources = next(
            record["source_coverage"]["retrieval_sources"]
            for record in records
            if record.get("source_coverage", {}).get("retrieval_sources")
        )
        retrieval = next(
            item for item in retrieval_sources
            if item.get("response_kind") == "captured_json_endpoint"
        )
        self.assertEqual(retrieval["requested_url"], endpoint_requested)
        self.assertEqual(retrieval["resolved_url"], endpoint_resolved)
        self.assertTrue(retrieval["redirected"])
        self.assertEqual(retrieval["http_status"], 200)
        self.assertEqual(retrieval["response_headers"]["etag"], '"feed-42"')
        self.assertEqual(retrieval["parent_page_url"], page_url)

    def test_website_fetcher_preserves_redirect_and_http_response_metadata(self):
        html = """
        <table>
          <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
          <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>QB rush for 4 yards</td></tr>
        </table>
        """
        response = Mock()
        response.text = html
        response.content = html.encode("utf-8")
        response.url = "https://www.example.test/games/42/pbp"
        response.status_code = 200
        response.headers = {
            "Content-Type": "text/html; charset=utf-8",
            "ETag": '"game-42"',
            "Last-Modified": "Sun, 13 Dec 2026 12:00:00 GMT",
        }
        response.raise_for_status.return_value = None
        with patch("play_by_play_import.requests.get", return_value=response):
            with patch.dict("sys.modules", {"playwright": None}):
                records = fetch_website_records("https://example.test/old-pbp-url")
        self.assertTrue(records)
        metadata = records[0]["source_coverage"]["retrieval"]
        self.assertEqual(metadata["requested_url"], "https://example.test/old-pbp-url")
        self.assertEqual(metadata["resolved_url"], "https://www.example.test/games/42/pbp")
        self.assertTrue(metadata["redirected"])
        self.assertEqual(metadata["http_status"], 200)
        self.assertEqual(metadata["content_type"], "text/html; charset=utf-8")
        self.assertEqual(metadata["response_headers"]["etag"], '"game-42"')
        self.assertEqual(records[0]["source_resolved_url"], metadata["resolved_url"])

    def test_website_fetcher_returns_complete_static_play_table(self):
        html = """
        <table>
          <tr><th>Qtr</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
          <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>QB rush for 4 yards</td></tr>
          <tr><td>1</td><td>11:20</td><td>2</td><td>6</td><td>Pass incomplete</td></tr>
        </table>
        """
        response = Mock()
        response.text = html
        response.raise_for_status.return_value = None

        with patch("play_by_play_import.requests.get", return_value=response) as request:
            with patch.dict("sys.modules", {"playwright": None}):
                records = fetch_website_records("https://example.test/game/pbp")

        request.assert_called_once()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["description"], "QB rush for 4 yards")
        self.assertEqual(records[1]["description"], "Pass incomplete")
        self.assertIn("QB rush for 4 yards", records[0]["source_document_text"])
        self.assertEqual(records[0]["source_extraction_mode"], "static_html_fallback")
        self.assertIn("Playwright is not installed", records[0]["extraction_warning"])



    def test_blocked_kick_blocker_and_recovery_are_distinct_actions(self):
        description = (
            "Punt blocked by #44 J.Smith recovered by #21 T.Carter"
        )
        actions = _extract_action_sequence(description)
        self.assertEqual(
            [item["action_type"] for item in actions],
            ["blocked_kick", "blocked_kick_recovery"],
        )
        self.assertEqual(
            [item["participant_role"] for item in actions],
            ["kick_blocker", "kick_recovery"],
        )
        self.assertEqual(
            [item["side_of_ball"] for item in actions],
            ["defense", "special_teams"],
        )
        candidates = _participant_candidates(description, [])
        roles_by_player = {
            item["source_player_name"]: item["role_guess"]
            for item in candidates
        }
        self.assertEqual(roles_by_player["J.Smith"], "kick_blocker")
        self.assertEqual(roles_by_player["T.Carter"], "kick_recovery")

        unattributed = _extract_action_sequence(
            "Punt blocked by defense and recovered by offense"
        )
        self.assertEqual(
            [item["action_type"] for item in unattributed],
            ["blocked_kick", "blocked_kick_recovery"],
        )

        blocked_then_fumbled = (
            "Punt blocked by #44 J.Smith, recovered by #21 T.Carter, "
            "then fumbled by #21 T.Carter and recovered by #55 D.Williams"
        )
        compound_actions = _extract_action_sequence(blocked_then_fumbled)
        self.assertEqual(
            [item["action_type"] for item in compound_actions],
            [
                "blocked_kick", "blocked_kick_recovery",
                "fumble", "fumble_recovery",
            ],
        )
        compound_roles = {
            (item["source_player_name"], item["participant_role"])
            for item in compound_actions
            if item["source_player_name"]
        }
        self.assertIn(("J.Smith", "kick_blocker"), compound_roles)
        self.assertIn(("T.Carter", "ball_carrier"), compound_roles)
        self.assertIn(("D.Williams", "fumble_recovery"), compound_roles)

    def test_kickoff_and_punt_returns_use_specific_participant_roles(self):
        kickoff = (
            "Kickoff by #1 K.Kicker 65 yards to #21 T.Carter return 5 yards"
        )
        kickoff_actions = _extract_action_sequence(kickoff)
        self.assertEqual(
            [item["action_type"] for item in kickoff_actions],
            ["kickoff", "kick_return"],
        )
        self.assertEqual(
            [item["participant_role"] for item in kickoff_actions],
            ["kickoff_kicker", "kick_returner"],
        )

        punt = (
            "Punt by #1 P.Punter 45 yards to #21 T.Carter return 12 yards"
        )
        punt_actions = _extract_action_sequence(punt)
        self.assertEqual(
            [item["action_type"] for item in punt_actions],
            ["punt", "punt_return"],
        )
        self.assertEqual(
            [item["participant_role"] for item in punt_actions],
            ["punter", "punt_returner"],
        )

    def test_swac_multi_action_fumble_return_and_lateral_remain_one_play(self):
        description = (
            "No Huddle-Shotgun #21 T.Carter rush middle for 1 yard gain to the AMU02 "
            "fumbled by #21 T.Carter at AMU02 forced by #54 D.Williams "
            "recovered by AMU #53 J.Robinson at AMU02 #53 J.Robinson return "
            "61 yards to the PVU37 lateral to #13 P.Clendenin for 35 yards "
            "gain to the PVU02 (#19 D.McDaniel)"
        )
        actions = _extract_action_sequence(description)
        action_types = [item["action_type"] for item in actions]
        self.assertEqual(
            action_types,
            [
                "rush_or_ball_advance",
                "fumble",
                "forced_fumble",
                "fumble_recovery",
                "fumble_or_interception_return",
                "lateral",
                "lateral_reception",
                "tackle",
            ],
            [
                (item["action_type"], item["participant_reference"], item["participant_role"])
                for item in actions
            ],
        )
        self.assertEqual(actions[0]["yards"], 1)
        self.assertEqual(actions[4]["yards"], 61)
        self.assertIsNone(actions[5]["yards"])
        self.assertEqual(actions[6]["yards"], 35)
        self.assertEqual(actions[7]["participant_role"], "tackler")
        self.assertEqual(actions[7]["jersey_number"], "19")
        self.assertEqual(
            [item["action_sequence"] for item in actions],
            list(range(1, len(actions) + 1)),
        )

        candidates = _participant_candidates(description, [])
        roles_by_player = {}
        for item in candidates:
            roles_by_player.setdefault(item["source_player_name"], set()).add(
                item["role_guess"]
            )
        self.assertIn("ball_carrier", roles_by_player["T.Carter"])
        self.assertIn("forced_fumble", roles_by_player["D.Williams"])
        self.assertIn("fumble_recovery", roles_by_player["J.Robinson"])
        self.assertIn("defensive_returner", roles_by_player["J.Robinson"])
        self.assertIn("lateral_passer", roles_by_player["J.Robinson"])
        self.assertIn("lateral_receiver", roles_by_player["P.Clendenin"])
        self.assertNotIn("AMU", roles_by_player)
        self.assertNotIn("PVU", roles_by_player)
        lateral_receiver = next(
            item for item in candidates
            if item["source_player_name"] == "P.Clendenin"
            and item["role_guess"] == "lateral_receiver"
        )
        self.assertEqual(lateral_receiver["side_of_ball"], "unknown")
        self.assertIn("tackler", roles_by_player.get("D.McDaniel", set()))

    def test_multi_action_stat_credits_keep_lateral_advancement_separate(self):
        event = {
            "event_type": "scrimmage",
            "play_type": "run",
            "description": (
                "rush for 1 yard fumbled forced by recovered by return "
                "61 yards lateral to player for 35 yards gain"
            ),
            "yards_gained": 1,
        }
        rush = _stat_values_for_participant(event, "ball_carrier")
        recovery = _stat_values_for_participant(event, "fumble_recovery")
        return_event = dict(event, yards_gained=61)
        returned = _stat_values_for_participant(
            return_event, "defensive_returner", side_of_ball="defense"
        )
        lateral_event = dict(event, yards_gained=35)
        lateral = _stat_values_for_participant(lateral_event, "lateral_receiver")
        self.assertEqual(rush["rush_attempts"], 1)
        self.assertEqual(rush["rush_yards"], 1)
        self.assertEqual(rush["rush_fumbles"], 1)
        self.assertEqual(recovery["fumble_recoveries"], 1)
        self.assertEqual(returned["fumble_return_yards"], 61)
        self.assertEqual(lateral["lateral_advances"], 1)
        self.assertEqual(lateral["lateral_advancement_yards"], 35)
        self.assertNotIn("receptions", lateral)

    def test_team_alias_detection_resolves_uapb_and_golden_lions_to_one_team(self):
        self.assertEqual(normalize_team_name("U.A.P.B."), "uapb")
        self.assertEqual(
            normalize_team_name("University of Arkansas at Pine Bluff"),
            "universityofarkansasatpinebluff",
        )
        teams = [
            {
                "id": 2,
                "name": "University of Arkansas at Pine Bluff",
                "abbreviation": "UAPB",
                "aliases": ["Golden Lions"],
            },
            {
                "id": 4,
                "name": "Prairie View A&M",
                "abbreviation": "PVU",
                "aliases": ["Panthers"],
            },
        ]
        self.assertEqual(
            detect_team_mentions(
                "Golden Lions fumble return to PVU37",
                teams,
            ),
            [2, 4],
        )


    def test_html_table_records_retain_original_html_document(self):
        html = """
        <html><body>
          <h1>Game Notes</h1>
          <table>
            <tr><th>Quarter</th><th>Time</th><th>Down</th><th>Distance</th><th>Play</th></tr>
            <tr><td>1</td><td>12:00</td><td>1</td><td>10</td><td>#21 T.Carter rush for 5 yards</td></tr>
          </table>
          <p>Provider note: official statistics are subject to review.</p>
        </body></html>
        """
        report = parse_website_html_with_report(html)
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["records"][0]["source_html"], html)
        self.assertIn("Provider note", report["records"][0]["source_document_text"])


    def test_unnumbered_player_name_variants_use_existing_game_identities(self):
        participants = [
            {
                "participation_id": 101,
                "player_id": 11,
                "team_id": 2,
                "jersey_number_snapshot": "21",
                "full_name": "Thomas Carter",
                "first_name": "Thomas",
                "last_name": "Carter",
                "team_name": "UAPB",
            }
        ]
        for reference in ("T. Carter", "T.Carter", "Thomas Carter", "Carter"):
            candidates = _participant_candidates(
                f"{reference} rush middle for 5 yards",
                participants,
            )
            carrier = next(
                item for item in candidates if item["role_guess"] == "ball_carrier"
            )
            self.assertEqual(carrier["match_status"], "matched", reference)
            self.assertEqual(carrier["player_id"], 11, reference)
            self.assertIsNone(carrier["source_jersey_number"], reference)

        full_name_actions = _extract_action_sequence(
            "Thomas Carter rush middle for 4 yards"
        )
        self.assertEqual(full_name_actions[0]["source_player_name"], "Thomas Carter")
        self.assertEqual(full_name_actions[0]["action_type"], "rush_or_ball_advance")

    def test_duplicate_player_names_are_resolved_by_possession_team_context(self):
        participants = [
            {
                "participation_id": 101,
                "player_id": 11,
                "team_id": 2,
                "jersey_number_snapshot": "21",
                "full_name": "Thomas Carter",
                "first_name": "Thomas",
                "last_name": "Carter",
                "team_name": "UAPB",
            },
            {
                "participation_id": 202,
                "player_id": 22,
                "team_id": 4,
                "jersey_number_snapshot": "21",
                "full_name": "Thomas Carter",
                "first_name": "Thomas",
                "last_name": "Carter",
                "team_name": "Prairie View",
            },
        ]
        teams = [
            {"id": 2, "name": "UAPB"},
            {"id": 4, "name": "Prairie View"},
        ]
        candidates = _participant_candidates(
            "T. Carter rush middle for 5 yards",
            participants,
        )
        carrier = next(
            item for item in candidates if item["role_guess"] == "ball_carrier"
        )
        self.assertEqual(carrier["match_status"], "ambiguous")
        _resolve_candidate_team_context(candidates, 2, teams)
        self.assertEqual(carrier["match_status"], "matched")
        self.assertEqual(carrier["player_id"], 11)
        self.assertEqual(carrier["team_id"], 2)

    def test_jersey_only_player_reference_requires_team_context(self):
        participants = [
            {
                "participation_id": 101,
                "player_id": 11,
                "team_id": 2,
                "jersey_number_snapshot": "21",
                "full_name": "Thomas Carter",
                "first_name": "Thomas",
                "last_name": "Carter",
                "team_name": "UAPB",
            },
            {
                "participation_id": 202,
                "player_id": 22,
                "team_id": 4,
                "jersey_number_snapshot": "21",
                "full_name": "Jordan Smith",
                "first_name": "Jordan",
                "last_name": "Smith",
                "team_name": "Prairie View",
            },
        ]
        teams = [
            {"id": 2, "name": "UAPB"},
            {"id": 4, "name": "Prairie View"},
        ]
        candidates = _participant_candidates("#21 rush middle", participants)
        carrier = next(
            item for item in candidates if item["role_guess"] == "ball_carrier"
        )
        self.assertEqual(carrier["match_status"], "ambiguous")
        self.assertIsNone(carrier["player_id"])
        _resolve_candidate_team_context(candidates, 2, teams)
        self.assertEqual(carrier["match_status"], "matched")
        self.assertEqual(carrier["player_id"], 11)
        self.assertEqual(carrier["team_id"], 2)

    def test_same_surname_is_not_treated_as_a_unique_player_reference(self):
        participants = [
            {
                "participation_id": 101,
                "player_id": 11,
                "team_id": 2,
                "jersey_number_snapshot": "21",
                "full_name": "Thomas Carter",
                "first_name": "Thomas",
                "last_name": "Carter",
                "team_name": "UAPB",
            },
            {
                "participation_id": 202,
                "player_id": 22,
                "team_id": 4,
                "jersey_number_snapshot": "22",
                "full_name": "Jordan Carter",
                "first_name": "Jordan",
                "last_name": "Carter",
                "team_name": "Prairie View",
            },
        ]
        candidates = _participant_candidates("Carter rush middle", participants)
        self.assertEqual(candidates, [])


    def test_player_identity_initial_and_full_name_variants_require_review(self):
        cases = [
            (
                "Thomas Carter",
                [(11, "T. Carter", "T", "Carter")],
            ),
            (
                "T. Carter",
                [(12, "Thomas Carter", "Thomas", "Carter")],
            ),
        ]
        for source_name, existing_rows in cases:
            cursor = _WeakIdentityCursor(existing_rows)
            result = resolve_player(
                cursor,
                organization_id=1,
                full_name=source_name,
                create_if_missing=True,
            )
            self.assertEqual(result["status"], "ambiguous", source_name)
            self.assertFalse(cursor.inserted_player, source_name)
            self.assertTrue(result["candidates"], source_name)

    def test_different_full_first_names_with_same_initial_are_not_auto_merged(self):
        cursor = _WeakIdentityCursor([(13, "Trey Carter", "Trey", "Carter")])
        result = resolve_player(
            cursor,
            organization_id=1,
            full_name="Thomas Carter",
            create_if_missing=False,
        )
        self.assertEqual(result["status"], "missing_name")
        self.assertFalse(cursor.inserted_player)


    def test_exact_initial_name_is_ambiguous_when_full_name_variant_also_exists(self):
        cursor = _WeakIdentityCursor(
            rows=[(22, "Thomas Carter", "Thomas", "Carter")],
            canonical_rows=[(11, "T. Carter", "T", "Carter", None)],
        )
        result = resolve_player(
            cursor,
            organization_id=1,
            full_name="T. Carter",
            create_if_missing=True,
        )
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(
            {item["player_id"] for item in result["candidates"]},
            {11, 22},
        )
        self.assertFalse(cursor.inserted_player)


    def test_uapb_school_and_nickname_aliases_normalize_consistently(self):
        self.assertEqual(
            normalize_team_name("UAPB"),
            "uapb",
        )
        self.assertEqual(
            normalize_team_name("Arkansas-Pine Bluff"),
            "arkansaspinebluff",
        )
        self.assertEqual(
            normalize_team_name("University of Arkansas-Pine Bluff"),
            "universityofarkansaspinebluff",
        )
        self.assertEqual(
            normalize_team_name("Golden Lions"),
            "goldenlions",
        )


    def test_known_team_nicknames_are_not_parsed_as_player_names(self):
        description = "Golden Lions rush middle for 5 yards"
        self.assertEqual(
            _participant_candidates(
                description, [], team_labels=["Golden Lions"]
            ),
            [],
        )
        self.assertEqual(
            _extract_action_sequence(
                description, team_labels=["Golden Lions"]
            ),
            [],
        )

    def test_action_persistence_keeps_swac_sequence_on_one_play(self):
        description = (
            "No Huddle-Shotgun #21 T.Carter rush middle for 1 yard gain to the AMU02 "
            "fumbled by #21 T.Carter at AMU02 forced by #54 D.Williams "
            "recovered by AMU #53 J.Robinson at AMU02 #53 J.Robinson return "
            "61 yards to the PVU37 lateral to #13 P.Clendenin for 35 yards "
            "gain to the PVU02 (#19 D.McDaniel)"
        )
        actions = _extract_action_sequence(description)
        candidates = [
            (1, "T.Carter", "21", "ball_carrier", "offense", "matched", 1.0, 11, 101, 1, None),
            (2, "D.Williams", "54", "forced_fumble", "defense", "matched", 1.0, 12, 102, 2, None),
            (3, "J.Robinson", "53", "fumble_recovery", "defense", "matched", 1.0, 13, 103, 2, None),
            (4, "J.Robinson", "53", "defensive_returner", "defense", "matched", 1.0, 13, 103, 2, None),
            (5, "J.Robinson", "53", "lateral_passer", "defense", "matched", 1.0, 13, 103, 2, None),
            (6, "P.Clendenin", "13", "lateral_receiver", "defense", "matched", 1.0, 14, 104, 2, None),
        ]

        class Cursor:
            def __init__(self):
                self.calls = []
                self.next_action_id = 1000
                self.rows = candidates
                self.last_query = ""

            def execute(self, query, params=None):
                self.last_query = query
                self.calls.append((query, params))

            def fetchall(self):
                return self.rows if "FROM play_by_play_participant_candidates" in self.last_query else self.rows

            def fetchone(self):
                self.next_action_id += 1
                return (self.next_action_id,)

        cursor = Cursor()
        persisted = _persist_play_action_sequence(
            cursor,
            organization_id=7,
            game_id=8,
            play_id=9,
            source_record_id=10,
            event={
                "possession_team_id": 1,
                "action_sequence": actions,
            },
        )
        action_inserts = [
            params for query, params in cursor.calls
            if "INSERT INTO play_actions" in query
        ]
        participant_inserts = [
            params for query, params in cursor.calls
            if "INSERT INTO play_action_participants" in query
        ]
        self.assertEqual(persisted, len(actions))
        self.assertEqual(len(action_inserts), len(actions))
        self.assertEqual(len(participant_inserts), len(actions))
        self.assertEqual({params[2] for params in action_inserts}, {9})
        self.assertEqual(
            [params[4] for params in action_inserts],
            list(range(1, len(actions) + 1)),
        )
        recovery = next(
            params for params in action_inserts
            if params[5] == "fumble_recovery"
        )
        self.assertEqual(recovery[10], 1)
        self.assertEqual(recovery[11], 2)
        self.assertEqual(recovery[12], "fumble_recovery")
        lateral_receiver = next(
            params for params in participant_inserts
            if params[9] == "P.Clendenin"
        )
        self.assertEqual(lateral_receiver[11], "lateral_receiver")



    def test_interception_and_return_are_separate_actions_with_possession_change(self):
        description = (
            "#12 Q.Brown pass intercepted by #22 D.Green "
            "return 14 yards to PVU40"
        )
        actions = _extract_action_sequence(description)
        self.assertEqual(
            [item["action_type"] for item in actions],
            ["pass", "interception", "fumble_or_interception_return"],
        )
        self.assertEqual(actions[1]["participant_role"], "interceptor")
        self.assertEqual(actions[2]["participant_role"], "defensive_returner")

        candidate = (
            1, "D.Green", "22", "interceptor", "defense",
            "matched", 1.0, 21, 202, 2, None,
        )

        class Cursor:
            def __init__(self):
                self.calls = []
                self.last_query = ""
                self.next_id = 2000

            def execute(self, query, params=None):
                self.last_query = query
                self.calls.append((query, params))

            def fetchall(self):
                return [candidate]

            def fetchone(self):
                self.next_id += 1
                return (self.next_id,)

        cursor = Cursor()
        _persist_play_action_sequence(
            cursor, 7, 8, 9, 10,
            {"possession_team_id": 1, "action_sequence": actions},
        )
        inserted = [
            params for query, params in cursor.calls
            if "INSERT INTO play_actions" in query
        ]
        interception = next(
            params for params in inserted if params[5] == "interception"
        )
        self.assertEqual(interception[10], 1)
        self.assertEqual(interception[11], 2)
        self.assertEqual(interception[12], "interception")




    def test_website_unknown_tables_preserve_all_rows_as_source_sections(self):
        html = """
        <table id="unmapped-game-table">
          <tr><th>Tempo Marker</th><th>Custom Adjustment</th></tr>
          <tr><td>Fast</td><td>42</td></tr>
          <tr><td>Slow</td><td>17</td></tr>
          <tr><td>Neutral</td><td>9</td></tr>
        </table>
        """
        sections, inventory = _extract_website_source_sections(
            BeautifulSoup(html, "html.parser")
        )
        self.assertEqual(len(inventory), 1)
        self.assertEqual(inventory[0]["section_type"], "unknown")
        self.assertEqual(len(sections), 1)
        section = sections[0]
        self.assertEqual(section["section_type"], "unknown")
        self.assertEqual(
            section["rows"],
            [
                {"source_row_index": 1, "values": ["Fast", "42"],
                 "source_field_values": {"Tempo Marker": "Fast", "Custom Adjustment": "42"}},
                {"source_row_index": 2, "values": ["Slow", "17"],
                 "source_field_values": {"Tempo Marker": "Slow", "Custom Adjustment": "17"}},
                {"source_row_index": 3, "values": ["Neutral", "9"],
                 "source_field_values": {"Tempo Marker": "Neutral", "Custom Adjustment": "9"}},
            ],
        )

    def test_website_and_pdf_tables_share_the_same_reconstruction_contract(self):
        headers = ["Player", "Att", "Yds"]
        values = [["Jordan Smith", "12", "84"], ["Alex Brown", "7", "31"]]
        html = (
            "<table><tr>" + "".join(f"<th>{value}</th>" for value in headers) + "</tr>"
            + "".join(
                "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>"
                for row in values
            )
            + "</table>"
        )
        website_sections, _inventory = _extract_website_source_sections(
            BeautifulSoup(html, "html.parser")
        )

        class FakeTable:
            bbox = (10, 20, 300, 120)

            def extract(self):
                return [headers, *values]

        class FakePage:
            def find_tables(self):
                return SimpleNamespace(tables=[FakeTable()])

            def get_text(self, kind):
                return []

        pdf_sections = _extract_pdf_source_sections(
            FakePage(), "Rushing", page_number=1
        )
        self.assertEqual(len(website_sections), 1)
        self.assertEqual(len(pdf_sections), 1)
        website_section, pdf_section = website_sections[0], pdf_sections[0]
        self.assertEqual(website_section["section_type"], "player_statistics")
        self.assertEqual(pdf_section["section_type"], "player_statistics")
        self.assertEqual(website_section["headers"], pdf_section["headers"])
        self.assertEqual(
            [row["values"] for row in website_section["rows"]],
            [row["values"] for row in pdf_section["rows"]],
        )

        website_document = build_game_source_document(
            [{"source_sections": website_sections}], [], source_kind="website"
        )
        pdf_document = build_game_source_document(
            [{"source_sections": pdf_sections}], [], source_kind="pdf"
        )
        project = lambda document: [
            (fact["source_label"], fact["source_value"], fact["destination_hint"])
            for fact in document["facts"]
        ]
        self.assertEqual(project(website_document), project(pdf_document))

    def test_pdf_tables_without_recognized_headers_are_preserved_unclassified(self):
        class FakeTable:
            bbox = (10, 20, 300, 120)

            def extract(self):
                return [
                    ["Metric Alpha", "Metric Beta"],
                    ["Unfamiliar value", "42"],
                    ["Second value", "17"],
                ]

        class FakePage:
            def find_tables(self):
                return SimpleNamespace(tables=[FakeTable()])

            def get_text(self, kind):
                return []

        sections = _extract_pdf_source_sections(
            FakePage(), "Game notes", page_number=4, table_index_start=12
        )
        self.assertEqual(len(sections), 1)
        section = sections[0]
        self.assertEqual(section["section_type"], "unknown")
        self.assertEqual(section["source_page"], 4)
        self.assertEqual(section["source_table_index"], 12)
        self.assertEqual(section["headers"], ["Column 1", "Column 2"])
        self.assertEqual(
            [row["values"] for row in section["rows"]],
            [
                ["Metric Alpha", "Metric Beta"],
                ["Unfamiliar value", "42"],
                ["Second value", "17"],
            ],
        )
        self.assertEqual(section["extraction_status"], "pdf_table_extracted_unclassified")



class PlayByPlayIntelligenceAdapterTests(unittest.TestCase):
    class FakeProvider:
        def __init__(self, canonical="clock", status="recognized"):
            self.canonical = canonical
            self.status = status
            self.interpret_calls = []
            self.candidate_calls = []

        def interpret_field(self, label, **kwargs):
            self.interpret_calls.append((label, kwargs))
            return {
                "status": self.status,
                "canonical_field": self.canonical if self.status == "recognized" else None,
                "confidence": 0.93,
                "explanation": "test evidence",
                "alternatives": [],
            }

        def submit_candidate(self, **kwargs):
            self.candidate_calls.append(kwargs)
            return {"result": "recorded"}

    def test_confirmed_pbp_mapping_is_applied_without_overwriting_existing_fields(self):
        from play_by_play_intelligence import apply_confirmed_pbp_field_mappings
        records = [
            {"source_field_values": {"Game Time": "12:34", "Drive Phase": "Opening"}, "clock": "10:00"},
            {"source_field_values": {"Game Time": "11:58", "Drive Phase": "Second"}},
        ]
        report = {"recognized_mappings": [{
            "source_label": "Game Time", "canonical_field": "clock", "confidence": 0.93,
        }, {
            "source_label": "Drive Phase", "canonical_field": "event_type", "confidence": 0.50,
        }]}
        applied = apply_confirmed_pbp_field_mappings(records, report)
        self.assertEqual(applied, 1)
        self.assertEqual(records[0]["clock"], "10:00")
        self.assertEqual(records[1]["clock"], "11:58")
        self.assertNotIn("source_field_values", records[0])
        self.assertEqual(report["applied_mapping_count"], 1)

    def test_pbp_field_interpretation_uses_dedicated_context_and_preserves_rows(self):
        records = [{"source_field_evidence": [{
            "source_label": "Game Time Display", "sample_values": ["12:34"],
            "nearby_headers": ["Quarter", "Down"],
        }]}]
        before = repr(records)
        provider = self.FakeProvider(canonical="clock")
        report = interpret_pbp_source_fields(
            records, source_type="clipboard", provider=provider,
            batch_id="00000000-0000-0000-0000-000000000001",
        )
        self.assertEqual(report["recognized_count"], 1)
        self.assertEqual(provider.interpret_calls[0][1]["context"], "college_football_pbp")
        self.assertEqual(provider.interpret_calls[0][1]["structural_context"]["source_kind"], "college_football_pbp")
        self.assertEqual(repr(records), before)
        self.assertEqual(provider.candidate_calls, [])

    def test_roster_only_canonical_field_is_sent_to_pbp_review_not_applied(self):
        records = [{"source_field_evidence": [{
            "source_label": "Ht.", "sample_values": ["6-2"],
        }]}]
        provider = self.FakeProvider(canonical="height")
        report = interpret_pbp_source_fields(
            records, source_type="website", source_url="https://example.edu/stats",
            provider=provider, batch_id="00000000-0000-0000-0000-000000000002",
        )
        self.assertEqual(report["recognized_count"], 0)
        self.assertEqual(report["review_count"], 1)
        self.assertEqual(provider.candidate_calls[0]["context"], "college_football_pbp")
        self.assertEqual(provider.candidate_calls[0]["source_domain"], "example.edu")

    def test_clipboard_unknown_fields_can_be_submitted_without_a_website_domain(self):
        records = [{"source_field_evidence": [{
            "source_label": "Drive Phase", "sample_values": ["Opening drive"],
        }]}]
        provider = self.FakeProvider(status="unrecognized")
        report = interpret_pbp_source_fields(
            records, source_type="clipboard", provider=provider,
            batch_id="00000000-0000-0000-0000-000000000003",
        )
        self.assertEqual(report["review_count"], 1)
        self.assertIsNone(provider.candidate_calls[0]["source_domain"])

    def test_intelligence_service_failure_does_not_stop_import_processing(self):
        class UnavailableProvider:
            def interpret_field(self, *_args, **_kwargs):
                raise RuntimeError("offline")
        report = interpret_pbp_source_fields(
            [{"source_field_evidence": [{"source_label": "Unrecognized Clock Field", "sample_values": ["12:34"]}]}],
            source_type="pdf", provider=UnavailableProvider(),
        )
        self.assertEqual(report["status"], "unavailable")
        self.assertIn("offline", report["errors"][0])




class PbpStatGroupInferenceTests(unittest.TestCase):
    def test_distinctive_player_table_headers_identify_stat_groups(self):
        from play_by_play_import import _infer_website_stat_group_from_headers

        cases = [
            (["Player", "Cmp", "Att", "YDS", "TD", "INT"], "passing"),
            (["Player", "Cmp", "Att", "YDS", "TD"], "passing"),
            (["Player", "Car", "YDS", "TD"], "rushing"),
            (["Player", "Rec", "Tgt", "YDS", "TD"], "receiving"),
            (["Player", "Rec", "YDS", "TD"], "receiving"),
            (["Player", "Solo", "Ast", "TFL", "Sacks"], "defense"),
            (["Player", "FGM", "FGA", "XPM", "XPA"], "kicking"),
            (["Player", "Punts", "YDS", "Net", "In20"], "punting"),
        ]
        for headers, expected in cases:
            with self.subTest(headers=headers):
                self.assertEqual(
                    _infer_website_stat_group_from_headers(headers),
                    expected,
                )

    def test_generic_player_headers_are_not_guessed_into_a_stat_group(self):
        from play_by_play_import import _infer_website_stat_group_from_headers

        self.assertIsNone(
            _infer_website_stat_group_from_headers(["Player", "YDS", "TD"])
        )
        self.assertIsNone(
            _infer_website_stat_group_from_headers(
                ["Player", "Cmp", "Att", "YDS", "TD", "INT"],
                section_type="team_statistics",
            )
        )


    def test_reviewed_stat_decision_sends_full_reuse_context(self):
        from roster_intelligence import ServiceIntelligenceProvider

        provider = ServiceIntelligenceProvider(organization_id="org-123")
        captured = {}

        def fake_request(method, endpoint, payload=None):
            captured.update({
                "method": method,
                "endpoint": endpoint,
                "payload": payload,
            })
            return {"result": "recorded", "stat_mapping_saved": True}

        provider._request_json = fake_request
        result = provider.decide_import_evidence(
            [101, 102],
            "map",
            selected_field="pass_yards",
            scope="website",
            context="college_football_pbp",
            stat_scope="player",
            stat_group="passing",
            provider_family="sidearm",
            extraction_mode="html_tables_sidearm",
            header_signature="team|player|cmp|att|yds|td|int",
        )
        self.assertTrue(result["stat_mapping_saved"])
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["endpoint"], "/v1/imports/evidence/decisions")
        self.assertEqual(captured["payload"]["organization_id"], "org-123")
        self.assertEqual(captured["payload"]["stat_scope"], "player")
        self.assertEqual(captured["payload"]["stat_group"], "passing")
        self.assertEqual(captured["payload"]["provider_family"], "sidearm")
        self.assertEqual(captured["payload"]["extraction_mode"], "html_tables_sidearm")
        self.assertEqual(
            captured["payload"]["header_signature"],
            "team|player|cmp|att|yds|td|int",
        )


class PbpOfflineFieldIntelligenceTests(unittest.TestCase):
    class OfflineProvider:
        def interpret_field(self, *_args, **_kwargs):
            raise RuntimeError("intelligence service is offline")

        def submit_candidate(self, **_kwargs):
            raise RuntimeError("intelligence service is offline")

    class RecognizingProvider:
        def __init__(self, canonical="yards_gained", confidence=0.99):
            self.canonical = canonical
            self.confidence = confidence
            self.candidates = []

        def interpret_field(self, *_args, **_kwargs):
            return {
                "status": "recognized",
                "canonical_field": self.canonical,
                "confidence": self.confidence,
                "explanation": "test mapping",
                "alternatives": [],
            }

        def submit_candidate(self, **kwargs):
            self.candidates.append(kwargs)
            return {"result": "recorded"}

    def test_common_pbp_headers_are_interpreted_offline_and_applied_safely(self):
        from play_by_play_intelligence import (
            interpret_pbp_source_fields,
            apply_confirmed_pbp_field_mappings,
        )
        records = [{
            "source_field_evidence": [
                {"source_label": "Ball On", "sample_values": ["OWN 20", "OPP 35"]},
                {"source_label": "Game Clock", "sample_values": ["12:34", "08:01"]},
                {"source_label": "Yards", "sample_values": ["5", "-2"]},
            ],
            "source_field_values": {
                "Ball On": "OWN 20", "Game Clock": "12:34", "Yards": "5",
            },
            "clock": "10:00",
        }]
        report = interpret_pbp_source_fields(
            records, source_type="website",
            source_url="https://athletics.example.edu/football/stats",
            provider=self.OfflineProvider(),
        )
        self.assertEqual(report["local_recognized_count"], 3)
        self.assertEqual(report["service_recognized_count"], 0)
        self.assertEqual(report["review_count"], 0)
        self.assertEqual(apply_confirmed_pbp_field_mappings(records, report), 2)
        self.assertEqual(records[0]["yardline"], "OWN 20")
        self.assertEqual(records[0]["yards_gained"], "5")
        self.assertEqual(records[0]["clock"], "10:00")

    def test_pbp_field_evidence_is_submitted_to_shared_review_workflow(self):
        from play_by_play_intelligence import interpret_pbp_source_fields

        class EvidenceProvider:
            def __init__(self):
                self.submitted = None

            def submit_import_evidence(self, batch_id, source_url, events):
                self.submitted = {
                    "batch_id": batch_id, "source_url": source_url, "events": events,
                }
                return {"count": len(events), "event_ids": list(range(101, 101 + len(events)))} 

            def interpret_field(self, *_args, **_kwargs):
                raise AssertionError("A local Qtr rule should not need remote interpretation.")

        provider = EvidenceProvider()
        report = interpret_pbp_source_fields(
            [{
                "source_field_evidence": [{
                    "source_label": "Qtr", "sample_values": ["1", "2"],
                    "nearby_headers": ["Time", "Down"],
                }],
            }],
            source_type="website",
            source_url="https://athletics.example.edu/football/stats",
            batch_id="pbp-evidence-test",
            provider=provider,
        )
        self.assertEqual(report["evidence_submission"]["status"], "submitted")
        self.assertEqual(report["evidence_submission"]["count"], 2)
        self.assertEqual(report["evidence_submission"]["event_ids"], [101, 102])
        self.assertEqual(
            [item["event_id"] for item in report["evidence_items"]], [101, 102]
        )
        self.assertEqual(report["evidence_items"][0]["source_label"], "Qtr")
        self.assertEqual(provider.submitted["events"][0]["context"], "college_football_pbp")
        self.assertEqual(provider.submitted["events"][0]["stage"], "source_column_detection")
        self.assertEqual(provider.submitted["events"][0]["source_value"], "1")
        self.assertEqual(provider.submitted["events"][1]["source_value"], "2")
        self.assertEqual(provider.submitted["events"][0]["status"], "accepted")
        self.assertEqual(provider.submitted["events"][0]["proposed_field"], "quarter")

    def test_incomplete_field_evidence_ids_are_not_attached_to_review_rows(self):
        from play_by_play_intelligence import interpret_pbp_source_fields

        class PartialEvidenceProvider:
            def interpret_field(self, *_args, **_kwargs):
                return {
                    "status": "unrecognized",
                    "confidence": 0.0,
                    "alternatives": [],
                }

            def submit_candidate(self, **_kwargs):
                return {"result": "recorded"}

            def submit_import_evidence(self, batch_id, source_url, events):
                return {"count": 1, "event_ids": [901]}

        report = interpret_pbp_source_fields(
            [{
                "source_field_evidence": [{
                    "source_label": "Mystery Clock Column",
                    "sample_values": ["12:00", "11:52"],
                    "nearby_headers": ["Quarter", "Down"],
                }],
            }],
            source_type="website",
            source_url="https://athletics.example.edu/football/stats",
            provider=PartialEvidenceProvider(),
        )
        self.assertEqual(report["evidence_submission"]["status"], "failed")
        self.assertEqual(report["evidence_items"], [])
        self.assertTrue(any("incomplete evidence-ID list" in item for item in report["errors"]))

    def test_remote_mapping_must_match_observed_value_shape(self):
        from play_by_play_intelligence import interpret_pbp_source_fields
        provider = self.RecognizingProvider(canonical="yards_gained")
        report = interpret_pbp_source_fields(
            [{
                "source_field_evidence": [{
                    "source_label": "YDS",
                    "sample_values": ["OWN 20", "OPP 35"],
                    "nearby_headers": ["Down", "Play"],
                }],
            }],
            source_type="website",
            source_url="https://athletics.example.edu/football/stats",
            provider=provider,
        )
        self.assertEqual(report["recognized_count"], 0)
        self.assertEqual(report["review_count"], 1)
        self.assertEqual(report["review_labels"][0]["status"], "ambiguous")
        self.assertEqual(len(provider.candidates), 1)

    def test_local_rules_continue_after_shared_service_failure(self):
        from play_by_play_intelligence import interpret_pbp_source_fields
        report = interpret_pbp_source_fields(
            [{
                "source_field_evidence": [
                    {"source_label": "Mystery Column", "sample_values": ["A"]},
                    {"source_label": "Qtr", "sample_values": ["1", "2"]},
                ],
            }],
            source_type="clipboard",
            provider=self.OfflineProvider(),
        )
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["local_recognized_count"], 1)
        self.assertEqual(report["recognized_mappings"][0]["canonical_field"], "quarter")
        self.assertEqual(report["review_count"], 1)
        self.assertEqual(report["review_labels"][0]["status"], "service_unavailable")

    def test_generic_stat_labels_are_not_guessed_by_local_pbp_rules(self):
        from play_by_play_intelligence import interpret_pbp_source_fields
        provider = self.RecognizingProvider(canonical="yards_gained", confidence=0.75)
        report = interpret_pbp_source_fields(
            [{
                "source_field_evidence": [{
                    "source_label": "YDS",
                    "sample_values": ["5", "12"],
                    "nearby_headers": ["Player", "Att", "TD"],
                }],
            }],
            source_type="website",
            provider=provider,
        )
        self.assertEqual(report["local_recognized_count"], 0)
        self.assertEqual(report["recognized_count"], 0)
        self.assertEqual(report["review_count"], 1)





class PbpStatIntelligenceTests(unittest.TestCase):
    class Provider:
        def __init__(self, canonical="pass_yards", confidence=0.99):
            self.canonical = canonical
            self.confidence = confidence
            self.interpret_calls = []
            self.candidates = []
            self.evidence = []

        def interpret_field(self, label, **kwargs):
            self.interpret_calls.append((label, kwargs))
            return {
                "status": "recognized",
                "canonical_field": self.canonical,
                "confidence": self.confidence,
                "explanation": "Contextual stat mapping for test.",
                "alternatives": [],
            }

        def submit_candidate(self, **kwargs):
            self.candidates.append(kwargs)
            return {"result": "recorded"}

        def submit_import_evidence(self, batch_id, source_url, events):
            self.evidence.extend(events)
            return {
                "count": len(events),
                "event_ids": list(range(201, 201 + len(events))),
            }

    def test_unknown_player_stat_label_uses_group_and_scope_context(self):
        from play_by_play_intelligence import interpret_pbp_source_stats
        provider = self.Provider()
        records = [{
            "source_provider_family": "sidearm",
            "source_provider_label": "SIDEARM Sports",
            "source_provider_kind": "athletics_cms",
            "source_extraction_mode": "html_tables_sidearm",
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "passing",
                "source_table_index": 4,
                "headers": ["Player", "Comp", "Att", "Total Passing Yards"],
                "rows": [
                    {"source_row_index": 1, "values": ["T. Carter", "2", "3", "35"]},
                    {"source_row_index": 2, "values": ["D. Williams", "1", "2", "21"]},
                ],
            }],
        }]
        report = interpret_pbp_source_stats(
            records, source_type="website",
            source_url="https://athletics.example.edu/football/boxscore",
            organization_id=7, batch_id="pbp-stat-test", provider=provider,
        )
        self.assertEqual(report["recognized_count"], 3)
        self.assertEqual(report["local_recognized_count"], 2)
        self.assertEqual(report["service_recognized_count"], 1)
        mapping = next(
            item for item in report["recognized_mappings"]
            if item["source_label"] == "Total Passing Yards"
        )
        self.assertEqual(mapping["canonical_stat_code"], "pass_yards")
        self.assertEqual(mapping["stat_scope"], "player")
        self.assertEqual(mapping["stat_group"], "passing")
        self.assertEqual(provider.interpret_calls[0][1]["context"], "college_football_pbp")
        self.assertEqual(
            provider.interpret_calls[0][1]["structural_context"]["stat_scope"],
            "player",
        )
        self.assertEqual(
            provider.interpret_calls[0][1]["structural_context"]["stat_group"],
            "passing",
        )
        self.assertEqual(
            provider.interpret_calls[0][1]["structural_context"]["provider_family"],
            "sidearm",
        )
        self.assertEqual(
            provider.interpret_calls[0][1]["structural_context"]["extraction_mode"],
            "html_tables_sidearm",
        )
        self.assertEqual(
            provider.interpret_calls[0][1]["structural_context"]["header_signature"],
            "player|comp|att|total passing yards",
        )
        self.assertEqual(report["evidence_submission"]["count"], 6)
        air_yards_evidence = next(
            item for item in provider.evidence
            if item["source_label"] == "Total Passing Yards"
        )
        self.assertEqual(air_yards_evidence["proposed_field"], "pass_yards")
        self.assertEqual(air_yards_evidence["record_type"], "source_stat_observation")
        self.assertEqual(air_yards_evidence["stat_scope"], "player")
        self.assertEqual(air_yards_evidence["stat_group"], "passing")
        self.assertEqual(air_yards_evidence["provider_family"], "sidearm")
        self.assertEqual(air_yards_evidence["extraction_mode"], "html_tables_sidearm")
        self.assertEqual(
            air_yards_evidence["header_signature"],
            "player|comp|att|total passing yards",
        )
        review_item = next(
            item for item in report["evidence_items"]
            if item["source_label"] == "Total Passing Yards"
        )
        self.assertEqual(review_item["stat_scope"], "player")
        self.assertEqual(review_item["stat_group"], "passing")
        self.assertIn("event_id", review_item)

    def test_incomplete_stat_evidence_ids_are_not_attached_to_review_rows(self):
        from play_by_play_intelligence import interpret_pbp_source_stats

        class PartialEvidenceProvider(self.Provider):
            def submit_import_evidence(self, batch_id, source_url, events):
                return {"count": 1, "event_ids": [902]}

        provider = PartialEvidenceProvider()
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "passing",
                "headers": ["Player", "Total Passing Yards"],
                "rows": [
                    {"source_row_index": 1, "values": ["T. Carter", "35"]},
                    {"source_row_index": 2, "values": ["D. Williams", "21"]},
                ],
            }],
        }]
        report = interpret_pbp_source_stats(
            records, source_type="website", provider=provider,
        )
        self.assertEqual(report["evidence_submission"]["status"], "failed")
        self.assertEqual(report["evidence_items"], [])
        self.assertTrue(any("incomplete evidence-ID list" in item for item in report["errors"]))

    def test_stat_mapping_with_wrong_scope_is_sent_to_review(self):
        from play_by_play_intelligence import interpret_pbp_source_stats
        provider = self.Provider(canonical="team_pass_yards")
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "passing",
                "headers": ["Player", "Total Passing Yards"],
                "rows": [{"values": ["T. Carter", "35"]}],
            }],
        }]
        report = interpret_pbp_source_stats(
            records, source_type="clipboard", provider=provider,
        )
        self.assertEqual(report["recognized_count"], 0)
        self.assertEqual(report["review_count"], 1)
        self.assertEqual(report["review_labels"][0]["status"], "ambiguous")
        self.assertEqual(provider.candidates[0]["context"], "college_football_pbp")

    def test_team_passing_mapping_uses_team_offense_catalog_category(self):
        from play_by_play_intelligence import interpret_pbp_source_stats

        provider = self.Provider(canonical="team_pass_yards")
        records = [{
            "source_sections": [{
                "section_type": "team_statistics",
                "stat_group": "passing",
                "source_table_index": 3,
                "headers": ["Statistic", "PVAMU", "Opponent"],
                "rows": [{
                    "source_row_index": 1,
                    "values": ["Aerial Production", "120", "100"],
                }],
            }],
        }]
        report = interpret_pbp_source_stats(
            records, source_type="website", provider=provider,
        )
        self.assertEqual(report["recognized_count"], 1)
        self.assertEqual(report["service_recognized_count"], 1)
        self.assertEqual(
            report["recognized_mappings"][0]["canonical_stat_code"],
            "team_pass_yards",
        )
        self.assertEqual(report["recognized_mappings"][0]["stat_scope"], "team")

    def test_shared_mapping_with_wrong_group_or_derived_stat_stays_in_review(self):
        from play_by_play_intelligence import interpret_pbp_source_stats

        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "passing",
                "source_table_index": 2,
                "headers": ["Player", "Unfamiliar Passing Measure"],
                "rows": [{"values": ["T. Carter", "35"]}],
            }],
        }]
        for canonical in ("rush_yards", "yards_per_attempt"):
            with self.subTest(canonical=canonical):
                provider = self.Provider(canonical=canonical)
                report = interpret_pbp_source_stats(
                    records, source_type="website", provider=provider,
                )
                self.assertEqual(report["recognized_count"], 0)
                self.assertEqual(report["service_recognized_count"], 0)
                self.assertEqual(report["review_count"], 1)
                self.assertEqual(report["review_labels"][0]["status"], "ambiguous")

    def test_stat_mapping_application_is_scoped_to_group_and_player_team(self):
        from play_by_play_import import _source_stat_components
        mappings = {
            "player|passing|total passing yards": "pass_yards",
        }
        mapped = _source_stat_components(
            "passing", "player", "Total Passing Yards", "35",
            intelligence_mappings=mappings,
        )
        wrong_group = _source_stat_components(
            "rushing", "player", "Total Passing Yards", "35",
            intelligence_mappings=mappings,
        )
        wrong_scope = _source_stat_components(
            "passing", "team", "Total Passing Yards", "35",
            intelligence_mappings=mappings,
        )
        self.assertEqual(mapped, [("pass_yards", 35.0, "Total Passing Yards")])
        self.assertEqual(wrong_group[0][0], None)
        self.assertEqual(wrong_scope[0][0], None)

    def test_local_stat_catalog_mapping_precedes_shared_interpretation(self):
        from play_by_play_intelligence import interpret_pbp_source_stats
        provider = self.Provider()
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "passing",
                "headers": ["Player", "YDS"],
                "rows": [{"values": ["T. Carter", "35"]}],
            }],
        }]
        report = interpret_pbp_source_stats(
            records, source_type="website", provider=provider,
        )
        self.assertEqual(report["local_recognized_count"], 1)
        self.assertEqual(report["recognized_mappings"][0]["canonical_stat_code"], "pass_yards")
        self.assertEqual(provider.interpret_calls, [])


class PbpSentenceReadingRegressionTests(unittest.TestCase):
    def test_later_return_does_not_reclassify_the_original_ball_carrier(self):
        description = (
            "#22 C.McDonald Jr. rush middle for 5 yards loss to ASU23 "
            "fumbled by #22 C.McDonald Jr. at ASU25 "
            "forced fumble by #25 R.Thomas "
            "recovered by ASU #17 A.Washington at ASU23 "
            "#17 A.Washington return 25 yards to ASU48"
        )
        actions = _extract_action_sequence(description)
        roles_by_player = {}
        for action in actions:
            if action.get("jersey_number"):
                roles_by_player.setdefault(action["jersey_number"], set()).add(
                    action["participant_role"]
                )
        self.assertIn("ball_carrier", roles_by_player["22"])
        self.assertNotIn("defensive_returner", roles_by_player["22"])
        self.assertIn("forced_fumble", roles_by_player["25"])
        self.assertIn("fumble_recovery", roles_by_player["17"])
        self.assertIn("defensive_returner", roles_by_player["17"])

    def test_mississippi_state_compound_play_preserves_actor_action_order(self):
        description = (
            "2-7 ASU28 (09:09) No Huddle-Shotgun #22 C.McDonald Jr. "
            "rush middle for 5 yards loss to the ASU23 fumbled by "
            "#22 C.McDonald Jr. at ASU25 forced fumble by #25 R.Thomas "
            "recovered by ASU #17 A.Washington at ASU23, End Of Play."
        )
        actions = _extract_action_sequence(description)
        player_actions = [
            (item["jersey_number"], item["participant_role"])
            for item in actions if item.get("jersey_number")
        ]
        self.assertIn(("22", "ball_carrier"), player_actions)
        self.assertIn(("25", "forced_fumble"), player_actions)
        self.assertIn(("17", "fumble_recovery"), player_actions)
        self.assertEqual(
            [item["action_sequence"] for item in actions],
            list(range(1, len(actions) + 1)),
        )
        # The source does not describe a defensive return in this play.
        self.assertNotIn(("22", "defensive_returner"), player_actions)

    def test_plain_language_interception_and_tackle_variants_are_recognized(self):
        description = (
            "#7 J.Smith pass picked off by #12 D.Williams "
            "return 40 yards, brought down by #80 A.Jones"
        )
        actions = _extract_action_sequence(description)
        roles = {
            (item.get("jersey_number"), item.get("participant_role"))
            for item in actions if item.get("jersey_number")
        }
        self.assertIn(("12", "interceptor"), roles)
        self.assertIn(("12", "defensive_returner"), roles)
        self.assertIn(("80", "tackler"), roles)

    def test_d3_last_first_names_match_roster_and_preserve_pass_roles(self):
        description = (
            "Ogden,Alec RE pass complete to Wind,Nick for 5 yards "
            "to the UWW42 (Jamari Edwards)."
        )
        participants = [
            {
                "player_id": 301, "full_name": "Alec Ogden",
                "first_name": "Alec", "last_name": "Ogden",
                "jersey_number_snapshot": None, "team_id": 1,
            },
            {
                "player_id": 302, "full_name": "Nick Wind",
                "first_name": "Nick", "last_name": "Wind",
                "jersey_number_snapshot": None, "team_id": 1,
            },
            {
                "player_id": 303, "full_name": "Jamari Edwards",
                "first_name": "Jamari", "last_name": "Edwards",
                "jersey_number_snapshot": None, "team_id": 2,
            },
        ]
        event = normalize_events([{"description": description}])[0]
        payload = _event_payload(event, participants=participants)
        roles = {
            (item.get("source_player_name"), item.get("participant_role"))
            for item in payload["action_sequence"]
        }
        self.assertIn(("Ogden,Alec", "passer"), roles)
        self.assertIn(("Wind,Nick", "receiver"), roles)
        self.assertIn(("Jamari Edwards", "tackler"), roles)

    def test_legacy_name_only_carries_and_tacklers_use_unique_roster_surnames(self):
        description = "WILLIAMS Carries (Hand Off) Tackled by MAY at the CBW45."
        participants = [
            {
                "player_id": 201, "full_name": "Chris Williams",
                "first_name": "Chris", "last_name": "Williams",
                "jersey_number_snapshot": None, "team_id": 1,
            },
            {
                "player_id": 202, "full_name": "Derek May",
                "first_name": "Derek", "last_name": "May",
                "jersey_number_snapshot": None, "team_id": 2,
            },
        ]
        event = normalize_events([{"description": description}])[0]
        payload = _event_payload(event, participants=participants)
        roles = {
            (item.get("source_player_name"), item.get("participant_role"))
            for item in payload["action_sequence"]
        }
        self.assertIn(("WILLIAMS", "ball_carrier"), roles)
        self.assertIn(("MAY", "tackler"), roles)
        self.assertEqual(payload["sentence_structure"]["terminal_field_position"], "CBW45")

    def test_kickoff_return_sentence_identifies_returner_and_final_defenders(self):
        description = (
            "#46 M.Lye kickoff 60 yards to the BUF05 "
            "#25 T.Shelton, Jr. return 27 yards to the BUF32 "
            "(#17 D.Elliott; #29 Z.Farris)."
        )
        actions = _extract_action_sequence(description)
        roles = {
            (item.get("jersey_number"), item.get("participant_role"))
            for item in actions if item.get("jersey_number")
        }
        self.assertIn(("46", "kickoff_kicker"), roles)
        self.assertIn(("25", "kick_returner"), roles)
        self.assertIn(("17", "tackler"), roles)
        self.assertIn(("29", "assisted_tackler"), roles)

    def test_active_voice_name_only_actions_use_game_roster_context(self):
        description = (
            "John Smith rushes for 8 yards. John Smith fumbles, "
            "forced by Ben Thomas, recovered by David Jones at SCST41."
        )
        participants = [
            {
                "player_id": 101, "full_name": "John Smith",
                "first_name": "John", "last_name": "Smith",
                "jersey_number_snapshot": "22", "team_id": 1,
                "team_name": "SCST",
            },
            {
                "player_id": 102, "full_name": "Ben Thomas",
                "first_name": "Ben", "last_name": "Thomas",
                "jersey_number_snapshot": "25", "team_id": 2,
                "team_name": "SCAR",
            },
            {
                "player_id": 103, "full_name": "David Jones",
                "first_name": "David", "last_name": "Jones",
                "jersey_number_snapshot": "17", "team_id": 2,
                "team_name": "SCAR",
            },
        ]
        event = normalize_events([{"description": description}])[0]
        payload = _event_payload(event, participants=participants)
        roles = {
            (item["source_player_name"], item["participant_role"])
            for item in payload["action_sequence"]
            if item.get("source_player_name")
        }
        self.assertIn(("John Smith", "ball_carrier"), roles)
        self.assertIn(("Ben Thomas", "forced_fumble"), roles)
        self.assertIn(("David Jones", "fumble_recovery"), roles)
        self.assertEqual(
            payload["sentence_structure"]["primary_subject"]["source_player_name"],
            "John Smith",
        )

    def test_sentence_structure_combines_subject_terminal_and_transition_context(self):
        description = (
            "2-7 ETA13 (13:08) No Huddle-Shotgun #12 M.Grant "
            "sacked for loss of 9 yards to the ETA22 (#1 K.Miles), "
            "fumble by #12 M.Grant recovered by ETA #98 P.Hamilton "
            "at ETA22 #98 P.Hamilton return 25 yards to the ETA47 "
            "(#79 L.Simmons; #65 A.Otto), End Of Play."
        )
        event = normalize_events([{"description": description}])[0]
        payload = _event_payload(event)
        structure = payload["sentence_structure"]
        self.assertEqual(
            structure["primary_subject"]["jersey_number"], "12"
        )
        self.assertEqual(structure["terminal_field_position"], "ETA47")
        self.assertEqual(structure["possession_transition"], "requires_team_comparison")
        self.assertEqual(
            [item["jersey_number"] for item in structure["terminal_defenders"]],
            ["79", "65"],
        )
        self.assertTrue(
            any(item["type"] == "end_of_play" for item in structure["play_stoppers"])
        )
        separator_types = [item["type"] for item in structure["separators"]]
        self.assertIn("fumble", separator_types)
        self.assertIn("recovery", separator_types)
        self.assertIn("dead_ball", separator_types)
        self.assertLess(
            next(item["source_offset"] for item in structure["separators"] if item["type"] == "fumble"),
            next(item["source_offset"] for item in structure["separators"] if item["type"] == "recovery"),
        )

    def test_sack_fumble_recovery_and_return_follow_sentence_roles(self):
        description = (
            "2-7 ETA13 (13:08) No Huddle-Shotgun #12 M.Grant "
            "sacked for loss of 9 yards to the ETA22 (#1 K.Miles), "
            "fumble by #12 M.Grant recovered by ETA #98 P.Hamilton "
            "at ETA22 #98 P.Hamilton return 25 yards to the ETA47 "
            "(#79 L.Simmons; #65 A.Otto)."
        )
        actions = _extract_action_sequence(description)
        roles = {}
        for action in actions:
            jersey = action.get("jersey_number")
            if jersey:
                roles.setdefault(jersey, set()).add(action["participant_role"])
        self.assertIn("passer", roles["12"])
        self.assertIn("sack_player", roles["1"])
        self.assertIn("ball_carrier", roles["12"])
        self.assertIn("fumble_recovery", roles["98"])
        self.assertIn("defensive_returner", roles["98"])
        self.assertIn("tackler", roles["79"])
        self.assertIn("assisted_tackler", roles["65"])

    def test_tackle_lists_assign_all_defenders_without_repeating_the_verb(self):
        description = (
            "#7 J.Smith rush right for 8 yards "
            "(#19 G.Reliford; #47 M.Blocton)"
        )
        actions = _extract_action_sequence(description)
        roles = {
            (item.get("jersey_number"), item.get("participant_role"))
            for item in actions if item.get("jersey_number")
        }
        self.assertIn(("19", "tackler"), roles)
        self.assertIn(("47", "assisted_tackler"), roles)

    def test_plain_language_fumble_and_recovery_terms_are_retained(self):
        description = (
            "#8 A.Runningback rushes for 12 yards, loses the ball, "
            "recovered by #21 B.Defender"
        )
        actions = _extract_action_sequence(description)
        roles = {
            (item.get("jersey_number"), item.get("participant_role"))
            for item in actions if item.get("jersey_number")
        }
        self.assertIn(("8", "ball_carrier"), roles)
        self.assertIn(("21", "fumble_recovery"), roles)


class _MaintenanceCursor:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.query = ""
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=None):
        self.query = query
        self.params = params

    def fetchall(self):
        return self.rows


class _MaintenanceConnection:
    def __init__(self, rows=None):
        self.test_cursor = _MaintenanceCursor(rows)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def cursor(self):
        return self.test_cursor


class PbpStorageMaintenanceTests(unittest.TestCase):
    def test_preview_scopes_payload_aggregation_to_eligible_org_batches(self):
        connection = _MaintenanceConnection([
            (7, "website", None, 1104, 1106, 100, 200, 300, None)
        ])
        result = preview_legacy_source_document_compaction(
            lambda: connection, organization_id=1, limit=1000
        )

        self.assertEqual(connection.test_cursor.params, (1, 500))
        self.assertIn("WITH eligible_batches AS", connection.test_cursor.query)
        self.assertIn(
            "JOIN eligible_batches eb ON eb.id = sr.import_batch_id",
            connection.test_cursor.query,
        )
        self.assertIn(
            "JOIN eligible_batches eb ON eb.id = r.import_batch_id",
            connection.test_cursor.query,
        )
        self.assertEqual(result[0]["batch_id"], 7)
        self.assertEqual(result[0]["estimated_payload_bytes"], 600)

    def test_selected_batch_must_be_eligible_in_active_organization(self):
        connection = _MaintenanceConnection(rows=[])
        with self.assertRaisesRegex(ValueError, "not eligible"):
            backfill_legacy_source_documents(
                lambda: connection,
                organization_id=1,
                batch_ids=[7],
            )

        self.assertIn("id = ANY(%s::integer[])", connection.test_cursor.query)
        self.assertEqual(
            connection.test_cursor.params,
            (1, 1, [7], [7], 1),
        )

    def test_selected_batch_ids_are_bounded_and_positive(self):
        connection = _MaintenanceConnection(rows=[])
        with self.assertRaisesRegex(ValueError, "positive"):
            backfill_legacy_source_documents(
                lambda: connection,
                organization_id=1,
                batch_ids=[0],
            )
        with self.assertRaisesRegex(ValueError, "no more than 25"):
            backfill_legacy_source_documents(
                lambda: connection,
                organization_id=1,
                batch_ids=list(range(1, 27)),
            )

    def test_storage_reclamation_preserves_explicit_no_snapshot_evidence(self):
        cursor = MagicMock()
        cursor.fetchone.side_effect = [
            (0,),       # No eligible batches remain.
            (0, 76),    # 76 source rows are preserved skipped evidence.
            (0, 76),    # 76 reconciliation rows are preserved skipped evidence.
            (0, 0),     # No play actions contain source fields.
            (100,), (100,), (100,),  # Relation sizes after each rewrite.
        ]
        cursor.fetchall.return_value = [
            ("play_import_source_records", 100, "/db"),
            ("play_import_reconciliations", 100, "/db"),
            ("play_actions", 100, "/db"),
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        connection_factory = MagicMock(return_value=connection)

        with patch(
            "play_by_play_import.shutil.disk_usage",
            return_value=SimpleNamespace(free=10**9),
        ):
            result = reclaim_compacted_source_storage(
                connection_factory, organization_id=7
            )

        self.assertEqual(
            result["preserved_skipped_source_records"], 76
        )
        self.assertEqual(
            result["preserved_skipped_reconciliations"], 76
        )
        self.assertEqual(result["preserved_skipped_actions"], 0)
        self.assertEqual(
            result["tables_rewritten"],
            [
                "play_import_source_records",
                "play_import_reconciliations",
                "play_actions",
            ],
        )
        self.assertEqual(result["bytes_reclaimed"], 0)
        statements = [
            str(call.args[0]) for call in cursor.execute.call_args_list
        ]
        self.assertTrue(
            all("legacy_source_compaction_skipped" in statement
                for statement in statements[1:4])
        )
        self.assertFalse(any("DELETE FROM" in statement for statement in statements))

    def test_storage_reclamation_still_blocks_unpreserved_source_fields(self):
        cursor = MagicMock()
        cursor.fetchone.side_effect = [
            (0,),  # No eligible batches remain.
            (1, 0),  # One source row is not tied to an explicit no-snapshot skip.
            (0, 0),  # No unpreserved reconciliation payloads.
            (0, 0),  # No unpreserved play-action payloads.
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        connection_factory = MagicMock(return_value=connection)

        with self.assertRaisesRegex(
            RuntimeError, "source records: 1"
        ):
            reclaim_compacted_source_storage(
                connection_factory, organization_id=7
            )

        statements = [
            str(call.args[0]) for call in cursor.execute.call_args_list
        ]
        self.assertIn("legacy_source_archive_status", statements[1])
        self.assertFalse(any("VACUUM" in statement for statement in statements))


if __name__ == "__main__":
    unittest.main()
