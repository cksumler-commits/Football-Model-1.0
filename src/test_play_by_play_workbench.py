import json
import os
import time
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import play_by_play_standalone as standalone
from play_by_play_core import normalize_event
from play_by_play_import import _build_source_field_evidence
from play_by_play_standalone import PbpWorkbenchWidget
from play_by_play_import_dialog import PlayByPlayImportDialog


class PlayByPlayWorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = PbpWorkbenchWidget()

    def test_identity_and_team_review_controls_record_all_decision_types(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[
                {"player_id": 71, "full_name": "Deuce Bailey", "team_id": 11},
                {"player_id": 72, "full_name": "Clayton Coppock", "team_id": 22},
            ],
            teams=[
                {"id": 11, "name": "UAB"},
                {"id": 22, "name": "Florida A&M"},
            ],
            reviewer_user_id=9001,
        )
        identity = {
            "source_name": "Deuce Bailey",
            "candidate_player_ids": [71],
            "name_match_candidate_player_ids": [71],
            "candidate_names": ["Deuce Bailey"],
            "roles": ["ball_carrier"],
            "jersey_numbers": ["7"],
            "evidence_refs": ["event:1/text:0-12"],
            "selected_player_id": None,
            "identity_review_status": "not_reviewed",
            "status": "matched",
        }
        attribution = {
            "attribution_type": "possession_team",
            "source_label": "Possession Team",
            "source_value": "UAB",
            "candidate_team_ids": [11],
            "candidate_teams": ["UAB"],
            "selected_team_id": None,
            "team_assignment_status": "candidate",
            "review_status": "not_reviewed",
            "status": "source_reported_team_candidate",
            "evidence_ref": "record:1/field:possession_team/value:0",
        }
        self.widget.game_source_document = {
            "player_identities": [identity],
            "team_attributions": [attribution],
            "review_history": [],
        }
        self.widget.source_review_history = self.widget.game_source_document["review_history"]

        self.widget._populate_identity_team_review()
        self.assertIn("do not write", self.widget.source_review_scope_note.text())
        self.assertEqual(self.widget.identity_review_table.rowCount(), 1)
        self.assertEqual(self.widget.team_review_table.rowCount(), 1)
        self.widget.identity_review_table.setCurrentCell(0, 0)
        self.widget.team_review_table.setCurrentCell(0, 0)
        self.widget._show_identity_review_detail()
        self.widget._show_team_review_detail()
        self.assertTrue(self.widget.accept_identity_button.isEnabled())
        self.assertTrue(self.widget.correct_identity_button.isEnabled())
        self.assertTrue(self.widget.accept_team_button.isEnabled())
        self.assertTrue(self.widget.correct_team_button.isEnabled())

        player_key = self.widget._source_review_key("player_identity", identity)
        team_key = self.widget._source_review_key("team_attribution", attribution)
        with self.assertRaisesRegex(ValueError, "Accept is limited"):
            self.widget._record_source_review_decision(
                "player_identity", player_key, "accepted", 72
            )
        self.assertEqual(self.widget.source_review_history, [])
        self.widget._record_source_review_decision("player_identity", player_key, "accepted", 71)
        self.assertEqual(identity["selected_player_id"], 71)
        self.assertEqual(identity["identity_review_status"], "accepted")
        self.assertEqual(identity["source_name"], "Deuce Bailey")

        self.widget._record_source_review_decision("player_identity", player_key, "corrected", 72)
        self.assertEqual(identity["selected_player_id"], 72)
        self.assertEqual(identity["resolved_player_name"], "Clayton Coppock")

        self.widget._record_source_review_decision("team_attribution", team_key, "accepted", 11)
        self.assertEqual(attribution["selected_team_id"], 11)
        self.assertEqual(attribution["team_assignment_status"], "resolved")
        self.assertEqual(attribution["status"], "source_reported_team_candidate")

        self.widget._record_source_review_decision("team_attribution", team_key, "corrected", 22)
        self.assertEqual(attribution["selected_team_id"], 22)
        self.assertEqual(attribution["selected_team_name"], "Florida A&M")
        self.assertEqual(attribution["status"], "source_reported_team_candidate")
        self.assertEqual(
            self.widget.game_source_document["coverage"]["team_attribution_coverage_statuses"]["resolved"],
            1,
        )

        self.widget._record_source_review_decision("player_identity", player_key, "rejected")
        self.assertIsNone(identity["selected_player_id"])
        self.assertEqual(identity["identity_resolution_status"], "rejected")
        self.widget._record_source_review_decision("team_attribution", team_key, "ignored")
        self.assertEqual(attribution["team_assignment_status"], "ignored")
        self.assertEqual(len(self.widget.source_review_history), 6)
        self.assertEqual(self.widget.source_review_history[0]["reviewer_user_id"], 9001)
        self.assertEqual(self.widget.source_review_history[-1]["before_payload"]["team_assignment_status"], "resolved")
        self.assertEqual(self.widget.source_review_history[-1]["after_payload"]["team_assignment_status"], "ignored")
        self.assertTrue(all(entry.get("source_snapshot") for entry in self.widget.source_review_history))
        self.assertEqual(
            self.widget.game_source_document["coverage"]["identity_review_statuses"]["rejected"],
            1,
        )
        self.assertEqual(
            self.widget.game_source_document["coverage"]["team_attribution_coverage_statuses"]["ignored"],
            1,
        )

    def test_ambiguous_review_candidates_are_not_preselected(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[
                {
                    "player_id": 71, "full_name": "Deuce Bailey",
                    "team_name": "UAB", "jersey_number_snapshot": "7",
                },
                {
                    "player_id": 72, "full_name": "Deuce Bailey",
                    "team_name": "Florida A&M", "jersey_number_snapshot": "11",
                },
            ],
            teams=[
                {"id": 11, "name": "UAB"},
                {"id": 22, "name": "Florida A&M"},
            ],
        )
        identity = {
            "source_name": "Deuce Bailey",
            "candidate_player_ids": [71, 72],
            "candidate_names": ["Deuce Bailey", "Deuce Bailey"],
            "roles": ["ball_carrier"],
            "evidence_refs": ["event:1/text:0-12"],
            "identity_review_status": "not_reviewed",
            "status": "ambiguous",
        }
        attribution = {
            "attribution_type": "credited_team",
            "source_label": "Team",
            "source_value": "UAB / Florida A&M",
            "candidate_team_ids": [11, 22],
            "candidate_teams": ["UAB", "Florida A&M"],
            "team_assignment_status": "candidate",
            "review_status": "not_reviewed",
            "evidence_ref": "record:1/field:team/value:0",
        }
        self.widget.game_source_document = {
            "player_identities": [identity],
            "team_attributions": [attribution],
            "coverage": {},
            "review_history": [],
        }
        self.widget.source_review_history = []
        self.widget._populate_identity_team_review()
        self.widget.identity_review_table.setCurrentCell(0, 0)
        self.widget.team_review_table.setCurrentCell(0, 0)
        self.widget._show_identity_review_detail()
        self.widget._show_team_review_detail()
        self.assertIsNone(self.widget.identity_player_choice.currentData())
        self.assertIn("UAB", self.widget.identity_player_choice.itemText(1))
        self.assertIn("Florida A&M", self.widget.identity_player_choice.itemText(2))
        self.assertIsNone(self.widget.team_choice.currentData())
        self.assertTrue(self.widget.accept_identity_button.isEnabled())
        self.assertTrue(self.widget.accept_team_button.isEnabled())

    def test_changed_identity_evidence_does_not_reapply_stale_review(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[{"player_id": 71, "full_name": "Deuce Bailey"}],
            teams=[{"id": 11, "name": "UAB"}],
        )
        identity = {
            "source_name": "Deuce Bailey",
            "candidate_player_ids": [71],
            "name_match_candidate_player_ids": [71],
            "roles": ["ball_carrier"],
            "jersey_numbers": ["7"],
            "evidence_refs": ["event:1/text:0-12"],
            "source_evidence": [{
                "evidence_ref": "event:1/text:0-12",
                "source_excerpt": "Deuce Bailey rushes for 5 yards",
                "source_role": "ball_carrier",
            }],
            "identity_review_status": "not_reviewed",
            "status": "matched",
        }
        self.widget.game_source_document = {
            "player_identities": [identity],
            "team_attributions": [],
            "coverage": {},
            "review_history": [],
        }
        self.widget.source_review_history = []
        key = self.widget._source_review_key("player_identity", identity)
        self.widget._record_source_review_decision("player_identity", key, "accepted", 71)

        changed_identity = dict(identity)
        # The source wording and locator are unchanged; only the newly
        # discovered review candidates changed. Old acceptance must not replay.
        changed_identity["near_name_candidate_player_ids"] = [72]
        changed_identity["source_identifier_candidate_player_ids"] = [73]
        changed_identity["source_player_ids"] = ["provider-73"]
        changed_identity["selected_player_id"] = None
        changed_identity["identity_review_status"] = "not_reviewed"
        self.widget.game_source_document = {
            "player_identities": [changed_identity],
            "team_attributions": [],
            "coverage": {},
            "review_history": [],
        }
        self.widget._reapply_source_review_history()
        self.assertIsNone(changed_identity.get("selected_player_id"))
        self.assertEqual(changed_identity["identity_review_status"], "not_reviewed")
        self.assertEqual(len(self.widget.source_review_history), 1)

    def test_identity_review_table_labels_spelling_and_source_id_suggestions(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[
                {"player_id": 71, "full_name": "Deuce Bailey", "team_name": "UAB"},
                {"player_id": 72, "full_name": "Clayton Coppock", "team_name": "Florida A&M"},
            ],
            teams=[{"id": 11, "name": "UAB"}, {"id": 22, "name": "Florida A&M"}],
        )
        self.widget.game_source_document = {
            "player_identities": [{
                "source_name": "Deuce Baily",
                "candidate_player_ids": [],
                "name_match_candidate_player_ids": [],
                "near_name_candidate_player_ids": [71],
                "source_identifier_candidate_player_ids": [72],
                "near_name_candidate_names": ["Deuce Bailey"],
                "source_identifier_candidate_names": ["Clayton Coppock"],
                "roles": ["ball_carrier"],
                "evidence_refs": ["event:1/text:0-12"],
                "identity_review_status": "not_reviewed",
                "status": "unmatched",
            }],
            "team_attributions": [],
            "coverage": {},
        }
        self.widget._populate_identity_team_review()
        labels = self.widget.identity_review_table.item(0, 2).text()
        self.assertIn("Deuce Bailey", labels)
        self.assertIn("possible spelling", labels)
        self.assertIn("Clayton Coppock", labels)
        self.assertIn("source ID suggestion", labels)

    def test_source_identifier_suggestion_can_be_accepted_and_replayed(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[{"player_id": 73, "full_name": "Jordan Smith"}],
            teams=[{"id": 11, "name": "UAB"}],
        )
        identity = {
            "source_name": "Unlisted Source Name",
            "candidate_player_ids": [],
            "name_match_candidate_player_ids": [],
            "near_name_candidate_player_ids": [],
            "source_identifier_candidate_player_ids": [73],
            "source_player_ids": ["provider-73"],
            "roles": ["listed_participant"],
            "jersey_numbers": [],
            "evidence_refs": ["record:1/section:1/row:1"],
            "source_evidence": [{
                "evidence_ref": "record:1/section:1/row:1",
                "source_excerpt": "Unlisted Source Name · provider-73",
            }],
            "identity_review_status": "not_reviewed",
            "status": "unmatched",
        }
        self.widget.game_source_document = {
            "player_identities": [identity],
            "team_attributions": [],
            "coverage": {},
            "review_history": [],
        }
        self.widget.source_review_history = []
        key = self.widget._source_review_key("player_identity", identity)
        self.widget._record_source_review_decision(
            "player_identity", key, "accepted", 73
        )
        self.assertEqual(identity["selected_player_id"], 73)
        identity["selected_player_id"] = None
        identity["identity_review_status"] = "not_reviewed"
        identity["review_status"] = None
        self.widget._reapply_source_review_history()
        self.assertEqual(identity["selected_player_id"], 73)
        self.assertEqual(identity["identity_review_status"], "accepted")

    def test_changed_team_candidates_do_not_reapply_stale_review(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            teams=[
                {"id": 11, "name": "UAB"},
                {"id": 22, "name": "Florida A&M"},
            ],
        )
        attribution = {
            "attribution_type": "possession_team",
            "source_label": "Possession Team",
            "source_value": "UAB",
            "source_excerpt": "Possession: UAB",
            "candidate_team_ids": [11],
            "candidate_teams": ["UAB"],
            "evidence_ref": "record:1/field:possession_team/value:0",
            "team_assignment_status": "candidate",
            "review_status": "not_reviewed",
        }
        self.widget.game_source_document = {
            "player_identities": [],
            "team_attributions": [attribution],
            "coverage": {},
            "review_history": [],
        }
        self.widget.source_review_history = []
        key = self.widget._source_review_key("team_attribution", attribution)
        self.widget._record_source_review_decision(
            "team_attribution", key, "accepted", 11
        )

        changed_attribution = dict(attribution)
        changed_attribution["candidate_team_ids"] = [11, 22]
        changed_attribution["candidate_teams"] = ["UAB", "Florida A&M"]
        changed_attribution["selected_team_id"] = None
        changed_attribution["team_assignment_status"] = "candidate"
        changed_attribution["review_status"] = "not_reviewed"
        self.widget.game_source_document = {
            "player_identities": [],
            "team_attributions": [changed_attribution],
            "coverage": {},
            "review_history": [],
        }
        self.widget._reapply_source_review_history()
        self.assertIsNone(changed_attribution.get("selected_team_id"))
        self.assertEqual(changed_attribution["review_status"], "not_reviewed")
        self.assertEqual(len(self.widget.source_review_history), 1)

    def test_review_replay_requires_current_game_participant_and_team(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[{"player_id": 71, "full_name": "Deuce Bailey"}],
            teams=[{"id": 11, "name": "UAB"}, {"id": 22, "name": "Florida A&M"}],
        )
        identity = {
            "source_name": "Deuce Bailey",
            "candidate_player_ids": [71],
            "name_match_candidate_player_ids": [71],
            "roles": ["ball_carrier"],
            "jersey_numbers": ["7"],
            "evidence_refs": ["event:1/text:0-12"],
            "source_evidence": [{
                "evidence_ref": "event:1/text:0-12",
                "source_excerpt": "Deuce Bailey rushes for 5 yards",
                "source_role": "ball_carrier",
            }],
            "identity_review_status": "not_reviewed",
            "status": "matched",
        }
        attribution = {
            "attribution_type": "possession_team",
            "source_label": "Possession Team",
            "source_value": "UAB",
            "source_excerpt": "Possession: UAB",
            "candidate_team_ids": [11],
            "candidate_teams": ["UAB"],
            "evidence_ref": "record:1/field:possession_team/value:0",
            "team_assignment_status": "candidate",
            "review_status": "not_reviewed",
        }
        self.widget.game_source_document = {
            "player_identities": [identity],
            "team_attributions": [attribution],
            "coverage": {},
            "review_history": [],
        }
        self.widget.source_review_history = []
        self.widget._record_source_review_decision(
            "player_identity",
            self.widget._source_review_key("player_identity", identity),
            "accepted",
            71,
        )
        self.widget._record_source_review_decision(
            "team_attribution",
            self.widget._source_review_key("team_attribution", attribution),
            "accepted",
            11,
        )

        stale_identity = dict(identity)
        stale_identity["selected_player_id"] = None
        stale_identity["identity_review_status"] = "not_reviewed"
        stale_attribution = dict(attribution)
        stale_attribution["selected_team_id"] = None
        stale_attribution["team_assignment_status"] = "candidate"
        stale_attribution["review_status"] = "not_reviewed"
        self.widget.game_source_document = {
            "player_identities": [stale_identity],
            "team_attributions": [stale_attribution],
            "coverage": {},
            "review_history": [],
        }
        self.widget.game_participants = []
        self.widget.game_teams = []

        self.widget._reapply_source_review_history()

        self.assertIsNone(stale_identity.get("selected_player_id"))
        self.assertEqual(stale_identity["identity_review_status"], "not_reviewed")
        self.assertIsNone(stale_attribution.get("selected_team_id"))
        self.assertEqual(stale_attribution["review_status"], "not_reviewed")
        self.assertEqual(len(self.widget.source_review_history), 2)

    def test_source_identity_and_team_decisions_survive_same_source_reextraction(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[{
                "player_id": 71, "full_name": "Deuce Bailey",
                "team_id": 11, "team_name": "UAB", "jersey_number_snapshot": "7",
            }],
            teams=[
                {"id": 11, "name": "UAB", "abbreviation": "UAB", "aliases": []},
                {"id": 22, "name": "Florida A&M", "abbreviation": "FAMU", "aliases": []},
            ],
        )
        source = {
            "record_kind": "event",
            "description": "Deuce Bailey rushes left for 5 yards",
            "possession_team_name": "UAB",
            "source_sequence": 1,
        }
        self.widget._load_preview("clipboard", "same source payload", [source])
        identity = self.widget.game_source_document["player_identities"][0]
        attribution = self.widget.game_source_document["team_attributions"][0]
        self.widget.identity_review_table.setCurrentCell(0, 0)
        self.widget._show_identity_review_detail()
        self.assertIn(
            "Deuce Bailey rushes left for 5 yards",
            self.widget.identity_review_detail.toPlainText(),
        )
        self.assertEqual(
            self.widget.identity_review_table.rowCount(),
            len(self.widget.game_source_document["player_identities"]),
        )
        self.widget.team_review_table.setCurrentCell(0, 0)
        self.widget._show_team_review_detail()
        self.assertIn(
            "Deuce Bailey rushes left for 5 yards",
            self.widget.team_review_detail.toPlainText(),
        )
        player_key = self.widget._source_review_key("player_identity", identity)
        team_key = self.widget._source_review_key("team_attribution", attribution)
        self.widget._record_source_review_decision("player_identity", player_key, "accepted", 71)
        self.widget._record_source_review_decision("team_attribution", team_key, "accepted", 11)

        self.widget._load_preview("clipboard", "different source payload", [dict(source)])
        self.assertEqual(self.widget.game_source_document["review_history"], [])
        self.widget._load_preview("clipboard", "same source payload", [dict(source)])
        identity_after = self.widget.game_source_document["player_identities"][0]
        attribution_after = self.widget.game_source_document["team_attributions"][0]
        self.assertEqual(identity_after["selected_player_id"], 71)
        self.assertEqual(identity_after["identity_review_status"], "accepted")
        self.assertEqual(attribution_after["selected_team_id"], 11)
        self.assertEqual(attribution_after["review_status"], "accepted")
        self.assertEqual(len(self.widget.game_source_document["review_history"]), 2)
        payload = self.widget._system_preview_payload()
        self.assertEqual(
            len(payload["game_source_document"]["review_history"]), 2
        )
        self.assertEqual(
            len(payload["source_intelligence_metadata"]["game_source_document"]["review_history"]),
            2,
        )

    def test_large_source_tables_are_paginated_and_remain_navigable(self):
        table = self.widget.source_table
        for index in range(450):
            self.widget._add_row(
                table,
                [index, "event", "Test provider", 0, f"Source row {index}"],
                {"source_record_index": index},
            )
        self.assertEqual(table.rowCount(), 200)
        self.assertEqual(table._page_selector.count(), 3)
        table._page_selector.setCurrentIndex(2)
        self.assertEqual(table.rowCount(), 50)
        self.assertEqual(table.item(0, 0).text(), "400")
        self.assertEqual(
            table.item(0, 0).data(standalone.Qt.ItemDataRole.UserRole),
            {"source_record_index": 400},
        )
        self.widget._clear_table(table)
        self.assertEqual(table.rowCount(), 0)
        self.assertEqual(table._page_selector.count(), 1)

    def test_standalone_reconstructs_game_document_and_compacts_event_evidence(self):
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            participants=[{
                "player_id": 71, "full_name": "Deuce Bailey",
                "team_id": 11, "team_name": "UAB",
                "jersey_number_snapshot": "7",
            }],
            teams=[
                {"id": 11, "name": "UAB", "abbreviation": "UAB", "aliases": []},
                {"id": 22, "name": "Florida A&M", "abbreviation": "FAMU", "aliases": []},
            ],
        )
        context = {
            "record_kind": "source_page_context",
            "source_rendered_html": "<html>" + ("x" * 50000) + "</html>",
            "source_sections": [{
                "section_type": "game_metadata",
                "title": "Game Information",
                "headers": ["Kickoff", "Stadium", "Wind"],
                "rows": [{"values": ["6:00 PM", "Protective Stadium", "NW 8 mph"]}],
            }],
        }
        event_record = {
            "record_kind": "event",
            "description": "Deuce Bailey rushes left for 5 yards",
            "quarter": 1,
            "yards_gained": 5,
            "possession_team_name": "UAB",
            "source_rendered_html": "<html>" + ("y" * 50000) + "</html>",
        }
        self.widget._load_preview("website", "https://example.test/game", [context, event_record])
        event = self.widget.events[0]
        self.assertNotIn("source_rendered_html", event["source_record"])
        self.assertNotIn("raw_payload", event)
        self.assertIn("source_rendered_html", self.widget.records[1])
        document = self.widget.game_source_document
        self.assertEqual(document["coverage"]["source_fact_count"], 3)
        self.assertEqual(document["teams"][0]["name"], "UAB")
        self.assertEqual(document["player_identities"][0]["candidate_player_ids"], [71])
        payload = self.widget._system_preview_payload()
        self.assertIn("game_source_document", payload)
        self.assertEqual(payload["game_source_document"]["fact_count"], 3)
        self.assertNotIn("facts", payload["game_source_document"])
        self.assertNotIn("sections", payload["game_source_document"])
        metadata = self.widget._source_intelligence_metadata()["game_source_document"]
        self.assertEqual(metadata["fact_count"], 3)
        self.assertIn("team_attributions", metadata)
        self.assertTrue(metadata["team_attributions"])
        self.assertNotIn("facts", metadata)
        self.assertIn("Reconstructed Game", [self.widget.navigation.item(i).text()
                                              for i in range(self.widget.navigation.count())])

    def test_reconstructed_game_displays_ocr_confidence_as_not_scored(self):
        self.widget._run_intelligence = lambda: None
        self.widget._load_preview(
            "pdf",
            "ocr-confidence.pdf",
            [{
                "record_kind": "source_page_context",
                "source_coverage": {
                    "page_count": 1,
                    "page_extraction_diagnostics": [{
                        "page_number": 1,
                        "selectable_text_status": "sparse",
                        "selectable_word_count": 2,
                        "ocr_attempted": True,
                        "ocr_status": "succeeded",
                        "ocr_added_line_count": 2,
                    }],
                },
                "source_sections": [{
                    "section_type": "game_metadata",
                    "source_page": 1,
                    "headers": ["Venue"],
                    "rows": [{"values": ["Example Stadium"]}],
                }],
            }],
        )
        rendered = self.widget.game_document_text.toPlainText()
        self.assertIn("confidence not scored", rendered)
        self.assertIn("ocr_assisted_source_text_requires_review", rendered)
        self.assertIn("TEAM ATTRIBUTION COVERAGE STATES", rendered)

    def test_reconstructed_game_displays_source_relative_coverage_states(self):
        self.widget._run_intelligence = lambda: None
        self.widget.set_game_context(
            "UAB vs Florida A&M",
            teams=[
                {"id": 11, "name": "UAB", "game_role": "home"},
                {"id": 22, "name": "Florida A&M", "game_role": "away"},
            ],
        )
        self.widget._load_preview(
            "pdf",
            "coverage-review.pdf",
            [{
                "record_kind": "source_page_context",
                "source_table_inventory": [
                    {"source_table_index": 1, "source_page": 1,
                     "section_type": "unknown", "headers": ["Mystery"], "row_count": 1},
                    {"source_table_index": 2, "source_page": 1,
                     "section_type": "team_statistics", "headers": ["First Downs"], "row_count": 1},
                    {"source_table_index": 3, "source_page": 2,
                     "section_type": "player_statistics", "headers": ["Player", "YDS"], "row_count": 1},
                ],
                "source_sections": [{
                    "section_type": "unknown", "source_table_index": 1,
                    "source_page": 1, "headers": ["Mystery"],
                    "rows": [{"values": ["unclassified"]}],
                }, {
                    "section_type": "player_statistics", "source_table_index": 3,
                    "source_page": 2, "headers": ["Player", "YDS"],
                    "rows": [{"values": ["Jane Player", "42"]}],
                }],
                "source_coverage": {
                    "page_count": 2,
                    "unreadable_pages": [2],
                    "extraction_warnings": ["Page 2 text layer unavailable."],
                    "page_extraction_diagnostics": [{
                        "page_number": 1, "selectable_text_status": "present",
                        "selectable_word_count": 8, "ocr_attempted": True,
                        "ocr_status": "succeeded", "ocr_added_line_count": 2,
                    }],
                },
            }],
        )
        rendered = self.widget.game_document_text.toPlainText()
        self.assertIn("SOURCE COVERAGE STATES", rendered)
        self.assertIn("Discovered Not Extracted: 1", rendered)
        self.assertIn("Extracted Unclassified: 1", rendered)
        self.assertIn("Extracted Not Interpreted: 1", rendered)
        self.assertIn("Unavailable: 1", rendered)
        self.assertIn("Unavailable pages: 2", rendered)
        self.assertIn("Table 1", rendered)
        self.assertIn("discovered_not_extracted", rendered)
        self.assertIn("ROW AND FIELD PROCESSING COVERAGE", rendered)
        self.assertIn("Rows Discovered: 3", rendered)
        self.assertIn("PDF PAGE EXTRACTION DIAGNOSTICS", rendered)
        self.assertIn("OCR status succeeded", rendered)
        self.assertIn("SOURCE GAME IDENTITY VALIDATION", rendered)
        self.assertIn("Overall: not_provided", rendered)

    def test_preview_corrections_survive_reextracting_the_same_source(self):
        source_record = {
            "record_kind": "event",
            "source_sequence": "7",
            "description": "Deuce Bailey rush for 5 yards",
            "quarter": 1,
            "clock": "10:00",
            "yards_gained": 5,
        }
        self.widget._load_preview(
            "clipboard", "same original source", [source_record]
        )
        event = self.widget.events[0]
        event["review_changes"] = [{
            "yards_gained": {"before": 5, "after": 9},
        }]
        event["yards_gained"] = 9
        event["review_status"] = "corrected_in_preview"

        self.widget._load_preview(
            "clipboard", "same original source", [source_record]
        )
        refreshed = self.widget.events[0]
        self.assertEqual(refreshed["yards_gained"], 9)
        self.assertEqual(refreshed["review_status"], "corrected_in_preview")
        self.assertEqual(
            refreshed["review_changes"][0]["yards_gained"]["after"], 9
        )
        self.assertEqual(
            refreshed["source_record"]["yards_gained"], 5
        )

    def test_reconstructed_game_section_navigation_bounds_large_documents(self):
        sections = [{
            "section_type": "team_statistics",
            "title": f"Team Statistics Page {index}",
            "source_page": index,
            "headers": ["First Downs"],
            "rows": [{"values": [str(index)]}],
        } for index in range(1, 61)]
        self.widget._load_preview(
            "pdf",
            "large-gamebook.pdf",
            [{
                "record_kind": "source_page_context",
                "source_sections": sections,
            }],
        )
        self.assertEqual(self.widget.game_document_filter.count(), 61)
        self.assertIn("first 50 of 60 sections", self.widget.game_document_text.toPlainText())
        self.widget.game_document_filter.setCurrentIndex(60)
        self.app.processEvents()
        rendered = self.widget.game_document_text.toPlainText()
        self.assertIn("Team Statistics Page 60", rendered)
        self.assertNotIn("Team Statistics Page 1 ·", rendered)

    def test_main_import_dialog_uses_structured_review_tabs(self):
        dialog = PlayByPlayImportDialog(
            organization_id=1,
            game_id=1,
            get_connection=lambda: None,
        )
        headers = [
            dialog.table.horizontalHeaderItem(index).text()
            for index in range(dialog.table.columnCount())
        ]
        self.assertNotIn("Description", headers)
        self.assertIn("Ball Carrier", headers)
        self.assertIn("Passer", headers)
        self.assertIn("Receiver", headers)
        self.assertEqual(
            [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())],
            ["Plays & Events", "Statistics", "Source Evidence"],
        )
        self.assertIsNotNone(dialog.source_evidence_preview)
        self.assertIsNotNone(dialog.stat_detail_preview)
        dialog.close()

    def test_widget_has_layout_and_import_is_disabled_in_preview_mode(self):
        self.assertIsNotNone(self.widget.layout())
        self.assertFalse(self.widget.import_button.isEnabled())

    def test_host_game_roster_enriches_participant_interpretation(self):
        self.widget.set_game_context(
            "Game #12 · Team A vs Team B",
            participants=[
                {
                    "player_id": 101, "full_name": "Deuce Bailey",
                    "first_name": "Deuce", "last_name": "Bailey",
                    "team_name": "Team A", "jersey_number_snapshot": "7",
                },
                {
                    "player_id": 102, "full_name": "Clayton Coppock",
                    "first_name": "Clayton", "last_name": "Coppock",
                    "team_name": "Team A", "jersey_number_snapshot": "21",
                },
            ],
            teams=[
                {"id": 1, "name": "Team A", "abbreviation": "TMA", "aliases": ["A"]},
                {"id": 2, "name": "Team B", "abbreviation": "TMB", "aliases": ["B"]},
            ],
        )
        source_record = {
            "record_kind": "event",
            "description": "Deuce Bailey pass complete short right to Clayton Coppock for 12 yards",
            "quarter": 2,
            "clock": "08:14",
            "down": 2,
            "distance": 7,
            "yards_gained": 12,
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "rushing",
                "headers": ["Player", "ATT", "YDS"],
                "rows": [
                    {"source_row_index": 1, "values": ["Bailey, Deuce", "5", "22"]},
                    {"source_row_index": 2, "values": ["Coppock, Clayton", "2", "8"]},
                    {"source_row_index": 3, "values": ["Unknown Player", "1", "3"]},
                ],
            }],
        }
        self.widget._load_preview("clipboard", "sample source", [source_record])

        headers = [
            self.widget.plays_table.horizontalHeaderItem(index).text()
            for index in range(self.widget.plays_table.columnCount())
        ]
        row = 0
        self.assertEqual(
            self.widget.plays_table.item(row, headers.index("Passer")).text(),
            "Deuce Bailey",
        )
        self.assertEqual(
            self.widget.plays_table.item(row, headers.index("Receiver")).text(),
            "Clayton Coppock",
        )
        self.assertEqual(self.widget.game_team_labels, ["Team A", "TMA", "A", "Team B", "TMB", "B"])
        identity_headers = [
            self.widget.participants_table.horizontalHeaderItem(index).text()
            for index in range(self.widget.participants_table.columnCount())
        ]
        status_column = identity_headers.index("Identity status")
        self.assertIn("Matched · Deuce Bailey · #7", self.widget.participants_table.item(0, status_column).text())
        self.assertIn("Matched · Clayton Coppock · #21", self.widget.participants_table.item(1, status_column).text())
        self.assertEqual(
            self.widget.participants_table.item(2, status_column).text(),
            "Unmatched · roster review required",
        )
        self.assertEqual(
            self.widget.participants_table.item(0, 0).data(256)["matched_game_player_id"],
            101,
        )

    def test_host_handoff_stages_only_after_explicit_import_click(self):
        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, *args):
                return None

            def fetchone(self):
                return ("Test Game", "Opponent", 2026, "2026-09-05")

        class FakeConnection:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def cursor(self):
                return FakeCursor()

        with (
            mock.patch.object(
                standalone, "_load_game_participants", return_value=[]
            ),
            mock.patch.object(
                standalone, "_load_game_team_context", return_value=[]
            ),
            mock.patch.object(
                standalone, "stage_reviewed_pbp_preview", return_value=123
            ) as stage_preview,
        ):
            dialog = standalone.PbpWorkbenchHostDialog(
                organization_id=1,
                game_id=99,
                connection_factory=FakeConnection,
                user_id=7,
            )
            self.assertFalse(dialog.workbench.import_button.isEnabled())
            stage_preview.assert_not_called()

            context_record = {
                "record_kind": "source_page_context",
                "source_sections": [{"section_type": "game_metadata", "headers": ["Venue"]}],
                "source_note": "preserve this context",
            }
            first_source_record = {
                "record_kind": "event",
                "description": "Smith rushes left for 5 yards",
                "quarter": 1,
                "distance": 10,
            }
            second_source_record = {
                "record_kind": "event",
                "description": "Jones rushes right for 9 yards",
                "quarter": 1,
                "distance": 4,
                "yards_gained": 9,
            }
            dialog.workbench._load_preview(
                "clipboard",
                "sample source",
                [context_record, first_source_record, second_source_record],
            )
            self.assertTrue(dialog.workbench.import_button.isEnabled())
            self.assertEqual(
                [event["source_order"] for event in dialog.workbench.events],
                [2, 3],
            )
            stage_preview.assert_not_called()

            # Multiple independent corrections to one event and another event
            # remain preview-only until explicit handoff.
            first_event, second_event = dialog.workbench.events
            for event, field, corrected_value in (
                (first_event, "distance", "7"),
                (first_event, "down", "2"),
                (second_event, "yards_gained", "11"),
            ):
                dialog.workbench.selected_play = event
                for review_field, editor in dialog.workbench.review_fields.items():
                    value = event.get(review_field)
                    editor.setText("" if value is None else str(value))
                dialog.workbench.review_event_type.setCurrentText(event["event_type"])
                dialog.workbench.review_fields[field].setText(corrected_value)
                dialog.workbench._apply_play_review()
            self.assertEqual(first_event["distance"], 7)
            self.assertEqual(first_event["down"], 2)
            self.assertEqual(second_event["yards_gained"], 11)
            self.assertEqual(first_source_record["distance"], 10)
            self.assertNotIn("down", first_source_record)
            self.assertEqual(second_source_record["yards_gained"], 9)
            self.assertEqual(len(first_event["review_changes"]), 2)
            self.assertEqual(first_event["review_changes"][0]["distance"], {
                "before": 10, "after": 7,
            })
            self.assertEqual(first_event["review_changes"][1]["down"], {
                "before": None, "after": 2,
            })
            stage_preview.assert_not_called()

            dialog.workbench._source_document_content = "raw clipboard evidence"
            dialog.workbench.import_button.click()

            self.assertEqual(dialog.staged_batch_id, 123)
            stage_preview.assert_called_once()
            self.assertEqual(stage_preview.call_args.args[1:3], (1, 99))
            payload = stage_preview.call_args.args[3]
            self.assertFalse(payload["database_writes"])
            self.assertEqual(payload["source_document_content"], "raw clipboard evidence")
            self.assertEqual(payload["source_record_count"], 3)
            reviewed_records = payload["reviewed_source_records"]
            self.assertEqual(len(reviewed_records), 3)
            self.assertEqual(reviewed_records[0]["source_note"], "preserve this context")
            self.assertNotIn("preview_review_changes", reviewed_records[0])
            self.assertEqual(reviewed_records[1]["record_kind"], "event")
            self.assertEqual(reviewed_records[1]["distance"], 7)
            self.assertEqual(reviewed_records[1]["down"], 2)
            self.assertEqual(reviewed_records[1]["preview_review_changes"], [
                {"distance": {"before": 10, "after": 7}},
                {"down": {"before": None, "after": 2}},
            ])
            self.assertEqual(reviewed_records[2]["record_kind"], "event")
            self.assertEqual(reviewed_records[2]["yards_gained"], 11)
            self.assertEqual(reviewed_records[2]["preview_review_changes"], [
                {"yards_gained": {"before": 9, "after": 11}},
            ])
            self.assertEqual(payload["source_document_content"], "raw clipboard evidence")
            self.assertEqual(payload["source_context_records"], [context_record])
            self.assertEqual(context_record["source_note"], "preserve this context")
            self.assertEqual(first_source_record["distance"], 10)
            self.assertEqual(second_source_record["yards_gained"], 9)

    def test_source_field_evidence_counts_all_values_but_bounds_unique_samples(self):
        rows = [[str(index % 15)] for index in range(20)]
        evidence = _build_source_field_evidence(["Down"], rows)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["observed_value_count"], 20)
        self.assertEqual(evidence[0]["sampled_value_count"], 12)
        self.assertEqual(evidence[0]["sample_values"], [str(index) for index in range(12)])

    def test_source_field_audit_accounts_for_mapped_unmapped_and_unknown_columns(self):
        records = [{
            "record_kind": "event",
            "source_table_index": 2,
            "source_field_values": {
                "Qtr": "1",
                "Drive Result Detail": "Punt",
            },
            "source_field_evidence": [{
                "source_label": "Qtr",
                "sample_values": ["1"],
                "sampled_value_count": 1,
                "observed_value_count": 3,
                "source_table_index": 2,
            }],
            "source_sections": [{
                "section_type": "player_statistics",
                "source_table_index": 4,
                "headers": ["Player", "Cmp", "Special Source Metric"],
                "rows": [{
                    "values": ["Jane Player", "12", "7"],
                }],
            }, {
                "section_type": "game_metadata",
                "source_table_index": 6,
                "headers": ["Venue", "Attendance"],
                "rows": [{
                    "values": ["Stadium Field", "12,345"],
                }],
            }, {
                "section_type": "game_events",
                "source_table_index": 7,
                "headers": ["Down"],
                "rows": [{
                    "values": ["3"],
                }],
            }],
            "source_table_inventory": [{
                "source_table_index": 5,
                "section_type": "unknown",
                "unclassified_headers": ["Mystery Field"],
                "unclassified_sample_rows": [["7"]],
            }],
        }, {
            # Repeated per-event evidence must not add the table-wide count again.
            "record_kind": "event",
            "source_table_index": 2,
            "source_field_values": {"Qtr": "1"},
            "source_field_evidence": [{
                "source_label": "Qtr",
                "sample_values": ["1"],
                "sampled_value_count": 1,
                "observed_value_count": 3,
                "source_table_index": 2,
            }],
        }]
        audit = standalone._build_source_field_audit(records)
        by_label = {item["source_label"]: item for item in audit["fields"]}
        self.assertEqual(by_label["Qtr"]["status"], "mapped")
        self.assertEqual(by_label["Qtr"]["destination"], "quarter")
        self.assertEqual(by_label["Qtr"]["observed_value_count"], 3)
        self.assertEqual(by_label["Qtr"]["sampled_value_count"], 1)
        self.assertEqual(by_label["Cmp"]["status"], "retained_structured")
        self.assertEqual(
            by_label["Special Source Metric"]["destination"],
            "source_sections.player_statistics",
        )
        self.assertEqual(
            by_label["Drive Result Detail"]["status"], "unmapped_play_field"
        )
        self.assertEqual(by_label["Mystery Field"]["status"], "unresolved")
        self.assertEqual(by_label["Mystery Field"]["sample_values"], ["7"])
        self.assertEqual(by_label["Mystery Field"]["sampled_value_count"], 1)
        self.assertEqual(by_label["Mystery Field"]["observed_value_count"], 0)
        self.assertEqual(by_label["Venue"]["status"], "retained_structured")
        self.assertEqual(by_label["Down"]["status"], "retained_structured")
        self.assertEqual(by_label["Down"]["destination"], "source_sections.game_events")
        self.assertEqual(
            by_label["Venue"]["destination"], "source_sections.game_metadata"
        )
        self.assertEqual(audit["field_count"], 9)
        self.assertEqual(audit["retained_structured_count"], 6)
        self.assertEqual(audit["unresolved_count"], 1)
        self.assertEqual(audit["unmapped_play_field_count"], 1)

    def test_unclassified_embedded_json_fields_remain_unresolved(self):
        audit = standalone._build_source_field_audit([{
            "record_kind": "source_page_context",
            "source_sections": [{
                "section_type": "unclassified_embedded_data",
                "title": "coachInsights",
                "headers": ["category", "note", "Down"],
                "rows": [{
                    "values": ["Personnel", "Boundary adjustment", "3"],
                }],
            }],
        }])
        by_label = {item["source_label"]: item for item in audit["fields"]}
        self.assertEqual(by_label["category"]["status"], "unresolved")
        self.assertIsNone(by_label["category"]["destination"])
        self.assertEqual(by_label["note"]["status"], "unresolved")
        self.assertEqual(by_label["Down"]["status"], "unresolved")
        self.assertIsNone(by_label["Down"]["destination"])
        self.assertEqual(audit["unresolved_count"], 3)

    def test_source_field_audit_is_in_system_preview_and_coverage_report(self):
        self.widget.records = [{
            "record_kind": "event",
            "source_field_values": {"Qtr": "1", "Unmapped Note": "Coach note"},
            "source_table_index": 1,
        }]
        payload = self.widget._system_preview_payload()
        self.assertEqual(payload["source_field_audit"]["mapped_count"], 1)
        self.assertEqual(payload["source_field_audit"]["unmapped_play_field_count"], 1)
        report = self.widget._source_coverage_report()
        self.assertIn("SOURCE FIELD DESTINATIONS", report)
        self.assertIn("Unmapped Note", report)

    def test_preview_displays_game_metadata_and_unclassified_source_tables(self):
        self.widget._run_intelligence = lambda: None
        self.widget._load_preview(
            "website",
            "https://example.edu/game",
            [{
                "record_kind": "source_page_context",
                "source_sections": [{
                    "section_type": "game_metadata",
                    "source_table_heading": "Game Information",
                    "headers": ["Venue", "Attendance"],
                    "rows": [{
                        "source_row_index": 1,
                        "values": ["Stadium Field", "12,345"],
                    }],
                }, {
                    "section_type": "unclassified_embedded_data",
                    "title": "coachInsights",
                    "source_json_path": ["__NEXT_DATA__", "game", "coachInsights"],
                    "headers": ["category", "note"],
                    "rows": [{
                        "source_row_index": 1,
                        "values": ["Personnel", "Boundary adjustment"],
                    }],
                    "row_count": 1,
                }],
                "source_table_inventory": [{
                    "source_table_index": 8,
                    "source_table_heading": "Officials",
                    "section_type": "unknown",
                    "row_count": 2,
                    "column_count": 2,
                    "unclassified_headers": ["Referee", "Umpire"],
                    "unclassified_sample_rows": [
                        ["Jane Official", "John Official"],
                    ],
                }],
            }],
        )
        tab_names = [
            self.widget.stats_tabs.tabText(index)
            for index in range(self.widget.stats_tabs.count())
        ]
        self.assertIn("Game / Other", tab_names)
        self.assertIn("Unclassified Source", tab_names)
        self.assertIn("Unclassified Embedded Data", tab_names)
        embedded_index = tab_names.index("Unclassified Embedded Data")
        embedded_table = self.widget.stats_tabs.widget(embedded_index).findChild(standalone.QTableWidget)
        self.assertEqual(embedded_table.rowCount(), 1)
        self.assertIn("coachInsights", embedded_table.item(0, 0).text())
        self.assertIn("Boundary adjustment", embedded_table.item(0, 4).text())
        other_index = tab_names.index("Game / Other")
        other_table = self.widget.stats_tabs.widget(other_index).findChild(standalone.QTableWidget)
        self.assertEqual(other_table.rowCount(), 2)
        self.assertEqual(other_table.item(0, 2).text(), "Venue")
        self.assertEqual(other_table.item(0, 3).text(), "Stadium Field")
        unknown_index = tab_names.index("Unclassified Source")
        unknown_table = self.widget.stats_tabs.widget(unknown_index).findChild(standalone.QTableWidget)
        self.assertEqual(unknown_table.rowCount(), 1)
        self.assertIn("Referee", unknown_table.item(0, 3).text())
        self.assertIn("Jane Official", unknown_table.item(0, 4).text())

    def test_source_context_records_are_not_normalized_as_unknown_plays(self):
        context = {
            "record_kind": "source_page_context",
            "source_sections": [{
                "section_type": "drive_summary",
                "headers": ["Team", "Plays-Yds."],
                "rows": [{"values": ["Team A", "4-30"]}],
            }],
        }
        event = {
            "record_kind": "event",
            "description": "Smith rushes left for 5 yards",
            "quarter": 1,
            "distance": 10,
        }
        self.widget._run_intelligence = lambda: None
        self.widget._refresh_views = lambda: None
        self.widget._load_preview("clipboard", "sample source", [context, event])
        self.assertEqual(len(self.widget.records), 2)
        self.assertEqual(len(self.widget.events), 1)
        self.assertEqual(self.widget.events[0]["source_order"], 2)
        self.assertEqual(self.widget.events[0]["event_type"], "scrimmage")

    def test_handoff_maps_later_corrections_after_middle_record_normalization_error(self):
        source_records = [
            {
                "record_kind": "event",
                "description": "Opening play",
                "quarter": 1,
                "distance": 10,
            },
            {
                "record_kind": "event",
                "description": "Malformed source record",
                "source_payload": object(),
            },
            {
                "record_kind": "event",
                "description": "Later play",
                "quarter": 2,
                "distance": 8,
            },
        ]
        real_normalize = normalize_event

        def normalize_with_middle_failure(record, source_order=None):
            if source_order == 2:
                raise ValueError("intentional normalization regression fixture")
            return real_normalize(record, source_order=source_order)

        with mock.patch.object(
            standalone, "normalize_event", side_effect=normalize_with_middle_failure
        ):
            self.widget._run_intelligence = lambda: None
            self.widget._refresh_views = lambda: None
            self.widget._load_preview("clipboard", "sample source", source_records)

        self.assertEqual(
            [event["source_order"] for event in self.widget.events], [1, 3]
        )
        self.assertEqual(
            [error["source_order"] for error in self.widget.normalization_errors], [2]
        )
        later_event = next(
            event for event in self.widget.events if event["source_order"] == 3
        )
        later_event["distance"] = 5
        later_event["review_changes"] = [{"distance": {"before": 8, "after": 5}}]

        reviewed = self.widget._reviewed_source_records()
        self.assertEqual(reviewed[0]["distance"], 10)
        self.assertEqual(
            reviewed[1]["description"], "Malformed source record"
        )
        self.assertNotIn("preview_review_changes", reviewed[1])
        self.assertEqual(reviewed[2]["distance"], 5)
        self.assertEqual(
            reviewed[2]["preview_review_changes"][-1]["distance"],
            {"before": 8, "after": 5},
        )
        self.assertEqual(source_records[2]["distance"], 8)

    def test_drive_page_displays_source_chart_without_claiming_possession(self):
        self.widget.records = [{
            "record_kind": "source_page_context",
            "source_sections": [{
                "section_type": "drive_summary",
                "headers": ["Team", "Plays-Yds.", "How Lost"],
                "rows": [{"values": ["Team A", "4-30", "Punt"]}],
            }],
        }]
        summary = self.widget._drive_summary()
        self.assertIn("Team: Team A", summary)
        self.assertIn("How Lost: Punt", summary)
        self.assertIn("not treated as verified team possession", summary)

    def test_drive_page_shows_explicit_context_without_creating_drive_boundaries(self):
        self.widget.events = [{
            "source_order": 3,
            "quarter": 2,
            "clock": "08:14",
            "description": "Smith fumbles",
            "possession_team_name": "Team B",
            "source_record": {
                "drive_context": {"drive_number": 4, "start_yardline": "OWN 25"},
                "possession_team_name": "Team B",
            },
            "football_signals": {
                "possession_status": ["possible_change_unconfirmed"],
            },
        }]
        summary = self.widget._drive_summary()
        self.assertIn('"drive_number": 4', summary)
        self.assertIn("Team B", summary)
        self.assertIn("does not create drive boundaries", summary)
        self.assertIn("Possible possession changes awaiting sequence/team evidence: 1", summary)

    def test_possession_correction_rebuilds_drive_candidates(self):
        records = [
            {
                "record_kind": "event",
                "description": "Alpha rush left for 4 yards",
                "quarter": 1,
                "possession_team_name": "Team A",
                "yards_gained": 4,
            },
            {
                "record_kind": "event",
                "description": "Bravo rush right for 3 yards",
                "quarter": 1,
                "possession_team_name": "Team A",
                "yards_gained": 3,
            },
            {
                "record_kind": "event",
                "description": "Charlie rush middle for 2 yards",
                "quarter": 1,
                "possession_team_name": "Team B",
                "yards_gained": 2,
            },
        ]
        self.widget._load_preview("clipboard", "sample source", records)
        self.assertEqual(len(self.widget.reconstructed_drives), 2)

        # The first two plays are already Team A; correcting the final
        # Team B play should merge the candidates into one reviewed sequence.
        corrected_event = self.widget.events[2]
        self.widget.selected_play = corrected_event
        for field, editor in self.widget.review_fields.items():
            value = corrected_event.get(field)
            editor.setText("" if value is None else str(value))
        self.widget.review_event_type.setCurrentText(corrected_event["event_type"])
        self.widget.review_fields["possession_team_name"].setText("Team A")

        self.widget._apply_play_review()

        self.assertEqual(corrected_event["possession_team_name"], "Team A")
        self.assertEqual(len(self.widget.reconstructed_drives), 1)
        self.assertEqual(self.widget.reconstructed_drives[0]["play_count"], 3)
        self.assertEqual(
            self.widget._system_preview_payload()["review_readiness"]["automatic_approval"],
            False,
        )

    def test_large_preview_exposes_stage_performance_metrics(self):
        records = [
            {
                "record_kind": "event",
                "description": f"Player {index} rushes left for 2 yards",
                "quarter": 1 + ((index // 60) % 4),
                "distance": 10,
                "yards_gained": 2,
            }
            for index in range(200)
        ]
        self.widget._load_preview("clipboard", "synthetic performance fixture", records)

        performance = self.widget._system_preview_payload()["standalone_performance"]
        self.assertEqual(performance["record_count"], 200)
        self.assertEqual(performance["normalized_event_count"], 200)
        for metric in (
            "normalization_seconds",
            "intelligence_seconds",
            "preview_render_seconds",
            "analysis_total_seconds",
        ):
            self.assertIn(metric, performance)
            self.assertGreaterEqual(performance[metric], 0)

    def test_review_readiness_never_claims_automatic_approval(self):
        self.widget._load_preview(
            "clipboard",
            "sample source",
            [{
                "record_kind": "event",
                "description": "Smith rushes left for 5 yards",
                "quarter": 1,
                "yards_gained": 5,
            }],
        )
        readiness = self.widget._review_readiness()
        self.assertIn(readiness["status"], {"review_required", "coach_review_required"})
        self.assertFalse(readiness["automatic_approval"])
        self.assertTrue(readiness["coach_approval_required"])
        self.assertIsInstance(readiness["warnings"], list)
        staged_metadata = self.widget._source_intelligence_metadata()
        self.assertEqual(staged_metadata["workbench_review"], readiness)
        self.assertEqual(
            staged_metadata["workbench_performance"]["record_count"], 1
        )
        self.assertIn(
            "analysis_total_seconds",
            staged_metadata["workbench_performance"],
        )

    def test_preview_correction_preserves_original_source_record(self):
        source_record = {
            "record_kind": "event",
            "description": "Smith rushes left for 5 yards",
            "quarter": 1,
            "distance": 10,
            "yards_gained": 5,
        }
        event = normalize_event(source_record, source_order=1).to_dict()
        event["source_record"] = dict(source_record)
        self.widget.records = [source_record]
        self.widget.events = [event]
        self.widget.selected_play = event
        for field, editor in self.widget.review_fields.items():
            value = event.get(field)
            editor.setText("" if value is None else str(value))
        self.widget.review_event_type.setCurrentText(event["event_type"])
        self.widget.review_fields["distance"].setText("7")

        self.widget._apply_play_review()

        self.assertEqual(event["distance"], 7)
        self.assertEqual(event["source_record"]["distance"], 10)
        self.assertEqual(event["review_status"], "corrected_in_preview")
        self.assertEqual(event["review_changes"][-1]["distance"]["before"], 10)
        self.assertEqual(event["review_changes"][-1]["distance"]["after"], 7)
        reviewed = self.widget._system_preview_payload()["reviewed_source_records"]
        self.assertEqual(reviewed[0]["distance"], 7)
        self.assertEqual(source_record["distance"], 10)
        self.assertFalse(self.widget.import_button.isEnabled())

    def test_timeline_event_correction_preserves_original_source(self):
        source_record = {
            "record_kind": "event",
            "description": "Timeout",
            "event_type": "timeout",
        }
        event = {
            "source_order": 1,
            "description": "Timeout",
            "event_type": "timeout",
            "source_record": dict(source_record),
        }
        self.widget.records = [source_record]
        self.widget.events = [event]
        self.widget.selected_event = event
        self.widget.event_review_type.setCurrentText("admin")

        self.widget._apply_event_review()

        self.assertEqual(event["description"], "Timeout")
        self.assertEqual(event["event_type"], "admin")
        self.assertEqual(event["source_record"]["description"], "Timeout")
        self.assertEqual(event["review_status"], "corrected_in_preview")
        reviewed = self.widget._system_preview_payload()["reviewed_source_records"]
        self.assertEqual(reviewed[0]["description"], "Timeout")
        self.assertEqual(source_record["description"], "Timeout")
        self.assertFalse(self.widget.import_button.isEnabled())

    def test_system_preview_keeps_non_play_source_context(self):
        context = {
            "record_kind": "source_page_context",
            "source_sections": [{"section_type": "team_statistics", "rows": []}],
        }
        self.widget.records = [context]
        payload = json.loads(self.widget._system_preview())
        self.assertFalse(payload["database_writes"])
        self.assertEqual(payload["source_record_count"], 1)
        self.assertEqual(payload["event_record_count"], 0)
        self.assertEqual(payload["source_context_records"], [context])
        self.assertEqual(payload["reviewed_source_records"], [context])
        self.assertIn("stat_intelligence", payload["source_intelligence_metadata"])


    def test_standalone_participant_review_requires_unique_game_roster_match(self):
        self.widget.game_participants = [{
            "player_id": 101,
            "full_name": "Deuce Bailey",
            "first_name": "Deuce",
            "last_name": "Bailey",
            "jersey_number_snapshot": "7",
        }]
        participant, status = self.widget._match_game_roster_participant("Deuce Bailey")
        self.assertEqual(participant["player_id"], 101)
        self.assertIn("Matched", status)
        self.assertIn("#7", status)

        self.widget.game_participants.append({
            "player_id": 102,
            "full_name": "Deuce Bailey",
            "first_name": "Deuce",
            "last_name": "Bailey",
            "jersey_number_snapshot": "17",
        })
        participant, status = self.widget._match_game_roster_participant("Deuce Bailey")
        self.assertIsNone(participant)
        self.assertIn("Ambiguous", status)

        self.widget.game_participants = []
        participant, status = self.widget._match_game_roster_participant("Unknown Player")
        self.assertIsNone(participant)
        self.assertIn("Unmatched", status)

    def test_multiline_clipboard_input_reaches_parser_and_preserves_original_text(self):
        original_text = (
            "Qtr | Time | Down | Distance | Play Description\n"
            "1 | 14:52 | 1 | 10 | Smith rushes left for 4 yards\n"
            "1 | 14:21 | 2 | 6 | Jones pass complete to Brown for 12 yards"
        )
        observed = {}
        original = standalone.parse_source

        def fake_parse_source(kind, **kwargs):
            observed["kind"] = kind
            observed["text"] = kwargs.get("text")
            return [{
                "record_kind": "event",
                "description": "Smith rushes left for 4 yards",
                "quarter": 1,
            }]

        standalone.parse_source = fake_parse_source
        try:
            self.widget.source_type.setCurrentIndex(1)
            self.widget.clipboard_input.setPlainText(original_text)
            self.assertFalse(self.widget.clipboard_input.isHidden())
            self.assertTrue(self.widget.source_input.isHidden())
            self.widget._extract()
            deadline = time.monotonic() + 5
            while self.widget._extract_thread is not None and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.app.processEvents()
            self.assertEqual(observed["kind"], "clipboard")
            self.assertEqual(observed["text"], original_text)
            self.assertEqual(self.widget._source_document_content, original_text)
        finally:
            standalone.parse_source = original

    def test_website_url_input_reaches_parser(self):
        observed = {}
        original = standalone.parse_source

        def fake_parse_source(kind, **kwargs):
            observed["kind"] = kind
            observed["url"] = kwargs.get("url")
            return [{
                "record_kind": "event",
                "description": "Smith rushes left for 4 yards",
                "quarter": 1,
            }]

        standalone.parse_source = fake_parse_source
        try:
            self.widget.source_type.setCurrentIndex(0)
            self.widget.source_input.setText("https://example.test/football/boxscore")
            self.assertFalse(self.widget.source_input.isHidden())
            self.assertTrue(self.widget.clipboard_input.isHidden())
            self.widget._extract()
            deadline = time.monotonic() + 5
            while self.widget._extract_thread is not None and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.app.processEvents()
            self.assertEqual(observed["kind"], "website")
            self.assertEqual(observed["url"], "https://example.test/football/boxscore")
            self.assertEqual(len(self.widget.events), 1)
        finally:
            standalone.parse_source = original

    def test_pdf_file_selection_reaches_parser_and_preserves_original_bytes(self):
        observed = {}
        original = standalone.parse_source
        pdf_path = "synthetic-gamebook.pdf"
        pdf_bytes = b"%PDF-1.7\\nsynthetic gamebook evidence"

        def fake_parse_source(kind, **kwargs):
            observed["kind"] = kind
            observed["pdf_path"] = kwargs.get("pdf_path")
            return [{
                "record_kind": "event",
                "description": "Smith rushes left for 4 yards",
                "quarter": 1,
            }]

        standalone.parse_source = fake_parse_source
        try:
            self.widget.source_type.setCurrentIndex(2)
            self.widget.source_path = pdf_path
            with mock.patch.object(standalone.Path, "read_bytes", return_value=pdf_bytes):
                self.widget._extract()
                deadline = time.monotonic() + 5
                while self.widget._extract_thread is not None and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.01)
                self.app.processEvents()
            self.assertEqual(observed["kind"], "pdf")
            self.assertEqual(observed["pdf_path"], pdf_path)
            self.assertEqual(self.widget._source_document_content, pdf_bytes)
        finally:
            standalone.parse_source = original

    def test_extract_runs_parser_off_the_ui_thread(self):
        main_thread = threading.current_thread()
        observed = {}
        original = standalone.parse_source

        def fake_parse_source(kind, **kwargs):
            observed["thread"] = threading.current_thread()
            return [{
                "record_kind": "event",
                "description": "Smith rushes left for 5 yards",
                "quarter": 1,
            }]

        standalone.parse_source = fake_parse_source
        try:
            self.widget.source_type.setCurrentIndex(1)
            self.widget.clipboard_input.setPlainText("sample clipboard text")
            self.widget._extract()
            self.assertFalse(self.widget.extract_button.isEnabled())
            deadline = time.monotonic() + 5
            while self.widget._extract_thread is not None and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.app.processEvents()
            self.assertIsNotNone(observed.get("thread"))
            self.assertIsNot(observed["thread"], main_thread)
            self.assertEqual(len(self.widget.events), 1)
            self.assertEqual(self.widget._source_document_content, "sample clipboard text")
            self.assertTrue(self.widget.extract_button.isEnabled())
        finally:
            standalone.parse_source = original


    def test_preview_analysis_failure_does_not_open_modal_dialog_offscreen(self):
        with mock.patch.object(
            self.widget, "_load_preview", side_effect=RuntimeError("synthetic preview failure")
        ), mock.patch.object(standalone, "record_exception", return_value="synthetic traceback"), \
             mock.patch.object(standalone, "show_exception_dialog") as show_dialog:
            self.widget._on_extraction_completed(
                [], "clipboard", "synthetic source", "synthetic source"
            )
        self.assertIn("Preview analysis failed", self.widget.status.text())
        show_dialog.assert_not_called()


    def test_cancel_requests_worker_interruption_and_cleans_up_thread(self):
        original = standalone.parse_source
        observed = {"cancelled": False}

        def cancellable_parse_source(kind, **kwargs):
            cancel_callback = kwargs.get("cancel_callback")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if cancel_callback and cancel_callback():
                    observed["cancelled"] = True
                    raise RuntimeError("cancelled in test")
                time.sleep(0.005)
            return [{
                "record_kind": "event",
                "description": "Smith rushes left for 5 yards",
                "quarter": 1,
            }]

        standalone.parse_source = cancellable_parse_source
        try:
            self.widget.source_type.setCurrentIndex(1)
            self.widget.clipboard_input.setPlainText("sample clipboard text")
            self.widget._extract()
            self.widget._cancel_extract()
            deadline = time.monotonic() + 5
            while self.widget._extract_thread is not None and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.app.processEvents()
            self.assertTrue(observed["cancelled"])
            self.assertIsNone(self.widget._extract_thread)
            self.assertTrue(self.widget.extract_button.isEnabled())
            self.assertIn("cancelled", self.widget.status.text().casefold())
        finally:
            standalone.parse_source = original

    def test_host_import_handoff_emits_preview_without_writing(self):
        payloads = []
        self.widget.import_requested.connect(payloads.append)
        self.widget.records = [{"record_kind": "source_page_context"}]
        self.widget._source_document_content = "raw clipboard"
        self.widget.set_import_enabled(
            True,
            "The host application is responsible for reviewed reconciliation.",
        )
        self.widget.import_button.click()
        self.assertEqual(len(payloads), 1)
        self.assertFalse(payloads[0]["database_writes"])
        self.assertEqual(payloads[0]["commit_status"], "not_connected")
        self.assertEqual(payloads[0]["source_document_content"], "raw clipboard")


    def test_host_cannot_enable_import_before_any_source_is_loaded(self):
        self.widget.set_import_enabled(True)
        self.assertFalse(self.widget.import_button.isEnabled())



    def test_structured_pages_separate_drive_participant_stat_and_source_rows(self):
        self.widget.records = [{
            "record_kind": "source_page_context",
            "source_provider_family": "SIDEARM",
            "source_sections": [
                {"section_type": "drive_summary", "title": "Drive Chart",
                 "headers": ["Drive", "Start", "End", "Result"],
                 "rows": [{"values": ["1", "OWN 25", "OPP 40", "Punt"]}]},
                {"section_type": "player_statistics", "title": "Rushing",
                 "headers": ["Player", "ATT", "YDS"],
                 "rows": [{"values": ["John Smith", "8", "42"]}]},
            ],
        }]
        self.widget.events = [{
            "source_order": 2, "description": "Pass complete",
            "source_record": {"passer": "John Smith", "receiver": "Mike Jones"},
        }]
        self.widget._populate_structured_tables()
        self.assertEqual(self.widget.drives_table.rowCount(), 1)
        self.assertEqual(self.widget.participants_table.rowCount(), 3)
        self.assertEqual(self.widget.stats_table.rowCount(), 1)
        stat_headers = [
            self.widget.stats_table.horizontalHeaderItem(index).text()
            for index in range(self.widget.stats_table.columnCount())
        ]
        self.assertIn("ATT", stat_headers)
        self.assertIn("YDS", stat_headers)
        self.assertEqual(self.widget.stats_table.item(0, stat_headers.index("ATT")).text(), "8")
        self.assertEqual(self.widget.stats_table.item(0, stat_headers.index("YDS")).text(), "42")
        self.assertEqual(self.widget.source_table.rowCount(), 1)
        self.assertIn("SIDEARM", self.widget.source_table.item(0, 2).text())
        self.assertIn("Unmatched", self.widget.participants_table.item(0, 4).text())


    def test_coach_tables_hide_raw_descriptions_and_show_supported_participant_roles(self):
        source_context = {
            "record_kind": "source_page_context",
            "source_sections": [{
                "section_type": "player_statistics",
                "stat_group": "passing",
                "headers": ["Player", "Cmp", "Att", "Yds"],
                "rows": [
                    {"source_row_index": 1, "values": ["Bailey,Deuce", "12", "20", "145"]},
                    {"source_row_index": 2, "values": ["Coppock,Clayton", "0", "0", "0"]},
                ],
            }],
        }
        event = {
            "source_order": 1, "event_type": "scrimmage", "quarter": 2,
            "clock": "08:14", "down": 2, "distance": 7, "yardline": "CCU 35",
            "yards_gained": 12, "result": "first_down",
            "description": "Bailey,Deuce pass complete short right to Coppock,Clayton for 12 yards",
            "source_record": {
                "description": "Bailey,Deuce pass complete short right to Coppock,Clayton for 12 yards",
            },
        }
        source_record = {
            **event,
            "record_kind": "event",
            "source_sections": source_context["source_sections"],
        }
        self.widget.records = [source_record]
        self.widget.events = [event]
        self.widget._refresh_views()

        play_headers = [
            self.widget.plays_table.horizontalHeaderItem(index).text()
            for index in range(self.widget.plays_table.columnCount())
        ]
        self.assertNotIn("Description", play_headers)
        self.assertEqual(self.widget.plays_table.item(0, play_headers.index("Passer")).text(), "Bailey,Deuce")
        self.assertEqual(self.widget.plays_table.item(0, play_headers.index("Receiver")).text(), "Coppock,Clayton")
        self.assertNotIn("Bailey,Deuce pass complete", " ".join(
            self.widget.plays_table.item(0, column).text()
            for column in range(self.widget.plays_table.columnCount())
        ))
        self.assertIn("Bailey,Deuce", self.widget.source_table.item(0, 0).data(
            standalone.Qt.ItemDataRole.UserRole
        )["source_sections"][0]["rows"][0]["values"][0])

        passer_row = next(
            row for row in range(self.widget.participants_table.rowCount())
            if self.widget.participants_table.item(row, 3).text() == "Passer"
        )
        self.widget.participants_table.setCurrentCell(passer_row, 0)
        self.widget._show_structured_detail(
            self.widget.participants_table, self.widget.participants_detail
        )
        self.assertNotIn(
            "Bailey,Deuce pass complete",
            self.widget.participants_detail.toPlainText(),
        )
        self.widget.source_table.setCurrentCell(0, 0)
        self.widget._show_structured_detail(
            self.widget.source_table, self.widget.source_detail
        )
        self.assertIn(
            "Bailey,Deuce pass complete",
            self.widget.source_detail.toPlainText(),
        )

    def test_no_play_penalty_and_timeout_records_are_not_mixed_into_play_table(self):
        self.widget.records = []
        self.widget.events = [
            {"source_order": 1, "event_type": "scrimmage", "description": "Smith rushes for 5 yards"},
            {"source_order": 2, "event_type": "no_play", "description": "PENALTY holding. NO PLAY."},
            {"source_order": 3, "event_type": "timeout", "description": "Timeout Team A"},
        ]
        self.widget._refresh_views()
        self.assertEqual(self.widget.plays_table.rowCount(), 1)
        self.assertEqual(self.widget.events_table.rowCount(), 2)
        event_headers = [
            self.widget.events_table.horizontalHeaderItem(index).text()
            for index in range(self.widget.events_table.columnCount())
        ]
        self.assertNotIn("Description", event_headers)
        self.assertEqual(self.widget.events_table.item(0, 1).text(), "no_play")
        self.assertEqual(self.widget.events_table.item(1, 1).text(), "timeout")

    def test_statistics_are_separated_into_team_scoring_and_player_group_tables(self):
        self.widget.records = [{
            "record_kind": "source_page_context",
            "source_sections": [
                {"section_type": "team_statistics",
                 "headers": ["Statistic", "TEAM A", "TEAM B"],
                 "rows": [{"values": ["First Downs", "18", "12"]}]},
                {"section_type": "scoring_summary",
                 "headers": ["Quarter", "Time", "Scoring Play", "TEAM A", "TEAM B"],
                 "rows": [{"values": ["1st", "10:00", "Smith 5 yd run", "7", "0"]}]},
                {"section_type": "player_statistics", "stat_group": "rushing",
                 "headers": ["Player", "ATT", "YDS"],
                 "rows": [{"values": ["John Smith", "8", "42"]}]},
                {"section_type": "player_statistics", "stat_group": "passing",
                 "headers": ["Player", "CMP", "ATT", "YDS"],
                 "rows": [{"values": ["Mike Jones", "12", "18", "145"]}]},
            ],
        }]
        self.widget.events = []
        self.widget._populate_structured_tables()

        labels = [
            self.widget.stats_tabs.tabText(index)
            for index in range(self.widget.stats_tabs.count())
        ]
        self.assertEqual(labels, ["Team", "Scoring", "Rushing", "Passing"])
        team_table = self.widget.stats_tabs.widget(0).findChild(standalone.QTableWidget)
        self.assertEqual(team_table.item(0, 1).text(), "First Downs")
        self.assertEqual(team_table.item(0, 2).text(), "18")
        self.assertEqual(team_table.item(0, 3).text(), "12")
        passing_table = self.widget.stats_tabs.widget(3).findChild(standalone.QTableWidget)
        passing_headers = [
            passing_table.horizontalHeaderItem(index).text()
            for index in range(passing_table.columnCount())
        ]
        self.assertIn("CMP", passing_headers)
        self.assertIn("YDS", passing_headers)
        self.assertEqual(passing_table.item(0, passing_headers.index("YDS")).text(), "145")

    def test_structured_row_detail_keeps_original_source_payload_available(self):
        source_record = {
            "record_kind": "source_page_context",
            "source_text": "Original drive row",
            "source_sections": [{"section_type": "drive_summary",
                                 "rows": [{"values": ["Team A", "Punt"]}]}],
        }
        self.widget.records = [source_record]
        self.widget.events = []
        self.widget._populate_structured_tables()
        self.widget.source_table.selectRow(0)
        self.widget._show_structured_detail(self.widget.source_table, self.widget.source_detail)
        self.assertIn("Original drive row", self.widget.source_detail.toPlainText())
        self.assertEqual(source_record["source_text"], "Original drive row")


    def test_system_preview_shows_compact_summary_without_rendering_large_raw_handoff(self):
        self.widget.records = [{"record_kind": "source_page_context"}]
        self.widget.events = [{
            "event_type": "scrimmage",
            "description": "Runner rushes for 4 yards",
        }]
        self.widget._populate_structured_tables()
        summary = self.widget._system_preview_text()
        self.assertIn("MODEL PREPARATION SUMMARY", summary)
        self.assertIn("Normalized play candidates: 1", summary)
        self.assertIn("IMPORT STATE", summary)
        self.assertIn("full reviewed payload is passed directly", summary)
        self.assertNotIn("RAW HANDOFF PAYLOAD", summary)
        self.assertNotIn('"database_writes": false', summary)
        payload = self.widget._system_preview_payload()
        self.assertFalse(payload["database_writes"])
        self.assertIn("reviewed_source_records", payload)

if __name__ == "__main__":
    unittest.main()
