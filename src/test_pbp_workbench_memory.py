"""Regression tests for bounded PBP workbench evidence retention."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QTableWidget, QVBoxLayout, QWidget

from play_by_play_standalone import PbpWorkbenchWidget


class PbpWorkbenchEvidenceMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = PbpWorkbenchWidget()
        section = {
            "section_type": "player_statistics",
            "headers": ["Player", "Yards"],
            "rows": [{"source_row_index": 1, "values": ["Example Player", 125]}],
        }
        self.record = {
            "record_kind": "source_page_context",
            "source_sections": [section],
            "source_table_inventory": [],
            "source_rendered_html": "<html>" + ("x" * 2_000_000) + "</html>",
        }
        self.widget.records = [self.record]
        self.widget._index_source_evidence()
        self.section = section
        self.source_row = section["rows"][0]

    def tearDown(self):
        self.widget.close()
        self.widget.deleteLater()

    def test_structured_row_payload_stores_references_not_source_objects(self):
        payload = self.widget._compact_table_payload({
            "source_record": self.record,
            "section": self.section,
            "row": self.source_row,
            "values": {"Player": "Example Player", "Yards": 125},
            "matched_game_player_id": 42,
        })
        self.assertEqual(payload["source_record_ref"], 0)
        self.assertEqual(payload["section_ref"], (0, 0))
        self.assertEqual(payload["row_ref"], (0, 0, 0))
        self.assertNotIn("source_record", payload)
        self.assertNotIn("section", payload)
        self.assertNotIn("row", payload)
        self.assertNotIn("values", payload)
        self.assertEqual(payload["matched_game_player_id"], 42)

        resolved = self.widget._resolve_table_payload(payload)
        self.assertIs(resolved["source_record"], self.record)
        self.assertIs(resolved["section"], self.section)
        self.assertIs(resolved["row"], self.source_row)
        self.assertEqual(resolved["values"]["Yards"], 125)

    def test_direct_source_record_payload_is_compacted(self):
        payload = self.widget._compact_table_payload(self.record)
        self.assertEqual(payload, {"source_record_ref": 0})
        self.assertIs(
            self.widget._resolve_table_payload(payload)["source_record"],
            self.record,
        )

    def test_normalized_event_payload_is_not_stripped(self):
        event = {
            "source_order": 1, "event_type": "scrimmage",
            "description": "Pass complete", "action_sequence": [{"participant_role": "receiver"}],
            "review_changes": [{"yards_gained": {"before": 4, "after": 8}}],
        }
        self.assertIs(self.widget._compact_table_payload(event), event)

    def test_table_cells_are_bounded_without_mutating_archive(self):
        oversized = "evidence" * 20_000
        bounded = self.widget._bounded_table_values([oversized])[0]
        self.assertLess(len(bounded), 11_000)
        self.assertIn("display truncated", bounded)
        self.assertEqual(len(oversized), 160_000)

    def test_nested_evidence_is_bounded_before_json_serialization(self):
        oversized = "x" * 2_000_000
        bounded = self.widget._bounded_evidence_for_display({
            "source_rendered_html": oversized,
            "rows": [{"value": index} for index in range(2_000)],
        })
        self.assertLess(len(bounded["source_rendered_html"]), 9_000)
        self.assertLessEqual(len(bounded["rows"]), 101)
        self.assertEqual(len(oversized), 2_000_000)

    def test_pagination_retains_compact_payloads(self):
        host = QWidget()
        layout = QVBoxLayout(host)
        table = QTableWidget(0, 1)
        self.widget._enable_table_pagination(table, layout, page_size=25)
        self.widget._add_row(table, ["Source row"], {
            "source_record": self.record,
            "section": self.section,
            "row": self.source_row,
        })
        stored_payload = table._paged_rows[0][1]
        self.assertEqual(stored_payload["source_record_ref"], 0)
        self.assertNotIn("source_record", stored_payload)
        self.assertEqual(
            table.item(0, 0).data(Qt.ItemDataRole.UserRole), stored_payload
        )
        host.close()

    def test_routine_preview_does_not_duplicate_full_source_archive(self):
        self.widget.source_kind = "website"
        self.widget.source_input.setText("https://example.edu/football/boxscore")
        self.widget.source_path = None
        self.widget.events = []
        self.widget.intelligence = {"fields": {}, "stats": {}}
        self.widget.game_source_document = {
            "schema_version": 1, "source_kind": "website", "teams": [],
            "team_attributions": [], "player_identities": [],
            "review_history": [], "drive_context": [], "coverage": {},
            "facts": [], "sections": [], "table_inventory": [],
        }
        self.widget._source_intelligence_metadata = lambda: {}
        self.widget._source_field_audit = lambda: {}
        self.widget._review_readiness = lambda: {"status": "review_required"}
        self.widget._performance_summary = lambda: {"record_count": 1}
        payload = self.widget._system_preview_payload()
        self.assertNotIn("reviewed_source_records", payload)
        self.assertNotIn("source_context_records", payload)
        self.assertEqual(payload["source_record_count"], 1)

        import_payload = self.widget._system_preview_payload(include_source_records=True)
        self.assertIn("reviewed_source_records", import_payload)
        self.assertIn("source_context_records", import_payload)
        self.assertEqual(
            import_payload["reviewed_source_records"][0]["source_rendered_html"],
            self.record["source_rendered_html"],
        )


if __name__ == "__main__":
    unittest.main()
