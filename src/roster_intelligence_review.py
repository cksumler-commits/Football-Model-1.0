"""Desktop review workflow for shared, context-aware roster intelligence."""

import json
import urllib.error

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
        self.concepts = []
        self.current_observations = []

        self.setWindowTitle("Football Intelligence — Human Review")
        self.resize(1250, 820)
        self._build_ui()
        self.refresh_data()

    def _build_ui(self):
        root = QVBoxLayout(self)

        heading = QLabel("Shared Football Intelligence Review")
        heading.setStyleSheet("font-size: 20px; font-weight: bold;")
        root.addWidget(heading)

        explanation = QLabel(
            "Review proposed terminology and concepts. Source labels and values "
            "remain preserved; only approved decisions become trusted knowledge. "
            "Mappings are scoped to semantic context, not to a school or team."
        )
        explanation.setWordWrap(True)
        root.addWidget(explanation)

        toolbar = QHBoxLayout()
        self.refresh_button = QPushButton("Refresh Pending Items")
        self.refresh_button.clicked.connect(self.refresh_data)
        toolbar.addWidget(self.refresh_button)
        self.connection_label = QLabel("Not loaded")
        toolbar.addWidget(self.connection_label)
        toolbar.addStretch()
        root.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.candidate_table = QTableWidget(0, 4)
        self.candidate_table.setHorizontalHeaderLabels(
            ["ID", "Type", "Source / Proposal", "Semantic Context"]
        )
        self.candidate_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.candidate_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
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
            pending = self.provider.get_pending_candidates(limit=500)
            concepts = self.provider.get_active_concepts()
            self.candidates = pending.get("candidates", []) or []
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

        self.candidate_table.blockSignals(True)
        self.candidate_table.setRowCount(len(self.candidates))
        for row, candidate in enumerate(self.candidates):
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
            ]
            for column, value in enumerate(values):
                self.candidate_table.setItem(
                    row, column, QTableWidgetItem(value)
                )
        self.candidate_table.blockSignals(False)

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

        is_alias = candidate.get("candidate_type") == "alias"
        has_observations = bool(self.current_observations)
        self.approve_button.setEnabled(
            (is_alias and self.concept_combo.count() > 0)
            or not is_alias
        )
        self.correct_button.setEnabled(
            is_alias and has_observations and self.concept_combo.count() > 0
        )
        self.reject_mapping_button.setEnabled(
            is_alias and has_observations and self.concept_combo.count() > 0
        )
        self.reject_candidate_button.setEnabled(True)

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
