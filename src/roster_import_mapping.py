
import copy
import json
from dataclasses import fields

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QApplication,
    QPushButton,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QSpinBox,
)

from roster_import_parser import (
    parse_table_records,
    parse_inferred_headerless_records,
    interpret_compound_roster_cells,
    extract_compound_components,
)
from roster_intelligence_review import RosterIntelligenceReviewDialog


STANDARD_FIELDS = {
    "jersey_number": "Jersey Number",
    "full_name": "Player Name",
    "first_name": "First Name",
    "last_name": "Last Name",
    "position": "Position",
    "height": "Height",
    "weight": "Weight",
    "classification": "Class",
    "major": "Major",
    "hometown": "Hometown",
    "high_school": "High School",
    "previous_school": "Previous School",
    "transfer_status": "Transfer Status",
    "experience": "Experience",
    "social_links": "Social Links",
}

IGNORE_FIELD = "__ignore__"
CUSTOM_FIELD = "__custom__"

FIELD_OPTIONS = [
    ("Ignore Column", IGNORE_FIELD),
    ("Custom Field", CUSTOM_FIELD),
] + [
    (label, field)
    for field, label in STANDARD_FIELDS.items()
]


def build_pdf_mapping_result(pdf_analysis):
    """
    Adapt generic PDF reconstruction output to the existing roster
    column-mapping dialog without assigning football meanings.
    """
    # Replace source candidates that participated in a successful
    # cross-lane hypothesis, but retain every unrelated candidate from
    # other regions/pages. Original candidates remain in pdf_analysis.
    original_records = list(pdf_analysis.get("records", []) or [])
    association_hypotheses = list(
        pdf_analysis.get("association_hypotheses", []) or []
    )
    associated_source_ids = {
        source_record_id
        for hypothesis in association_hypotheses
        for source_record_id in hypothesis.get("source_record_ids", [])
    }
    standalone_records = [
        record
        for record in original_records
        if record.get("record_id") not in associated_source_ids
    ]
    source_records = association_hypotheses + standalone_records
    column_count = max(
        (len(record.get("normalized_fields", []) or []) for record in source_records),
        default=0,
    )

    if not source_records or column_count == 0:
        raise ValueError(
            "The PDF reconstruction did not produce normalized player "
            "columns to map. Inspect the PDF diagnostics and unassigned "
            "text before trying again."
        )

    headers = [f"Field {index + 1}" for index in range(column_count)]
    table_rows = [headers]

    for record in source_records:
        normalized = record.get("normalized_fields", []) or []
        table_rows.append([
            str((normalized[index] if index < len(normalized) else {}).get("text", "") or "").strip()
            for index in range(column_count)
        ])

    return {
        "pipeline_type": "pdf",
        "table_rows": table_rows,
        "header_result": {
            "header_index": 0,
            "headers": headers,
            "has_header": True,
        },
        "column_mapping": {},
        "pdf_source_records": source_records,
        "pdf_diagnostics": pdf_analysis.get("diagnostics", {}),
        "pdf_analysis": pdf_analysis,
        "pdf_path": pdf_analysis.get("pdf_path"),
        "import_readiness": "needs_review",
    }


