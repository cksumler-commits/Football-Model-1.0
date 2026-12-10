import unittest

from play_by_play_core import (
    EVENT_NO_PLAY,
    EVENT_SCRIMMAGE,
    EVENT_TIMEOUT,
    classify_event,
    normalize_events,
)
from play_by_play_import import (
    build_reconciliation_plan,
    parse_clipboard_text,
    parse_website_html,
)


class PlayByPlayParsingTests(unittest.TestCase):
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

    def test_tabular_clipboard_uses_headers(self):
        records = parse_clipboard_text(
            "Qtr\\tTime\\tDown\\tDistance\\tPlay\\n"
            "1\\t12:00\\t1\\t10\\tQB pass complete for 8 yards"
        )
        self.assertEqual(records[0]["quarter"], "1")
        self.assertEqual(records[0]["clock"], "12:00")
        self.assertEqual(records[0]["description"], "QB pass complete for 8 yards")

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
        self.assertEqual(records[0]["yards_gained"], None)
        self.assertEqual(records[0]["description"], "RB rush left for 4 yards")

    def test_event_classifier_separates_timeline_and_no_play(self):
        self.assertEqual(classify_event("Team timeout"), EVENT_TIMEOUT)
        self.assertEqual(classify_event("No play, holding on offense"), EVENT_NO_PLAY)
        self.assertEqual(
            classify_event("QB pass complete for 12 yards"),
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


if __name__ == "__main__":
    unittest.main()
