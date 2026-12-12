"""Desktop review workflow for shared, context-aware roster intelligence."""

import json
import urllib.error
from urllib.parse import urlparse
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from roster_intelligence import ServiceIntelligenceProvider


class RosterIntelligenceReviewDialog(QDialog):
    """Review shared terminology candidates without duplicating API logic."""

    def __init__(self, provider=None, parent=None):
        super().__init__(parent)
        self.provider = provider or ServiceIntelligenceProvider()
        self.candidates = []
        self.all_candidates = []
        self.concepts = []
        self.current_observations = []

        self.setWindowTitle("Football Intelligence — Human Review")
        self.resize(1250, 820)
        self._build_ui()
        self.refresh_data()

    def open_import_history(self):
        dialog = ImportEvidenceHistoryDialog(
            provider=self.provider,
            parent=self,
        )
        dialog.exec()

    def open_website_mappings(self):
        dialog = WebsiteMappingsDialog(
            provider=self.provider,
            domains=[
                domain
                for candidate in self.all_candidates
                for evidence in (candidate.get("evidence") or [])
                for domain in [evidence.get("source_domain")]
                if domain
            ],
            parent=self,
        )
        dialog.exec()

    def _build_ui(self):
        root = QVBoxLayout(self)

        heading = QLabel("Shared Football Intelligence Review")
        heading.setStyleSheet("font-size: 20px; font-weight: bold;")
        root.addWidget(heading)

        explanation = QLabel(
            "Review proposed terminology and concepts. Source labels and values "
            "remain preserved; only approved decisions become trusted knowledge. "
            "Global aliases are scoped by semantic context; website/page rules are managed separately and take precedence."
        )
        explanation.setWordWrap(True)
        root.addWidget(explanation)

        toolbar = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter by alias, context, website, or sample value…")
        self.search_input.textChanged.connect(self.apply_filters)
        toolbar.addWidget(self.search_input, 2)

        self.status_filter = QComboBox()
        self.status_filter.addItem("Pending review", "pending_review")
        self.status_filter.addItem("Rejected", "rejected")
        self.status_filter.addItem("All statuses", "all")
        self.status_filter.currentIndexChanged.connect(self.refresh_data)
        toolbar.addWidget(self.status_filter)

        self.type_filter = QComboBox()
        self.type_filter.addItems(["All types", "Aliases", "Concepts"])
        self.type_filter.currentIndexChanged.connect(self.apply_filters)
        toolbar.addWidget(self.type_filter)

        self.context_filter = QComboBox()
        self.context_filter.addItem("All contexts", "all")
        self.context_filter.addItem("Player roster", "college_roster")
        self.context_filter.addItem("Staff directory", "staff_directory")
        self.context_filter.addItem("College Football PBP", "college_football_pbp")
        self.context_filter.currentIndexChanged.connect(self.apply_filters)
        toolbar.addWidget(self.context_filter)

        self.domain_filter = QComboBox()
        self.domain_filter.addItem("All websites")
        self.domain_filter.currentIndexChanged.connect(self.apply_filters)
        toolbar.addWidget(self.domain_filter)

        self.refresh_button = QPushButton("Refresh Pending Items")
        self.refresh_button.clicked.connect(self.refresh_data)
        toolbar.addWidget(self.refresh_button)
        self.website_mappings_button = QPushButton("Website Intelligence")
        self.website_mappings_button.clicked.connect(self.open_website_mappings)
        toolbar.addWidget(self.website_mappings_button)
        self.import_history_button = QPushButton("Import Evidence History")
        self.import_history_button.clicked.connect(self.open_import_history)
        toolbar.addWidget(self.import_history_button)
        self.connection_label = QLabel("Not loaded")
        toolbar.addWidget(self.connection_label)
        toolbar.addStretch()
        root.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.candidate_table = QTableWidget(0, 5)
        self.candidate_table.setHorizontalHeaderLabels(
            ["ID", "Type", "Source / Proposal", "Semantic Context", "Status"]
        )
        self.candidate_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.candidate_table.setSelectionMode(
            QTableWidget.SelectionMode.ExtendedSelection
        )
        self.candidate_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.candidate_table.horizontalHeader().setStretchLastSection(True)
        self.candidate_table.itemSelectionChanged.connect(
            self._selection_changed
        )
        splitter.addWidget(self.candidate_table)

        detail_panel = QWidget()
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.addWidget(QLabel("Source Evidence"))

        self.evidence_view = QTextEdit()
        self.evidence_view.setReadOnly(True)
        self.evidence_view.setPlaceholderText(
            "Select a pending item to inspect its observations and evidence."
        )
        detail_layout.addWidget(self.evidence_view, 1)

        mapping_form = QFormLayout()
        self.observation_combo = QComboBox()
        self.observation_combo.setToolTip(
            "Select the exact source observation to correct or reject."
        )
        mapping_form.addRow("Source observation:", self.observation_combo)

        self.concept_combo = QComboBox()
        mapping_form.addRow("Existing concept:", self.concept_combo)

        self.reason_input = QLineEdit()
        self.reason_input.setPlaceholderText("Optional decision explanation")
        mapping_form.addRow("Reason:", self.reason_input)
        detail_layout.addLayout(mapping_form)

        actions = QHBoxLayout()
        self.approve_button = QPushButton("Approve Alias / Concept")
        self.approve_button.clicked.connect(self.approve_selected)
        actions.addWidget(self.approve_button)

        self.correct_button = QPushButton("Correct Selected Mapping")
        self.correct_button.clicked.connect(self.correct_selected_mapping)
        actions.addWidget(self.correct_button)

        self.reject_mapping_button = QPushButton("Reject This Mapping")
        self.reject_mapping_button.clicked.connect(self.reject_selected_mapping)
        actions.addWidget(self.reject_mapping_button)

        self.reject_candidate_button = QPushButton("Reject Candidate")
        self.reject_candidate_button.setToolTip(
            "Reject this pending candidate in its displayed semantic context."
        )
        self.reject_candidate_button.clicked.connect(self.reject_selected_candidate)
        actions.addWidget(self.reject_candidate_button)
        self.bulk_approve_button = QPushButton("Approve Selected with Concept")
        self.bulk_approve_button.clicked.connect(self.bulk_approve_selected)
        actions.addWidget(self.bulk_approve_button)
        self.bulk_reject_button = QPushButton("Reject Selected")
        self.bulk_reject_button.clicked.connect(self.bulk_reject_selected)
        actions.addWidget(self.bulk_reject_button)
        detail_layout.addLayout(actions)

        splitter.addWidget(detail_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter, 1)

        proposal_heading = QLabel("Propose a New Global Concept")
        proposal_heading.setStyleSheet("font-weight: bold;")
        root.addWidget(proposal_heading)

        proposal_form = QFormLayout()
        self.proposal_key = QLineEdit()
        self.proposal_key.setPlaceholderText("e.g. staff_role")
        proposal_form.addRow("Knowledge key:", self.proposal_key)

        self.proposal_name = QLineEdit()
        self.proposal_name.setPlaceholderText("e.g. Staff Role")
        proposal_form.addRow("Display name:", self.proposal_name)

        self.proposal_category = QLineEdit()
        self.proposal_category.setPlaceholderText("e.g. personnel")
        proposal_form.addRow("Category:", self.proposal_category)

        self.proposal_description = QLineEdit()
        self.proposal_description.setPlaceholderText(
            "What does this concept represent?"
        )
        proposal_form.addRow("Description:", self.proposal_description)
        root.addLayout(proposal_form)

        proposal_actions = QHBoxLayout()
        self.propose_button = QPushButton("Submit Concept for Review")
        self.propose_button.clicked.connect(self.propose_new_concept)
        proposal_actions.addWidget(self.propose_button)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.reject)
        proposal_actions.addWidget(close_button)
        root.addLayout(proposal_actions)

    def _api_call(self, action, success_message):
        try:
            result = action()
        except urllib.error.HTTPError as error:
            try:
                detail = error.read().decode("utf-8")
            except Exception:
                detail = str(error)
            QMessageBox.critical(
                self, "Intelligence Service Rejected the Request",
                f"HTTP {error.code}: {detail}"
            )
            return None
        except Exception as error:
            QMessageBox.critical(
                self, "Intelligence Service Unavailable",
                f"{type(error).__name__}: {error}"
            )
            return None

        QMessageBox.information(self, "Decision Recorded", success_message)
        self.refresh_data()
        return result

    def refresh_data(self):
        self.refresh_button.setEnabled(False)
        self.connection_label.setText("Loading…")
        try:
            pending = self.provider.get_pending_candidates(
                limit=500,
                status=self.status_filter.currentData() or "pending_review",
            )
            concepts = self.provider.get_active_concepts()
            self.all_candidates = pending.get("candidates", []) or []
            self.candidates = list(self.all_candidates)
            self.concepts = concepts.get("concepts", []) or []
        except Exception as error:
            self.connection_label.setText("Service unavailable")
            QMessageBox.warning(
                self,
                "Could Not Load Intelligence",
                f"{type(error).__name__}: {error}\n\n"
                "Check that the intelligence API and its database are running."
            )
            self.refresh_button.setEnabled(True)
            return

        domains = sorted({
            domain
            for candidate in self.all_candidates
            for evidence in (candidate.get("evidence") or [])
            for domain in [evidence.get("source_domain")]
            if domain
        })
        selected_domain = self.domain_filter.currentText()
        self.domain_filter.blockSignals(True)
        self.domain_filter.clear()
        self.domain_filter.addItem("All websites")
        self.domain_filter.addItems(domains)
        if selected_domain in domains or selected_domain == "All websites":
            self.domain_filter.setCurrentText(selected_domain)
        self.domain_filter.blockSignals(False)
        self.apply_filters()

        self.concept_combo.clear()
        for concept in self.concepts:
            label = (
                f"{concept.get('display_name')} "
                f"[{concept.get('knowledge_key')}] — "
                f"{concept.get('category')}"
            )
            self.concept_combo.addItem(label, concept)

        self.connection_label.setText(
            f"{len(self.candidates)} pending items · "
            f"{len(self.concepts)} active concepts"
        )
        self.refresh_button.setEnabled(True)

        if self.candidates:
            self.candidate_table.selectRow(0)
        else:
            self.current_observations = []
            self.observation_combo.clear()
            self.evidence_view.setPlainText(
                "No pending terminology or concept candidates."
            )

    def apply_filters(self):
        query = self.search_input.text().strip().casefold()
        selected_type = self.type_filter.currentText()
        selected_context = self.context_filter.currentData() or "all"
        selected_domain = self.domain_filter.currentText()
        filtered = []
        for candidate in self.all_candidates:
            candidate_type = candidate.get("candidate_type", "alias")
            candidate_context = candidate.get("context") or ""
            if selected_context != "all" and candidate_context != selected_context:
                continue
            if selected_type == "Aliases" and candidate_type != "alias":
                continue
            if selected_type == "Concepts" and candidate_type != "concept":
                continue
            domains = {
                evidence.get("source_domain")
                for evidence in (candidate.get("evidence") or [])
                if evidence.get("source_domain")
            }
            if selected_domain != "All websites" and selected_domain not in domains:
                continue
            searchable = " ".join([
                str(candidate.get("proposed_alias") or ""),
                str(candidate.get("proposed_display_name") or ""),
                str(candidate.get("proposed_knowledge_key") or ""),
                str(candidate.get("context") or ""),
                " ".join(str(value) for evidence in (candidate.get("evidence") or []) for value in [evidence.get("source_domain"), evidence.get("batch_id")]),
                " ".join(str(value) for observation in (candidate.get("observations") or []) for value in (observation.get("sample_values") or [])),
            ]).casefold()
            if query and query not in searchable:
                continue
            filtered.append(candidate)
        self.candidates = filtered
        self.candidate_table.blockSignals(True)
        self.candidate_table.setRowCount(len(filtered))
        for row, candidate in enumerate(filtered):
            candidate_type = candidate.get("candidate_type", "alias")
            label = (
                candidate.get("proposed_alias")
                if candidate_type == "alias"
                else candidate.get("proposed_display_name")
            ) or candidate.get("proposed_knowledge_key") or "(unnamed)"
            context = candidate.get("context") or "Global / unscoped"
            values = [
                str(candidate.get("candidate_id", "")),
                candidate_type,
                str(label),
                str(context),
                str(candidate.get("status", "")),
            ]
            for column, value in enumerate(values):
                self.candidate_table.setItem(row, column, QTableWidgetItem(value))
        self.candidate_table.blockSignals(False)
        self.connection_label.setText(
            f"{len(filtered)} shown · {len(self.all_candidates)} pending · "
            f"{len(self.concepts)} active concepts"
        )
        if filtered:
            self.candidate_table.selectRow(0)
        else:
            self.current_observations = []
            self.observation_combo.clear()
            self.evidence_view.setPlainText("No pending items match these filters.")
            for button in (
                self.approve_button, self.correct_button,
                self.reject_mapping_button, self.reject_candidate_button,
                self.bulk_approve_button, self.bulk_reject_button,
            ):
                button.setEnabled(False)

    def _selected_candidates(self):
        rows = sorted({index.row() for index in self.candidate_table.selectionModel().selectedRows()})
        return [self.candidates[row] for row in rows if 0 <= row < len(self.candidates)]

    def bulk_approve_selected(self):
        selected = self._selected_candidates()
        concept = self._selected_concept()
        if not selected:
            QMessageBox.information(self, "Nothing Selected", "Select one or more pending candidates.")
            return
        if any(item.get("status") != "pending_review" for item in selected):
            QMessageBox.warning(self, "Selection Includes Reviewed Items", "Bulk approval is only available for pending candidates.")
            return
        if not concept:
            QMessageBox.warning(self, "Select a Concept", "Choose the destination concept first.")
            return
        aliases = [item for item in selected if item.get("candidate_type", "alias") == "alias"]
        if len(aliases) != len(selected):
            QMessageBox.warning(
                self, "Mixed Candidate Types",
                "Bulk alias approval only applies to alias candidates. Filter to Aliases or select only aliases."
            )
            return
        answer = QMessageBox.question(
            self, "Bulk Approve",
            f"Map {len(aliases)} selected aliases to '{concept.get('display_name')}' in their existing contexts?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        completed = 0
        failures = []
        for candidate in aliases:
            try:
                self.provider.approve_candidate(
                    candidate["candidate_id"], concept["knowledge_key"],
                    self.reason_input.text().strip() or None,
                )
                completed += 1
            except Exception as error:
                failures.append(f"{candidate.get('proposed_alias')}: {error}")
        QMessageBox.information(
            self, "Bulk Approval Results",
            f"Approved: {completed} of {len(aliases)}"
            + (("\n\nFailures:\n" + "\n".join(failures[:10])) if failures else "")
        )
        self.refresh_data()

    def bulk_reject_selected(self):
        selected = self._selected_candidates()
        if not selected:
            QMessageBox.information(self, "Nothing Selected", "Select one or more pending candidates.")
            return
        if any(item.get("status") != "pending_review" for item in selected):
            QMessageBox.warning(self, "Selection Includes Reviewed Items", "Bulk rejection is only available for pending candidates.")
            return
        answer = QMessageBox.question(
            self, "Bulk Reject",
            f"Reject {len(selected)} selected candidates? Their source observations remain preserved."
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        completed = 0
        failures = []
        for candidate in selected:
            try:
                self.provider.reject_candidate(
                    candidate["candidate_id"],
                    self.reason_input.text().strip() or None,
                )
                completed += 1
            except Exception as error:
                failures.append(f"{candidate.get('candidate_id')}: {error}")
        QMessageBox.information(
            self, "Bulk Rejection Results",
            f"Rejected: {completed} of {len(selected)}"
            + (("\n\nFailures:\n" + "\n".join(failures[:10])) if failures else "")
        )
        self.refresh_data()

    @staticmethod
    def _format_candidate_details(candidate):
        candidate_type = candidate.get("candidate_type", "alias")
        title = (
            candidate.get("proposed_alias")
            if candidate_type == "alias"
            else candidate.get("proposed_display_name")
        ) or candidate.get("proposed_knowledge_key") or "(unnamed)"
        lines = [
            f"Candidate: {title}",
            f"Candidate ID: {candidate.get('candidate_id')}",
            f"Type: {candidate_type}",
            f"Semantic context: {candidate.get('context') or 'Global / unscoped'}",
            f"Status: {candidate.get('status', 'pending_review')}",
        ]

        if candidate.get("proposed_knowledge_key"):
            lines.append(
                f"Proposed concept key: {candidate['proposed_knowledge_key']}"
            )
        if candidate.get("proposed_category"):
            lines.append(
                f"Proposed category: {candidate['proposed_category']}"
            )
        if candidate.get("proposed_description"):
            lines.append(
                f"Description: {candidate['proposed_description']}"
            )

        evidence = candidate.get("evidence") or []
        lines.append(f"\nCANDIDATE EVIDENCE ({len(evidence)})")
        for item in evidence:
            lines.append(
                f"- Domain: {item.get('source_domain') or 'unknown'} | "
                f"Occurrences: {item.get('occurrence_count', 0)} | "
                f"Batch: {item.get('batch_id', 'unknown')}"
            )

        observations = candidate.get("observations") or []
        lines.append(f"\nSOURCE OBSERVATIONS ({len(observations)})")
        for index, observation in enumerate(observations, start=1):
            lines.extend([
                f"\nObservation {index} (ID {observation.get('observation_id')})",
                f"  Label: {observation.get('source_label')}",
                f"  Context: {observation.get('context') or 'Global / unscoped'}",
                f"  Interpretation: {observation.get('interpretation_status')}",
                f"  Source URL: {observation.get('source_url') or 'Not supplied'}",
                "  Sample values: "
                + json.dumps(observation.get("sample_values") or [], ensure_ascii=False),
                "  Nearby headers: "
                + json.dumps(observation.get("nearby_headers") or [], ensure_ascii=False),
                "  Surrounding record: "
                + json.dumps(
                    observation.get("surrounding_record") or {},
                    ensure_ascii=False,
                    default=str,
                ),
                "  Structural evidence: "
                + json.dumps(
                    observation.get("structural_context") or {},
                    ensure_ascii=False,
                    default=str,
                ),
                f"  Element: {observation.get('element_tag') or 'unknown'}",
                "  Element classes: "
                + json.dumps(observation.get("element_classes") or []),
                f"  Page section: {observation.get('page_section') or 'unknown'}",
            ])

        if not observations:
            lines.append(
                "No source observations are attached yet. This may be a "
                "manually proposed concept or an older candidate."
            )
        return "\n".join(lines)

    def _selected_candidate(self):
        row = self.candidate_table.currentRow()
        if row < 0 or row >= len(self.candidates):
            return None
        return self.candidates[row]

    def _selection_changed(self):
        candidate = self._selected_candidate()
        if candidate is None:
            return

        self.current_observations = candidate.get("observations") or []
        self.observation_combo.clear()

        for index, observation in enumerate(self.current_observations):
            samples = observation.get("sample_values") or []
            sample_preview = ", ".join(str(value) for value in samples[:3])
            label = (
                f"Observation {observation.get('observation_id')} · "
                f"{observation.get('context') or 'global'} · "
                f"{sample_preview[:90]}"
            )
            self.observation_combo.addItem(label, index)

        self.evidence_view.setPlainText(
            self._format_candidate_details(candidate)
        )

        # Default to the candidate's currently proposed concept, never an
        # arbitrary first item in the global concept list.
        self.concept_combo.setCurrentIndex(-1)
        proposed_key = candidate.get("proposed_knowledge_key")
        if proposed_key:
            for index, concept in enumerate(self.concepts):
                if concept.get("knowledge_key") == proposed_key:
                    self.concept_combo.setCurrentIndex(index)
                    break

        is_pending = candidate.get("status") == "pending_review"
        is_alias = candidate.get("candidate_type") == "alias"
        has_observations = bool(self.current_observations)
        self.approve_button.setEnabled(
            is_pending and (
                (is_alias and self.concept_combo.count() > 0)
                or not is_alias
            )
        )
        self.correct_button.setEnabled(
            is_pending and is_alias and has_observations and self.concept_combo.count() > 0
        )
        self.reject_mapping_button.setEnabled(
            is_pending and is_alias and has_observations and self.concept_combo.count() > 0
        )
        self.reject_candidate_button.setEnabled(is_pending)
        self.bulk_approve_button.setEnabled(is_pending)
        self.bulk_reject_button.setEnabled(is_pending)

    def _selected_observation(self):
        index = self.observation_combo.currentData()
        if index is None or not (0 <= int(index) < len(self.current_observations)):
            return None
        return self.current_observations[int(index)]

    def _selected_concept(self):
        return self.concept_combo.currentData()

    def approve_selected(self):
        candidate = self._selected_candidate()
        if candidate is None:
            return

        candidate_id = candidate.get("candidate_id")
        reason = self.reason_input.text().strip() or None

        if candidate.get("candidate_type") == "concept":
            self._api_call(
                lambda: self.provider.approve_concept_candidate(candidate_id),
                "The proposed concept is now approved as global trusted knowledge."
            )
            return

        concept = self._selected_concept()
        if not concept:
            QMessageBox.warning(self, "Select a Concept", "Choose an existing concept.")
            return

        self._api_call(
            lambda: self.provider.approve_candidate(
                candidate_id, concept["knowledge_key"], reason
            ),
            (
                f"'{candidate.get('proposed_alias')}' is now mapped to "
                f"'{concept.get('display_name')}' in context "
                f"'{candidate.get('context') or 'global'}'."
            )
        )

    def correct_selected_mapping(self):
        observation = self._selected_observation()
        concept = self._selected_concept()
        if not observation or not concept:
            QMessageBox.warning(
                self, "Select Evidence and Concept",
                "Choose a source observation and an existing concept."
            )
            return

        self._api_call(
            lambda: self.provider.correct_mapping(
                observation["observation_id"],
                concept["id"],
                self.reason_input.text().strip() or None,
            ),
            (
                "The selected observation has been corrected. The alias is "
                "stored only in that observation's semantic context."
            )
        )

    def reject_selected_mapping(self):
        observation = self._selected_observation()
        concept = self._selected_concept()
        if not observation or not concept:
            QMessageBox.warning(
                self, "Select Evidence and Concept",
                "Choose the source observation and the proposed concept "
                "whose relationship should be rejected."
            )
            return

        self._api_call(
            lambda: self.provider.reject_mapping(
                observation["observation_id"],
                concept["id"],
                self.reason_input.text().strip() or None,
            ),
            (
                "Only this label-to-concept relationship in the selected "
                "semantic context was rejected. The candidate remains available "
                "for other valid mappings."
            )
        )

    def reject_selected_candidate(self):
        candidate = self._selected_candidate()
        if candidate is None:
            return

        answer = QMessageBox.question(
            self,
            "Reject Candidate",
            (
                "Reject this candidate in its displayed semantic context? "
                "This does not delete its source observations."
            ),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self._api_call(
            lambda: self.provider.reject_candidate(
                candidate["candidate_id"],
                self.reason_input.text().strip() or None,
            ),
            "The pending candidate was rejected. Its source observations remain preserved."
        )

    def propose_new_concept(self):
        key = self.proposal_key.text().strip()
        name = self.proposal_name.text().strip()
        category = self.proposal_category.text().strip()
        description = self.proposal_description.text().strip() or None

        if not key or not name or not category:
            QMessageBox.warning(
                self, "Missing Concept Information",
                "Knowledge key, display name, and category are required."
            )
            return

        result = self._api_call(
            lambda: self.provider.propose_concept(
                key, name, category, description
            ),
            (
                "The proposed concept has been submitted for review. "
                "It is not trusted or available for automatic interpretation yet."
            )
        )
        if result is not None:
            self.proposal_key.clear()
            self.proposal_name.clear()
            self.proposal_category.clear()
            self.proposal_description.clear()

class WebsiteMappingsDialog(QDialog):
    """Inspect and create domain/page-specific roster field mappings."""

    def __init__(self, provider, domains=None, parent=None):
        super().__init__(parent)
        self.provider = provider
        self.setWindowTitle("Website Intelligence — Source Mappings")
        self.resize(1050, 650)
        root = QVBoxLayout(self)

        form = QFormLayout()
        self.domain_input = QLineEdit()
        unique_domains = list(dict.fromkeys(domains or []))
        if unique_domains:
            self.domain_input.setText(unique_domains[0])
        form.addRow("Website domain:", self.domain_input)

        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Optional exact page path, e.g. /sports/fb/roster")
        form.addRow("Page path (optional):", self.path_input)

        self.label_input = QLineEdit()
        self.label_input.setPlaceholderText("Original source label, e.g. Ht.")
        form.addRow("Source label:", self.label_input)

        self.context_combo = QComboBox()
        self.context_combo.addItem("Player roster", "college_roster")
        self.context_combo.addItem("Staff directory", "staff_directory")
        self.context_combo.addItem("College Football PBP", "college_football_pbp")
        form.addRow("Semantic context:", self.context_combo)

        self.concept_combo = QComboBox()
        form.addRow("Map to canonical field:", self.concept_combo)
        root.addLayout(form)

        actions = QHBoxLayout()
        refresh_button = QPushButton("Load Website Mappings")
        refresh_button.clicked.connect(self.refresh_mappings)
        actions.addWidget(refresh_button)
        save_button = QPushButton("Save / Update Mapping")
        save_button.clicked.connect(self.save_mapping)
        actions.addWidget(save_button)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        actions.addWidget(close_button)
        root.addLayout(actions)

        self.mapping_table = QTableWidget(0, 5)
        self.mapping_table.setHorizontalHeaderLabels([
            "Source Label", "Page Path", "Canonical Field", "Context", "Status",
        ])
        self.mapping_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.mapping_table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.mapping_table, 1)

        self.status_label = QLabel("Enter a website domain to inspect its mappings.")
        root.addWidget(self.status_label)

        try:
            concepts = self.provider.get_active_concepts().get("concepts", []) or []
            for concept in concepts:
                self.concept_combo.addItem(
                    f"{concept.get('display_name')} [{concept.get('knowledge_key')}]",
                    concept,
                )
        except Exception as error:
            self.status_label.setText(f"Could not load canonical fields: {error}")

        if self.domain_input.text().strip():
            self.refresh_mappings()

    def refresh_mappings(self):
        domain = self.domain_input.text().strip()
        if not domain:
            QMessageBox.warning(self, "Website Required", "Enter a website domain.")
            return
        try:
            result = self.provider.get_website_mappings(
                domain, context=self.context_combo.currentData() or "college_roster"
            )
        except Exception as error:
            QMessageBox.critical(self, "Could Not Load Mappings", f"{type(error).__name__}: {error}")
            return
        mappings = result.get("mappings", []) or []
        self.mapping_table.setRowCount(len(mappings))
        for row, mapping in enumerate(mappings):
            values = [
                mapping.get("source_label", ""),
                mapping.get("source_path") or "(all pages on domain)",
                mapping.get("display_name", ""),
                mapping.get("context", ""),
                mapping.get("status", ""),
            ]
            for column, value in enumerate(values):
                self.mapping_table.setItem(row, column, QTableWidgetItem(str(value)))
        self.mapping_table.resizeColumnsToContents()
        self.status_label.setText(f"{len(mappings)} active or historical mappings for {domain}")

    def save_mapping(self):
        domain = self.domain_input.text().strip()
        label = self.label_input.text().strip()
        concept = self.concept_combo.currentData()
        if not domain or not label or not concept:
            QMessageBox.warning(
                self, "Missing Mapping Information",
                "Website domain, source label, and canonical destination are required."
            )
            return
        try:
            result = self.provider.save_website_mapping(
                source_domain=domain,
                source_label=label,
                source_path=self.path_input.text().strip() or None,
                knowledge_key=concept["knowledge_key"],
                context=self.context_combo.currentData() or "college_roster",
            )
        except Exception as error:
            QMessageBox.critical(self, "Mapping Could Not Be Saved", f"{type(error).__name__}: {error}")
            return
        self.status_label.setText(
            f"Saved {label} → {concept.get('display_name')} for {domain}."
        )
        self.refresh_mappings()



class ImportEvidenceHistoryDialog(QDialog):
    """Search all central website extraction evidence and apply bulk decisions."""

    FIELD_OPTIONS = [
        "name", "first_name", "last_name", "jersey_number", "position",
        "height", "weight", "class_year", "experience", "hometown",
        "high_school", "previous_school", "major", "transfer_status",
        "social_links", "staff_role", "record_type",
    ]

    def __init__(self, provider, parent=None):
        super().__init__(parent)
        self.provider = provider
        self.events = []
        self.setWindowTitle("Central Website Import Evidence History")
        self.resize(1500, 850)
        root = QVBoxLayout(self)

        filters = QHBoxLayout()
        self.domain_input = QLineEdit()
        self.domain_input.setPlaceholderText("Website domain (optional)")
        filters.addWidget(self.domain_input)
        self.label_filter = QComboBox()
        self.label_filter.addItem("All source labels", "")
        self.label_filter.setMinimumWidth(150)
        self.label_filter.currentIndexChanged.connect(self.refresh_events)
        filters.addWidget(self.label_filter)
        self.batch_input = QLineEdit()
        self.batch_input.setPlaceholderText("Batch UUID (optional)")
        filters.addWidget(self.batch_input)
        self.status_filter = QComboBox()
        self.status_filter.addItem("All outcomes", "")
        for value in ("rejected", "unresolved", "ignored", "accepted"):
            self.status_filter.addItem(value.title(), value)
        filters.addWidget(self.status_filter)
        self.stage_filter = QComboBox()
        self.stage_filter.addItem("All stages", "")
        filters.addWidget(self.stage_filter)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search source label, value, reason…")
        filters.addWidget(self.search_input, 2)
        refresh = QPushButton("Search / Refresh")
        refresh.clicked.connect(self.refresh_events)
        filters.addWidget(refresh)
        root.addLayout(filters)
        explanation = QLabel(
            "This screen manages central evidence and reusable website/page rules. "
            "It does not rewrite a roster that has already been extracted. "
            "To change the active roster preview, use Source Evidence Review in that extraction."
        )
        explanation.setWordWrap(True)
        root.addWidget(explanation)

        self.table = QTableWidget(0, 13)
        self.table.setHorizontalHeaderLabels([
            "Event ID", "Website", "Batch", "Record Type", "Context",
            "Source Label", "Original Value", "Stage", "Outcome", "Reason",
            "Latest Decision", "Mapped Field", "Decision Reason",
        ])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table, 1)

        actions = QHBoxLayout()
        select_label_button = QPushButton("Select All Label Matches")
        select_label_button.setToolTip(
            "Select every visible evidence row matching the chosen source label."
        )
        select_label_button.clicked.connect(self.select_all_label_matches)
        actions.addWidget(select_label_button)

        self.field_combo = QComboBox()
        self.field_combo.addItem("Select destination…", "")
        for field in self.FIELD_OPTIONS:
            self.field_combo.addItem(field.replace("_", " ").title(), field)
        actions.addWidget(self.field_combo)

        self.scope_combo = QComboBox()
        self.scope_combo.addItem("Save for this website/domain", "website")
        self.scope_combo.addItem("Save for this page only", "page")
        actions.addWidget(self.scope_combo)

        for label, decision in [
            ("Map Selected", "map"),
            ("Ignore Selected", "ignore"),
            ("Reject Selected", "reject"),
            ("Flag for Retry", "retry"),
        ]:
            button = QPushButton(label)
            button.clicked.connect(
                lambda _checked=False, selected_decision=decision:
                    self.apply_decision(selected_decision)
            )
            actions.addWidget(button)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        actions.addWidget(close_button)
        root.addLayout(actions)

        self.status_label = QLabel("Load central evidence to begin.")
        root.addWidget(self.status_label)
        self.refresh_events()

    def refresh_events(self):
        try:
            result = self.provider.get_import_evidence(
                source_domain=self.domain_input.text().strip() or None,
                status=self.status_filter.currentData() or None,
                stage=None,
                batch_id=self.batch_input.text().strip() or None,
                search=self.search_input.text().strip() or None,
                limit=2000,
            )
        except Exception as error:
            QMessageBox.critical(self, "Evidence History Unavailable", f"{type(error).__name__}: {error}")
            return
        all_events = result.get("events", []) or []
        stages = sorted({event.get("stage") for event in all_events if event.get("stage")})
        labels = sorted({
            str(event.get("source_label") or "").strip()
            for event in all_events
            if str(event.get("source_label") or "").strip()
        }, key=str.casefold)
        current_stage = self.stage_filter.currentData()
        current_label = self.label_filter.currentData()
        self.stage_filter.blockSignals(True)
        self.stage_filter.clear()
        self.stage_filter.addItem("All stages", "")
        for stage in stages:
            self.stage_filter.addItem(stage, stage)
        if current_stage:
            index = self.stage_filter.findData(current_stage)
            if index >= 0:
                self.stage_filter.setCurrentIndex(index)
        self.stage_filter.blockSignals(False)

        self.label_filter.blockSignals(True)
        self.label_filter.clear()
        self.label_filter.addItem("All source labels", "")
        for label in labels:
            self.label_filter.addItem(label, label)
        if current_label:
            index = self.label_filter.findData(current_label)
            if index >= 0:
                self.label_filter.setCurrentIndex(index)
        self.label_filter.blockSignals(False)

        selected_stage = self.stage_filter.currentData()
        selected_label = self.label_filter.currentData()
        self.events = [
            event for event in all_events
            if (not selected_stage or event.get("stage") == selected_stage)
            and (
                not selected_label
                or str(event.get("source_label") or "").strip().casefold()
                    == str(selected_label).strip().casefold()
            )
        ]
        self.stage_filter.blockSignals(True)
        self.stage_filter.clear()
        self.stage_filter.addItem("All stages", "")
        for stage in stages:
            self.stage_filter.addItem(stage, stage)
        if current_stage:
            index = self.stage_filter.findData(current_stage)
            if index >= 0:
                self.stage_filter.setCurrentIndex(index)
        self.stage_filter.blockSignals(False)

        self.table.setRowCount(len(self.events))
        for row, event in enumerate(self.events):
            values = [
                event.get("event_id", ""),
                event.get("source_domain", ""),
                event.get("batch_id", ""),
                event.get("record_type", ""),
                event.get("context", ""),
                event.get("source_label", ""),
                event.get("source_value", ""),
                event.get("stage", ""),
                event.get("status", ""),
                event.get("reason", ""),
                event.get("latest_decision") or "—",
                event.get("decision_field") or "—",
                event.get("decision_reason") or "—",
            ]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value or "")))
        self.table.resizeColumnsToContents()
        self.status_label.setText(
            f"{len(self.events)} central evidence events loaded"
            + (f" for source label '{selected_label}'." if selected_label else ".")
        )

    def select_all_label_matches(self):
        if not self.label_filter.currentData():
            QMessageBox.information(
                self, "Choose a Source Label",
                "Choose a specific source label before selecting all matching observations."
            )
            return
        self.table.selectAll()
        self.status_label.setText(
            f"Selected all {len(self.events)} visible observations for "
            f"'{self.label_filter.currentData()}'."
        )

    def _selected_events(self):
        indexes = sorted({item.row() for item in self.table.selectionModel().selectedRows()})
        return [self.events[index] for index in indexes if 0 <= index < len(self.events)]

    def apply_decision(self, decision_type):
        selected = self._selected_events()
        if not selected:
            QMessageBox.information(self, "Nothing Selected", "Select one or more evidence rows.")
            return
        selected_field = self.field_combo.currentData() if decision_type == "map" else None
        if decision_type == "map" and not selected_field:
            QMessageBox.warning(self, "Destination Required", "Choose a canonical destination field.")
            return
        scope = self.scope_combo.currentData() if decision_type == "map" else "import"
        domains = {event.get("source_domain") for event in selected}
        labels = {str(event.get("source_label") or "").casefold() for event in selected}
        contexts = {event.get("context") or (
            "staff_directory" if event.get("record_type") == "staff" else "college_roster"
        ) for event in selected}
        if decision_type == "map" and len(labels) != 1:
            QMessageBox.warning(self, "Select One Source Label", "Bulk mapping requires one source label at a time.")
            return
        if decision_type == "map" and scope in {"website", "page"} and (len(domains) != 1 or None in domains):
            QMessageBox.warning(self, "Select One Website", "Website-level mapping requires one source domain.")
            return
        if decision_type == "map" and len(contexts) > 1:
            QMessageBox.warning(self, "Mixed Semantic Contexts", "Do not bulk-map player-roster and staff-directory evidence together.")
            return
        source_path = None
        if decision_type == "map" and scope == "page":
            paths = {urlparse(event.get("source_url") or "").path for event in selected}
            if len(paths) != 1:
                QMessageBox.warning(self, "Select One Page", "Page-specific mapping requires one source path.")
                return
            source_path = next(iter(paths))
        context = next(iter(contexts)) if len(contexts) == 1 else "college_roster"
        try:
            result = self.provider.decide_import_evidence(
                [event["event_id"] for event in selected],
                decision_type,
                selected_field=selected_field,
                scope=scope,
                source_path=source_path,
                context=context,
                reason="Bulk decision from central import evidence history",
            )
        except Exception as error:
            QMessageBox.critical(self, "Decision Failed", f"{type(error).__name__}: {error}")
            return
        if decision_type == "map":
            destination = selected_field.replace("_", " ").title()
            QMessageBox.information(
                self, "Reusable Mapping Saved",
                f"Saved a {scope}-scoped mapping for {len(selected)} evidence observations "
                f"to {destination}. This history action does not rewrite a roster that "
                "was already extracted. The mapping will be considered on a subsequent "
                "website extraction."
            )
        else:
            QMessageBox.information(
                self, "Decision Recorded",
                f"Recorded {result.get('decision_count', len(selected))} {decision_type} decisions."
            )
        self.refresh_events()




if __name__ == "__main__":
    import sys
    from PySide6.QtWidgets import QApplication

    application = QApplication(sys.argv)
    review_dialog = RosterIntelligenceReviewDialog(
        provider=ServiceIntelligenceProvider()
    )
    review_dialog.exec()
    sys.exit(0)