def build_pdf_diagnostic_report(pdf_analysis, max_characters=26000, page_number=None):
    """
    Build a chat-friendly, plain-text report from the complete PDF analysis.

    The report separates source extraction, structural detection,
    reconstruction decisions, normalization, and unresolved content.
    It intentionally omits repetitive per-word geometry unless a word
    is part of a candidate; candidate word coordinates remain available
    in compact form for debugging spatial association.
    """
    if not isinstance(pdf_analysis, dict):
        raise TypeError("PDF analysis must be a dictionary.")

    lines = []
    character_count = 0
    truncated = False

    def add(value=""):
        nonlocal character_count, truncated
        text = str(value)
        if truncated:
            return
        remaining = max_characters - character_count
        if len(text) + 1 > remaining:
            if remaining > 80:
                lines.append(text[:remaining - 50])
                lines.append(
                    "[REPORT TRUNCATED: diagnostic output exceeded "
                    f"{max_characters:,} characters. Narrow the PDF "
                    "to fewer pages or records and copy again.]"
                )
            else:
                lines.append("[REPORT TRUNCATED]")
            truncated = True
            return
        lines.append(text)
        character_count += len(text) + 1

    def compact_json(value, limit=1800):
        try:
            rendered = json.dumps(
                value,
                ensure_ascii=False,
                default=str,
                separators=(",", ":"),
            )
        except Exception:
            rendered = repr(value)
        if len(rendered) > limit:
            return rendered[:limit] + "... [JSON shortened]"
        return rendered

    pdf_path = str(pdf_analysis.get("pdf_path") or "")
    report_scope = f"PAGE {page_number}" if page_number is not None else "FULL DOCUMENT"
    add(f"FOOTBALL MODEL - PDF ROSTER DIAGNOSTIC REPORT ({report_scope})")
    add("=" * 62)
    add(f"FILE: {pdf_path.replace(chr(92), '/').split('/')[-1] or '[unknown]'}")
    add(f"PAGES: {pdf_analysis.get('page_count', 0)}")
    diagnostics = pdf_analysis.get("diagnostics", {}) or {}
    add(
        "DOCUMENT TOTALS: "
        f"words={diagnostics.get('total_words', 0)} | "
        f"assigned={diagnostics.get('assigned_words', 0)} | "
        f"unassigned={diagnostics.get('unassigned_words', 0)} | "
        f"candidates={diagnostics.get('total_candidate_records', 0)} | "
        f"associated_hypotheses={diagnostics.get('total_association_hypotheses', 0)}"
    )
    add(f"ANALYSIS MESSAGE: {diagnostics.get('message', 'not provided')}")
    errors = diagnostics.get("structural_analysis_errors", []) or []
    if errors:
        add("STRUCTURAL ANALYSIS ERRORS:")
        for error in errors:
            add(f"  page {error.get('page_number')}: {error.get('error')}")
    add("")

    pages = pdf_analysis.get("pages", []) or []
    if page_number is not None:
        pages = [page for page in pages if page.get("page_number") == page_number]
        if not pages:
            raise ValueError(f"Page {page_number} was not found in the PDF analysis.")
    for page in pages:
        page_number = page.get("page_number", "?")
        page_diag = page.get("diagnostics", {}) or {}
        add("-" * 62)
        add(
            f"PAGE {page_number} | words={page_diag.get('word_count', 0)} "
            f"| visual_rows={page_diag.get('row_count', 0)} "
            f"| candidates={page_diag.get('record_count', 0)} "
            f"| structure={page_diag.get('structure_type', 'unknown')}"
        )
        accounting = page_diag.get("source_word_accounting", {}) or {}
        add(
            "ACCOUNTING: "
            f"assigned={page_diag.get('assigned_word_count', 0)} "
            f"unassigned={page_diag.get('unassigned_word_count', 0)} "
            f"duplicates={page_diag.get('duplicate_record_assignments', 0)} "
            f"coverage_complete={accounting.get('coverage_complete', 'n/a')} "
            f"assignment_unique={accounting.get('assignment_unique', 'n/a')}"
        )
        add(
            "LAYOUT: "
            f"columns={page_diag.get('column_count', 'n/a')} "
            f"regions={page_diag.get('structural_region_count', 'n/a')} "
            f"parallel_lanes={page_diag.get('parallel_lane_count', 'n/a')} "
            f"median_text_height={page_diag.get('median_text_height', 'n/a')} "
            f"row_tolerance={page_diag.get('row_tolerance', 'n/a')} "
            f"gap_threshold={page_diag.get('gap_threshold', 'n/a')}"
        )
        add(f"COLUMN BOUNDARIES: {compact_json(page_diag.get('column_boundaries', []), 900)}")

        regions = page.get("structural_regions", []) or []
        if regions:
            add("STRUCTURAL REGIONS:")
            for region in regions:
                add(
                    "  "
                    f"{region.get('region_id', '?')} "
                    f"type={region.get('region_type', '?')} "
                    f"words={region.get('word_count', '?')} "
                    f"candidates={region.get('candidate_record_count', '?')} "
                    f"lane_split={region.get('lane_split', False)} "
                    f"lane_evidence={compact_json(region.get('lane_evidence'), 700)}"
                )
                if region.get("cross_lane_association"):
                    add(
                        "    CROSS-LANE ASSOCIATION: "
                        + compact_json(region.get("cross_lane_association"), 1200)
                    )

        add("EXTRACTED VISUAL ROWS (source order):")
        visual_rows = page.get("visual_rows", []) or []
        for row in visual_rows:
            flags = []
            if row.get("is_header_candidate"):
                flags.append("HEADER?")
            if row.get("is_metadata_candidate"):
                flags.append("METADATA?")
            suffix = f" [{' '.join(flags)}]" if flags else ""
            add(
                f"  R{row.get('row_index', '?')}: "
                f"{str(row.get('text', '')).strip()}{suffix}"
            )
        if not visual_rows and not page.get("source_words"):
            add("  [No selectable text words extracted on this page.]")

        records = page.get("records", []) or []
        add(f"CANDIDATE RECORDS ({len(records)}):")
        for record in records:
            add(
                f"  [{record.get('record_id', '?')}] "
                f"confidence={record.get('confidence', 'unknown')} "
                f"score={record.get('confidence_score', 'n/a')} "
                f"content_score={record.get('content_confidence_score', 'n/a')} "
                f"method={record.get('segmentation_method', 'unknown')} "
                f"region={record.get('structural_region_id', 'unknown')} "
                f"lane={record.get('lane_index', 'n/a')}/{record.get('lane_count', 'n/a')}"
            )
            add(f"    RAW RECORD TEXT: {str(record.get('text', '')).replace(chr(10), ' | ')}")
            add(f"    ROW INDICES: {record.get('row_indices', [])}")
            add("    NORMALIZED GENERIC COLUMNS:")
            for field in record.get("normalized_fields", []) or []:
                field_text = str(field.get("text", "") or "").replace("\n", " / ")
                add(
                    f"      Field {field.get('field_index', '?')} "
                    f"[{field.get('label', 'unlabeled')}]: {field_text or '[EMPTY]'}"
                )
            features = record.get("record_features", {}) or {}
            add(f"    ANCHOR FEATURES: {compact_json(features, 1000)}")
            add(f"    BOUNDARY / ASSOCIATION EVIDENCE: {compact_json(record.get('boundary_evidence', {}), 2200)}")
            add(
                "    WORDS (text@bbox): "
                + " ".join(
                    f"{word.get('text', '')}@"
                    f"{','.join(str(round(float(v), 1)) for v in word.get('bbox', []))}"
                    for word in (record.get('source_words', []) or [])[:32]
                    if isinstance(word, dict)
                )
            )
            if len(record.get("source_words", []) or []) > 32:
                add(f"      ... {len(record.get('source_words', [])) - 32} additional words omitted from coordinate listing")
            recovered = record.get("recovered_fragments", []) or []
            if recovered:
                add(f"    RECOVERED FRAGMENTS: {compact_json(recovered, 1500)}")

        hypotheses = page.get("association_hypotheses", []) or []
        add(f"ASSOCIATION HYPOTHESES ({len(hypotheses)}):")
        for hypothesis in hypotheses:
            add(
                f"  [{hypothesis.get('record_id', '?')}] "
                f"coherence={hypothesis.get('record_coherence_confidence', 'unknown')} "
                f"score={hypothesis.get('record_coherence_score', 'n/a')} "
                f"source_records={hypothesis.get('source_record_ids', [])}"
            )
            for field in hypothesis.get("normalized_fields", []) or []:
                field_text = str(field.get("text", "") or "").replace("\n", " / ")
                add(
                    f"    Field {field.get('field_index', '?')}: "
                    f"{field_text or '[EMPTY]'}"
                )
            add(
                "    EVIDENCE: "
                + compact_json(hypothesis.get("association_evidence", {}), 1600)
            )

        unassigned = page.get("unassigned_content", []) or []
        add(f"UNASSIGNED CONTENT ({len(unassigned)} items):")
        if not unassigned:
            add("  [None]")
        for item in unassigned:
            add(
                f"  row={item.get('row_index', '?')} "
                f"reason={item.get('reason', 'unknown')} "
                f"text={str(item.get('text', '')).replace(chr(10), ' | ')} "
                f"bbox={item.get('bbox')}"
            )

        add("")

    add("=" * 62)
    add("HOW TO READ THIS REPORT")
    add("- Extracted visual rows are the engine's page-level text grouping.")
    add("- Candidate records are the engine's proposed player groupings.")
    add("- Normalized generic columns are spatial groupings, not football labels.")
    add("- Unassigned content was not confidently associated with a candidate.")
    add("- Confidence is a reconstruction estimate, not proof that the grouping is correct.")
    return "\n".join(lines)



