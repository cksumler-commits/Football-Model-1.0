import unittest
from unittest.mock import Mock

from custom_fields_repository import (
    ensure_import_custom_field_definition,
    make_custom_field_key,
    merge_custom_field_options,
    normalize_custom_field_data_type,
    normalize_custom_field_options,
    validate_custom_field_value,
)


class CustomFieldValidationTests(unittest.TestCase):
    def test_supported_types_and_legacy_aliases(self):
        self.assertEqual(normalize_custom_field_data_type("Long Text"), "long_text")
        self.assertEqual(normalize_custom_field_data_type("int"), "integer")
        self.assertEqual(normalize_custom_field_data_type("decimal"), "decimal")
        self.assertEqual(normalize_custom_field_data_type("yes/no"), "boolean")
        self.assertEqual(normalize_custom_field_data_type("multi-select"), "multi_select")
        with self.assertRaises(ValueError):
            normalize_custom_field_data_type("made_up_type")

    def test_field_key_is_stable_and_safe(self):
        self.assertEqual(make_custom_field_key("Coverage Shell"), "coverage_shell")
        self.assertEqual(make_custom_field_key("3rd Down Note"), "field_3rd_down_note")
        with self.assertRaises(ValueError):
            make_custom_field_key("!!!")

    def test_options_reject_blank_and_duplicate_values(self):
        self.assertEqual(
            normalize_custom_field_options(["Cover 3", "Man"]),
            [
                {"value": "Cover 3", "label": "Cover 3", "is_active": True},
                {"value": "Man", "label": "Man", "is_active": True},
            ],
        )
        with self.assertRaises(ValueError):
            normalize_custom_field_options(["Cover 3", "cover 3"])
        with self.assertRaises(ValueError):
            normalize_custom_field_options([""])

    def test_removed_choice_options_are_preserved_as_inactive(self):
        merged = merge_custom_field_options(
            [
                {"value": "cover_3", "label": "Cover 3", "is_active": True},
                {"value": "man", "label": "Man", "is_active": True},
            ],
            [{"value": "cover_3", "label": "Cover 3 Match"}],
        )
        self.assertEqual(
            merged,
            [
                {"value": "cover_3", "label": "Cover 3 Match", "is_active": True},
                {"value": "man", "label": "Man", "is_active": False},
            ],
        )

    def test_typed_value_validation(self):
        self.assertEqual(
            validate_custom_field_value({"data_type": "integer"}, "014"),
            "14",
        )
        self.assertEqual(
            validate_custom_field_value({"data_type": "decimal"}, "2.500"),
            "2.5",
        )
        self.assertEqual(
            validate_custom_field_value({"data_type": "boolean"}, "Yes"),
            "true",
        )
        self.assertEqual(
            validate_custom_field_value({"data_type": "date"}, "2026-12-13"),
            "2026-12-13",
        )
        self.assertEqual(
            validate_custom_field_value(
                {
                    "data_type": "dropdown",
                    "options": [{"value": "cover_3", "label": "Cover 3"}],
                },
                "cover_3",
            ),
            "cover_3",
        )
        self.assertEqual(
            validate_custom_field_value(
                {
                    "data_type": "multi_select",
                    "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
                },
                ["a", "b"],
            ),
            '["a", "b"]',
        )

    def test_typed_value_validation_rejects_invalid_values(self):
        cases = [
            ({"data_type": "integer"}, "2.5"),
            ({"data_type": "boolean"}, "sometimes"),
            ({"data_type": "date"}, "12/13/2026"),
            ({"data_type": "url"}, "not a url"),
            (
                {"data_type": "dropdown", "options": [{"value": "a", "label": "A"}]},
                "b",
            ),
        ]
        for definition, value in cases:
            with self.subTest(definition=definition, value=value):
                with self.assertRaises(ValueError):
                    validate_custom_field_value(definition, value)

    def test_required_multi_select_rejects_empty_selection(self):
        definition = {
            "display_name": "Scouting Tags",
            "data_type": "multi_select",
            "is_required": True,
            "options": [{"value": "red_zone", "label": "Red Zone"}],
        }
        with self.assertRaisesRegex(ValueError, "required"):
            validate_custom_field_value(definition, [])
        definition["is_required"] = False
        self.assertIsNone(validate_custom_field_value(definition, []))

    def test_required_field_rejects_empty_value(self):
        with self.assertRaisesRegex(ValueError, "required"):
            validate_custom_field_value(
                {"display_name": "Coverage", "data_type": "text", "is_required": True},
                "",
            )
        self.assertIsNone(
            validate_custom_field_value(
                {"data_type": "text", "is_required": False},
                "",
            )
        )

    def test_import_definition_does_not_overwrite_existing_configuration(self):
        cursor = Mock()
        cursor.fetchone.side_effect = [(17, "Coverage", "both")]
        field_id = ensure_import_custom_field_definition(
            cursor, 4, "Coverage", "integer", "both"
        )
        self.assertEqual(field_id, 17)
        self.assertEqual(cursor.execute.call_count, 1)
        self.assertNotIn("UPDATE", cursor.execute.call_args.args[0].upper())

    def test_import_can_reuse_a_field_for_its_existing_record_scope(self):
        cursor = Mock()
        cursor.fetchone.return_value = (21, "Hometown", "player")
        field_id = ensure_import_custom_field_definition(
            cursor, 4, "Hometown", "text", "both", record_scope="player"
        )
        self.assertEqual(field_id, 21)

    def test_import_rejects_a_field_owned_by_another_record_scope(self):
        cursor = Mock()
        cursor.fetchone.return_value = (22, "Offensive System", "team")
        with self.assertRaisesRegex(ValueError, "different record type"):
            ensure_import_custom_field_definition(
                cursor, 4, "Offensive System", "text", "both",
                record_scope="player",
            )

    def test_import_definition_resolves_display_name_key_collisions(self):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            (12, "Coverage Shell", "both"),
            None,
            (19,),
        ]
        field_id = ensure_import_custom_field_definition(
            cursor, 4, "Coverage-Shell", "text", "both"
        )
        self.assertEqual(field_id, 19)
        insert_sql = cursor.execute.call_args.args[0]
        self.assertIn("ON CONFLICT", insert_sql)
        self.assertIn("DO NOTHING", insert_sql)
        self.assertNotIn("DO UPDATE", insert_sql.upper())


if __name__ == "__main__":
    unittest.main()
