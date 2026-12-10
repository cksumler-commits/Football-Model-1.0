"""Post-mapping verification for imported seasonal rosters.

This dialog makes the normalized fields and unmapped source columns visible
before any roster membership is written to PostgreSQL.
"""

from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from roster_field_normalization import (
    normalize_roster_import_record,
    standard_roster_field_for_label,
)


STANDARD_TARGETS = [
    ("Player Name", "full_name"),
    ("Jersey Number", "jersey_number"),
    ("Position", "position"),
    ("Height", "height"),
    ("Weight", "weight"),
    ("Class", "classification"),
    ("Hometown", "hometown"),
    ("High School", "high_school"),
    ("Previous School", "previous_school"),
    ("Major", "major"),
    ("First Name", "first_name"),
    ("Last Name", "last_name"),
    ("Middle Name", "middle_name"),
    ("Suffix", "suffix"),
    ("Preferred Name", "preferred_name"),
]


def _display_value(record, field):
    value = record.get(field)
    if field == "height":
        value = record.get("height") or record.get("height_inches")
        if value not in (None, ""):
            try:
                inches = int(value)
                return f"{inches // 12}'{inches % 12}\""
            except (TypeError, ValueError):
                return str(value)
    if field == "weight":
        value = record.get("weight") or record.get("weight_lbs")
    return "" if value is None else str(value)