class RosterImportMappingDialog(QDialog):
    """
    Allows users to correct source-column mappings and preview
    rebuilt roster records without writing anything to the database.
    """

    def __init__(self, import_result, parent=None):
        super().__init__(parent)

        self.original_result = copy.deepcopy(import_result)
        self.import_result = None
        self.records = []

        self.pipeline_type = self.original_result.get(
            "pipeline_type"
        )

        self.rows = self.original_result.get("table_rows", [])
        self.header_result = self.original_result.get(
            "header_result"
        )

        self.mapping_widgets = {}

        self.setWindowTitle("Map Roster Import Columns")
        self.resize(1150, 750)

        self.build_ui()
        self.populate_mapping_table()
        self.rebuild_preview()

    def open_intelligence_review(self):
        dialog = RosterIntelligenceReviewDialog(parent=self)
        dialog.exec()

    def build_ui(self):
        layout = QVBoxLayout(self)

        heading = QLabel("Review and Correct Column Mappings")
        heading.setStyleSheet("font-size: 18px; font-weight: bold;")
        layout.addWidget(heading)

        instructions = QLabel(
            "Review the source columns, inspect their sample values, "
            "and select where each column should be stored. "
            "These choices apply to this import only; they do not teach "
            "the shared intelligence service."
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)

        self.intelligence_review_button = QPushButton(
            "Review Shared Intelligence Decisions"
        )
        self.intelligence_review_button.setToolTip(
            "Open the separate workflow for reusable, context-scoped decisions."
        )
        self.intelligence_review_button.clicked.connect(
            self.open_intelligence_review
        )
        layout.addWidget(self.intelligence_review_button)

        self.mapping_table = QTableWidget()
        self.mapping_table.setColumnCount(4)
        self.mapping_table.setHorizontalHeaderLabels([
            "Source Column",
            "Sample Values",
            "Suggested Mapping",
            "Destination",
        ])

        self.mapping_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.mapping_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )

        self.mapping_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.mapping_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.mapping_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self.mapping_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.ResizeToContents
        )

        layout.addWidget(self.mapping_table)

        preview_heading = QLabel("Rebuilt Player Preview")
        preview_heading.setStyleSheet(
            "font-size: 16px; font-weight: bold;"
        )
        layout.addWidget(preview_heading)

        self.status_label = QLabel()
        layout.addWidget(self.status_label)

        self.preview_table = QTableWidget()
        self.preview_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.preview_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.preview_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        layout.addWidget(self.preview_table)

        if self.pipeline_type == "pdf":
            self.copy_diagnostics_button = QPushButton(
                "Copy PDF Diagnostic Report"
            )
            self.copy_diagnostics_button.setToolTip(
                "Copy extracted rows, candidate groupings, column evidence, "
                "unassigned text, and accounting details for troubleshooting."
            )
            self.copy_diagnostics_button.clicked.connect(
                self.copy_pdf_diagnostic_report
            )
            layout.addWidget(self.copy_diagnostics_button)

            page_count = len(
                (self.original_result.get("pdf_analysis") or {}).get("pages", []) or []
            )
            page_report_layout = QHBoxLayout()
            page_report_layout.addWidget(QLabel("Page report:"))

            self.diagnostic_page_spin = QSpinBox()
            self.diagnostic_page_spin.setRange(1, max(1, page_count))
            self.diagnostic_page_spin.setValue(1)
            self.diagnostic_page_spin.setSuffix(f" of {max(1, page_count)}")
            self.diagnostic_page_spin.setToolTip(
                "Choose one PDF page so its complete reconstruction evidence "
                "can be copied without the full-document report being truncated."
            )
            page_report_layout.addWidget(self.diagnostic_page_spin)

            self.copy_page_diagnostics_button = QPushButton(
                "Copy Selected Page Report"
            )
            self.copy_page_diagnostics_button.setToolTip(
                "Copy all visual rows, candidate records, word coordinates, "
                "structural regions, and unassigned content for one page."
            )
            self.copy_page_diagnostics_button.clicked.connect(
                self.copy_selected_pdf_page_diagnostic_report
            )
            page_report_layout.addWidget(self.copy_page_diagnostics_button)
            layout.addLayout(page_report_layout)

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )

        self.button_box.button(
            QDialogButtonBox.StandardButton.Apply
        ).setText("Apply Mappings")

        self.button_box.button(
            QDialogButtonBox.StandardButton.Apply
            ).clicked.connect(self.apply_mappings)

        self.button_box.rejected.connect(self.reject)

        layout.addWidget(self.button_box)


    def copy_pdf_diagnostic_report(self):
        """Copy a compact, chat-ready report of the original PDF analysis."""
        analysis = self.original_result.get("pdf_analysis")
        if not analysis:
            QMessageBox.warning(
                self,
                "PDF Diagnostics Unavailable",
                "The original PDF analysis was not retained in this import result.",
            )
            return

        try:
            report = build_pdf_diagnostic_report(analysis)
            QApplication.clipboard().setText(report)
            QMessageBox.information(
                self,
                "Diagnostic Report Copied",
                (
                    f"Copied {len(report):,} characters to your clipboard. "
                    "Paste the report directly into the chat. "
                    "The report does not include your database contents."
                ),
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could Not Copy Diagnostics",
                f"{type(error).__name__}: {error}",
            )

    def copy_selected_pdf_page_diagnostic_report(self):
        """Copy the complete diagnostic evidence for one selected PDF page."""
        analysis = self.original_result.get("pdf_analysis")
        if not analysis:
            QMessageBox.warning(
                self,
                "PDF Diagnostics Unavailable",
                "The original PDF analysis was not retained in this import result.",
            )
            return

        page_number = self.diagnostic_page_spin.value()
        try:
            # A single page gets a larger independent budget than the
            # full-document report, preventing unrelated pages from consuming it.
            report = build_pdf_diagnostic_report(
                analysis,
                max_characters=100000,
                page_number=page_number,
            )
            QApplication.clipboard().setText(report)
            QMessageBox.information(
                self,
                "Page Diagnostic Report Copied",
                (
                    f"Copied the complete diagnostic report for page {page_number} "
                    f"({len(report):,} characters). Paste it directly into the chat. "
                    "If the report itself says it was truncated, tell me and we will "
                    "split that page into smaller diagnostic sections."
                ),
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could Not Copy Page Diagnostics",
                f"{type(error).__name__}: {error}",
            )

    def get_source_columns(self):
        """
        Returns source-column metadata:
        index, label, sample values, and original mapping.
        """

        if not self.rows:
            return []

        max_columns = max(len(row) for row in self.rows)

        if self.pipeline_type in {"headered", "pdf"}:
            headers = self.header_result.get("headers", [])
            header_index = self.header_result.get(
                "header_index", 0
            )

            original_mapping = self.original_result.get(
                "column_mapping", {}
            )

            columns = []

            for index in range(max_columns):
                if index < len(headers):
                    label = str(headers[index]).strip()
                    if not label:
                        label = f"Column {index + 1}"
                else:
                    label = f"Unlabeled Column {index + 1}"

                samples = []

                for row_index, row in enumerate(self.rows):
                    if row_index == header_index:
                        continue

                    if index < len(row):
                        value = str(row[index]).strip()
                        if value and value not in samples:
                            samples.append(value)

                    if len(samples) >= 4:
                        break

                columns.append({
                    "index": index,
                    "label": label,
                    "samples": samples,
                    "mapping": original_mapping.get(index),
                })

            return columns

        original_mapping = self.original_result.get(
            "analysis", {}
        ).get("mapping", {})

        columns = []

        for index in range(max_columns):
            samples = []

            for row in self.rows:
                if index < len(row):
                    value = str(row[index]).strip()
                    if value and value not in samples:
                        samples.append(value)

                if len(samples) >= 4:
                    break

            columns.append({
                "index": index,
                "label": f"Column {index + 1}",
                "samples": samples,
                "mapping": original_mapping.get(index),
            })

        return columns

    def get_mapping_description(self, mapping):
        if isinstance(mapping, dict):
            return mapping.get("custom_field", "Custom Field")

        if mapping:
            return STANDARD_FIELDS.get(
                mapping,
                str(mapping)
            )

        return "Unmapped"


    def populate_mapping_table(self):
        columns = self.get_source_columns()

        self.mapping_table.setRowCount(len(columns))

        for row_index, column in enumerate(columns):
            index = column["index"]
            mapping = column["mapping"]

        # Source column name
            source_item = QTableWidgetItem(column["label"])
            source_item.setData(
                Qt.ItemDataRole.UserRole,
                index
            )

        # Sample values
            sample_text = " | ".join(column["samples"])

        # Original suggested mapping
            suggested_item = QTableWidgetItem(
                self.get_mapping_description(mapping)
            )

            self.mapping_table.setItem(
                row_index, 0, source_item
            )
            self.mapping_table.setItem(
                row_index, 1,
                QTableWidgetItem(sample_text)
            )
            self.mapping_table.setItem(
                row_index, 2, suggested_item
            )

        # Destination dropdown
            combo = QComboBox()

            for label, value in FIELD_OPTIONS:
                combo.addItem(label, value)

            if isinstance(mapping, dict):
                selected_value = CUSTOM_FIELD
            elif mapping in STANDARD_FIELDS:
                selected_value = mapping
            else:
                selected_value = CUSTOM_FIELD

            combo_index = combo.findData(selected_value)

            if combo_index >= 0:
                combo.setCurrentIndex(combo_index)

        # Custom field name editor
            custom_name = QLineEdit()

            if isinstance(mapping, dict):
                custom_name.setText(
                    mapping.get("custom_field", "")
            )
            elif not mapping:
                custom_name.setText(column["label"])

            custom_name.setPlaceholderText(
                "Enter custom field name"
            )

            custom_name.setEnabled(
                selected_value == CUSTOM_FIELD
            )

        # Update preview when destination changes
            combo.currentIndexChanged.connect(
                self.rebuild_preview
            )

            combo.currentIndexChanged.connect(
                lambda _, c=combo, n=custom_name:
                n.setEnabled(c.currentData() == CUSTOM_FIELD)
            )

            custom_name.textChanged.connect(
                self.rebuild_preview
         )

        # Keep references to the actual widgets
            self.mapping_widgets[index] = {
                "combo": combo,
                "custom_name": custom_name,
            }

        # Put both controls inside one container
            from PySide6.QtWidgets import QWidget

            container = QVBoxLayout()
            container.setContentsMargins(4, 4, 4, 4)
            container.addWidget(combo)
            container.addWidget(custom_name)

            widget = QWidget()
            widget.setLayout(container)

        # Insert the container ONCE.
            self.mapping_table.setCellWidget(
                row_index, 3, widget
            )

            self.mapping_table.setRowHeight(
                row_index, 75
            )

    def get_updated_mapping(self):
        mapping = {}

        for column_index, widgets in self.mapping_widgets.items():
            combo = widgets["combo"]
            custom_name = widgets["custom_name"]

            selected = combo.currentData()

            if selected == IGNORE_FIELD:
                continue

            if selected == CUSTOM_FIELD:
                name = custom_name.text().strip()

                if not name:
                    name = f"Custom Column {column_index + 1}"

                mapping[column_index] = {
                    "custom_field": name
                }
            else:
                mapping[column_index] = selected

        return mapping

    def rebuild_preview(self):
        try:
            mapping = self.get_updated_mapping()

            if self.pipeline_type == "pdf":
                records = self._build_pdf_mapped_records(mapping)

            elif self.pipeline_type == "headered":
                records = parse_table_records(
                    self.rows,
                    self.header_result,
                    mapping,
                )

            elif self.pipeline_type == "headerless":
                analysis = copy.deepcopy(
                    self.original_result.get("analysis") or {}
                )

                analysis["mapping"] = {
                    index: (
                        value["custom_field"]
                        if isinstance(value, dict)
                        else value
                    )
                    for index, value in mapping.items()
                }

                # Preserve original inference metadata.
                records = parse_inferred_headerless_records(
                    self.rows,
                    analysis,
                )

                records = interpret_compound_roster_cells(
                    self.rows,
                    records,
                    analysis,
                )

            else:
                records = []

            self.records = records
            if self.pipeline_type == "pdf":
                self.component_candidates = []
            else:
                self.component_candidates = extract_compound_components(
                    rows=self.rows,
                    records=self.records,
                    column_mapping=mapping,
                    header_result=self.header_result,
                    pipeline_type=self.pipeline_type,
                )

            print("\n--- COMPONENT EXTRACTION TEST ---")
            print("Pipeline:", self.pipeline_type)
            print("Players:", len(self.records))
            print("Extracted components:", len(self.component_candidates))

            for component in self.component_candidates:
                if (
                    component["player_name"] == "Akram Elnagmi"
                    or component["record_index"] == 0
                    ):
                    print({
            "player": component["player_name"],
            "source_column": component["source_column_name"],
            "original_cell": component["original_cell_value"],
            "component": component["component_value"],
            "suggestion": component["suggested_field"],
            "reason": component["suggestion_reason"],
            "status": component["review_status"],
        })

            print("--- END COMPONENT EXTRACTION TEST ---\n")




            self.populate_preview_table()

            if self.pipeline_type == "pdf":
                missing_names = sum(
                    1 for record in records
                    if not str(record.get("full_name") or "").strip()
                )
                self.status_label.setText(
                    f"Candidates: {len(records)} | "
                    f"Missing mapped names: {missing_names} | "
                    "Review source confidence before importing."
                )
            else:
                self.status_label.setText(
                    f"Players detected: {len(records)}"
                )

        except Exception as error:
            self.records = []
            self.status_label.setText(
                f"Preview error: {error}"
            )


    def _build_pdf_mapped_records(self, mapping):
        """Map generic PDF columns and retain reconstruction evidence."""
        mapped_records = []

        for source_record in self.original_result.get("pdf_source_records", []):
            result = {field: None for field in STANDARD_FIELDS}
            result["custom_fields"] = {}
            result["duplicate_columns"] = []
            result["source_values"] = {}
            result["source_record_id"] = source_record.get("record_id")
            result["source_page"] = source_record.get("page_number")
            result["source_confidence"] = source_record.get("confidence")
            result["source_confidence_score"] = source_record.get("confidence_score")
            result["source_record"] = source_record

            normalized_fields = source_record.get("normalized_fields", []) or []

            for column_index, field in enumerate(normalized_fields):
                value = str(field.get("text", "") or "").strip()
                if not value:
                    continue

                source_label = str(field.get("label") or f"Field {column_index + 1}")
                result["source_values"][source_label] = value
                destination = mapping.get(column_index)

                if destination is None:
                    continue

                if isinstance(destination, dict):
                    custom_name = str(destination.get("custom_field") or source_label).strip() or source_label
                    existing = result["custom_fields"].get(custom_name)

                    if existing is None:
                        result["custom_fields"][custom_name] = value
                    elif str(existing).casefold() != value.casefold():
                        result["duplicate_columns"].append({
                            "destination": custom_name,
                            "source_column": source_label,
                            "value": value,
                        })
                    continue

                if destination not in STANDARD_FIELDS:
                    continue

                existing = result.get(destination)
                if existing in (None, ""):
                    result[destination] = value
                elif str(existing).casefold() != value.casefold():
                    result["duplicate_columns"].append({
                        "destination": destination,
                        "source_column": source_label,
                        "value": value,
                    })

            first_name = str(result.get("first_name") or "").strip()
            last_name = str(result.get("last_name") or "").strip()

            if not result.get("full_name") and (first_name or last_name):
                result["full_name"] = " ".join(
                    part for part in (first_name, last_name) if part
                )

            mapped_records.append(result)

        return mapped_records


    def populate_preview_table(self):
        fields = [
        "jersey_number",
        "full_name",
        "first_name",
        "last_name",
        "position",
        "classification",
        "height",
        "weight",
        "hometown",
        "high_school",
        "previous_school",
        "major",
        "transfer_status",
        "experience",
        "social_links",
        ]

    # Collect every custom field found in the rebuilt records.
        custom_fields = []

        for record in self.records:
            for field_name in record.get("custom_fields", {}):
                if field_name not in custom_fields:
                    custom_fields.append(field_name)

    # Combine standard and custom fields.
        all_fields = fields + custom_fields

        headers = [
            STANDARD_FIELDS.get(field, field)
            for field in all_fields
        ]

        self.preview_table.setColumnCount(len(all_fields))
        self.preview_table.setHorizontalHeaderLabels(headers)
        self.preview_table.setRowCount(len(self.records))

        for row_index, record in enumerate(self.records):
            for column_index, field in enumerate(all_fields):

                if field in fields:
                    value = record.get(field)
                else:
                    value = record.get(
                    "custom_fields", {}
                    ).get(field)

                if value is None:
                    value = ""

                self.preview_table.setItem(
                    row_index,
                    column_index,
                    QTableWidgetItem(str(value))
             )

    def apply_mappings(self):
        print("\n--- MAPPING DIAGNOSTIC ---")
        print("UPDATED MAPPING:", self.get_updated_mapping())
        print("FIRST REBUILT RECORD:", self.records[0] if self.records else None)
        required_fields = (
            ["full_name"]
            if self.pipeline_type == "pdf"
            else [
                "jersey_number",
                "full_name",
                "position",
            ]
        )

        missing = [
            field
            for field in required_fields
            if not any(record.get(field) for record in self.records)
        ]

        if missing:
            names = ", ".join(
                STANDARD_FIELDS[field]
                for field in missing
            )

            QMessageBox.warning(
                self,
                "Required Fields Missing",
                (
                    "The PDF import must map at least one player name. "
                    "Map a source column to Player Name, or map First Name "
                    "and Last Name so they can be joined."
                    if self.pipeline_type == "pdf"
                    else (
                        "The following required fields have no values:\n\n"
                        + names
                        + "\n\nCorrect the mappings before applying."
                    )
                )
            )
            return

        self.import_result = copy.deepcopy(
            self.original_result
        )

        self.import_result["records"] = self.records
        self.import_result["column_mapping"] = (
            self.get_updated_mapping()
        )

        self.import_result["import_readiness"] = "needs_review"

        self.accept()
