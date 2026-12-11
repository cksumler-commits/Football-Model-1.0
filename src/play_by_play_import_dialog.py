"""Desktop UI for importing and reconciling play-by-play sources."""

import json
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from play_by_play_core import normalize_event
from statistics_repository import seed_global_stat_catalog

from play_by_play_import import (
    apply_reconciliation_decision,
    create_import_batch,
    create_missing_player_from_candidate,
    resolve_existing_player_candidate,
    parse_source,
    parse_clipboard_text,
)


class PlayByPlayImportWorker(QThread):
    """Run extraction and database staging away from the Qt UI thread."""

    progress = Signal(str)
    succeeded = Signal(int, int)
    failed = Signal(str)

    def __init__(
        self, connection_factory, organization_id, game_id, source_type, *,
        text=None, url=None, pdf_path=None, source_reference=None,
        source_url=None, source_file_name=None, created_by_user_id=None,
        parent=None,
    ):
        super().__init__(parent)
        self.connection_factory = connection_factory
        self.organization_id = organization_id
        self.game_id = game_id
        self.source_type = source_type
        self.text = text
        self.url = url
        self.pdf_path = pdf_path
        self.source_reference = source_reference
        self.source_url = source_url
        self.source_file_name = source_file_name
        self.created_by_user_id = created_by_user_id

    def _report_progress(self, message, _current=None, _total=None):
        self.progress.emit(str(message))

    def run(self):
        try:
            self._report_progress("Starting source extraction")
            records = parse_source(
                self.source_type,
                text=self.text,
                url=self.url,
                pdf_path=self.pdf_path,
                progress_callback=self._report_progress,
                cancel_check=self.isInterruptionRequested,
            )
            if self.isInterruptionRequested():
                raise InterruptedError("Play-by-play import was cancelled.")
            self._report_progress(
                f"Extracted {len(records)} records; interpreting players and teams"
            )
            batch_id = create_import_batch(
                self.connection_factory,
                self.organization_id,
                self.game_id,
                self.source_type,
                records,
                source_reference=self.source_reference,
                source_url=self.source_url,
                source_file_name=self.source_file_name,
                created_by_user_id=self.created_by_user_id,
                progress_callback=self._report_progress,
                cancel_check=self.isInterruptionRequested,
            )
            self.succeeded.emit(batch_id, len(records))
        except InterruptedError as error:
            self.failed.emit(str(error))
        except Exception as error:
            self.failed.emit(f"{type(error).__name__}: {error}")


class PlayByPlayReviewWorker(QThread):
    """Apply a selected review set off the UI thread, reporting partial failures."""

    progress = Signal(str)
    completed = Signal(int, int, object)
    failed = Signal(str)

    def __init__(
        self, connection_factory, organization_id, reconciliation_ids,
        decision, reviewer_user_id=None, apply_participants=True, parent=None,
    ):
        super().__init__(parent)
        self.connection_factory = connection_factory
        self.organization_id = organization_id
        self.reconciliation_ids = list(reconciliation_ids)
        self.decision = decision
        self.reviewer_user_id = reviewer_user_id
        self.apply_participants = apply_participants

    def run(self):
        applied = 0
        errors = []
        try:
            if self.apply_participants and self.decision == "accepted":
                self.progress.emit("Preparing the shared statistic catalog")
                with self.connection_factory() as connection:
                    seed_global_stat_catalog(connection)
            total = len(self.reconciliation_ids)
            for index, reconciliation_id in enumerate(self.reconciliation_ids, start=1):
                if self.isInterruptionRequested():
                    errors.append(
                        f"Cancelled after {applied} of {total} selected items; completed decisions remain saved."
                    )
                    break
                self.progress.emit(
                    f"Applying {self.decision} decision {index} of {total}"
                )
                try:
                    apply_reconciliation_decision(
                        self.connection_factory,
                        self.organization_id,
                        reconciliation_id,
                        self.decision,
                        reviewer_user_id=self.reviewer_user_id,
                        apply_participants=self.apply_participants,
                        seed_stat_catalog=False,
                    )
                    applied += 1
                except Exception as error:
                    errors.append(f"Review item {reconciliation_id}: {error}")
            self.completed.emit(applied, len(errors), errors)
        except Exception as error:
            self.failed.emit(f"{type(error).__name__}: {error}")


