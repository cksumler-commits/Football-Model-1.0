import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFileDialog,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QGroupBox,
    QPlainTextEdit,
    QMessageBox,
    QSplitter,
)

from roster_pdf_reconstruction import analyze_roster_pdf
from roster_import_mapping import (
    RosterImportMappingDialog,
    build_pdf_mapping_result,
)


class RosterPDFTestWindow(QMainWindow):
    """
    Diagnostic front end for the generalized PDF roster pipeline.

    This window intentionally stops before database writes. It lets
    the user inspect reconstructed candidates, then hands the generic
    columns to the same mapping dialog used by clipboard imports.
    """

    def __init__(self):
        super().__init__()

        self.setWindowTitle("Roster PDF Reconstruction and Import")
        self.resize(1450, 850)

        self.current_file = None
        self.current_analysis = None
        self.current_records = []
        self.mapped_import_result = None

        self.build_ui()

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)

        main_layout = QVBoxLayout(central)
        controls = QHBoxLayout()

        self.open_button = QPushButton("Select PDF")
        self.open_button.clicked.connect(self.select_pdf)

        self.map_button = QPushButton("Map Extracted Columns")
        self.map_button.setEnabled(False)
        self.map_button.clicked.connect(self.open_mapping_dialog)

        self.file_label = QLabel("No PDF selected")
        self.file_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        controls.addWidget(self.open_button)
        controls.addWidget(self.map_button)
        controls.addWidget(self.file_label, 1)
        main_layout.addLayout(controls)

        summary_group = QGroupBox("PDF Analysis")
        summary_layout = QHBoxLayout(summary_group)

        self.page_label = QLabel("Pages: —")
        self.word_label = QLabel("Words: —")
        self.player_label = QLabel("Candidates: —")
        self.status_label = QLabel("Waiting for PDF")

        for label in (
            self.page_label,
            self.word_label,
            self.player_label,
            self.status_label,
        ):
            label.setStyleSheet("font-weight: bold; padding: 5px;")
            summary_layout.addWidget(label)

        main_layout.addWidget(summary_group)

        splitter = QSplitter(Qt.Orientation.Vertical)

        table_group = QGroupBox("Generic Reconstructed Columns")
        table_layout = QVBoxLayout(table_group)

        self.player_table = QTableWidget()
        self.player_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.player_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.player_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.player_table.setAlternatingRowColors(True)
        self.player_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.player_table.horizontalHeader().setStretchLastSection(True)
        self.player_table.itemSelectionChanged.connect(
            self.show_selected_player
        )

        table_layout.addWidget(self.player_table)
        splitter.addWidget(table_group)

        bottom_widget = QWidget()
        bottom_layout = QHBoxLayout(bottom_widget)

        details_group = QGroupBox("Selected Candidate and Evidence")
        details_layout = QVBoxLayout(details_group)
        self.details_text = QPlainTextEdit()
        self.details_text.setReadOnly(True)
        self.details_text.setPlaceholderText(
            "Select a reconstructed candidate above."
        )
        details_layout.addWidget(self.details_text)

        raw_group = QGroupBox("PDF Text and Diagnostics")
        raw_layout = QVBoxLayout(raw_group)
        self.raw_text = QPlainTextEdit()
        self.raw_text.setReadOnly(True)
        self.raw_text.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth
        )
        raw_layout.addWidget(self.raw_text)

        bottom_layout.addWidget(details_group, 1)
        bottom_layout.addWidget(raw_group, 2)
        splitter.addWidget(bottom_widget)
        splitter.setSizes([500, 300])

        main_layout.addWidget(splitter, 1)

    def select_pdf(self):
        pdf_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select roster PDF",
            str(Path.home()),
            "PDF Files (*.pdf)",
        )
        if pdf_path:
            self.load_pdf(pdf_path)

    def load_pdf(self, pdf_path):
        self.current_file = Path(pdf_path)
        self.file_label.setText(str(self.current_file))
        self.player_table.clear()
        self.player_table.setRowCount(0)
        self.player_table.setColumnCount(0)
        self.details_text.clear()
        self.raw_text.clear()
        self.current_records = []
        self.current_analysis = None
        self.mapped_import_result = None
        self.map_button.setEnabled(False)
        self.status_label.setText("Analyzing PDF...")

        try:
            result = analyze_roster_pdf(self.current_file)
            self.current_analysis = result
            self.current_records = result.get("records", [])

            self.update_summary()
            self.populate_table()
            self.show_pdf_diagnostics()

            has_normalized_columns = any(
                record.get("normalized_fields")
                for record in self.current_records
            )
            self.map_button.setEnabled(has_normalized_columns)

            if not sum(
                page.get("diagnostics", {}).get("word_count", 0)
                for page in result.get("pages", [])
            ):
                self.status_label.setText(
                    "No selectable text found — OCR is needed for this PDF."
                )
            elif self.current_records:
                self.status_label.setText(
                    "Reconstruction complete — review candidates and map columns."
                )
            else:
                self.status_label.setText(
                    "Text extracted, but no supported player boundaries were found."
                )

        except Exception as error:
            self.status_label.setText("PDF analysis failed")
            QMessageBox.critical(
                self,
                "PDF Analysis Error",
                f"{type(error).__name__}: {error}",
            )

    def update_summary(self):
        result = self.current_analysis or {}
        diagnostics = result.get("diagnostics", {})

        self.page_label.setText(
            f"Pages: {result.get('page_count', 0)}"
        )
        self.word_label.setText(
            f"Words: {diagnostics.get('total_words', 0)}"
        )
        self.player_label.setText(
            f"Candidates: {len(self.current_records)}"
        )

    def populate_table(self):
        records = self.current_records
        column_count = max(
            (
                len(record.get("normalized_fields", []) or [])
                for record in records
            ),
            default=0,
        )

        headers = [f"Field {index + 1}" for index in range(column_count)]
        self.player_table.setColumnCount(column_count)
        self.player_table.setHorizontalHeaderLabels(headers)
        self.player_table.setRowCount(len(records))

        for row_index, record in enumerate(records):
            normalized = record.get("normalized_fields", []) or []
            for column_index in range(column_count):
                field = normalized[column_index] if column_index < len(normalized) else {}
                value = str(field.get("text", "") or "")
                item = QTableWidgetItem(value)
                item.setToolTip(
                    f"Candidate: {record.get('record_id', '')}\n"
                    f"Confidence: {record.get('confidence', 'unknown')} "
                    f"({record.get('confidence_score', 'n/a')})"
                )
                self.player_table.setItem(row_index, column_index, item)

        self.player_table.resizeRowsToContents()
        self.player_table.resizeColumnsToContents()

    def show_selected_player(self):
        selected = self.player_table.selectionModel().selectedRows()
        if not selected:
            return

        row_index = selected[0].row()
        if row_index < 0 or row_index >= len(self.current_records):
            return

        record = self.current_records[row_index]
        lines = [
            f"RECORD: {record.get('record_id', row_index + 1)}",
            f"PAGE: {record.get('page_number', 'unknown')}",
            f"CONFIDENCE: {record.get('confidence', 'unknown')} "
            f"({record.get('confidence_score', 'n/a')})",
            f"SEGMENTATION: {record.get('segmentation_method', 'unknown')}",
            "",
            "NORMALIZED SOURCE COLUMNS:",
        ]

        for field in record.get("normalized_fields", []) or []:
            lines.append(f"{field.get('label', 'Field')}:")
            lines.append(field.get("text", "") or "[BLANK]")
            lines.append("")

        lines.append("SOURCE ROWS:")
        for source_row in record.get("rows", []) or []:
            lines.append(str(source_row))

        lines.append("")
        lines.append("BOUNDARY EVIDENCE:")
        lines.append(str(record.get("boundary_evidence", {})))

        self.details_text.setPlainText("\n".join(lines))

    def show_pdf_diagnostics(self):
        result = self.current_analysis or {}
        lines = [
            f"FILE: {result.get('pdf_path', self.current_file)}",
            f"PAGES: {result.get('page_count', 0)}",
            f"TOTAL WORDS: {result.get('diagnostics', {}).get('total_words', 0)}",
            f"CANDIDATE RECORDS: {len(result.get('records', []))}",
            "",
            "=" * 75,
            "DOCUMENT DIAGNOSTICS",
            "=" * 75,
            str(result.get("diagnostics", {})),
        ]

        for page in result.get("pages", []):
            diagnostics = page.get("diagnostics", {})
            lines.extend([
                "",
                "=" * 75,
                f"PAGE {page.get('page_number', '?')}",
                f"WORDS: {diagnostics.get('word_count', 0)}",
                f"RECORDS: {diagnostics.get('record_count', 0)}",
                f"ASSIGNED WORDS: {diagnostics.get('assigned_word_count', 0)}",
                f"UNASSIGNED WORDS: {diagnostics.get('unassigned_word_count', 0)}",
                f"ACCOUNTING: {diagnostics.get('source_word_accounting', {})}",
                "-" * 75,
            ])

            if not page.get("source_words"):
                lines.append("[No selectable PDF text on this page; OCR may be required.]")
            else:
                for visual_row in page.get("visual_rows", []):
                    lines.append(visual_row.get("text", ""))

            if page.get("unassigned_content"):
                lines.append("")
                lines.append("UNASSIGNED CONTENT:")
                for item in page["unassigned_content"]:
                    lines.append(
                        f"[{item.get('reason', 'unassigned')}] "
                        f"{item.get('text', '')}"
                    )

        self.raw_text.setPlainText("\n".join(lines))

    def open_mapping_dialog(self):
        if not self.current_analysis:
            return

        try:
            import_result = build_pdf_mapping_result(
                self.current_analysis
            )
            dialog = RosterImportMappingDialog(import_result, self)

            if dialog.exec() == dialog.DialogCode.Accepted:
                self.mapped_import_result = dialog.import_result
                mapped_count = len(
                    self.mapped_import_result.get("records", [])
                )
                QMessageBox.information(
                    self,
                    "Column Mapping Applied",
                    f"Mappings applied to {mapped_count} reconstructed candidates.\n\n"
                    "The mapped records and their original PDF evidence are "
                    "available in the import result. No database records have "
                    "been written by this diagnostic window.",
                )
                self.status_label.setText(
                    f"Column mapping applied to {mapped_count} candidates."
                )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Column Mapping Error",
                f"{type(error).__name__}: {error}",
            )


def main():
    app = QApplication(sys.argv)
    window = RosterPDFTestWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
