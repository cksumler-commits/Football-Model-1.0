"""Review and map fields discovered by the website roster extractor.

The dialog works from raw_fields so mapping decisions never destroy source
labels or values. Unknown fields remain available for later review.
"""

from copy import deepcopy
import re

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

STANDARD_FIELDS = {
    "Player Name": "name",
    "Jersey Number": "jersey_number",
    "Position": "position",
    "Height": "height",
    "Weight": "weight",
    "Class Year": "class_year",
    "Experience": "experience",
    "Hometown": "hometown",
    "High School": "high_school",
    "Previous School": "previous_school",
}

FIELD_OPTIONS = [
    "Leave Unresolved",
    *STANDARD_FIELDS.keys(),
    "Custom Player Field",
    "Ignore from Roster",
]

CORE_ALIASES = {
    "name": "name", "player": "name", "playername": "name",
    "athlete": "name", "fullname": "name",
    "number": "jersey_number", "jerseynumber": "jersey_number",
    "jersey": "jersey_number", "no": "jersey_number",
    "uniformnumber": "jersey_number", "num": "jersey_number",
    "position": "position", "pos": "position",
    "height": "height", "ht": "height", "playerheight": "height",
    "weight": "weight", "wt": "weight", "playerweight": "weight",
    "class": "class_year", "year": "class_year",
    "academicclass": "class_year", "classyear": "class_year",
    "eligibility": "class_year", "academicyear": "class_year",
    "eligibilityyear": "class_year", "rosterclass": "class_year",
    "experience": "experience", "seasonsplayed": "experience",
    "eligibilityexperience": "experience",
    "collegiateexperience": "experience", "yearsplayed": "experience",
    "hometown": "hometown", "home": "hometown",
    "hometownlocation": "hometown", "citystate": "hometown",
    "highschool": "high_school", "prep": "high_school",
    "prepschool": "high_school",
    "previousschool": "previous_school", "prevschool": "previous_school",
    "lastschool": "previous_school", "collegetransfer": "previous_school",
}

NON_PLAYER_TERMS = (
    "coach", "staff", "schedule", "ticket", "donate", "sponsor",
    "socialmedia", "instagram", "twitter", "facebook", "youtube",
    "navigation", "menu", "rosterdetails", "sourcerecordtext",
    "profileurl", "cardtext", "teamrecord", "stadium",
)

PLAYER_CUSTOM_TERMS = (
    "award", "honor", "accolade", "bio", "biography", "major",
    "academic", "standing", "award", "stat", "career", "captain",
    "leadership", "transfer", "redshirt", " hometown", "hometown",
    "highschool", "previousschool", " hometown", " hometown",
)


