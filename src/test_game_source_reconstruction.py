import unittest

from game_source_reconstruction import (
    apply_source_intelligence_coverage,
    build_game_source_document,
)


class GameSourceReconstructionTests(unittest.TestCase):
    def setUp(self):
        self.teams = [
            {"id": 11, "name": "UAB", "abbreviation": "UAB", "aliases": ["Blazers"]},
            {"id": 22, "name": "Florida A&M", "abbreviation": "FAMU", "aliases": ["Rattlers"]},
        ]
        self.participants = [
            {
                "player_id": 101, "full_name": "Deuce Bailey",
                "team_id": 11, "team_name": "UAB",
                "jersey_number_snapshot": "7",
            },
            {
                "player_id": 202, "full_name": "Clayton Coppock",
                "team_id": 22, "team_name": "Florida A&M",
                "jersey_number_snapshot": "21",
            },
        ]

    def test_reconstructs_game_context_and_retains_original_source_values(self):
        records = [{
            "record_kind": "source_page_context",
            "source_sections": [{
                "section_type": "game_metadata",
                "title": "Game Information",
                "headers": ["Kickoff", "Stadium", "Temperature", "Wind", "Referee"],
                "rows": [{
                    "source_row_index": 4,
                    "values": ["6:00 PM", "Protective Stadium", "82 F", "NW 8 mph", "John Smith"],
                }],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
            source_kind="website",
        )
        self.assertEqual(document["coverage"]["source_fact_count"], 5)
        self.assertEqual(document["sections"][0]["title"], "Game Information")
        facts = {item["source_label"]: item["source_value"] for item in document["facts"]}
        self.assertEqual(facts["Kickoff"], "6:00 PM")
        self.assertEqual(facts["Wind"], "NW 8 mph")
        self.assertEqual(facts["Referee"], "John Smith")
        self.assertEqual(document["teams"][0]["name"], "UAB")

    def test_player_identity_uses_roster_and_explicit_team_context(self):
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "headers": ["Player", "Team", "No.", "YDS"],
                "rows": [
                    {"values": ["Deuce Bailey", "UAB", "7", "120"]},
                    {"values": ["Clayton Coppock", "FAMU", "21", "88"]},
                ],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
        )
        identities = {item["source_name"]: item for item in document["player_identities"]}
        self.assertEqual(identities["Deuce Bailey"]["candidate_player_ids"], [101])
        self.assertEqual(identities["Deuce Bailey"]["candidate_team_ids"], [11])
        self.assertEqual(identities["Deuce Bailey"]["status"], "matched")
        self.assertEqual(identities["Deuce Bailey"]["confidence_basis"], "exact_name_plus_jersey_and_team")
        self.assertEqual(identities["Deuce Bailey"]["team_assignment_status"], "source_team_candidate")
        self.assertEqual(identities["Deuce Bailey"]["identity_review_status"], "not_reviewed")
        self.assertIn(
            "Team: UAB",
            identities["Deuce Bailey"]["source_evidence"][0]["source_excerpt"],
        )
        self.assertEqual(
            identities["Deuce Bailey"]["source_evidence"][0]["source_role"],
            "player_statistics",
        )
        self.assertEqual(identities["Clayton Coppock"]["candidate_player_ids"], [202])
        self.assertEqual(identities["Clayton Coppock"]["candidate_team_ids"], [22])

    def test_ambiguous_player_match_is_not_silently_resolved(self):
        participants = self.participants + [{
            "player_id": 303, "full_name": "Deuce Bailey",
            "team_id": 22, "team_name": "Florida A&M",
        }]
        records = [{
            "source_sections": [{
                "section_type": "participation",
                "headers": ["Player", "Team"],
                "rows": [{"values": ["Deuce Bailey", "UAB"]}],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=participants,
        )
        identity = document["player_identities"][0]
        # The explicit UAB team context safely narrows duplicate names to
        # the UAB participant instead of treating a resolvable duplicate as ambiguous.
        self.assertEqual(identity["status"], "matched")
        self.assertEqual(identity["candidate_player_ids"], [101])
        self.assertEqual(identity["selected_player_id"], 101)


    def test_duplicate_name_without_team_or_jersey_stays_ambiguous(self):
        participants = self.participants + [{
            "player_id": 303, "full_name": "Deuce Bailey",
            "team_id": 22, "team_name": "Florida A&M",
        }]
        records = [{
            "source_sections": [{
                "section_type": "participation",
                "headers": ["Player"],
                "rows": [{"values": ["Deuce Bailey"]}],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["status"], "ambiguous")
        self.assertEqual(set(identity["candidate_player_ids"]), {101, 303})
        self.assertIsNone(identity["selected_player_id"])

    def test_jersey_number_and_team_narrow_player_identity(self):
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "headers": ["Player", "Team", "No.", "YDS"],
                "rows": [{"values": ["Deuce Bailey", "UAB", "7", "120"]}],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["selected_player_id"], 101)
        self.assertEqual(identity["jersey_numbers"], ["7"])
        self.assertEqual(identity["status"], "matched")

    def test_conflicting_jersey_and_team_context_is_not_silently_matched(self):
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "headers": ["Player", "Team", "No."],
                "rows": [{"values": ["Deuce Bailey", "Florida A&M", "99"]}],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["status"], "identity_context_conflict")
        self.assertIsNone(identity["selected_player_id"])
        self.assertEqual(identity["candidate_player_ids"], [101])

    def test_generic_name_column_in_officials_is_not_a_player_identity(self):
        records = [{
            "source_sections": [{
                "section_type": "officials",
                "title": "Officials",
                "headers": ["Name", "Role"],
                "rows": [{"values": ["John Smith", "Referee"]}],
            }],
        }]
        document = build_game_source_document(records, [], participants=self.participants)
        self.assertEqual(document["player_identities"], [])

    def test_description_role_mention_is_retained_without_assuming_team(self):
        events = [{
            "source_order": 3,
            "description": "Pass complete to Deuce Bailey for 12 yards.",
            "possession_team_name": "UAB",
        }]
        document = build_game_source_document(
            [], events, teams=self.teams, participants=self.participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["source_name"], "Deuce Bailey")
        self.assertIn("receiver", identity["roles"])
        self.assertEqual(identity["status"], "matched_team_unresolved")
        self.assertEqual(identity["candidate_team_ids"], [])
        self.assertEqual(identity["roster_team_ids"], [11])

    def test_known_player_mentioned_as_rusher_in_event_is_retained(self):
        events = [{
            "source_order": 4,
            "description": "Deuce Bailey rushes left for 5 yards",
            "possession_team_name": "UAB",
        }]
        document = build_game_source_document(
            [], events, teams=self.teams, participants=self.participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["source_name"], "Deuce Bailey")
        self.assertEqual(identity["candidate_player_ids"], [101])
        self.assertIn("ball_carrier", identity["roles"])
        self.assertEqual(identity["status"], "matched_team_unresolved")
        self.assertEqual(identity["candidate_team_ids"], [])
        self.assertEqual(identity["roster_team_ids"], [11])

    def test_multiword_role_extraction_handles_real_whitespace(self):
        events = [{
            "source_order": 5,
            "description": "Pass complete to Deuce Bailey for 12 yards.",
        }]
        document = build_game_source_document(
            [], events, teams=self.teams, participants=self.participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["source_name"], "Deuce Bailey")
        self.assertIn("receiver", identity["roles"])

    def test_player_identity_evidence_excerpts_are_bounded_but_all_mentions_are_fingerprinted(self):
        events = [
            {
                "source_order": index,
                "description": f"Deuce Bailey rushes for {index} yards",
            }
            for index in range(1, 26)
        ]
        document = build_game_source_document(
            [], events, teams=self.teams, participants=self.participants,
        )
        identity = next(
            item for item in document["player_identities"]
            if item["source_name"] == "Deuce Bailey"
        )
        self.assertEqual(len(identity["evidence_refs"]), 25)
        self.assertEqual(len(identity["source_evidence"]), 12)
        self.assertEqual(identity["source_evidence_omitted_count"], 13)
        self.assertTrue(identity["source_evidence_fingerprint"])

    def test_event_team_attributions_are_not_duplicated_from_raw_and_normalized_records(self):
        source_record = {
            "record_kind": "event",
            "source_order": 1,
            "description": "QB rush for 4 yards",
            "possession_team_name": "UAB",
        }
        event = {
            "source_order": 1,
            "description": "QB rush for 4 yards",
            "source_record": source_record,
        }
        document = build_game_source_document(
            [source_record], [event], teams=self.teams,
        )
        possession_attributions = [
            item for item in document["team_attributions"]
            if item["attribution_type"] == "possession_team"
        ]
        self.assertEqual(len(possession_attributions), 1)
        self.assertEqual(possession_attributions[0]["candidate_team_ids"], [11])

    def test_possession_team_is_not_assigned_to_explicit_defensive_actor(self):
        event = {
            "source_order": 1,
            "description": "Pass intercepted by Clayton Coppock",
            "source_record": {
                "interceptor": "Clayton Coppock",
                "possession_team_name": "UAB",
            },
        }
        document = build_game_source_document(
            [], [event], teams=self.teams, participants=self.participants,
        )
        identity = next(
            item for item in document["player_identities"]
            if item["source_name"] == "Clayton Coppock"
        )
        self.assertEqual(identity["candidate_player_ids"], [202])
        self.assertEqual(identity["candidate_team_ids"], [])
        self.assertFalse(identity["context_conflict"])
        self.assertEqual(identity["status"], "matched_team_unresolved")
        possession = next(
            item for item in document["team_attributions"]
            if item["attribution_type"] == "possession_team"
        )
        self.assertEqual(possession["candidate_team_ids"], [11])

    def test_drive_context_is_not_used_as_identity_proof(self):
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "headers": ["Player"],
                "rows": [{"values": ["Unlisted Athlete"]}],
            }],
        }]
        drives = [{
            "drive_number": 1, "possession_team_name": "UAB",
            "review_status": "candidate_requires_drive_review",
            "events": [{"description": "Unlisted Athlete rushes for five yards"}],
        }]
        document = build_game_source_document(records, [], drives=drives)
        identity = document["player_identities"][0]
        self.assertEqual(identity["status"], "unmatched")
        self.assertIsNone(identity["confidence"])
        self.assertEqual(identity["confidence_status"], "not_calibrated")
        self.assertEqual(identity["drive_context"][0]["possession_team_name"], "UAB")


    def test_adapter_metadata_is_not_misclassified_as_game_facts(self):
        document = build_game_source_document([{
            "source_page": 3,
            "source_sequence": "17",
            "source_extraction_mode": "pdf_text",
            "source_provider_family": "example_provider",
            "source_frame_url": "https://example.test/frame",
            "source_frame_kind": "main_document_tab",
            "source_parent_page_url": "https://example.test/game",
            "source_interaction_label": "Box Score",
            "source_interaction_kind": "main_document_tab",
            "source_http_status": 200,
            "source_resolved_url": "https://example.test/game",
            "source_document_page_count": 8,
            "source_coverage": {"page_count": 8},
            "opponent": "UAB",
        }], [])
        labels = {fact["source_label"] for fact in document["facts"]}
        self.assertEqual(labels, {"opponent"})

    def test_ocr_assisted_source_fields_are_not_given_selectable_text_confidence(self):
        document = build_game_source_document([{
            "source_coverage": {
                "page_extraction_diagnostics": [{
                    "page_number": 1,
                    "selectable_text_status": "sparse",
                    "ocr_status": "succeeded",
                    "ocr_added_line_count": 3,
                }],
            },
            "source_sections": [{
                "section_type": "game_metadata",
                "source_page": 1,
                "headers": ["Venue"],
                "rows": [{"values": ["Example Stadium"]}],
            }],
        }], [])
        fact = document["facts"][0]
        self.assertIsNone(fact["confidence"])
        self.assertEqual(
            fact["confidence_basis"],
            "ocr_assisted_source_text_requires_review",
        )
        self.assertEqual(fact["confidence_status"], "not_scored_ocr_assisted")
        self.assertEqual(fact["extraction_status"], "extracted")
        self.assertEqual(fact["review_status"], "not_reviewed")
        cell = document["sections"][0]["rows"][0]["values"][0]
        self.assertIsNone(cell["confidence"])
        self.assertEqual(
            cell["confidence_basis"],
            "ocr_assisted_source_text_requires_review",
        )

    def test_source_field_confidence_extraction_mapping_and_review_are_separate(self):
        document = build_game_source_document([{
            "source_sections": [{
                "section_type": "game_metadata",
                "headers": ["Kickoff"],
                "rows": [{"values": ["6:00 PM"]}],
            }],
        }], [])
        fact = document["facts"][0]
        self.assertEqual(fact["status"], "source_reported")
        self.assertEqual(fact["confidence"], 1.0)
        self.assertEqual(fact["confidence_basis"], "verbatim_source_value")
        self.assertEqual(fact["confidence_status"], "scored_verbatim_source")
        self.assertEqual(fact["extraction_status"], "extracted")
        self.assertEqual(fact["interpretation_status"], "not_interpreted")
        self.assertEqual(fact["mapping_status"], "not_evaluated")
        self.assertEqual(fact["review_status"], "not_reviewed")
        row_value = document["sections"][0]["rows"][0]["values"][0]
        self.assertEqual(row_value["evidence_ref"], fact["evidence_ref"])
        self.assertEqual(row_value["review_status"], "not_reviewed")

    def test_field_evidence_has_distinct_column_locators_and_source_metadata(self):
        records = [{
            "source_sections": [{
                "section_type": "game_metadata",
                "source_table_index": 3,
                "source_page": 2,
                "source_table_id": "game-info",
                "source_table_heading": "Game Information",
                "source_table_caption": "Official game details",
                "source_table_classes": ["stats", "compact"],
                "source_section_index": 7,
                "headers": ["Kickoff", "Stadium"],
                "rows": [{
                    "source_row_index": 12,
                    "values": ["6:00 PM", "Memorial Stadium"],
                }],
            }],
        }]
        document = build_game_source_document(records, [], source_kind="pdf")
        facts = document["facts"]
        self.assertEqual(len(facts), 2)
        self.assertNotEqual(facts[0]["evidence_ref"], facts[1]["evidence_ref"])
        self.assertIn("/row:12/column:0", facts[0]["evidence_ref"])
        self.assertIn("/row:12/column:1", facts[1]["evidence_ref"])
        for fact in facts:
            self.assertEqual(fact["source_table_index"], 3)
            self.assertEqual(fact["source_page"], 2)
            self.assertEqual(fact["source_table_id"], "game-info")
            self.assertEqual(fact["source_table_heading"], "Game Information")
            self.assertEqual(fact["source_table_caption"], "Official game details")
            self.assertEqual(fact["source_table_classes"], ["stats", "compact"])
            self.assertEqual(fact["source_section_index"], 7)
        self.assertEqual(document["sections"][0]["source_table_index"], 3)
        self.assertEqual(document["sections"][0]["rows"][0]["source_row_index"], 12)
        self.assertEqual(
            [value["source_column_index"] for value in document["sections"][0]["rows"][0]["values"]],
            [0, 1],
        )

    def test_identical_sections_on_distinct_pages_are_not_deduplicated(self):
        records = [{
            "source_sections": [
                {
                    "section_type": "team_statistics",
                    "source_page": 2,
                    "headers": ["First Downs"],
                    "rows": [{"values": ["10"]}],
                },
                {
                    "section_type": "team_statistics",
                    "source_page": 3,
                    "headers": ["First Downs"],
                    "rows": [{"values": ["12"]}],
                },
            ],
        }]
        document = build_game_source_document(records, [])
        self.assertEqual(len(document["sections"]), 2)
        self.assertEqual([item["source_page"] for item in document["sections"]], [2, 3])
        self.assertEqual([item["source_value"] for item in document["facts"]], ["10", "12"])

    def test_empty_source_cells_preserve_original_column_positions(self):
        document = build_game_source_document([{
            "source_sections": [{
                "section_type": "game_metadata",
                "headers": ["Kickoff", "Stadium", "Wind"],
                "rows": [{"source_row_index": 6, "values": ["6:00 PM", "", "NW 8 mph"]}],
            }],
        }], [])
        row = document["sections"][0]["rows"][0]
        self.assertEqual(len(row["values"]), 3)
        self.assertEqual(
            [cell["source_column_index"] for cell in row["values"]],
            [0, 1, 2],
        )
        self.assertEqual(row["values"][1]["extraction_status"], "empty_source_cell")
        self.assertIn("/row:6/column:2", row["values"][2]["evidence_ref"])
        self.assertEqual(len(document["facts"]), 2)

    def test_coverage_inventory_preserves_unknown_tables_and_page_warnings(self):
        records = [{
            "source_sections": [{
                "section_type": "unknown",
                "source_table_index": 9,
                "headers": ["Unmapped metric"],
                "rows": [{"values": ["42"]}],
            }],
            "source_table_inventory": [
                {"source_table_index": 9, "source_page": 4, "section_type": "unknown",
                 "headers": ["Unmapped metric"]},
                {"source_table_index": 10, "source_page": 5, "section_type": "team_statistics",
                 "headers": ["First Downs"]},
            ],
            "source_coverage": {
                "pages": [{"page_number": 4}, {"page_number": 5}],
                "extraction_warnings": ["Page 6 could not be read."],
            },
        }]
        document = build_game_source_document(records, [], source_kind="pdf")
        coverage = document["coverage"]
        self.assertEqual(coverage["discovered_table_count"], 2)
        self.assertEqual(coverage["recognized_table_count"], 1)
        self.assertEqual(coverage["unclassified_table_count"], 1)
        self.assertEqual(coverage["discovered_pages"], ["4", "5"])
        self.assertIn("Page 6 could not be read.", coverage["extraction_warnings"])
        self.assertEqual(document["table_inventory"][0]["section_type"], "unknown")
        self.assertEqual(coverage["source_fact_count"], 1)

    def test_pbp_table_coverage_matches_extracted_events_without_section_rows(self):
        # PBP tables are represented as event records, not non-play sections.
        # Coverage must not incorrectly call those tables "not extracted".
        records = [{
            "record_kind": "event",
            "source_table_index": 3,
            "description": "Quarterback rush for 7 yards",
            "source_table_inventory": [{
                "source_table_index": 3,
                "source_table_id": "game-pbp",
                "section_type": "play_by_play",
                "header_detected": True,
                "structural_status": "header_detected",
                "classification_status": "classified",
                "extraction_status": "play_rows_extracted",
                "extracted_record_count": 1,
                "interpretation_status": "not_evaluated",
                "headers": ["Qtr", "Time", "Down", "Play"],
            }],
        }]
        events = [{
            "source_order": 1,
            "description": "Quarterback rush for 7 yards",
            "source_record": {"source_table_index": 3},
        }]

        document = build_game_source_document(records, events)
        table = document["table_inventory"][0]

        self.assertEqual(table["structural_status"], "header_detected")
        self.assertEqual(table["classification_status"], "classified")
        self.assertEqual(table["extraction_status"], "play_rows_extracted")
        self.assertEqual(table["coverage_status"], "extracted_not_interpreted")
        self.assertEqual(table["matched_event_count"], 1)
        self.assertEqual(table["extracted_record_count"], 1)
        self.assertEqual(
            document["coverage"]["table_processing_stages"]["pbp_tables_identified"],
            1,
        )
        self.assertEqual(
            document["coverage"]["table_processing_stages"]["rows_extracted"],
            1,
        )

    def test_field_and_stat_intelligence_updates_distinct_coverage_states(self):
        document = build_game_source_document([{
            "source_sections": [{
                "section_type": "game_events",
                "source_table_index": 1,
                "headers": ["Down", "Mystery"],
                "rows": [{"values": ["1", "opaque value"]}],
            }, {
                "section_type": "player_statistics",
                "source_table_index": 2,
                "stat_group": "rushing",
                "headers": ["Player", "ATT", "YDS"],
                "rows": [{"values": ["Jane Player", "5", "42"]}],
            }],
        }], [])
        intelligence = {
            "fields": {
                "recognized_mappings": [{
                    "source_label": "Down",
                    "canonical_field": "down",
                    "source": "local_rules",
                    "confidence": 0.99,
                }],
                "review_labels": [{
                    "source_label": "Mystery",
                    "status": "ambiguous",
                    "explanation": "Could be one of several provider fields.",
                }],
            },
            "stats": {
                "recognized_mappings": [{
                    "source_label": "YDS",
                    "stat_scope": "player",
                    "stat_group": "rushing",
                    "source_table_index": 2,
                    "canonical_stat_code": "rushing_yards",
                    "source": "local_stat_catalog",
                    "confidence": 0.99,
                }],
                "review_labels": [],
            },
        }
        apply_source_intelligence_coverage(document, intelligence)
        facts = {fact["source_label"]: fact for fact in document["facts"]}
        self.assertEqual(facts["Down"]["mapping_status"], "mapped")
        self.assertEqual(facts["Down"]["canonical_field"], "down")
        self.assertEqual(facts["YDS"]["mapping_status"], "mapped")
        self.assertEqual(facts["YDS"]["canonical_stat_code"], "rushing_yards")
        self.assertEqual(facts["Mystery"]["interpretation_status"], "interpreted")
        self.assertEqual(facts["Mystery"]["mapping_status"], "unmapped")
        statuses = document["coverage"]["coverage_statuses"]
        self.assertEqual(statuses["mapped"], 2)
        self.assertEqual(statuses["interpreted_unmapped"], 1)
        self.assertGreater(statuses["extracted_not_interpreted"], 0)

    def test_coverage_states_distinguish_unsupported_and_not_extracted_tables(self):
        records = [{
            "source_table_inventory": [
                {"source_table_index": 9, "source_page": 4, "section_type": "unknown",
                 "headers": ["Unmapped metric"]},
                {"source_table_index": 10, "source_page": 5, "section_type": "team_statistics",
                 "headers": ["First Downs"]},
                {"source_table_index": 11, "source_page": 5, "section_type": "player_statistics",
                 "headers": ["Player", "YDS"]},
            ],
            "source_sections": [
                {"section_type": "unknown", "source_table_index": 9, "source_page": 4,
                 "headers": ["Unmapped metric"], "rows": [{"values": ["42"]}]},
                {"section_type": "player_statistics", "source_table_index": 11, "source_page": 5,
                 "headers": ["Player", "YDS"], "rows": [{"values": ["Deuce Bailey", "120"]}]},
            ],
        }]
        document = build_game_source_document(records, [], teams=self.teams, participants=self.participants)
        statuses = {item["source_table_index"]: item["coverage_status"] for item in document["table_inventory"]}
        self.assertEqual(statuses[9], "extracted_unclassified")
        self.assertEqual(statuses[10], "discovered_not_extracted")
        self.assertEqual(statuses[11], "extracted_not_interpreted")
        counts = document["coverage"]["table_coverage_statuses"]
        self.assertEqual(counts["extracted_unclassified"], 1)
        self.assertEqual(counts["discovered_not_extracted"], 1)
        self.assertEqual(counts["extracted_not_interpreted"], 1)
        self.assertIn("not_present", document["coverage"]["coverage_statuses_not_assessable"])
        self.assertIn("not_discovered", document["coverage"]["coverage_statuses_not_assessable"])

    def test_scoring_turnover_special_teams_and_stat_credit_team_dimensions(self):
        records = [{
            "record_kind": "event",
            "source_order": 12,
            "scoring_team": "UAB",
            "turnover_team": "Florida A&M",
            "defensive_touchdown_team": "Florida A&M",
            "kickoff_team": "UAB",
            "punt_team": "UAB",
            "kick_return_team": "Florida A&M",
            "stat_credit_team": "Florida A&M",
        }]
        document = build_game_source_document(records, [], teams=self.teams)
        attributions = {item["attribution_type"]: item for item in document["team_attributions"]}
        self.assertEqual(attributions["scoring_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["turnover_team"]["candidate_team_ids"], [22])
        self.assertEqual(attributions["defensive_scoring_team"]["candidate_team_ids"], [22])
        self.assertEqual(attributions["kicking_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["punting_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["kick_return_team"]["candidate_team_ids"], [22])
        self.assertEqual(attributions["credited_team"]["candidate_team_ids"], [22])

    def test_unclassified_table_rows_are_reported_as_extracted_not_missing(self):
        records = [{
            "record_kind": "event",
            "source_table_index": 14,
            "description": "Unfamiliar source row with preserved evidence",
            "source_table_inventory": [{
                "source_table_index": 14,
                "section_type": "unknown",
                "headers": ["Sequence", "Unfamiliar Detail"],
                "row_count": 1,
                "header_detected": True,
            }],
        }]
        document = build_game_source_document(records, [])
        table = next(
            item for item in document["table_inventory"]
            if item.get("source_table_index") == 14
        )
        self.assertEqual(table["coverage_status"], "extracted_unclassified")
        self.assertEqual(table["matched_source_record_count"], 1)
        self.assertEqual(table["extracted_record_count"], 1)
        self.assertEqual(
            document["coverage"]["table_coverage_statuses"]["extracted_unclassified"],
            1,
        )

    def test_table_without_stable_locator_is_not_assumed_extracted(self):
        document = build_game_source_document([{
            "source_table_inventory": [{
                "section_type": "team_statistics",
                "headers": ["First Downs"],
            }],
            "source_sections": [{
                "section_type": "team_statistics",
                "headers": ["First Downs"],
                "rows": [{"values": ["18"]}],
            }],
        }], [])
        table = document["table_inventory"][0]
        self.assertEqual(table["coverage_status"], "discovered_not_extracted")
        self.assertEqual(table["matched_section_count"], 0)

    def test_unavailable_pages_are_not_inferred_from_generic_warnings(self):
        records = [{
            "source_coverage": {
                "page_count": 3,
                "unreadable_pages": [2],
                "extraction_warnings": [
                    "Page 2 could not be read.",
                    "Some page elements were not classified.",
                ],
            },
        }]
        coverage = build_game_source_document(records, [], source_kind="pdf")["coverage"]
        self.assertEqual(coverage["unavailable_pages"], ["2"])
        self.assertEqual(coverage["page_coverage_statuses"]["unavailable"], 1)
        self.assertEqual(coverage["discovered_page_count"], 3)
        self.assertEqual(coverage["extraction_warning_count"], 2)

    def test_explicit_team_attribution_dimensions_remain_separate(self):
        records = [{
            "record_kind": "event",
            "source_order": 8,
            "home_team": "UAB",
            "away_team": "Florida A&M",
            "possession_team_name": "UAB",
            "defensive_team": "Florida A&M",
            "credited_team": "Florida A&M",
            "penalty_responsible_team": "UAB",
            "return_team": "Florida A&M",
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
        )
        attributions = {
            item["attribution_type"]: item
            for item in document["team_attributions"]
        }
        self.assertEqual(attributions["home_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["away_team"]["candidate_team_ids"], [22])
        self.assertEqual(attributions["possession_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["defensive_team"]["candidate_team_ids"], [22])
        self.assertEqual(attributions["credited_team"]["candidate_team_ids"], [22])
        self.assertEqual(attributions["penalty_responsible_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["return_team"]["candidate_team_ids"], [22])
        for attribution in attributions.values():
            self.assertEqual(attribution["team_assignment_status"], "candidate")
            self.assertIsNone(attribution["selected_team_id"])
            self.assertEqual(attribution["review_status"], "not_reviewed")
        coverage = document["coverage"]["team_attribution_coverage_statuses"]
        self.assertEqual(coverage["candidate"], len(attributions))
        self.assertEqual(coverage["resolved"], 0)
        self.assertEqual(coverage["unresolved"], 0)
        self.assertIn("requires an explicit accepted/confirmed decision", coverage["semantics"])
        self.assertNotEqual(
            attributions["possession_team"]["attribution_type"],
            attributions["defensive_team"]["attribution_type"],
        )

    def test_generic_team_columns_use_their_source_section_context(self):
        records = [{
            "source_sections": [{
                "section_type": "scoring_summary",
                "source_table_index": 1,
                "headers": ["Quarter", "Team", "Scoring Play"],
                "rows": [{"values": ["1", "UAB", "Smith 12 yd pass"]}],
            }, {
                "section_type": "team_statistics",
                "source_table_index": 2,
                "headers": ["Team", "First Downs"],
                "rows": [{"values": ["Florida A&M", "18"]}],
            }, {
                "section_type": "player_statistics",
                "source_table_index": 3,
                "headers": ["Player", "Team", "YDS"],
                "rows": [{"values": ["Deuce Bailey", "UAB", "120"]}],
            }],
        }]
        document = build_game_source_document(records, [], teams=self.teams, participants=self.participants)
        by_type = {}
        for item in document["team_attributions"]:
            by_type.setdefault(item["attribution_type"], []).append(item)
        self.assertEqual(by_type["scoring_team"][0]["candidate_team_ids"], [11])
        self.assertEqual(by_type["credited_team"][0]["candidate_team_ids"], [22])
        self.assertEqual(by_type["player_stat_team"][0]["candidate_team_ids"], [11])
        self.assertNotIn("possession_team", by_type)

    def test_multiple_player_role_columns_preserve_each_actor_and_role(self):
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "headers": ["Passer", "Receiver", "Tackler"],
                "rows": [{
                    "values": [
                        "Deuce Bailey", "Clayton Coppock", "Deuce Bailey",
                    ],
                }],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
        )
        identities = {
            item["source_name"]: set(item["roles"])
            for item in document["player_identities"]
        }
        self.assertIn("passer", identities["Deuce Bailey"])
        self.assertIn("tackler", identities["Deuce Bailey"])
        self.assertIn("receiver", identities["Clayton Coppock"])

    def test_explicit_player_alias_and_suffix_variants_are_supported(self):
        participants = [{
            "player_id": 404,
            "full_name": "Michael J Smith Jr.",
            "team_id": 11,
            "team_name": "UAB",
            "aliases": ["Mike Smith"],
        }]
        records = [{
            "source_sections": [{
                "section_type": "participation",
                "headers": ["Player", "Team"],
                "rows": [{"values": ["Mike Smith", "UAB"]}],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["candidate_player_ids"], [404])
        self.assertEqual(identity["selected_player_id"], 404)
        self.assertEqual(identity["status"], "matched")

    def test_player_identity_uses_middle_name_suffix_and_preferred_name_variants(self):
        participants = [{
            "player_id": 505,
            "full_name": "Michael J Smith Jr.",
            "first_name": "Michael",
            "middle_name": "J",
            "last_name": "Smith",
            "suffix": "Jr.",
            "preferred_name": "Mike Smith",
            "team_id": 11,
            "team_name": "UAB",
        }]
        records = [{
            "source_sections": [{
                "section_type": "participation",
                "headers": ["Player", "Team"],
                "rows": [
                    {"values": ["Michael Smith", "UAB"]},
                    {"values": ["Mike Smith", "UAB"]},
                ],
            }],
        }]
        document = build_game_source_document(records, [], teams=self.teams, participants=participants)
        identities = {item["source_name"]: item for item in document["player_identities"]}
        self.assertEqual(identities["Michael Smith"]["candidate_player_ids"], [505])
        self.assertEqual(identities["Michael Smith"]["confidence_basis"], "exact_name_plus_jersey_or_team")
        self.assertEqual(identities["Mike Smith"]["candidate_player_ids"], [505])
        self.assertEqual(identities["Mike Smith"]["confidence_basis"], "preferred_name_plus_jersey_or_team")
        self.assertEqual(identities["Mike Smith"]["status"], "matched")

    def test_initial_and_surname_abbreviation_matches_canonical_player(self):
        records = [{
            "source_sections": [{
                "section_type": "participation",
                "headers": ["Player"],
                "rows": [{"values": ["D. Bailey"]}],
            }],
        }]
        document = build_game_source_document(records, [], teams=self.teams, participants=self.participants)
        identity = document["player_identities"][0]
        self.assertEqual(identity["candidate_player_ids"], [101])
        self.assertEqual(identity["selected_player_id"], 101)
        self.assertEqual(identity["status"], "matched_team_unresolved")
        self.assertEqual(identity["confidence_basis"], "initial_abbreviation_only")
        self.assertIsNone(identity["confidence"])
        self.assertEqual(identity["confidence_status"], "not_calibrated")

    def test_near_spelling_is_not_fuzzy_auto_matched(self):
        records = [{
            "source_sections": [{
                "section_type": "participation",
                "headers": ["Player"],
                "rows": [{"values": ["Deuce Baily"]}],
            }],
        }]
        document = build_game_source_document(records, [], teams=self.teams, participants=self.participants)
        identity = document["player_identities"][0]
        self.assertEqual(identity["status"], "unmatched")
        self.assertIsNone(identity["selected_player_id"])
        self.assertEqual(identity["near_name_candidate_player_ids"], [101])
        self.assertEqual(identity["near_name_candidate_names"], ["Deuce Bailey"])
        self.assertEqual(identity["candidate_player_ids"], [])

    def test_source_player_identifiers_are_review_candidates_not_auto_matches(self):
        participants = [
            {
                **self.participants[0],
                "source_ids": {"sidearm": "athlete-101"},
            },
        ]
        records = [{
            "source_sections": [{
                "section_type": "participation",
                "headers": ["Player", "Provider Player ID"],
                "rows": [{"values": ["Unlisted Source Name", "athlete-101"]}],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=participants
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["source_player_ids"], ["athlete-101"])
        self.assertEqual(identity["source_identifier_candidate_player_ids"], [101])
        self.assertEqual(identity["candidate_player_ids"], [])
        self.assertEqual(identity["status"], "unmatched")
        self.assertIsNone(identity["selected_player_id"])

    def test_source_home_and_away_claims_are_validated_against_game_teams(self):
        teams = [
            {"id": 11, "name": "UAB", "abbreviation": "UAB", "game_role": "home"},
            {
                "id": 22, "name": "Florida A&M", "abbreviation": "FAMU",
                "game_role": "away",
            },
        ]
        matching = build_game_source_document(
            [{
                "record_kind": "game_metadata",
                "source_order": 1,
                "home_team": "UAB",
                "away_team": "Florida A&M",
            }],
            [],
            teams=teams,
        )
        validation = matching["coverage"]["game_identity_validation"]
        self.assertEqual(validation["status"], "candidate_match")
        self.assertEqual(validation["home_team"]["status"], "candidate_match")
        self.assertEqual(validation["away_team"]["status"], "candidate_match")
        self.assertEqual(validation["expected_team_ids"], ["11", "22"])

        conflicting = build_game_source_document(
            [{
                "record_kind": "game_metadata",
                "source_order": 1,
                "home_team": "Florida A&M",
                "away_team": "UAB",
            }],
            [],
            teams=teams,
        )
        validation = conflicting["coverage"]["game_identity_validation"]
        self.assertEqual(validation["status"], "conflict")
        self.assertEqual(validation["home_team"]["status"], "conflict")
        self.assertEqual(validation["away_team"]["status"], "conflict")

        absent = build_game_source_document(
            [{"record_kind": "game_metadata", "source_order": 1, "venue": "Stadium"}],
            [],
            teams=teams,
        )
        self.assertEqual(
            absent["coverage"]["game_identity_validation"]["status"],
            "not_provided",
        )

    def test_source_game_identity_does_not_hide_ambiguous_team_aliases(self):
        teams = [
            {"id": 11, "name": "UAB", "abbreviation": "UAB", "game_role": "home"},
            {
                "id": 22, "name": "Florida A&M", "abbreviation": "FAMU",
                "aliases": ["UAB"], "game_role": "away",
            },
        ]
        document = build_game_source_document(
            [{
                "record_kind": "game_metadata",
                "source_order": 1,
                "home_team": "UAB",
            }],
            [],
            teams=teams,
        )
        validation = document["coverage"]["game_identity_validation"]
        self.assertEqual(validation["status"], "ambiguous")
        self.assertEqual(validation["home_team"]["status"], "ambiguous_candidate")
        self.assertEqual(validation["home_team"]["candidate_team_ids"], ["11", "22"])

    def test_team_attribution_is_extracted_from_source_table_fields(self):
        records = [{
            "source_sections": [{
                "section_type": "game_metadata",
                "source_table_index": 4,
                "headers": ["Home Team", "Away Team", "Offense", "Defense"],
                "rows": [{
                    "source_row_index": 2,
                    "values": ["UAB", "Florida A&M", "UAB", "Florida A&M"],
                }],
            }],
        }]
        document = build_game_source_document(records, [], teams=self.teams)
        attributions = {
            item["attribution_type"]: item
            for item in document["team_attributions"]
        }
        self.assertEqual(attributions["home_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["away_team"]["candidate_team_ids"], [22])
        self.assertEqual(attributions["offensive_team"]["candidate_team_ids"], [11])
        self.assertEqual(attributions["defensive_team"]["candidate_team_ids"], [22])
        self.assertIn("/row:2/column:0", attributions["home_team"]["evidence_ref"])
        self.assertIn("Home Team: UAB", attributions["home_team"]["source_excerpt"])
        for attribution in attributions.values():
            self.assertIsNone(attribution["confidence"])
            self.assertEqual(attribution["confidence_status"], "not_calibrated")

    def test_additional_special_teams_and_turnover_roles_are_retained(self):
        events = [
            {"source_order": 1, "description": "Fumble forced by Clayton Coppock."},
            {"source_order": 2, "description": "Fumble recovered by Deuce Bailey."},
            {"source_order": 3, "description": "Punt blocked by Clayton Coppock."},
            {"source_order": 4, "description": "Kickoff held by Deuce Bailey."},
            {"source_order": 5, "description": "Long snap by Clayton Coppock."},
        ]
        document = build_game_source_document(
            [], events, teams=self.teams, participants=self.participants,
        )
        roles = {
            item["source_name"]: set(item["roles"])
            for item in document["player_identities"]
        }
        self.assertIn("forced_fumble_player", roles["Clayton Coppock"])
        self.assertIn("blocker", roles["Clayton Coppock"])
        self.assertIn("long_snapper", roles["Clayton Coppock"])
        self.assertIn("fumble_recovery_player", roles["Deuce Bailey"])
        self.assertIn("holder", roles["Deuce Bailey"])

    def test_optional_source_categories_are_not_required_for_valid_reconstruction(self):
        document = build_game_source_document([{
            "source_sections": [{
                "section_type": "game_metadata",
                "headers": ["Opponent"],
                "rows": [{"values": ["UAB"]}],
            }],
        }], [], source_kind="clipboard")
        self.assertEqual(document["coverage"]["source_fact_count"], 1)
        self.assertEqual(document["coverage"]["extraction_warning_count"], 0)
        self.assertEqual(document["coverage"]["unclassified_table_count"], 0)


    def test_conflicting_player_mention_cannot_be_overridden_by_later_clean_mention(self):
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "headers": ["Player", "Team", "No."],
                "rows": [
                    {"values": ["Deuce Bailey", "Florida A&M", "99"]},
                    {"values": ["Deuce Bailey", "UAB", "7"]},
                ],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["status"], "identity_context_conflict")
        self.assertIsNone(identity["selected_player_id"])
        self.assertEqual(identity["candidate_player_ids"], [101])
        self.assertEqual(identity["name_match_candidate_player_ids"], [101])
        self.assertEqual(len(identity["context_conflict_evidence_refs"]), 1)

    def test_clean_player_mention_cannot_hide_conflicting_later_mention(self):
        records = [{
            "source_sections": [{
                "section_type": "player_statistics",
                "headers": ["Player", "Team", "No."],
                "rows": [
                    {"values": ["Deuce Bailey", "UAB", "7"]},
                    {"values": ["Deuce Bailey", "Florida A&M", "99"]},
                ],
            }],
        }]
        document = build_game_source_document(
            records, [], teams=self.teams, participants=self.participants,
        )
        identity = document["player_identities"][0]
        self.assertEqual(identity["status"], "identity_context_conflict")
        self.assertIsNone(identity["selected_player_id"])
        self.assertEqual(identity["candidate_player_ids"], [101])
        self.assertEqual(len(identity["context_conflict_evidence_refs"]), 1)



    def test_repeated_pdf_page_diagnostics_are_deduplicated(self):
        diagnostic = {
            "page_number": 2, "selectable_text_status": "present",
            "ocr_attempted": True, "ocr_status": "failed",
        }
        coverage = {
            "page_count": 2,
            "page_extraction_diagnostics": [diagnostic],
        }
        document = build_game_source_document([
            {"record_kind": "source_page_context", "source_coverage": coverage},
            {"record_kind": "event", "source_coverage": coverage},
        ], [], source_kind="pdf")
        self.assertEqual(
            document["coverage"]["page_extraction_diagnostics"],
            [diagnostic],
        )


    def test_row_level_coverage_counts_distinct_rows_with_mixed_field_states(self):
        document = build_game_source_document([{
            "source_sections": [{
                "section_type": "game_events",
                "source_table_index": 8,
                "headers": ["Down", "YDS", "Mystery"],
                "rows": [
                    {"source_row_index": 10, "values": ["1", "7", "opaque"]},
                    {"source_row_index": 11, "values": ["", "4", ""]},
                ],
            }],
            "source_table_inventory": [{
                "source_table_index": 8,
                "section_type": "game_events",
                "row_count": 2,
                "headers": ["Down", "YDS", "Mystery"],
            }],
        }], [])
        apply_source_intelligence_coverage(document, {
            "fields": {
                "recognized_mappings": [{
                    "source_label": "Down", "canonical_field": "down",
                    "source": "test", "confidence": 1.0,
                }],
                "review_labels": [{
                    "source_label": "Mystery", "status": "ambiguous",
                    "explanation": "Multiple possible meanings.",
                }],
            },
            "stats": {"recognized_mappings": [], "review_labels": []},
        })
        stages = document["coverage"]["table_processing_stages"]
        self.assertEqual(stages["rows_discovered"], 2)
        self.assertEqual(stages["rows_with_extracted_fields"], 2)
        self.assertEqual(stages["rows_with_interpreted_fields"], 1)
        self.assertEqual(stages["rows_with_mapped_fields"], 1)
        self.assertEqual(stages["rows_with_unresolved_fields"], 1)
        self.assertEqual(stages["rows_with_excluded_fields"], 0)
        self.assertIn("Distinct source rows", stages["row_metric_semantics"])
        self.assertEqual(stages["field_processing_stages"]["mapped"], 1)
        self.assertEqual(stages["field_processing_stages"]["unresolved"], 1)


if __name__ == "__main__":
    unittest.main()