class PlayByPlayImportDialog(QDialog):
    """Stage source records, review alignment issues, and apply selected changes."""

    def __init__(
        self,
        organization_id,
        game_id,
        get_connection,
        parent=None,
        user_id=None,
    ):
        super().__init__(parent)
        self.organization_id = organization_id
        self.game_id = game_id
        self.get_connection = get_connection
        self.user_id = user_id
        self.batch_id = None
        self.batch_summary = ""
        self.pdf_path = None
        self.import_worker = None
        self.review_worker = None

        self.setWindowTitle("Import and Reconcile Play-by-Play")
        self.resize(1180, 760)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Import website, clipboard, or PDF play-by-play. Original source "
            "records are retained; proposed changes are not applied until reviewed."
        ))

        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("Source:"))
        self.source_selector = QComboBox()
        self.source_selector.addItem("Website", "website")
        self.source_selector.addItem("Clipboard", "clipboard")
        self.source_selector.addItem("PDF", "pdf")
        self.source_selector.currentIndexChanged.connect(self._update_source_controls)
        source_row.addWidget(self.source_selector)
        source_row.addStretch()
        layout.addLayout(source_row)

        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Paste the public play-by-play page URL")
        layout.addWidget(self.url_input)

        self.clipboard_input = QTextEdit()
        self.clipboard_input.setPlaceholderText(
            "Paste play-by-play rows or descriptions here..."
        )
        self.clipboard_input.setMinimumHeight(130)
        layout.addWidget(self.clipboard_input)

        pdf_row = QHBoxLayout()
        self.pdf_label = QLabel("No PDF selected")
        self.pdf_button = QPushButton("Choose PDF")
        self.pdf_button.clicked.connect(self._choose_pdf)
        pdf_row.addWidget(self.pdf_label, 1)
        pdf_row.addWidget(self.pdf_button)
        layout.addLayout(pdf_row)

        action_row = QHBoxLayout()
        self.parse_button = QPushButton("Parse and Stage Import")
        self.parse_button.clicked.connect(self._parse_and_stage)
        action_row.addWidget(self.parse_button)
        self.batch_label = QLabel("No import staged")
        action_row.addWidget(self.batch_label, 1)
        self.cancel_import_button = QPushButton("Cancel Import")
        self.cancel_import_button.setVisible(False)
        self.cancel_import_button.clicked.connect(self._cancel_import)
        action_row.addWidget(self.cancel_import_button)
        layout.addLayout(action_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "Source #", "Event", "Description", "Proposed Action",
            "Issue", "Existing Play", "Decision",
        ])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(2, 430)
        self.table.itemSelectionChanged.connect(self._show_selected_detail)
        layout.addWidget(self.table, 1)

        self.detail_preview = QTextEdit()
        self.detail_preview.setReadOnly(True)
        self.detail_preview.setMaximumHeight(180)
        self.detail_preview.setPlaceholderText(
            "Select a reconciliation row to inspect the before/after data "
            "and player identity candidates."
        )
        layout.addWidget(self.detail_preview)

        self.apply_participants_check = QCheckBox(
            "Apply matched player roles and stat credits when accepting events"
        )
        self.apply_participants_check.setChecked(True)
        layout.addWidget(self.apply_participants_check)

        self.overwrite_check = QCheckBox(
            "Allow corrected imports to replace already populated play fields"
        )
        self.overwrite_check.setChecked(False)
        layout.addWidget(self.overwrite_check)

        review_row = QHBoxLayout()
        self.accept_button = QPushButton("Accept Selected")
        self.reject_button = QPushButton("Reject Selected")
        self.correct_button = QPushButton("Correct Selected")
        self.refresh_button = QPushButton("Refresh Review")
        self.resolve_player_button = QPushButton("Resolve / Create Missing Player")
        self.close_button = QPushButton("Close")
        self.accept_button.clicked.connect(lambda: self._apply_selected("accepted"))
        self.reject_button.clicked.connect(lambda: self._apply_selected("rejected"))
        self.correct_button.clicked.connect(self._correct_selected)
        self.refresh_button.clicked.connect(self.refresh_review)
        self.resolve_player_button.clicked.connect(self._resolve_selected_player)
        self.close_button.clicked.connect(self.accept)
        for button in (
            self.accept_button, self.reject_button, self.correct_button,
            self.refresh_button, self.resolve_player_button,
        ):
            review_row.addWidget(button)
        review_row.addStretch()
        review_row.addWidget(self.close_button)
        layout.addLayout(review_row)

        self.status_label = QLabel("Ready.")
        layout.addWidget(self.status_label)
        self._update_source_controls()

    def _update_source_controls(self, *_):
        source = self.source_selector.currentData()
        self.url_input.setVisible(source == "website")
        self.clipboard_input.setVisible(source == "clipboard")
        self.pdf_button.setVisible(source == "pdf")
        self.pdf_label.setVisible(source == "pdf")

    def _choose_pdf(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Play-by-Play PDF", "", "PDF files (*.pdf)"
        )
        if path:
            self.pdf_path = path
            self.pdf_label.setText(Path(path).name)

    def _set_import_busy(self, busy):
        for widget in (
            self.source_selector, self.url_input, self.clipboard_input,
            self.pdf_button, self.parse_button,
        ):
            widget.setEnabled(not busy)
        for button in (
            self.accept_button, self.reject_button, self.correct_button,
            self.refresh_button, self.resolve_player_button, self.close_button,
        ):
            button.setEnabled(not busy)
        self.cancel_import_button.setVisible(busy)
        self.cancel_import_button.setEnabled(busy)
        if busy and self.review_worker is not None:
            self.cancel_import_button.setText("Cancel Operation")
        elif busy:
            self.cancel_import_button.setText("Cancel Import")
        else:
            self.cancel_import_button.setText("Cancel Import")
        self.progress_bar.setVisible(busy)
        if busy:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(1)

    def _cancel_import(self):
        worker = self.import_worker or self.review_worker
        if worker is None or not worker.isRunning():
            return
        worker.requestInterruption()
        self.cancel_import_button.setEnabled(False)
        self.status_label.setText(
            "Cancellation requested. Waiting for the current operation to reach a safe stopping point..."
        )

    def _on_import_progress(self, message):
        self.status_label.setText(message)

    def _on_worker_thread_finished(self):
        worker = self.sender()
        if worker is self.import_worker:
            self.import_worker = None
        if worker is self.review_worker:
            self.review_worker = None
        self._set_import_busy(False)
        if worker is not None:
            worker.deleteLater()

    def _on_import_succeeded(self, batch_id, record_count):
        self.batch_id = batch_id
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT source_metadata
                        FROM play_import_batches
                        WHERE id = %s AND organization_id = %s
                        """,
                        (self.batch_id, self.organization_id),
                    )
                    metadata_row = cursor.fetchone()
            metadata = metadata_row[0] if metadata_row else {}
            if isinstance(metadata, str):
                metadata = json.loads(metadata)
            detected_names = metadata.get("detected_team_names") or []
            team_summary = (
                "Teams detected: " + " / ".join(detected_names)
                if detected_names
                else "No explicit game-team aliases detected in source text."
            )
            unresolved_team_names = metadata.get("unresolved_team_references") or []
            unresolved_team_summary = (
                " Unresolved team labels: " + " / ".join(unresolved_team_names)
                + ". Add or correct team aliases in Team Management."
                if unresolved_team_names else ""
            )
            warnings = metadata.get("extraction_warnings") or []
            warning_summary = (
                " Extraction warning: " + " ".join(warnings)
                if warnings else ""
            )
            extraction_report = metadata.get("extraction_report") or {}
            coverage_summary = ""
            if "source_line_count" in extraction_report:
                coverage_summary = (
                    f" Source coverage: {extraction_report.get('covered_line_count', 0)}"
                    f"/{extraction_report.get('source_line_count', 0)} non-empty lines."
                )
                if not extraction_report.get("coverage_complete", False):
                    coverage_summary += " Some source lines need attention."
            elif extraction_report.get("page_count") is not None:
                coverage_summary = (
                    f" PDF: {len(extraction_report.get('pages_with_recognized_rows') or [])}"
                    f" pages with play rows; "
                    f"{len(extraction_report.get('pages_without_recognized_rows') or [])}"
                    " pages without recognized play rows."
                )
            elif extraction_report.get("record_count") is not None:
                coverage_summary = (
                    f" Website extraction modes: "
                    f"{', '.join(extraction_report.get('extraction_modes') or []) or 'unknown'}."
                )
            self.batch_summary = (
                f"{team_summary}{unresolved_team_summary}"
                f"{coverage_summary}{warning_summary}"
            )
            self.batch_label.setText(
                f"Import #{self.batch_id} — {record_count} source records staged. "
                f"{self.batch_summary}"
            )
            self.refresh_review()
        except Exception as error:
            QMessageBox.critical(
                self, "Import Review Error",
                f"The batch was staged, but its review summary could not be loaded.\\n\\n{error}",
            )

    def _on_import_failed(self, message):
        self.status_label.setText(message)
        if "cancelled" not in message.casefold():
            QMessageBox.critical(
                self, "Play-by-Play Import Error",
                f"Could not stage this source.\\n\\n{message}",
            )

    def _parse_and_stage(self):
        if self.import_worker is not None and self.import_worker.isRunning():
            return
        source_type = self.source_selector.currentData()
        if source_type == "website":
            url = self.url_input.text().strip()
            if not url:
                QMessageBox.information(self, "Website Required", "Paste the play-by-play URL first.")
                return
            worker_values = {"url": url, "source_reference": url, "source_url": url}
        elif source_type == "clipboard":
            pasted = self.clipboard_input.toPlainText()
            if not pasted.strip():
                QMessageBox.information(self, "Clipboard Text Required", "Paste play-by-play text first.")
                return
            worker_values = {"text": pasted, "source_reference": "clipboard paste"}
        else:
            if not self.pdf_path:
                QMessageBox.information(self, "PDF Required", "Choose a PDF file first.")
                return
            worker_values = {
                "pdf_path": self.pdf_path,
                "source_reference": self.pdf_path,
                "source_file_name": Path(self.pdf_path).name,
            }

        self.batch_summary = ""
        self._set_import_busy(True)
        self.status_label.setText("Starting play-by-play extraction...")
        self.batch_label.setText("Import in progress...")
        self.import_worker = PlayByPlayImportWorker(
            self.get_connection, self.organization_id, self.game_id, source_type,
            created_by_user_id=self.user_id, parent=self, **worker_values,
        )
        self.import_worker.progress.connect(self._on_import_progress)
        self.import_worker.succeeded.connect(self._on_import_succeeded)
        self.import_worker.failed.connect(self._on_import_failed)
        self.import_worker.finished.connect(self._on_worker_thread_finished)
        self.import_worker.start()

    def reject(self):
        if (
            (self.import_worker is not None and self.import_worker.isRunning())
            or (self.review_worker is not None and self.review_worker.isRunning())
        ):
            self._cancel_import()
            return
        super().reject()

    def closeEvent(self, event):
        if (
            (self.import_worker is not None and self.import_worker.isRunning())
            or (self.review_worker is not None and self.review_worker.isRunning())
        ):
            self._cancel_import()
            event.ignore()
            return
        super().closeEvent(event)

    def refresh_review(self):
        if self.batch_id is None:
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            r.id,
                            s.source_sequence,
                            s.normalized_event_type,
                            s.source_text,
                            r.proposed_action,
                            r.conflict_type,
                            r.existing_play_id,
                            r.decision_status,
                            r.proposed_payload
                        FROM play_import_reconciliations r
                        LEFT JOIN play_import_source_records s
                          ON s.id = r.source_record_id
                         AND s.organization_id = r.organization_id
                        WHERE r.organization_id = %s
                          AND r.import_batch_id = %s
                        ORDER BY
                            s.source_sequence NULLS LAST,
                            r.id
                        """,
                        (self.organization_id, self.batch_id),
                    )
                    rows = cursor.fetchall()

            self.table.setRowCount(len(rows))
            pending = 0
            for row_index, row in enumerate(rows):
                (
                    reconciliation_id, source_sequence, event_type,
                    description, action, issue, existing_play_id,
                    decision, proposed_payload,
                ) = row
                if decision == "pending":
                    pending += 1
                values = [
                    str(source_sequence or "—"),
                    str(event_type or "missing source"),
                    str(description or "Existing play not found in source"),
                    str(action),
                    str(issue or "—"),
                    str(existing_play_id or "—"),
                    str(decision),
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, reconciliation_id)
                    if column == 2:
                        item.setToolTip(value)
                    self.table.setItem(row_index, column, item)

            self.batch_label.setText(
                f"Import #{self.batch_id} — {len(rows)} review items; "
                f"{pending} pending. {self.batch_summary}"
            )
            self.status_label.setText("Review loaded.")
        except Exception as error:
            QMessageBox.critical(
                self, "Review Error",
                f"Could not load reconciliation items.\\n\\n{error}",
            )

    def _show_selected_detail(self):
        selected = self._selected_reconciliation_ids()
        if len(selected) != 1:
            self.detail_preview.clear()
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            r.conflict_type,
                            r.decision_status,
                            r.before_payload,
                            r.proposed_payload,
                            r.source_record_id,
                            s.source_sequence,
                            s.source_text,
                            s.normalized_event_type,
                            s.source_fingerprint,
                            s.raw_payload,
                            b.source_type,
                            b.source_reference,
                            b.source_url,
                            b.source_file_name,
                            b.created_at
                        FROM play_import_reconciliations r
                        JOIN play_import_batches b
                          ON b.id = r.import_batch_id
                         AND b.organization_id = r.organization_id
                        LEFT JOIN play_import_source_records s
                          ON s.id = r.source_record_id
                         AND s.organization_id = r.organization_id
                        WHERE r.id = %s AND r.organization_id = %s
                        """,
                        (selected[0], self.organization_id),
                    )
                    row = cursor.fetchone()
            if row is None:
                self.detail_preview.clear()
                return
            (
                conflict, decision, before, proposed, source_record_id,
                source_sequence, source_text, normalized_type, fingerprint,
                raw_payload, source_type, source_reference, source_url,
                source_file_name, imported_at,
            ) = row
            if isinstance(raw_payload, str):
                try:
                    raw_payload = json.loads(raw_payload)
                except (TypeError, ValueError):
                    raw_payload = {"raw_value": raw_payload}
            raw_payload = raw_payload or {}
            if not isinstance(raw_payload, dict):
                raw_payload = {"raw_value": raw_payload}
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            source_jersey_number,
                            source_player_name,
                            role_guess,
                            side_of_ball,
                            match_status,
                            confidence,
                            player_id,
                            team_id,
                            notes
                        FROM play_import_participant_candidates
                        WHERE organization_id = %s
                          AND source_record_id = %s
                        ORDER BY id
                        """,
                        (self.organization_id, source_record_id),
                    )
                    current_candidates = cursor.fetchall()
            source_detail = {
                "current_player_resolutions": [
                    {
                        "source_jersey_number": item[0],
                        "source_player_name": item[1],
                        "role": item[2],
                        "side_of_ball": item[3],
                        "match_status": item[4],
                        "confidence": float(item[5]),
                        "player_id": item[6],
                        "team_id": item[7],
                        "notes": item[8],
                    }
                    for item in current_candidates
                ],
                "import_source": {
                    "type": source_type,
                    "reference": source_reference,
                    "url": source_url,
                    "file_name": source_file_name,
                    "imported_at": imported_at,
                },
                "sequence": source_sequence,
                "source_text": source_text,
                "normalized_event_type": normalized_type,
                "fingerprint": fingerprint,
                "source_document_text_excerpt": str(
                    raw_payload.get("source_document_text")
                    or raw_payload.get("source_page_text")
                    or ""
                )[:8000],
                "source_page_text_excerpt": str(
                    raw_payload.get("source_page_text") or ""
                )[:5000],
                "original_html_excerpt": str(
                    raw_payload.get("source_html")
                    or raw_payload.get("source_static_html")
                    or raw_payload.get("source_rendered_html")
                    or ""
                )[:5000],
                "source_metadata": {
                    key: value for key, value in raw_payload.items()
                    if key not in {
                        "source_document_text", "source_page_text",
                        "source_html", "source_static_html", "source_rendered_html",
                    }
                },
            }
            detail = {
                "issue": conflict,
                "decision": decision,
                "original_source_record": source_detail,
                "existing_play": before or {},
                "interpreted_source_event": proposed or {},
            }
            self.detail_preview.setPlainText(
                json.dumps(detail, indent=2, ensure_ascii=False, default=str)
            )
        except Exception as error:
            self.detail_preview.setPlainText(
                f"Could not load review details: {error}"
            )

    def _selected_reconciliation_ids(self):
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        selected = []
        for row in rows:
            item = self.table.item(row, 0)
            if item is not None:
                value = item.data(Qt.ItemDataRole.UserRole)
                if value is not None:
                    selected.append(int(value))
        return selected

    def _on_review_completed(self, applied, error_count, errors):
        self.refresh_review()
        self.status_label.setText(
            f"{applied} item(s) {self._last_review_decision}; "
            f"{error_count} need additional review."
        )
        if errors:
            QMessageBox.warning(
                self,
                "Some Items Need More Review",
                "\\n\\n".join(str(error) for error in errors[:5]),
            )

    def _on_review_failed(self, message):
        self.status_label.setText(message)
        QMessageBox.critical(self, "Review Error", message)

    def _apply_selected(self, decision):
        if self.review_worker is not None and self.review_worker.isRunning():
            return
        selected = self._selected_reconciliation_ids()
        if not selected:
            QMessageBox.information(
                self, "Nothing Selected", "Select one or more review rows first."
            )
            return
        self._last_review_decision = decision
        self._set_import_busy(True)
        self.status_label.setText(f"Starting {decision} operation...")
        self.cancel_import_button.setText("Cancel Operation")
        self.review_worker = PlayByPlayReviewWorker(
            self.get_connection,
            self.organization_id,
            selected,
            decision,
            reviewer_user_id=self.user_id,
            apply_participants=self.apply_participants_check.isChecked(),
            parent=self,
        )
        self.review_worker.progress.connect(self._on_import_progress)
        self.review_worker.completed.connect(self._on_review_completed)
        self.review_worker.failed.connect(self._on_review_failed)
        self.review_worker.finished.connect(self._on_worker_thread_finished)
        self.review_worker.start()

    def _resolve_selected_player(self):
        selected = self._selected_reconciliation_ids()
        if len(selected) != 1:
            QMessageBox.information(
                self, "Select One Event",
                "Select one play-by-play event containing an unresolved player.",
            )
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT source_record_id
                        FROM play_import_reconciliations
                        WHERE id = %s AND organization_id = %s
                        """,
                        (selected[0], self.organization_id),
                    )
                    source_row = cursor.fetchone()
                    if source_row is None or source_row[0] is None:
                        raise ValueError("This review item has no source player records.")
                    source_record_id = source_row[0]
                    cursor.execute(
                        """
                        SELECT id, source_jersey_number, source_player_name,
                               role_guess, match_status, notes, team_id
                        FROM play_import_participant_candidates
                        WHERE organization_id = %s
                          AND source_record_id = %s
                          AND match_status IN ('unmatched', 'ambiguous')
                        ORDER BY id
                        """,
                        (self.organization_id, source_record_id),
                    )
                    candidates = cursor.fetchall()
                    cursor.execute(
                        """
                        SELECT
                            t.id,
                            t.name || CASE
                                WHEN aliases.alias_text IS NULL OR aliases.alias_text = ''
                                    THEN ''
                                ELSE ' (' || aliases.alias_text || ')'
                            END
                        FROM games g
                        JOIN teams t
                          ON t.organization_id = g.organization_id
                         AND t.id IN (g.home_team_id, g.away_team_id)
                        LEFT JOIN LATERAL (
                            SELECT STRING_AGG(a.alias, ' / ' ORDER BY a.alias) AS alias_text
                            FROM team_aliases a
                            WHERE a.organization_id = t.organization_id
                              AND a.team_id = t.id
                        ) aliases ON TRUE
                        WHERE g.organization_id = %s AND g.id = %s
                        ORDER BY CASE WHEN t.id = g.home_team_id THEN 0 ELSE 1 END
                        """,
                        (self.organization_id, self.game_id),
                    )
                    teams = cursor.fetchall()

            if not candidates:
                QMessageBox.information(
                    self, "No Unresolved Players",
                    "There are no unmatched or ambiguous player candidates in this event.",
                )
                return
            if not teams:
                raise ValueError(
                    "Assign both teams to the game before resolving imported players."
                )

            candidate_labels = [
                f"#{row[1] or '?'} {row[2] or '[name not supplied]'} — "
                f"{row[3] or 'role unknown'} ({row[4]})"
                for row in candidates
            ]
            candidate_label, accepted = QInputDialog.getItem(
                self, "Select Player Candidate",
                "Choose the unresolved player reference:",
                candidate_labels, 0, False,
            )
            if not accepted:
                return
            candidate = candidates[candidate_labels.index(candidate_label)]

            # Ambiguous references and jersey-only references must be bound to
            # an existing identity. Never create another player to hide ambiguity.
            if candidate[4] == "ambiguous" or not candidate[2]:
                with self.get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            SELECT DISTINCT
                                p.id,
                                p.full_name,
                                COALESCE(gp.team_id, tr.team_id) AS team_id,
                                COALESCE(t.name, 'Unassigned') AS team_name,
                                COALESCE(gp.jersey_number_snapshot, rm.jersey_number, '')
                                    AS jersey_number
                            FROM games g
                            JOIN players p
                              ON p.organization_id = g.organization_id
                            LEFT JOIN game_player_participation gp
                              ON gp.organization_id = g.organization_id
                             AND gp.game_id = g.id
                             AND gp.player_id = p.id
                            LEFT JOIN roster_memberships rm
                              ON rm.organization_id = p.organization_id
                             AND rm.player_id = p.id
                             AND rm.archived_at IS NULL
                            LEFT JOIN team_rosters tr
                              ON tr.id = rm.roster_id
                             AND tr.organization_id = rm.organization_id
                             AND tr.season = g.season
                            LEFT JOIN teams t
                              ON t.organization_id = g.organization_id
                             AND t.id = COALESCE(gp.team_id, tr.team_id)
                            WHERE g.organization_id = %s
                              AND g.id = %s
                              AND p.archived_at IS NULL
                              AND (
                                  gp.id IS NOT NULL
                                  OR tr.team_id IN (g.home_team_id, g.away_team_id)
                                  OR NOT EXISTS (
                                      SELECT 1
                                      FROM roster_memberships rm_other
                                      JOIN team_rosters tr_other
                                        ON tr_other.id = rm_other.roster_id
                                       AND tr_other.organization_id = rm_other.organization_id
                                      WHERE rm_other.organization_id = p.organization_id
                                        AND rm_other.player_id = p.id
                                        AND rm_other.archived_at IS NULL
                                        AND tr_other.season = g.season
                                        AND tr_other.team_id NOT IN (
                                            g.home_team_id, g.away_team_id
                                        )
                                  )
                              )
                            ORDER BY team_name, jersey_number, p.full_name, p.id
                            """,
                            (self.organization_id, self.game_id),
                        )
                        player_options = cursor.fetchall()

                if not player_options:
                    QMessageBox.information(
                        self, "No Existing Player Candidates",
                        "No eligible existing player identity is available. "
                        "Add or correct the player in Player Management before resolving this ambiguous reference.",
                    )
                    return

                player_labels = [
                    f"{row[3]} — #{row[4] or '?'} {row[1]} [Player ID {row[0]}]"
                    for row in player_options
                ]
                player_label, accepted = QInputDialog.getItem(
                    self, "Confirm Existing Player",
                    "Select the actual player. Names and jersey numbers may repeat across teams:",
                    player_labels, 0, False,
                )
                if not accepted:
                    return
                player_option = player_options[player_labels.index(player_label)]
                selected_player_id = player_option[0]
                selected_team_id = player_option[2] or candidate[6]

                if selected_team_id is None:
                    team_labels = [row[1] for row in teams]
                    team_label, accepted = QInputDialog.getItem(
                        self, "Assign Player to Team",
                        "This identity has no team association for the game season. Choose its team:",
                        team_labels, 0, False,
                    )
                    if not accepted:
                        return
                    selected_team_id = teams[team_labels.index(team_label)][0]

                result = resolve_existing_player_candidate(
                    self.get_connection,
                    self.organization_id,
                    candidate[0],
                    selected_player_id,
                    selected_team_id,
                    reviewer_user_id=self.user_id,
                )
                QMessageBox.information(
                    self,
                    "Player Identity Resolved",
                    f"The source reference is now linked to {player_option[1]} "
                    f"on {result['team_name']}. The statistical credits will be "
                    "applied only when the associated play is accepted.",
                )
            else:
                team_labels = [row[1] for row in teams]
                team_label, accepted = QInputDialog.getItem(
                    self, "Assign Player to Team",
                    "Choose which game team this new or unmatched player belongs to:",
                    team_labels, 0, False,
                )
                if not accepted:
                    return
                team_id = teams[team_labels.index(team_label)][0]

                result = create_missing_player_from_candidate(
                    self.get_connection,
                    self.organization_id,
                    candidate[0],
                    team_id,
                    reviewer_user_id=self.user_id,
                )
                if result.get("status") == "ambiguous":
                    QMessageBox.information(
                        self,
                        "Possible Existing Player",
                        result["reason"]
                        + "\n\nThe candidate is now marked for identity review. "
                        "Select it again to bind it to the correct existing player.",
                    )
                    self.refresh_review()
                    self._show_selected_detail()
                    return
                message = (
                    f"Player added to {result['team_name']} and this game's participant list."
                )
                if result["created_new_identity"]:
                    message += (
                        "\n\nA new player identity was created and flagged for verification. "
                        "Confirm the player's full name and roster details in Player Management."
                    )
                QMessageBox.information(self, "Player Added", message)

            self.refresh_review()
            self._show_selected_detail()
        except Exception as error:
            QMessageBox.warning(
                self, "Player Resolution Error",
                f"Could not resolve this imported player.\n\n{error}",
            )


    def _correct_selected(self):
        selected = self._selected_reconciliation_ids()
        if len(selected) != 1:
            QMessageBox.information(
                self, "Select One Item",
                "Correct one source record at a time.",
            )
            return
        reconciliation_id = selected[0]
        with self.get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT proposed_payload, proposed_action
                    FROM play_import_reconciliations
                    WHERE id = %s AND organization_id = %s
                    """,
                    (reconciliation_id, self.organization_id),
                )
                row = cursor.fetchone()
        if row is None:
            return
        payload = row[0] or {}
        proposed_action = row[1]
        original = str(payload.get("description") or "")
        if proposed_action == "split":
            corrected, accepted = QInputDialog.getMultiLineText(
                self,
                "Split Combined Source Event",
                "Enter one coached play per line. The original source record remains preserved:",
                original,
            )
            if not accepted or not corrected.strip():
                return
            try:
                corrected_event = parse_clipboard_text(corrected)
            except Exception as error:
                QMessageBox.warning(
                    self, "Split Correction Error",
                    f"Could not parse the separate play rows.\\n\\n{error}",
                )
                return
            if len(corrected_event) < 2:
                QMessageBox.warning(
                    self, "More Plays Required",
                    "Enter at least two separate play descriptions, one per line.",
                )
                return
        else:
            corrected, accepted = QInputDialog.getMultiLineText(
                self,
                "Correct Source Event",
                "Edit the event description. The original source text remains preserved:",
                original,
            )
            if not accepted or not corrected.strip():
                return
            corrected_event = normalize_event({
                **payload,
                "description": corrected.strip(),
            }).to_dict()
        try:
            apply_reconciliation_decision(
                self.get_connection,
                self.organization_id,
                reconciliation_id,
                "corrected",
                reviewer_user_id=self.user_id,
                corrected_event=corrected_event,
                overwrite_existing=self.overwrite_check.isChecked(),
                apply_participants=self.apply_participants_check.isChecked(),
            )
            self.refresh_review()
            self.status_label.setText("Corrected event applied.")
        except Exception as error:
            QMessageBox.warning(
                self, "Correction Not Applied",
                f"This item still needs a valid correction.\\n\\n{error}",
            )
