"""Review, filter, and correct source evidence from the current website extraction batch."""

import re
from urllib.parse import urlparse

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QInputDialog,
    QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
)

PLAYER_FIELDS = [
    "name", "first_name", "last_name", "jersey_number", "position",
    "height", "weight", "class_year", "experience", "hometown",
    "high_school", "previous_school", "major", "transfer_status",
    "social_links",
]


def clean_text(value):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).replace("\xa0", " ")).strip()


def source_hostname(value):
    """Return a hostname even when legacy evidence stores a full URL in source_domain."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    return (parsed.hostname or "").lower().rstrip(".")


class RosterEvidenceReviewDialog(QDialog):
    """Batch-scoped source evidence review; source observations are never overwritten."""

    CATEGORIES = [
        ("Pending Review", {"unresolved"}),
        ("Mapped", {"mapped"}),
        ("Rejected", {"rejected"}),
        ("Ignored", {"ignored"}),
        ("Accepted", {"accepted"}),
    ]

    def __init__(self, records, provider=None, parent=None):
        super().__init__(parent)
        self.records = records
        self.provider = provider
        self.setWindowTitle("Website Roster Evidence Review")
        self.resize(1450, 850)
        self.tables = {}
        self.rows_by_category = {}
        self._build_ui()
        self.refresh_tables()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.addWidget(QLabel(
            "Review source evidence from this extraction batch. Mapping updates the current "
            "roster preview; website/page scope also saves a reusable rule for future uploads. "
            "Original source labels and values remain preserved."
        ))

        filters = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Search source label, value, website, reason, stage, or player…"
        )
        self.search_input.textChanged.connect(self.refresh_tables)
        filters.addWidget(self.search_input, 2)

        self.domain_filter = QComboBox()
        self.domain_filter.addItem("All websites")
        self.domain_filter.currentIndexChanged.connect(self.refresh_tables)
        filters.addWidget(self.domain_filter)

        self.stage_filter = QComboBox()
        self.stage_filter.addItem("All issue types")
        self.stage_filter.currentIndexChanged.connect(self.refresh_tables)
        filters.addWidget(self.stage_filter)

        self.label_filter = QComboBox()
        self.label_filter.addItem("All source labels", "")
        self.label_filter.currentIndexChanged.connect(self.refresh_tables)
        filters.addWidget(self.label_filter)
        root.addLayout(filters)

        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._update_action_state)
        for title, _statuses in self.CATEGORIES:
            table = QTableWidget(0, 9)
            table.setHorizontalHeaderLabels([
                "Player / Record", "Website", "Source Label", "Original Value",
                "Stage", "Reason", "Proposed Field", "Interpretation", "Decision",
            ])
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
            table.itemSelectionChanged.connect(self._update_action_state)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.horizontalHeader().setStretchLastSection(True)
            self.tables[title] = table
            self.tabs.addTab(table, title)
        root.addWidget(self.tabs, 1)

        actions = QHBoxLayout()
        select_label_button = QPushButton("Select All Label Matches")
        select_label_button.setToolTip(
            "Select every visible observation with the chosen source label."
        )
        select_label_button.clicked.connect(self.select_all_label_matches)
        actions.addWidget(select_label_button)

        self.field_combo = QComboBox()
        self.field_combo.addItem("Select destination field…", "")
        self.field_combo.currentIndexChanged.connect(self._update_action_state)
        for field in PLAYER_FIELDS:
            self.field_combo.addItem(field.replace("_", " ").title(), field)
        self.field_combo.addItem("Staff Role", "staff_role")
        self.field_combo.addItem("Record Type", "record_type")
        self.field_combo.addItem("Create Custom Field…", "__create_custom__")
        self.field_combo.currentIndexChanged.connect(self._handle_destination_selection)
        actions.addWidget(self.field_combo)

        self.scope_combo = QComboBox()
        self.scope_combo.addItem("This import only", "import")
        self.scope_combo.addItem("This website/domain (all pages)", "website")
        self.scope_combo.addItem("This page only", "page")
        actions.addWidget(self.scope_combo)

        self.map_button = QPushButton("Map Selected Items")
        self.map_button.setToolTip(
            "Mapping is available from every status tab: Pending Review, Mapped, "
            "Rejected, Ignored, and Accepted. A correction updates this import's "
            "player/staff record immediately."
        )
        self.map_button.clicked.connect(self.map_selected)
        actions.addWidget(self.map_button)

        self.ignore_button = QPushButton("Mark Selected Ignored")
        self.ignore_button.clicked.connect(self.ignore_selected)
        actions.addWidget(self.ignore_button)

        self.reject_button = QPushButton("Mark Selected Rejected")
        self.reject_button.clicked.connect(self.reject_selected)
        actions.addWidget(self.reject_button)

        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        actions.addWidget(close_button)
        root.addLayout(actions)

    def _all_events(self):
        result = []
        for record_index, record in enumerate(self.records):
            for event_index, event in enumerate(record.get("source_evidence") or []):
                result.append((record_index, event_index, event, record))
        return result

    def refresh_tables(self):
        all_events = self._all_events()
        domains = sorted({
            source_hostname(event.get("source_domain"))
            or source_hostname(event.get("source_url"))
            for _, _, event, _ in all_events
            if event.get("source_domain") or event.get("source_url")
        } - {""})
        selected_domain = self.domain_filter.currentText()
        self.domain_filter.blockSignals(True)
        self.domain_filter.clear()
        self.domain_filter.addItem("All websites")
        self.domain_filter.addItems(domains)
        if selected_domain in domains or selected_domain == "All websites":
            self.domain_filter.setCurrentText(selected_domain)
        self.domain_filter.blockSignals(False)

        stages = sorted({
            str(event.get("stage") or "unknown")
            for _, _, event, _ in all_events
        })
        selected_stage = self.stage_filter.currentText()
        self.stage_filter.blockSignals(True)
        self.stage_filter.clear()
        self.stage_filter.addItem("All issue types")
        self.stage_filter.addItems(stages)
        if selected_stage in stages or selected_stage == "All issue types":
            self.stage_filter.setCurrentText(selected_stage)
        self.stage_filter.blockSignals(False)

        labels = sorted({
            clean_text(event.get("source_label"))
            for _, _, event, _ in all_events
            if clean_text(event.get("source_label"))
        }, key=str.casefold)
        selected_label = self.label_filter.currentData()
        self.label_filter.blockSignals(True)
        self.label_filter.clear()
        self.label_filter.addItem("All source labels", "")
        for label in labels:
            self.label_filter.addItem(label, label)
        if selected_label:
            index = self.label_filter.findData(selected_label)
            if index >= 0:
                self.label_filter.setCurrentIndex(index)
        self.label_filter.blockSignals(False)

        query = self.search_input.text().strip().casefold()
        selected_domain = self.domain_filter.currentText()
        selected_stage = self.stage_filter.currentText()
        selected_label = self.label_filter.currentData()
        for title, statuses in self.CATEGORIES:
            rows = []
            for record_index, event_index, event, record in all_events:
                decision_list = record.get("evidence_decisions") or []
                decision = next((
                    item.get("decision_type", "")
                    for item in reversed(decision_list)
                    if item.get("record_index") == record_index
                    and item.get("event_index") == event_index
                ), "")
                effective_status = {
                    "map": "mapped",
                    "ignore": "ignored",
                    "reject": "rejected",
                    "retry": "unresolved",
                }.get(decision, event.get("status"))
                if effective_status not in statuses:
                    continue
                if selected_stage != "All issue types" and event.get("stage") != selected_stage:
                    continue
                if selected_label and clean_text(event.get("source_label")).casefold() != clean_text(selected_label).casefold():
                    continue
                domain = (
                    source_hostname(event.get("source_domain"))
                    or source_hostname(event.get("source_url"))
                )
                if selected_domain != "All websites" and domain != selected_domain:
                    continue
                searchable = " ".join([
                    str(record.get("name") or ""),
                    str(domain),
                    str(event.get("source_label") or ""),
                    str(event.get("source_value") or ""),
                    str(event.get("stage") or ""),
                    str(event.get("reason") or ""),
                    str(event.get("proposed_field") or ""),
                    str(event.get("interpretation_explanation") or ""),
                    str(decision),
                ]).casefold()
                if query and query not in searchable:
                    continue
                rows.append((record_index, event_index, event, record, domain, decision))
            self.rows_by_category[title] = rows
            table = self.tables[title]
            table.setRowCount(len(rows))
            for row_index, (record_index, event_index, event, record, domain, decision) in enumerate(rows):
                values = [
                    str(record.get("name") or "(unnamed record)"),
                    str(domain or "(unknown)"),
                    str(event.get("source_label") or ""),
                    str(event.get("source_value") or ""),
                    str(event.get("stage") or ""),
                    str(event.get("reason") or ""),
                    str(event.get("proposed_field") or ""),
                    str(event.get("interpretation_explanation") or ""),
                    str(decision or "—"),
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, (record_index, event_index))
                    table.setItem(row_index, column, item)
            table.resizeColumnsToContents()
        self._update_action_state()

    def select_all_label_matches(self):
        if not self.label_filter.currentData():
            QMessageBox.information(
                self, "Choose a Source Label",
                "Choose a specific source label before selecting all matching observations."
            )
            return
        title = self.tabs.tabText(self.tabs.currentIndex())
        table = self.tables[title]
        table.selectAll()
        self._update_action_state()

    def _active_rows(self):
        title = self.tabs.tabText(self.tabs.currentIndex())
        table = self.tables[title]
        rows = []
        for selected in table.selectionModel().selectedRows():
            if 0 <= selected.row() < len(self.rows_by_category.get(title, [])):
                rows.append(self.rows_by_category[title][selected.row()])
        return rows

    def _handle_destination_selection(self, *_args):
        if not hasattr(self, "field_combo"):
            return
        if self.field_combo.currentData() != "__create_custom__":
            self._update_action_state()
            return
        name, accepted = QInputDialog.getText(
            self, "Create Custom Roster Field", "Custom field name:"
        )
        name = clean_text(name)
        if not accepted or not name:
            self.field_combo.setCurrentIndex(0)
            return
        if len(name) > 80:
            QMessageBox.warning(self, "Field Name Too Long", "Custom field names must be 80 characters or fewer.")
            self.field_combo.setCurrentIndex(0)
            return
        existing = self.field_combo.findData(f"custom_field:{name}")
        if existing >= 0:
            self.field_combo.setCurrentIndex(existing)
            return
        self.field_combo.insertItem(
            self.field_combo.count() - 1,
            f"Custom: {name}",
            f"custom_field:{name}",
        )
        self.field_combo.setCurrentIndex(self.field_combo.count() - 2)
        self._update_action_state()

    def _update_action_state(self, *_args):
        # Qt may emit signals while _build_ui is still constructing controls.
        required = ("map_button", "ignore_button", "reject_button", "field_combo")
        if not all(hasattr(self, name) for name in required):
            return
        selected = self._active_rows() if hasattr(self, "tables") and self.tabs.count() else []
        self.map_button.setEnabled(bool(selected) and bool(self.field_combo.currentData()))
        self.ignore_button.setEnabled(bool(selected))
        self.reject_button.setEnabled(bool(selected))

    @staticmethod
    def _normalize_value(field, value):
        value = clean_text(value)
        if field == "jersey_number":
            return value.lstrip("#").strip()
        if field == "weight":
            return re.sub(r"\s*(?:lbs?|pounds?)$", "", value, flags=re.IGNORECASE).strip()
        if field == "height":
            value = value.replace("′", "'").replace("″", '"')
            match = re.search(r"(?<!\d)([4-7])\s*['-]\s*(\d{1,2})", value)
            if match:
                inches = int(match.group(2))
                if 0 <= inches <= 11:
                    return f"{match.group(1)}'{inches}\""
        if field == "position":
            return value.upper()
        if field == "class_year":
            aliases = {
                "fr": "Freshman", "so": "Sophomore", "jr": "Junior",
                "sr": "Senior", "gr": "Graduate", "5th": "Fifth Year", "5th year": "Fifth Year",
                "rfr": "Redshirt Freshman", "rso": "Redshirt Sophomore",
                "rjr": "Redshirt Junior", "rsr": "Redshirt Senior",
            }
            return aliases.get(value.replace(".", "").casefold(), value)
        return value

    def _record_decision(self, record, record_index, event_index, event, decision_type, field=None):
        record.setdefault("evidence_decisions", []).append({
            "record_index": record_index,
            "event_index": event_index,
            "source_label": event.get("source_label"),
            "source_value": event.get("source_value"),
            "decision_type": decision_type,
            "selected_field": field,
            "scope": self.scope_combo.currentData() if decision_type == "map" else "import",
            "context": "staff_directory" if record.get("record_type") == "staff" else "college_roster",
            "reason": "Human decision from website evidence review",
        })

    def map_selected(self):
        rows = self._active_rows()
        destination = self.field_combo.currentData()
        if not rows or not destination or destination == "__create_custom__":
            QMessageBox.warning(self, "Select Items and Destination", "Select source items and a destination field.")
            return
        custom_field_name = (
            destination.split(":", 1)[1]
            if str(destination).startswith("custom_field:")
            else None
        )
        field = destination
        scope = self.scope_combo.currentData() or "import"
        record_types = {
            "staff" if record.get("record_type") == "staff" else "player"
            for _, _, _, record, _, _ in rows
        }
        if len(record_types) > 1:
            QMessageBox.warning(
                self, "Mixed Record Types",
                "Bulk mapping cannot mix player and staff records because their semantic contexts differ."
            )
            return
        mapping_context = "staff_directory" if record_types == {"staff"} else "college_roster"
        selected_labels = {
            clean_text(event.get("source_label")).casefold()
            for _, _, event, _, _, _ in rows
        }
        if len(selected_labels) != 1:
            QMessageBox.warning(
                self, "Select One Source Field",
                "Bulk mapping applies one correction to one source label at a time. Filter/select matching labels first."
            )
            return
        normalized_values = [
            self._normalize_value(field, event.get("source_value") or "")
            for _, _, event, _, _, _ in rows
        ]
        invalid_values = []
        for (_record_index, _event_index, event, _record, _domain, _decision), value in zip(rows, normalized_values):
            valid = bool(value)
            if field == "jersey_number":
                valid = bool(re.fullmatch(r"\d{1,2}", value))
            elif field == "weight":
                valid = bool(re.fullmatch(r"\d{2,3}", value))
            elif field == "height":
                valid = bool(re.fullmatch(r"[4-7]'(?:[0-9]|1[01])\"", value))
            if not valid:
                invalid_values.append(
                    f"{event.get('source_label')}: {event.get('source_value')}"
                )
        if invalid_values:
            QMessageBox.warning(
                self, "Some Values Do Not Match the Destination",
                "The bulk mapping was not applied because these values fail validation:\n"
                + "\n".join(invalid_values[:12])
            )
            return
        central_ids = [
            record.get("central_evidence_ids", {}).get(str(event_index))
            for _record_index, event_index, _event, record, _domain, _decision in rows
        ]
        central_ids = [int(value) for value in central_ids if value]
        if scope in {"website", "page"}:
            domains = {domain for _, _, _, _, domain, _ in rows}
            labels = {clean_text(event.get("source_label")).casefold() for _, _, event, _, _, _ in rows}
            paths = {
                urlparse(event.get("source_url") or "").path
                for _, _, event, _, _, _ in rows
            }
            if len(domains) != 1 or len(labels) != 1 or not next(iter(domains), ""):

                QMessageBox.warning(
                    self, "Bulk Website Mapping Requires One Source",
                    "Website-level bulk mapping requires one website and one source label. "
                    "Filter or select a compatible group first."
                )
                return
            if self.provider is None:
                QMessageBox.warning(self, "Intelligence Service Unavailable", "Website mappings require the intelligence service.")
                return
            try:
                if scope == "page" and len(paths) != 1:
                    QMessageBox.warning(
                        self, "Select One Page",
                        "Page-specific bulk mapping requires all selected observations to come from the same page path."
                    )
                    return
                source_path = next(iter(paths)) if scope == "page" else None
                if central_ids:
                    self.provider.decide_import_evidence(
                        central_ids, "map", selected_field=field,
                        custom_field_name=custom_field_name,
                        scope=scope, source_path=source_path,
                        context=mapping_context,
                        reason="Approved website-specific source field mapping",
                    )
                else:
                    self.provider.save_website_mapping(
                        source_domain=next(iter(domains)),
                        source_label=rows[0][2].get("source_label", ""),
                        source_path=source_path,
                        knowledge_key=None if custom_field_name else field,
                        custom_field_name=custom_field_name,
                        context=mapping_context,
                    )
            except Exception as error:
                QMessageBox.critical(
                    self, "Website Mapping Could Not Be Saved",
                    f"{type(error).__name__}: {error}\\n\\nThe local records were not changed."
                )
                return
        elif central_ids and self.provider is not None:
            try:
                self.provider.decide_import_evidence(
                    central_ids, "map", selected_field=field,
                    custom_field_name=custom_field_name,
                    scope="import",
                    context=mapping_context,
                    reason="Approved for this extraction batch",
                )
            except Exception as error:
                QMessageBox.warning(
                    self, "Central Decision Sync Failed",
                    f"{type(error).__name__}: {error}\\n\\nThe local mapping will still be applied."
                )
        mapped = 0
        for (record_index, event_index, event, record, _domain, _decision), value in zip(rows, normalized_values):
            if custom_field_name:
                record.setdefault("custom_fields", {})[custom_field_name] = value
            elif field == "name":
                record["name"] = value
                parts = value.split()
                # First token is the given name; preserve the rest, including
                # compound surnames and suffixes such as Jr. or III.
                record["first_name"] = parts[0] if parts else value
                record["last_name"] = " ".join(parts[1:]) if len(parts) > 1 else ""
            else:
                record[field] = value
            # Keep original evidence/raw_fields intact; only remove the
            # unresolved display copy when it is distinct from the destination.
            custom_fields = record.setdefault("custom_fields", {})
            source_label = clean_text(event.get("source_label"))
            if source_label in custom_fields and source_label.casefold() != clean_text(custom_field_name).casefold():
                custom_fields.pop(source_label, None)
            selected_destination = (
                f"custom_field:{custom_field_name}" if custom_field_name else field
            )
            # Update the live review state as well as recording the decision.
            # Corrected items immediately leave Rejected/Ignored/Accepted and
            # appear under Mapped without requiring a re-upload.
            event["status"] = "mapped"
            event["proposed_field"] = selected_destination
            event["reason"] = "manually_mapped_to_selected_destination"
            self._record_decision(
                record, record_index, event_index, event, "map", selected_destination,
            )
            mapped += 1
        self.refresh_tables()
        QMessageBox.information(self, "Mapping Applied", f"Mapped {mapped} selected source observations to {field.replace('_', ' ').title()}.")

    def _bulk_decision(self, decision_type):
        rows = self._active_rows()
        if not rows:
            return
        central_ids = [
            record.get("central_evidence_ids", {}).get(str(event_index))
            for _record_index, event_index, _event, record, _domain, _decision in rows
        ]
        central_ids = [int(value) for value in central_ids if value]
        if central_ids and self.provider is not None:
            try:
                self.provider.decide_import_evidence(
                    central_ids, decision_type, scope="import",
                    reason="Bulk decision from website evidence review",
                )
            except Exception as error:
                QMessageBox.warning(
                    self, "Central Decision Sync Failed",
                    f"{type(error).__name__}: {error}\\n\\nLocal decisions will still be recorded."
                )
        for record_index, event_index, event, record, _domain, _decision in rows:
            self._record_decision(record, record_index, event_index, event, decision_type)
        self.refresh_tables()
        QMessageBox.information(self, "Decisions Recorded", f"Recorded {len(rows)} {decision_type} decisions. Original source evidence was not changed.")

    def ignore_selected(self):
        self._bulk_decision("ignore")

    def reject_selected(self):
        self._bulk_decision("reject")