class RosterImportVerificationDialog(QDialog):
    """Review normalized player fields and map any remaining source columns."""

    def __init__(self, records, parent=None):
        super().__init__(parent)
        self.original_records = [
            normalize_roster_import_record(record)
            for record in (records or [])
        ]
        self.records = deepcopy(self.original_records)
        self.source_labels = self._collect_source_labels()
        self.mapping_controls = {}
        self.mapping_type_controls = {}

        self.setWindowTitle("Roster Import — Verify Detected Fields")
        self.resize(1250, 760)
        self._build_ui()
        self._apply_mapping_to_records()

    def _collect_source_labels(self):
        labels = []
        for record in self.original_records:
            for source_key in ("source_values", "raw_fields", "mapped_custom_fields", "custom_fields"):
                values = record.get(source_key)
                if not isinstance(values, dict):
                    continue
                for label in values:
                    label = str(label or "").strip()
                    if label.casefold().startswith("import review:"):
                        continue
                    if label and label not in labels:
                        labels.append(label)
        return labels

    def _build_ui(self):
        root = QVBoxLayout(self)
        title = QLabel("Verify what the roster importer understood")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        root.addWidget(title)

        description = QLabel(
            "This is the final import verification before saving. Confirm the standard "
            "fields the system recognized, map any remaining source column to a standard "
            "field, or keep it as an organization-specific custom field. Custom fields "
            "can be text, number, yes/no, dropdown, or multiple values. Ignored values "
            "remain in source evidence. Nothing is saved until you confirm this screen."
        )
        description.setWordWrap(True)
        root.addWidget(description)

        root.addWidget(QLabel("Source column mapping"))
        self.mapping_table = QTableWidget(len(self.source_labels), 4)
        self.mapping_table.setHorizontalHeaderLabels(
            ["Imported Source Column", "Sample Value", "Save As", "Custom Field Type"]
        )
        self.mapping_table.setAlternatingRowColors(True)
        for row, label in enumerate(self.source_labels):
            label_item = QTableWidgetItem(label)
            label_item.setFlags(label_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.mapping_table.setItem(row, 0, label_item)

            sample = ""
            for record in self.original_records:
                for source_key in ("source_values", "raw_fields", "mapped_custom_fields", "custom_fields"):
                    values = record.get(source_key)
                    if isinstance(values, dict) and values.get(label) not in (None, ""):
                        sample = str(values[label])
                        break
                if sample:
                    break
            sample_item = QTableWidgetItem(sample)
            sample_item.setFlags(sample_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.mapping_table.setItem(row, 1, sample_item)

            combo = QComboBox()
            combo.addItem("Keep as organization custom field", "custom")
            combo.addItem("Ignore this column", "ignore")
            for display, field in STANDARD_TARGETS:
                combo.addItem(f"Standard: {display}", field)
            detected = standard_roster_field_for_label(label)
            target_index = combo.findData(detected) if detected else 0
            combo.setCurrentIndex(max(0, target_index))
            self.mapping_controls[label] = combo
            self.mapping_table.setCellWidget(row, 2, combo)

            type_combo = QComboBox()
            for type_label, type_value in (
                ("Text", "text"),
                ("Number", "number"),
                ("Yes / No", "boolean"),
                ("Dropdown / Choice", "dropdown"),
                ("Multiple Values", "multi_select"),
                ("URL / Link", "url"),
            ):
                type_combo.addItem(type_label, type_value)
            existing_type = next(
                (
                    str((record.get("custom_field_types") or {}).get(label) or "")
                    for record in self.original_records
                    if (record.get("custom_field_types") or {}).get(label)
                ),
                "text",
            )
            type_aliases = {
                "string": "text", "varchar": "text", "integer": "number",
                "int": "number", "float": "number", "decimal": "number",
                "numeric": "number", "bool": "boolean", "yes_no": "boolean",
                "choice": "dropdown", "select": "dropdown",
                "multi": "multi_select", "multiselect": "multi_select",
                "url": "url", "link": "url",
            }
            normalized_type = type_aliases.get(existing_type.casefold(), existing_type.casefold())
            type_index = type_combo.findData(normalized_type)
            if type_index < 0:
                type_combo.setCurrentIndex(type_combo.findData("text"))
                type_combo.setToolTip(
                    f"Existing type '{existing_type}' is not recognized. "
                    "It will be treated as text unless you select another supported type."
                )
            else:
                type_combo.setCurrentIndex(type_index)
            type_combo.setEnabled(combo.currentData() == "custom")
            combo.currentIndexChanged.connect(
                lambda _index, control=type_combo, target=combo:
                    control.setEnabled(target.currentData() == "custom")
            )
            self.mapping_type_controls[label] = type_combo
            self.mapping_table.setCellWidget(row, 3, type_combo)
        self.mapping_table.resizeColumnsToContents()
        self.mapping_table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.mapping_table, 1)

        actions = QHBoxLayout()
        self.apply_button = QPushButton("Apply Mapping & Refresh Preview")
        self.apply_button.clicked.connect(self._apply_mapping_to_records)
        actions.addWidget(self.apply_button)
        self.preview_status = QLabel("")
        self.preview_status.setWordWrap(True)
        actions.addWidget(self.preview_status, 1)
        root.addLayout(actions)

        root.addWidget(QLabel("Normalized roster preview"))
        self.preview_table = QTableWidget(0, 11)
        self.preview_table.setHorizontalHeaderLabels([
            "Player Name", "Jersey", "Position", "Height", "Weight",
            "Class", "Hometown", "High School", "Previous School", "Major",
            "Additional Mapped Fields",
        ])
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.setWordWrap(False)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.preview_table, 3)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            "Confirm & Import Roster"
        )
        buttons.accepted.connect(self._accept_mappings)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _accept_mappings(self):
        self._apply_mapping_to_records()
        self.accept()

    def _apply_mapping_to_records(self):
        mapped_records = deepcopy(self.original_records)
        for record in mapped_records:
            source_values = dict(record.get("source_values") or {})
            raw_fields = dict(record.get("raw_fields") or {})
            original_custom = {
                key: value
                for key, value in (record.get("custom_fields") or {}).items()
                if not str(key).casefold().startswith("import review:")
            }
            original_custom.update({
                key: value
                for key, value in (record.get("mapped_custom_fields") or {}).items()
                if not str(key).casefold().startswith("import review:")
            })
            custom_fields = {
                key: value for key, value in original_custom.items()
                if key not in self.source_labels
            }
            forced_custom_fields = [
                label for label in (record.get("force_custom_fields") or [])
                if label not in self.source_labels
            ]
            custom_field_types = dict(record.get("custom_field_types") or {})
            retained_source_values = {}

            for label in self.source_labels:
                value = source_values.get(label)
                if value in (None, ""):
                    value = raw_fields.get(label)
                if value in (None, ""):
                    value = original_custom.get(label)
                if value in (None, ""):
                    continue

                combo = self.mapping_controls.get(label)
                target = combo.currentData() if combo is not None else "custom"
                detected = standard_roster_field_for_label(label)

                if detected and target != detected:
                    if detected == "height":
                        record["height"] = None
                        record["height_inches"] = None
                    elif detected == "weight":
                        record["weight"] = None
                        record["weight_lbs"] = None
                    elif str(record.get(detected) or "") == str(value):
                        record[detected] = None

                if target == "ignore":
                    retained_source_values[f"Ignored source: {label}"] = value
                elif target == "custom":
                    custom_fields[label] = value
                    forced_custom_fields.append(label)
                    type_combo = self.mapping_type_controls.get(label)
                    custom_field_types[label] = (
                        type_combo.currentData() if type_combo is not None else "text"
                    )
                    retained_source_values[f"Source: {label}"] = value
                else:
                    record[target] = value
                    if detected and target != detected:
                        retained_source_values[f"Source: {label}"] = value
                    else:
                        retained_source_values[label] = value

            # Keep provenance without allowing a deliberately ignored/custom
            # alias to be promoted back into a standard field by normalization.
            for label, value in source_values.items():
                if label not in self.source_labels:
                    retained_source_values[label] = value
            record["source_values"] = retained_source_values
            record["mapped_custom_fields"] = custom_fields
            record["custom_fields"] = {}
            record["raw_fields"] = {}
            record["force_custom_fields"] = forced_custom_fields
            record["custom_field_types"] = custom_field_types
            record.update({
                key: value for key, value in raw_fields.items()
                if key not in self.source_labels
            })

        self.records = [
            normalize_roster_import_record(record)
            for record in mapped_records
        ]
        self._refresh_preview()

    def _refresh_preview(self):
        self.preview_table.setRowCount(len(self.records))
        for row, record in enumerate(self.records):
            custom = record.get("mapped_custom_fields") or {}
            values = [
                _display_value(record, "full_name"),
                _display_value(record, "jersey_number"),
                _display_value(record, "position"),
                _display_value(record, "height"),
                _display_value(record, "weight"),
                _display_value(record, "classification"),
                _display_value(record, "hometown"),
                _display_value(record, "high_school"),
                _display_value(record, "previous_school"),
                _display_value(record, "major"),
                "; ".join(f"{key}: {value}" for key, value in custom.items()),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row)
                self.preview_table.setItem(row, column, item)
        self.preview_table.resizeColumnsToContents()
        missing_names = sum(
            not str(record.get("full_name") or "").strip()
            for record in self.records
        )
        custom_count = sum(
            len(record.get("mapped_custom_fields") or {})
            for record in self.records
        )
        self.preview_status.setText(
            f"{len(self.records)} records · {missing_names} missing names · "
            f"{custom_count} mapped custom values"
        )

    def get_records(self):
        return deepcopy(self.records)
