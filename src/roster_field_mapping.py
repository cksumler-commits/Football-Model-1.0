"""Review and classify source fields without discarding extracted evidence."""

from copy import deepcopy

from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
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
    "First Name": "first_name",
    "Last Name": "last_name",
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

DECISIONS = [
    "Unresolved",
    *[f"Standard: {label}" for label in STANDARD_FIELDS],
    "Custom Player Field",
    "Non-player / Ignore",
]


def _clean(value):
    return " ".join(str(value or "").replace("\xa0", " ").split())


def build_field_inventory(players):
    """Aggregate source labels and representative values across players."""
    inventory = {}

    system_evidence_labels = {
        "source record text",
        "pattern source text",
        "card index",
    }

    for player in players:
        sources = {}
        sources.update(player.get("raw_fields") or {})
        sources.update(player.get("custom_fields") or {})

        for label, value in sources.items():
            label = _clean(label)
            if not label or label.casefold() in system_evidence_labels:
                continue

            entry = inventory.setdefault(label, {
                "count": 0,
                "samples": [],
                "suggested": "Unresolved",
            })

            if value not in (None, ""):
                entry["count"] += 1
                sample = _clean(value)
                if sample and sample not in entry["samples"] and len(entry["samples"]) < 4:
                    entry["samples"].append(sample[:100])

    # Only use explicit, conservative aliases for automatic standard suggestions.
    aliases = {
        "name": {"name", "player", "playername", "athlete", "fullname"},
        "jersey_number": {"number", "jersey", "jerseynumber", "uniformnumber", "uniform", "playernumber"},
        "position": {"position", "pos"},
        "height": {"height", "ht"},
        "weight": {"weight", "wt"},
        "class_year": {"class", "classyear", "academicyear", "eligibility"},
        "experience": {"experience", "yearsplayed", "collegiateexperience"},
        "hometown": {"hometown", "home", "citystate"},
        "high_school": {"highschool", "prepschool"},
        "previous_school": {"previousschool", "prevschool", "lastschool"},
    }

    import re
    for label, entry in inventory.items():
        normalized = re.sub(r"[^a-z0-9]", "", label.lower())
        for field, names in aliases.items():
            if normalized in names:
                display = next(
                    (name for name, value in STANDARD_FIELDS.items() if value == field),
                    None,
                )
                if display:
                    entry["suggested"] = f"Standard: {display}"
                break

    return inventory


def _source_core_field(label):
    """Conservative mirror of the extractor's core-field aliases."""
    import re
    normalized = re.sub(r"[^a-z0-9]", "", _clean(label).lower())

    aliases = {
        "name": {"name", "player", "playername", "athlete", "studentathlete", "fullname"},
        "jersey_number": {"number", "jerseynumber", "jersey", "no", "uniformnumber", "num",
                          "uniform", "uniformno", "squadnumber", "playernumber"},
        "position": {"position", "pos"},
        "height": {"height", "ht", "playerheight"},
        "weight": {"weight", "wt", "playerweight"},
        "class_year": {"class", "year", "academicclass", "classyear", "eligibility",
                       "academicyear", "eligibilityyear", "rosterclass", "studentclass"},
        "experience": {"experience", "eligibilityexperience", "seasonsplayed",
                       "yearsplayed", "collegiateexperience"},
        "hometown": {"hometown", "home", "hometownlocation", "citystate"},
        "high_school": {"highschool", "prep", "prepschool"},
        "previous_school": {"previousschool", "prevschool", "lastschool", "collegetransfer"},
    }

    for field, names in aliases.items():
        if normalized in names:
            return field
    return ""


def apply_field_mappings(players, mappings):
    """
    Apply reviewed classifications while retaining all raw source evidence.

    Existing standard values are only cleared when they exactly match a source
    value being reclassified. Manually edited/different values are left alone.
    """
    records = deepcopy(players)

    for player in records:
        raw_fields = player.get("raw_fields") or {}
        original_custom = player.get("custom_fields") or {}
        sources = dict(raw_fields)
        sources.update(original_custom)

        custom_fields = player.setdefault("custom_fields", {})
        conflicts = player.setdefault("source_conflicts", {})

        # Work out which currently populated core values came from labels
        # that the user is now moving away from their automatic core field.
        values_to_remove = {}
        values_to_keep = {}

        for source_label, decision in mappings.items():
            if source_label not in sources:
                continue

            value = _clean(sources[source_label])
            if not value:
                continue

            original_field = _source_core_field(source_label)
            target_field = (
                decision.get("field")
                if decision.get("type") == "standard"
                else ""
            )

            if original_field and target_field != original_field:
                values_to_remove.setdefault(original_field, set()).add(value)

            if target_field:
                values_to_keep.setdefault(target_field, set()).add(value)

        for field, removable_values in values_to_remove.items():
            current = _clean(player.get(field))
            retained_values = values_to_keep.get(field, set())

            if current and current in removable_values and current not in retained_values:
                player[field] = ""

        for source_label, decision in mappings.items():
            if source_label not in sources:
                continue

            value = sources[source_label]
            if value in (None, ""):
                continue

            decision_type = decision.get("type")
            custom_fields.pop(source_label, None)

            if decision_type == "standard":
                target = decision.get("field")
                if not target:
                    continue

                current = _clean(player.get(target))
                incoming = _clean(value)

                if not current:
                    player[target] = incoming
                elif current.casefold() != incoming.casefold():
                    alternatives = conflicts.setdefault(target, [])
                    if incoming not in alternatives:
                        alternatives.append(incoming)

            elif decision_type == "custom":
                field_name = _clean(decision.get("field_name")) or source_label

                if field_name not in custom_fields:
                    custom_fields[field_name] = value
                elif custom_fields[field_name] != value:
                    key = f"{field_name} (additional values)"
                    values = custom_fields.setdefault(key, [])
                    if not isinstance(values, list):
                        values = [values]
                        custom_fields[key] = values
                    if value not in values:
                        values.append(value)

            # Ignore and unresolved hide the field from active roster columns.
            # raw_fields remains unchanged, so the source can be reviewed later.

        player["field_mappings"] = deepcopy(mappings)

    return records