def normalize_label(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def suggested_mapping(label):
    normalized = normalize_label(label)

    if normalized in CORE_ALIASES:
        return {"type": "standard", "field": CORE_ALIASES[normalized]}

    if any(term in normalized for term in NON_PLAYER_TERMS):
        return {"type": "ignore"}

    if any(term.strip() in normalized for term in PLAYER_CUSTOM_TERMS):
        return {"type": "custom", "field_name": str(label).strip()}

    # Unknown source fields are retained but not automatically promoted
    # into the roster display. The user can explicitly classify them.
    return {"type": "unresolved"}


class RosterFieldMappingDialog(QDialog):
    """Map discovered source labels to roster fields or custom player fields."""

    def __init__(self, players, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Review Roster Fields")
        self.resize(1050, 680)

        self.base_players = deepcopy(players or [])
        self.controls = {}
        self.mapping = {}

        self.setModal(True)
        self._build_ui()
        self._populate_fields()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        heading = QLabel(
            "Review the information found on the roster website. "
            "The original source data is always preserved."
        )
        heading.setWordWrap(True)
        layout.addWidget(heading)

        self.field_table = QTableWidget()
        self.field_table.setColumnCount(4)
        self.field_table.setHorizontalHeaderLabels([
            "Source Field",
            "Example Values",
            "Suggested Meaning",
            "Store As",
        ])
        self.field_table.setAlternatingRowColors(True)
        self.field_table.setWordWrap(True)
        self.field_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.field_table)

        self.status_label = QLabel("No field decisions applied yet.")
        layout.addWidget(self.status_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            "Apply Mappings"
        )
        buttons.accepted.connect(self._accept_mappings)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _discover_fields(self):
        samples = {}
        for player in self.base_players:
            for label, value in (player.get("raw_fields") or {}).items():
                label = str(label).strip()
                if not label or value is None or not str(value).strip():
                    continue
                values = samples.setdefault(label, [])
                value_text = str(value).strip()
                if value_text not in values and len(values) < 3:
                    values.append(value_text)
        return samples

    def _populate_fields(self):
        fields = self._discover_fields()
        existing_mappings = (
            self.base_players[0].get("field_mappings") or {}
            if self.base_players else {}
        )
        self.field_table.setRowCount(len(fields))

        for row, (label, values) in enumerate(fields.items()):
            suggestion = existing_mappings.get(label) or suggested_mapping(label)
            self.field_table.setItem(row, 0, QTableWidgetItem(label))
            self.field_table.setItem(
                row, 1, QTableWidgetItem(" | ".join(values))
            )

            if suggestion["type"] == "standard":
                suggested_text = next(
                    (
                        name for name, field in STANDARD_FIELDS.items()
                        if field == suggestion["field"]
                    ),
                    "Standard Field",
                )
            elif suggestion["type"] == "custom":
                suggested_text = "Custom Player Field"
            elif suggestion["type"] == "ignore":
                suggested_text = "Non-player / Website Information"
            else:
                suggested_text = "Unresolved — preserve for review"

            self.field_table.setItem(
                row, 2, QTableWidgetItem(suggested_text)
            )

            combo = QComboBox()
            combo.addItems(FIELD_OPTIONS)
            custom_name = QLineEdit()
            custom_name.setPlaceholderText("Custom field name")
            custom_name.setText(
                suggestion.get("field_name", label)
                if suggestion["type"] == "custom"
                else label
            )

            if suggestion["type"] == "standard":
                display = next(
                    (
                        name for name, field in STANDARD_FIELDS.items()
                        if field == suggestion["field"]
                    ),
                    "Leave Unresolved",
                )
            elif suggestion["type"] == "custom":
                display = "Custom Player Field"
            elif suggestion["type"] == "ignore":
                display = "Ignore from Roster"
            else:
                display = "Leave Unresolved"

            combo.setCurrentText(display)
            custom_name.setEnabled(display == "Custom Player Field")
            combo.currentTextChanged.connect(
                lambda value, editor=custom_name:
                    editor.setEnabled(value == "Custom Player Field")
            )

            container = QWidget()
            cell_layout = QVBoxLayout(container)
            cell_layout.setContentsMargins(3, 3, 3, 3)
            cell_layout.addWidget(combo)
            cell_layout.addWidget(custom_name)
            self.field_table.setCellWidget(row, 3, container)

            self.controls[label] = {
                "combo": combo,
                "custom_name": custom_name,
            }

        self.field_table.resizeColumnsToContents()
        self.field_table.resizeRowsToContents()
        self.status_label.setText(
            f"Discovered {len(fields)} distinct source fields."
        )

    def _get_mapping(self):
        mapping = {}
        for label, widgets in self.controls.items():
            selection = widgets["combo"].currentText()

            if selection in STANDARD_FIELDS:
                mapping[label] = {
                    "type": "standard",
                    "field": STANDARD_FIELDS[selection],
                }
            elif selection == "Custom Player Field":
                name = widgets["custom_name"].text().strip()
                if not name:
                    name = label
                mapping[label] = {
                    "type": "custom",
                    "field_name": name,
                }
            elif selection == "Ignore from Roster":
                mapping[label] = {"type": "ignore"}
            else:
                mapping[label] = {"type": "unresolved"}
        return mapping

    def _accept_mappings(self):
        mapping = self._get_mapping()
        destinations = [
            value["field"]
            for value in mapping.values()
            if value.get("type") == "standard"
        ]
        duplicates = sorted({
            field for field in destinations
            if destinations.count(field) > 1
        })

        if duplicates:
            labels = {
                field: [
                    label for label, decision in mapping.items()
                    if decision.get("type") == "standard"
                    and decision.get("field") == field
                ]
                for field in duplicates
            }
            detail = "\n".join(
                f"{field}: {', '.join(source_labels)}"
                for field, source_labels in labels.items()
            )
            QMessageBox.warning(
                self,
                "Multiple Sources Mapped to One Field",
                "More than one source label is mapped to the same standard "
                "field. Keep only one mapping for each field.\n\n" + detail,
            )
            return

        self.mapping = mapping
        self.status_label.setText(
            f"Applied decisions for {len(mapping)} source fields."
        )
        self.accept()

    def get_mapped_players(self):
        """Return rebuilt player records while retaining all raw source data."""
        if not self.mapping:
            return deepcopy(self.base_players)

        players = deepcopy(self.base_players)

        # Remove previous source-driven assignments before rebuilding.
        # Manual values are retained unless they exactly match the old source.
        for player in players:
            raw_fields = player.get("raw_fields") or {}
            custom_fields = dict(player.get("custom_fields") or {})
            previous_mapping = player.get("field_mappings") or {}

            for label, value in raw_fields.items():
                old_decision = previous_mapping.get(label) or suggested_mapping(label)
                old_type = old_decision.get("type")

                if old_type == "standard":
                    old_field = old_decision.get("field")
                else:
                    old_field = CORE_ALIASES.get(normalize_label(label))

                if (
                    old_field
                    and str(player.get(old_field, "")).strip()
                    == str(value).strip()
                ):
                    player[old_field] = ""

                if old_type == "custom":
                    old_name = old_decision.get("field_name", "").strip()
                    if (
                        old_name in custom_fields
                        and str(custom_fields[old_name]).strip()
                        == str(value).strip()
                    ):
                        custom_fields.pop(old_name, None)

            player["custom_fields"] = custom_fields

        for player in players:
            raw_fields = player.get("raw_fields") or {}
            custom_fields = dict(player.get("custom_fields") or {})

            # Remove the extractor's default unknown-label copies first.
            # They are rebuilt below according to the user's decisions.
            for label in raw_fields:
                custom_fields.pop(label, None)

            for label, decision in self.mapping.items():
                value = raw_fields.get(label)
                if value is None or not str(value).strip():
                    continue

                decision_type = decision.get("type")

                if decision_type == "standard":
                    field = decision.get("field")
                    if not field:
                        continue

                    current = str(player.get(field, "") or "").strip()
                    value_text = str(value).strip()

                    if not current:
                        if field == "height":
                            value_text = value_text.replace("′", "'").replace("″", '"')
                        player[field] = value_text
                    elif current.casefold() != value_text.casefold():
                        conflicts = player.setdefault("source_conflicts", {})
                        alternatives = conflicts.setdefault(field, [])
                        if value_text not in alternatives:
                            alternatives.append(value_text)

                elif decision_type == "custom":
                    field_name = decision.get("field_name", "").strip()
                    if field_name:
                        custom_fields[field_name] = value

                # Ignore and unresolved fields remain in raw_fields only.

            player["custom_fields"] = custom_fields
            player["field_mappings"] = deepcopy(self.mapping)

        return players
