from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from pdf_roster_extractor import PDFRosterExtractor, RosterExtractionResult

EDITABLE_COLUMNS = [
    "record_id",
    "page",
    "jersey_number",
    "full_name",
    "first_name",
    "last_name",
    "position",
    "height",
    "weight",
    "class_year",
    "hometown",
    "state",
    "high_school",
    "previous_college",
    "transfer_info",
    "extra_info",
    "confidence",
    "needs_review",
    "warnings",
]

DEFAULT_DB_TARGET_OPTIONS = [
    "",
    "jersey_number",
    "player_name",
    "first_name",
    "last_name",
    "position",
    "height",
    "weight",
    "class_year",
    "hometown",
    "state",
    "high_school",
    "previous_college",
    "transfer_info",
    "notes",
]


class RosterReviewWindow(QMainWindow):
    """Interactive PySide6 viewer, auditor, and column mapper for extracted PDF rosters."""

    def __init__(self, initial_pdf: str | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Football Intelligence Platform — PDF Roster Extraction & Mapping Review")
        self.resize(1460, 860)

        self.extractor = PDFRosterExtractor(enable_ocr=True)
        self.result: RosterExtractionResult | None = None
        self.rows_data: list[dict[str, Any]] = []
        self.mapping_combos: dict[str, QComboBox] = {}

        self._build_ui()
        if initial_pdf and Path(initial_pdf).exists():
            self.load_pdf(initial_pdf)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)

        # Top control bar
        top_bar = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Select a college football roster PDF...")
        browse_btn = QPushButton("Browse PDF...")
        browse_btn.clicked.connect(self._on_browse_pdf)
        extract_btn = QPushButton("Run Extraction")
        extract_btn.clicked.connect(self._on_run_clicked)

        self.only_review_cb = QCheckBox("Show Only Needs Review")
        self.only_review_cb.stateChanged.connect(self._refresh_table)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter by name, #, position, hometown...")
        self.search_input.textChanged.connect(self._refresh_table)

        export_json_btn = QPushButton("Export Mapped JSON")
        export_json_btn.clicked.connect(self._on_export_json)
        export_csv_btn = QPushButton("Export Mapped CSV")
        export_csv_btn.clicked.connect(self._on_export_csv)

        top_bar.addWidget(self.path_input, stretch=3)
        top_bar.addWidget(browse_btn)
        top_bar.addWidget(extract_btn)
        top_bar.addWidget(self.only_review_cb)
        top_bar.addWidget(self.search_input, stretch=2)
        top_bar.addWidget(export_json_btn)
        top_bar.addWidget(export_csv_btn)
        root_layout.addLayout(top_bar)

        # Summary banner
        self.summary_label = QLabel("No PDF loaded yet.")
        self.summary_label.setStyleSheet("font-weight: bold; padding: 4px;")
        root_layout.addWidget(self.summary_label)

        # Main splitter: Left = Player Table | Right = Provenance, Diagnostics & Column Mapping
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root_layout.addWidget(splitter, stretch=1)

        self.table = QTableWidget(0, len(EDITABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(EDITABLE_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.itemSelectionChanged.connect(self._on_row_selected)
        self.table.itemChanged.connect(self._on_cell_edited)
        splitter.addWidget(self.table)

        right_tabs = QTabWidget()
        splitter.addWidget(right_tabs)
        splitter.setSizes([980, 460])

        # Tab 1: Player Provenance & Evidence
        self.provenance_view = QTextEdit()
        self.provenance_view.setReadOnly(True)
        right_tabs.addTab(self.provenance_view, "Player Evidence & Raw Text")

        # Tab 2: Diagnostics & Unassigned Text
        self.diagnostics_view = QTextEdit()
        self.diagnostics_view.setReadOnly(True)
        right_tabs.addTab(self.diagnostics_view, "Diagnostics & Unassigned")

        # Tab 3: Column Mapping Configuration
        mapping_container = QWidget()
        mapping_layout = QVBoxLayout(mapping_container)
        mapping_box = QGroupBox("Map Extracted Columns -> Platform Roster Fields")
        form = QFormLayout(mapping_box)
        mappable_sources = [
            "jersey_number",
            "full_name",
            "first_name",
            "last_name",
            "position",
            "height",
            "weight",
            "class_year",
            "hometown",
            "state",
            "high_school",
            "previous_college",
            "transfer_info",
            "extra_info",
        ]
        for src in mappable_sources:
            combo = QComboBox()
            combo.setEditable(True)
            combo.addItems(DEFAULT_DB_TARGET_OPTIONS)
            default_target = "player_name" if src == "full_name" else ("notes" if src == "extra_info" else src)
            combo.setCurrentText(default_target)
            self.mapping_combos[src] = combo
            form.addRow(QLabel(src), combo)
        mapping_layout.addWidget(mapping_box)
        mapping_layout.addStretch(1)
        right_tabs.addTab(mapping_container, "Column Mapping")

    def _on_browse_pdf(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Open Roster PDF", "", "PDF Files (*.pdf);;All Files (*)"
        )
        if file_path:
            self.path_input.setText(file_path)
            self.load_pdf(file_path)

    def _on_run_clicked(self) -> None:
        pdf_path = self.path_input.text().strip()
        if not pdf_path:
            QMessageBox.warning(self, "Missing PDF", "Please choose a roster PDF file first.")
            return
        self.load_pdf(pdf_path)

    def load_pdf(self, pdf_path: str) -> None:
        try:
            self.result = self.extractor.extract_from_pdf(pdf_path)
            self.rows_data = self.result.to_rows()
        except Exception as exc:
            QMessageBox.critical(self, "Extraction Error", f"Failed to extract PDF:\n{exc}")
            return

        diag = self.result.diagnostics
        self.summary_label.setText(
            f"Pages: {diag['pages_processed']}  |  "
            f"Players Extracted: {diag['total_records']}  |  "
            f"Complete Names: {diag['records_with_complete_names']}  |  "
            f"Needs Review: {diag['records_requiring_review']}  |  "
            f"Duplicates Flagged: {diag['potential_duplicates_count']}  |  "
            f"Unassigned Elements: {diag['unassigned_text_elements']}"
        )

        diag_report = {
            "diagnostics": diag,
            "discovered_columns": self.result.discovered_columns,
            "potential_duplicates": self.result.potential_duplicates,
            "sample_unassigned_elements": self.result.unassigned_page_elements[:50],
        }
        self.diagnostics_view.setPlainText(json.dumps(diag_report, indent=2))
        self._refresh_table()

    def _refresh_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        query = self.search_input.text().strip().lower()
        only_review = self.only_review_cb.isChecked()

        visible_rows: list[tuple[int, dict[str, Any]]] = []
        for idx, row in enumerate(self.rows_data):
            if only_review and not row.get("needs_review"):
                continue
            if query:
                haystack = " ".join(str(v or "") for v in row.values()).lower()
                if query not in haystack:
                    continue
            visible_rows.append((idx, row))

        self.table.setRowCount(len(visible_rows))
        for table_r, (orig_idx, row) in enumerate(visible_rows):
            needs_rev = bool(row.get("needs_review"))
            for c, col_name in enumerate(EDITABLE_COLUMNS):
                val = row.get(col_name)
                item = QTableWidgetItem("" if val is None else str(val))
                item.setData(Qt.ItemDataRole.UserRole, (orig_idx, col_name))
                if col_name in ("record_id", "page", "confidence"):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if needs_rev:
                    item.setBackground(QColor(255, 244, 214))
                self.table.setItem(table_r, c, item)

        self.table.resizeColumnsToContents()
        self.table.blockSignals(False)

    def _on_cell_edited(self, item: QTableWidgetItem) -> None:
        meta = item.data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        orig_idx, col_name = meta
        new_val = item.text().strip()
        self.rows_data[orig_idx][col_name] = new_val if new_val != "" else None

    def _on_row_selected(self) -> None:
        if not self.result:
            return
        selected = self.table.selectedItems()
        if not selected:
            return
        meta = selected[0].data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        orig_idx, _ = meta
        player = self.result.players[orig_idx]
        self.provenance_view.setPlainText(json.dumps(player.to_dict(), indent=2))

    def _get_current_mapping(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for src, combo in self.mapping_combos.items():
            target = combo.currentText().strip()
            if target:
                mapping[src] = target
        return mapping

    def _build_mapped_output(self) -> list[dict[str, Any]]:
        mapping = self._get_current_mapping()
        mapped: list[dict[str, Any]] = []
        for row in self.rows_data:
            rec: dict[str, Any] = {}
            for src, target in mapping.items():
                rec[target] = row.get(src)
            rec["_provenance"] = {
                "record_id": row.get("record_id"),
                "page": row.get("page"),
                "confidence": row.get("confidence"),
                "needs_review": row.get("needs_review"),
                "warnings": row.get("warnings"),
            }
            mapped.append(rec)
        return mapped

    def _on_export_json(self) -> None:
        if not self.rows_data:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Save Mapped Roster JSON", "mapped_roster.json", "JSON Files (*.json)"
        )
        if not out_path:
            return
        Path(out_path).write_text(json.dumps(self._build_mapped_output(), indent=2), encoding="utf-8")
        QMessageBox.information(self, "Export Complete", f"Saved mapped JSON to:\n{out_path}")

    def _on_export_csv(self) -> None:
        if not self.rows_data:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Save Mapped Roster CSV", "mapped_roster.csv", "CSV Files (*.csv)"
        )
        if not out_path:
            return
        mapped = self._build_mapped_output()
        flat_rows = [{k: v for k, v in r.items() if k != "_provenance"} for r in mapped]
        if not flat_rows:
            return
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(flat_rows[0].keys()))
            writer.writeheader()
            writer.writerows(flat_rows)
        QMessageBox.information(self, "Export Complete", f"Saved mapped CSV to:\n{out_path}")


def main() -> None:
    app = QApplication(sys.argv)
    initial_pdf = sys.argv[1] if len(sys.argv) > 1 else None
    win = RosterReviewWindow(initial_pdf=initial_pdf)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()