class RosterFieldMappingDialog(QDialog):
    """Review source fields once and apply each decision across the roster."""

    def __init__(self, players, existing_mappings=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Roster Field Classification")
        self.resize(1050, 700)

        self.inventory = build_field_inventory(players)
        self.existing_mappings = existing_mappings or {}
        self.controls = {}

        layout = QVBoxLayout(self)
        explanation = QLabel(
            "Classify each source label across the roster. Standard fields and "
            "custom player fields appear in the active roster. Non-player and "
            "unresolved fields stay preserved in Raw Source Data and can be "
            "reclassified later."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        self.table = QTableWidget(len(self.inventory), 4)
        self.table.setHorizontalHeaderLabels([
            "Source Label", "Values Found", "Suggested / Saved Decision", "Classification"
        ])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)

        for row, (label, info) in enumerate(sorted(self.inventory.items(), key=lambda item: item[0].casefold())):
            label_item = QTableWidgetItem(label)
            label_item.setToolTip(f"Found in {info['count']} player record(s)")
            self.table.setItem(row, 0, label_item)
            self.table.setItem(row, 1, QTableWidgetItem(" | ".join(info["samples"])))

            saved = self.existing_mappings.get(label)
            if saved:
                decision = saved.get("type", "unresolved")
                if decision == "standard":
                    display = next(
                        (f"Standard: {name}" for name, field in STANDARD_FIELDS.items()
                         if field == saved.get("field")),
                        "Unresolved",
                    )
                elif decision == "custom":
                    display = "Custom Player Field"
                elif decision == "ignore":
                    display = "Non-player / Ignore"
                else:
                    display = "Unresolved"
            else:
                display = info["suggested"]

            self.table.setItem(row, 2, QTableWidgetItem(display))

            combo = QComboBox()
            combo.addItems(DECISIONS)
            combo.setCurrentText(display if display in DECISIONS else "Unresolved")

            custom = QLineEdit()
            custom.setPlaceholderText("Custom field name")
            custom.setEnabled(combo.currentText() == "Custom Player Field")
            if saved and saved.get("type") == "custom":
                custom.setText(saved.get("field_name", ""))
            elif combo.currentText() == "Custom Player Field":
                custom.setText(label)

            combo.currentTextChanged.connect(
                lambda value, editor=custom: editor.setEnabled(value == "Custom Player Field")
            )

            cell = QWidget()
            from PySide6.QtWidgets import QHBoxLayout
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(2, 2, 2, 2)
            cell_layout.addWidget(combo)
            cell_layout.addWidget(custom)
            self.table.setCellWidget(row, 3, cell)
            self.controls[label] = (combo, custom)

        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_mappings(self):
        mappings = {}

        for label, (combo, custom_input) in self.controls.items():
            selection = combo.currentText()

            if selection.startswith("Standard: "):
                display = selection.replace("Standard: ", "", 1)
                mappings[label] = {
                    "type": "standard",
                    "field": STANDARD_FIELDS[display],
                }
            elif selection == "Custom Player Field":
                field_name = _clean(custom_input.text()) or label
                mappings[label] = {
                    "type": "custom",
                    "field_name": field_name,
                }
            elif selection == "Non-player / Ignore":
                mappings[label] = {"type": "ignore"}
            else:
                mappings[label] = {"type": "unresolved"}

        return mappings

    def accept(self):
        mappings = self.get_mappings()
        missing_names = [
            label for label, decision in mappings.items()
            if decision.get("type") == "custom" and not decision.get("field_name")
        ]
        if missing_names:
            QMessageBox.warning(self, "Custom Field Name Required", "Enter a name for each custom player field.")
            return
        super().accept()
