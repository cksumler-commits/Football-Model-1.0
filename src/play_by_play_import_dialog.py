"""Desktop UI for importing and reconciling play-by-play sources."""

import json
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from PySide6.QtCore import QObject, QThread, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTabWidget,
    QWidget,
    QHeaderView,
    QVBoxLayout,
)

from backup_manager import create_backup
from football_stat_catalog import STAT_BY_CODE, stat_matches_scope_group
from football_participant_roles import participant_role_options
from roster_intelligence import ServiceIntelligenceProvider
from play_by_play_core import EVENT_TYPES, normalize_event
from play_by_play_intelligence import (
    PBP_CANONICAL_FIELDS,
    apply_confirmed_pbp_field_mappings,
    interpret_pbp_source_fields,
    interpret_pbp_source_stats,
)
from play_by_play_import import (
    apply_reconciliation_decision,
    apply_source_stat_observation_decision,
    map_source_stat_observations,
    create_import_batch,
    create_missing_player_from_candidate,
    resolve_existing_player_candidate,
    correct_participant_candidate_role,
    parse_source,
    parse_clipboard_text,
    resolve_source_stat_observation_identity,
    ImportCancelledError,
    backfill_legacy_source_documents,
    preview_legacy_source_document_compaction,
    reclaim_compacted_source_storage,
)




class PbpIntelligenceReviewDialog(QDialog):
    """Review unresolved PBP labels and save context-scoped intelligence decisions."""

    def __init__(
        self, source_intelligence, organization_id, connection_factory=None,
        batch_id=None, reviewer_user_id=None, parent=None,
    ):
        super().__init__(parent)
        self.source_intelligence = source_intelligence or {}
        self.organization_id = organization_id
        self.connection_factory = connection_factory
        self.batch_id = batch_id
        self.reviewer_user_id = reviewer_user_id
        self.provider = ServiceIntelligenceProvider(
            organization_id=organization_id, timeout=3.0,
        )
        self.review_rows = []
        self.setWindowTitle("Review PBP Source Intelligence")
        self.resize(1040, 560)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Review unfamiliar source labels. Approved play-by-play field mappings "
            "can be saved to the source page. Reviewed stat mappings are reusable "
            "only for the same organization, source domain, provider, extraction "
            "mode, table header layout, player/team scope, and stat group. "
            "Mapped observations still require "
            "separate source-stat acceptance."
        ))
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Kind", "Source Label", "Football Context", "Sample Values",
            "Canonical Destination", "Status",
        ])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        note = QLabel(
            "These decisions update the shared intelligence evidence and future "
            "source mappings. They do not silently rewrite already-staged plays "
            "or accepted coach data."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        action_row = QHBoxLayout()
        self.save_button = QPushButton("Save Selected Interpretation")
        self.save_button.clicked.connect(self._save_selected)
        action_row.addWidget(self.save_button)
        self.reject_button = QPushButton("Reject Selected Label")
        self.reject_button.clicked.connect(self._reject_selected)
        action_row.addWidget(self.reject_button)
        action_row.addStretch()
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        action_row.addWidget(close_button)
        layout.addLayout(action_row)

        self._populate_rows()
        has_central_evidence = any(row["event_ids"] for row in self.review_rows)
        has_local_stat_review = any(
            row["kind"] == "stat"
            and self.connection_factory is not None
            and self.batch_id is not None
            for row in self.review_rows
        )
        self.save_button.setEnabled(has_central_evidence or has_local_stat_review)
        self.reject_button.setEnabled(has_central_evidence)

    def _append_review_row(self, kind, review, evidence_items):
        label = str(review.get("source_label") or "").strip()
        if not label:
            return
        if kind == "field":
            matching = [
                item for item in evidence_items
                if str(item.get("source_label") or "").casefold() == label.casefold()
            ]
            context_label = "PBP field"
            choices = sorted(PBP_CANONICAL_FIELDS)
        else:
            scope = str(review.get("stat_scope") or "")
            group = str(review.get("stat_group") or "")
            stat_report = self.source_intelligence.get("stat_intelligence") or {}
            provider_context = stat_report.get("provider_context") or {}
            matching = [
                item for item in evidence_items
                if str(item.get("source_label") or "").casefold() == label.casefold()
                and item.get("stat_scope") == scope
                and (item.get("stat_group") or "") == group
                and item.get("header_signature") == review.get("header_signature")
                and item.get("source_table_index") == review.get("source_table_index")
            ]
            context_label = f"{scope or 'unknown'} / {group or 'unspecified'}"
            choices = [
                code for code, definition in sorted(STAT_BY_CODE.items())
                if stat_matches_scope_group(
                    definition, scope, group, require_group=False,
                )
            ]
        event_ids = [
            int(item["event_id"]) for item in matching
            if item.get("event_id") is not None
        ]
        samples = []
        for item in matching:
            value = str(item.get("source_value") or "").strip()
            if value and value not in samples and len(samples) < 6:
                samples.append(value)
        if not samples:
            samples = [
                str(value) for value in (review.get("sample_values") or [])[:6]
            ]
        row_index = self.table.rowCount()
        self.table.insertRow(row_index)
        self.table.setItem(row_index, 0, QTableWidgetItem(kind.title()))
        self.table.setItem(row_index, 1, QTableWidgetItem(label))
        self.table.setItem(row_index, 2, QTableWidgetItem(context_label))
        self.table.setItem(row_index, 3, QTableWidgetItem(" | ".join(samples)))
        combo = QComboBox()
        combo.addItem("Choose a destination...", None)
        for choice in choices:
            if kind == "field":
                combo.addItem(choice.replace("_", " ").title(), choice)
            else:
                combo.addItem(
                    f"{STAT_BY_CODE[choice].label} ({choice})", choice
                )
        self.table.setCellWidget(row_index, 4, combo)
        status = str(review.get("status") or "unresolved")
        status_item = QTableWidgetItem(
            (
                "Previously rejected for this exact source context — review only"
                if status == "rejected"
                else "Ready to review"
            )
            if event_ids else f"No central evidence ID ({status})"
        )
        self.table.setItem(row_index, 5, status_item)
        self.review_rows.append({
            "kind": kind, "label": label, "scope": review.get("stat_scope"),
            "group": review.get("stat_group"), "event_ids": event_ids,
            "source_url": next(
                (item.get("source_url") for item in matching if item.get("source_url")),
                (
                    (self.source_intelligence.get("stat_intelligence") or {}).get("source_url")
                    if kind == "stat"
                    else self.source_intelligence.get("source_url")
                ) or self.source_intelligence.get("source_url"),
            ),
            "source_domain": next(
                (item.get("source_domain") for item in matching if item.get("source_domain")),
                (
                    (self.source_intelligence.get("stat_intelligence") or {}).get("source_domain")
                    if kind == "stat"
                    else self.source_intelligence.get("source_domain")
                ) or self.source_intelligence.get("source_domain"),
            ),
            "provider_family": (
                provider_context.get("provider_family", "unknown")
                if kind == "stat" else None
            ),
            "extraction_mode": (
                provider_context.get("extraction_mode", "unknown")
                if kind == "stat" else None
            ),
            "header_signature": review.get("header_signature"),
            "source_table_index": review.get("source_table_index"),
            "combo": combo, "status_item": status_item,
            "decision_state": "pending",
            "local_mapping_applied": False,
        })
        if not event_ids and not (
            kind == "stat"
            and self.connection_factory is not None
            and self.batch_id is not None
        ):
            combo.setEnabled(False)

    def _populate_rows(self):
        field_evidence = self.source_intelligence.get("evidence_items") or []
        for review in self.source_intelligence.get("review_labels") or []:
            self._append_review_row("field", review, field_evidence)

        stat_report = self.source_intelligence.get("stat_intelligence") or {}
        stat_evidence = stat_report.get("evidence_items") or []
        for review in stat_report.get("review_labels") or []:
            self._append_review_row("stat", review, stat_evidence)

        if not self.review_rows:
            self.table.insertRow(0)
            self.table.setItem(
                0, 0,
                QTableWidgetItem("No unresolved PBP source labels were submitted for review."),
            )
            self.save_button.setEnabled(False)
            self.reject_button.setEnabled(False)

    def _selected_review(self):
        row_index = self.table.currentRow()
        if row_index < 0 or row_index >= len(self.review_rows):
            QMessageBox.information(
                self, "Select an Evidence Row",
                "Select one unresolved source label first.",
            )
            return None
        row = self.review_rows[row_index]
        if row.get("decision_state") != "pending":
            QMessageBox.information(
                self, "Evidence Already Reviewed",
                "This source label already has a saved review decision for this import.",
            )
            return None
        if not row["event_ids"] and not (
            row["kind"] == "stat"
            and self.connection_factory is not None
            and self.batch_id is not None
        ):
            QMessageBox.warning(
                self, "Evidence Not Available",
                "The shared service did not return central evidence IDs for this label. "
                "It cannot be reviewed through the shared workflow.",
            )
            return None
        return row

    def _decision_scope(self, row):
        if row["kind"] == "stat":
            parsed = urlparse(str(row.get("source_url") or ""))
            if (
                parsed.hostname
                and row.get("scope") in {"player", "team"}
                and str(row.get("group") or "").casefold() in {
                    "passing", "rushing", "receiving", "defense", "punting",
                    "kick_returns", "punt_returns", "kicking", "scoring",
                }
                and row.get("provider_family") not in {None, "", "unknown"}
                and row.get("extraction_mode") not in {None, "", "unknown"}
                and row.get("header_signature")
                and row.get("source_table_index") is not None
            ):
                # Header signature + group + scope make this domain-wide mapping
                # safe to reuse across game-specific URL paths on the same provider.
                return "website", None
            return "import", None
        parsed = urlparse(str(row.get("source_url") or ""))
        if parsed.hostname:
            path = parsed.path or "/"
            return ("page", path) if path != "/" else ("website", None)
        return "import", None

    def _save_selected(self):
        row = self._selected_review()
        if row is None:
            return
        target = row["combo"].currentData()
        if not target:
            QMessageBox.warning(
                self, "Destination Required",
                "Choose a canonical destination before saving this interpretation.",
            )
            return
        scope, source_path = self._decision_scope(row)
        reason = (
            "Approved PBP source-field interpretation."
            if row["kind"] == "field"
            else (
                "Approved PBP source-stat interpretation; "
                f"scope={row['scope']}; group={row['group'] or 'unspecified'}."
            )
        )
        local_mapping = None
        if row["kind"] == "stat":
            if self.connection_factory is None or self.batch_id is None:
                QMessageBox.warning(
                    self, "Import Mapping Unavailable",
                    "The current import database context is unavailable. "
                    "The source-stat mapping was not applied.",
                )
                return
            try:
                local_mapping = map_source_stat_observations(
                    self.connection_factory,
                    self.organization_id,
                    self.batch_id,
                    row["label"],
                    row["scope"],
                    row["group"],
                    target,
                    header_signature=row["header_signature"],
                    source_table_index=row.get("source_table_index"),
                    reviewer_user_id=self.reviewer_user_id,
                )
                row["local_mapping_applied"] = True
            except Exception as error:
                QMessageBox.critical(
                    self, "Source Statistic Could Not Be Mapped",
                    f"{type(error).__name__}: {error}",
                )
                return

        if not row["event_ids"]:
            row["status_item"].setText(
                f"Mapped in this import ({local_mapping['mapped_count']} row(s)); "
                "shared evidence unavailable."
            )
            row["combo"].setEnabled(False)
            row["decision_state"] = "mapped_local_only"
            return

        try:
            decision_result = self.provider.decide_import_evidence(
                row["event_ids"], "map", selected_field=target,
                scope=scope, source_path=source_path,
                context="college_football_pbp", reason=reason,
                stat_scope=(row["scope"] if row["kind"] == "stat" and scope == "website" else None),
                stat_group=(row["group"] if row["kind"] == "stat" and scope == "website" else None),
                provider_family=(row["provider_family"] if row["kind"] == "stat" and scope == "website" else None),
                extraction_mode=(row["extraction_mode"] if row["kind"] == "stat" and scope == "website" else None),
                header_signature=(row["header_signature"] if row["kind"] == "stat" and scope == "website" else None),
            )
            if not isinstance(decision_result, dict):
                raise RuntimeError("The intelligence service returned no verifiable decision response.")
            if (
                decision_result.get("success") is False
                or str(decision_result.get("status") or "").casefold() in {"failed", "error"}
                or str(decision_result.get("result") or "").casefold() in {"failed", "error"}
            ):
                raise RuntimeError(
                    str(decision_result.get("message") or decision_result.get("error")
                        or "The intelligence service did not confirm the evidence decision.")
                )
            if (
                row["kind"] == "stat" and scope == "website"
                and not decision_result.get("stat_mapping_saved")
            ):
                raise RuntimeError(
                    "The service recorded the evidence decision but did not confirm "
                    "saving a reusable provider-scoped PBP stat mapping."
                )
        except Exception as error:
            if local_mapping:
                row["status_item"].setText(
                    f"Mapped in this import ({local_mapping['mapped_count']} row(s)); "
                    "shared evidence save failed."
                )
                row["combo"].setEnabled(False)
                QMessageBox.warning(
                    self, "Partial Intelligence Save",
                    "The current import's source-stat observations were mapped safely, "
                    "but the shared intelligence decision could not be saved. "
                    f"\n\n{type(error).__name__}: {error}",
                )
            else:
                QMessageBox.critical(
                    self, "Intelligence Decision Could Not Be Saved",
                    f"{type(error).__name__}: {error}",
                )
            return
        if local_mapping:
            row["status_item"].setText(
                f"Mapped in this import ({local_mapping['mapped_count']} row(s)) "
                + (
                    "and saved for future imports on this provider/layout."
                    if scope == "website"
                    else "and saved to shared evidence."
                )
            )
        else:
            row["status_item"].setText(
                "Saved for this import" if scope == "import" else "Saved to source page"
            )
        row["combo"].setEnabled(False)
        row["decision_state"] = "mapped"

    def _reject_selected(self):
        row = self._selected_review()
        if row is None:
            return
        if row.get("local_mapping_applied"):
            QMessageBox.warning(
                self, "Current Import Already Mapped",
                "This label has already been applied to pending observations in the current import. "
                "Rejecting it now could leave the current batch and shared intelligence inconsistent. "
                "Finish the mapping decision or restart the import review before rejecting it.",
            )
            return
        if not row["event_ids"]:
            QMessageBox.warning(
                self, "Evidence Not Available",
                "This label has no shared evidence ID, so a central rejection "
                "cannot be recorded.",
            )
            return
        scope, source_path = (
            self._decision_scope(row)
            if row["kind"] == "stat"
            else ("import", None)
        )
        try:
            decision_result = self.provider.decide_import_evidence(
                row["event_ids"], "reject", scope=scope,
                source_path=source_path,
                context="college_football_pbp",
                reason="Rejected as an invalid or inapplicable PBP source label.",
                stat_scope=(row["scope"] if row["kind"] == "stat" and scope == "website" else None),
                stat_group=(row["group"] if row["kind"] == "stat" and scope == "website" else None),
                provider_family=(row["provider_family"] if row["kind"] == "stat" and scope == "website" else None),
                extraction_mode=(row["extraction_mode"] if row["kind"] == "stat" and scope == "website" else None),
                header_signature=(row["header_signature"] if row["kind"] == "stat" and scope == "website" else None),
            )
            if not isinstance(decision_result, dict):
                raise RuntimeError("The intelligence service returned no verifiable decision response.")
        except Exception as error:
            QMessageBox.critical(
                self, "Intelligence Decision Could Not Be Saved",
                f"{type(error).__name__}: {error}",
            )
            return
        if (
            decision_result.get("success") is False
            or str(decision_result.get("status") or "").casefold() in {"failed", "error"}
            or str(decision_result.get("result") or "").casefold() in {"failed", "error"}
        ):
            QMessageBox.critical(
                self, "Intelligence Decision Not Confirmed",
                str(decision_result.get("message") or decision_result.get("error")
                    or "The intelligence service did not confirm the rejection."),
            )
            return
        if row["kind"] == "stat" and scope == "website":
            row["status_item"].setText(
                "Rejected; reusable provider/layout mapping disabled."
                if decision_result.get("stat_mapping_deactivated")
                else "Rejected in shared evidence; no active reusable mapping existed."
            )
        else:
            row["status_item"].setText("Rejected in shared evidence")
        row["combo"].setEnabled(False)
        row["decision_state"] = "rejected"


class _PlayByPlayImportWorker(QObject):
    progress = Signal(str)
    completed = Signal(int, int, object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self, source_type, source_value, connection_factory,
        organization_id, game_id, user_id,
    ):
        super().__init__()
        self.source_type = source_type
        self.source_value = source_value
        self.connection_factory = connection_factory
        self.organization_id = organization_id
        self.game_id = game_id
        self.user_id = user_id

    def run(self):
        try:
            self.progress.emit("Extracting source records; the window remains responsive...")
            source_document_content = None
            if self.source_type == "website":
                records = parse_source(
                    "website", url=self.source_value,
                    cancel_callback=lambda: QThread.currentThread().isInterruptionRequested(),
                )
                source_reference = self.source_value
                source_url = self.source_value
                source_file_name = None
            elif self.source_type == "clipboard":
                records = parse_source(
                    "clipboard", text=self.source_value,
                    cancel_callback=lambda: QThread.currentThread().isInterruptionRequested(),
                )
                source_reference = "clipboard paste"
                source_url = None
                source_file_name = None
                source_document_content = self.source_value
            else:
                records = parse_source(
                    "pdf", pdf_path=self.source_value,
                    cancel_callback=lambda: QThread.currentThread().isInterruptionRequested(),
                )
                source_reference = self.source_value
                source_url = None
                source_file_name = Path(self.source_value).name
                source_document_content = Path(self.source_value).read_bytes()

            if QThread.currentThread().isInterruptionRequested():
                self.cancelled.emit()
                return
            if not records:
                raise ValueError("The selected source did not produce any records.")

            intelligence_report = interpret_pbp_source_fields(
                records, source_type=self.source_type, source_url=source_url,
                organization_id=self.organization_id, batch_id=str(uuid4()),
            )
            if QThread.currentThread().isInterruptionRequested():
                self.cancelled.emit()
                return
            apply_confirmed_pbp_field_mappings(records, intelligence_report)
            stat_intelligence_report = interpret_pbp_source_stats(
                records, source_type=self.source_type, source_url=source_url,
                organization_id=self.organization_id,
                batch_id=intelligence_report.get("intelligence_batch_id"),
            )
            if QThread.currentThread().isInterruptionRequested():
                self.cancelled.emit()
                return
            intelligence_report["stat_intelligence"] = stat_intelligence_report
            self.progress.emit(
                f"PBP intelligence: {intelligence_report.get('recognized_count', 0)} "
                f"source field(s) and {stat_intelligence_report.get('recognized_count', 0)} "
                f"stat label(s) recognized; "
                f"{intelligence_report.get('review_count', 0) + stat_intelligence_report.get('review_count', 0)} "
                "item(s) need review."
            )
            self.progress.emit(
                f"Extracted {len(records)} source records. Building player/team "
                "matches and the game reconciliation plan..."
            )
            # Do not begin persistent staging after a cancellation request.
            # Once create_import_batch starts, its transaction is allowed to
            # finish atomically rather than being interrupted mid-write.
            if QThread.currentThread().isInterruptionRequested():
                self.cancelled.emit()
                return
            batch_id = create_import_batch(
                self.connection_factory,
                self.organization_id,
                self.game_id,
                self.source_type,
                records,
                source_reference=source_reference,
                source_url=source_url,
                source_file_name=source_file_name,
                created_by_user_id=self.user_id,
                source_document_content=source_document_content,
                source_intelligence_metadata=intelligence_report,
            )
            with self.connection_factory() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT source_metadata
                        FROM play_import_batches
                        WHERE id = %s AND organization_id = %s
                        """,
                        (batch_id, self.organization_id),
                    )
                    metadata_row = cursor.fetchone()
            metadata = metadata_row[0] if metadata_row else {}
            if isinstance(metadata, str):
                metadata = json.loads(metadata)
            self.completed.emit(batch_id, len(records), metadata)
        except ImportCancelledError:
            self.cancelled.emit()
        except Exception as error:
            self.failed.emit(str(error))



class _PlayByPlayReconciliationWorker(QObject):
    progress = Signal(str)
    completed = Signal(int, object)

    def __init__(
        self, connection_factory, organization_id, reconciliation_ids,
        decision, reviewer_user_id, apply_participants,
    ):
        super().__init__()
        self.connection_factory = connection_factory
        self.organization_id = organization_id
        self.reconciliation_ids = list(reconciliation_ids)
        self.decision = decision
        self.reviewer_user_id = reviewer_user_id
        self.apply_participants = apply_participants

    def run(self):
        applied = 0
        errors = []
        total = len(self.reconciliation_ids)
        for index, reconciliation_id in enumerate(self.reconciliation_ids, start=1):
            if QThread.currentThread().isInterruptionRequested():
                errors.append(
                    f"Stopped after {applied} item(s); remaining decisions were not applied."
                )
                break
            self.progress.emit(
                f"Applying {index} of {total} review decisions..."
            )
            try:
                apply_reconciliation_decision(
                    self.connection_factory,
                    self.organization_id,
                    reconciliation_id,
                    self.decision,
                    reviewer_user_id=self.reviewer_user_id,
                    apply_participants=self.apply_participants,
                )
                applied += 1
            except Exception as error:
                errors.append(f"Item {reconciliation_id}: {error}")
        self.completed.emit(applied, errors)


class _LegacyCompactionPreviewDialog(QDialog):
    """Display a read-only compaction estimate with clipboard-friendly output."""

    HEADERS = [
        "Batch ID", "Source", "Created", "Records", "Reviews",
        "Raw MB", "Normalized MB", "Proposed MB", "Total MB",
        "Source Document ID",
    ]

    def __init__(self, candidates, parent=None):
        super().__init__(parent)
        self.candidates = list(candidates or [])
        self.setWindowTitle("Eligible Legacy Imports — Read-only Preview")
        self.resize(1260, 560)

        layout = QVBoxLayout(self)
        note = QLabel(
            "This is a read-only estimate. No batches are selected and no data "
            "is changed by viewing or copying this preview. Review the estimates, "
            "then close this window to enter exact batch IDs."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        self.table = QTableWidget(len(self.candidates), len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        for row_index, item in enumerate(self.candidates):
            values = [
                item.get("batch_id"),
                item.get("source_type"),
                item.get("created_at"),
                f'{int(item.get("record_count") or 0):,}',
                f'{int(item.get("reconciliation_count") or 0):,}',
                self._mb(item.get("raw_payload_bytes")),
                self._mb(item.get("normalized_payload_bytes")),
                self._mb(item.get("proposed_payload_bytes")),
                self._mb(item.get("estimated_payload_bytes")),
                item.get("source_document_id") if item.get("source_document_id") is not None else "—",
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value if value is not None else "—"))
                if column in (0, 3, 4, 5, 6, 7, 8):
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                self.table.setItem(row_index, column, cell)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        total_bytes = sum(
            int(item.get("estimated_payload_bytes") or 0)
            for item in self.candidates
        )
        total_records = sum(
            int(item.get("record_count") or 0)
            for item in self.candidates
        )
        total_reviews = sum(
            int(item.get("reconciliation_count") or 0)
            for item in self.candidates
        )
        self.total_label = QLabel(
            f"{len(self.candidates):,} eligible batches | "
            f"{total_records:,} source records | {total_reviews:,} reviews | "
            f"{self._mb(total_bytes)} MB estimated duplicated payload "
            f"({total_bytes:,} bytes)"
        )
        self.total_label.setWordWrap(True)
        layout.addWidget(self.total_label)

        actions = QHBoxLayout()
        copy_table = QPushButton("Copy Table (TSV)")
        copy_table.setToolTip(
            "Copy all rows and columns in a tab-separated format for pasting into a spreadsheet or chat."
        )
        copy_table.clicked.connect(self._copy_table)
        actions.addWidget(copy_table)
        copy_summary = QPushButton("Copy Summary")
        copy_summary.clicked.connect(self._copy_summary)
        actions.addWidget(copy_summary)
        copy_image = QPushButton("Copy Preview Image")
        copy_image.setToolTip(
            "Copy an image of the preview window as currently displayed, ready to paste into chat."
        )
        copy_image.clicked.connect(self._copy_preview_image)
        actions.addWidget(copy_image)
        actions.addStretch()
        close_button = QPushButton("Close Preview")
        close_button.clicked.connect(self.accept)
        actions.addWidget(close_button)
        layout.addLayout(actions)

    @staticmethod
    def _mb(value):
        return f"{int(value or 0) / (1024 * 1024):,.2f}"

    def _table_text(self):
        lines = ["\t".join(self.HEADERS)]
        for item in self.candidates:
            values = [
                item.get("batch_id", ""),
                item.get("source_type", ""),
                item.get("created_at", ""),
                item.get("record_count", 0),
                item.get("reconciliation_count", 0),
                f'{int(item.get("raw_payload_bytes") or 0):,}',
                f'{int(item.get("normalized_payload_bytes") or 0):,}',
                f'{int(item.get("proposed_payload_bytes") or 0):,}',
                f'{int(item.get("estimated_payload_bytes") or 0):,}',
                item.get("source_document_id") if item.get("source_document_id") is not None else "",
            ]
            lines.append("\t".join(str(value if value is not None else "") for value in values))
        return "\n".join(lines)

    def _copy_table(self):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self._table_text())
        QMessageBox.information(
            self, "Preview Copied",
            "The complete preview table has been copied as tab-separated text. "
            "You can paste it into a spreadsheet, document, or chat.",
        )

    def _copy_preview_image(self):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setPixmap(self.grab())
        QMessageBox.information(
            self, "Preview Image Copied",
            "An image of the preview window has been copied. Paste it into your message. "
            "For the complete dataset, use Copy Table (TSV).",
        )


    def _copy_summary(self):
        from PySide6.QtWidgets import QApplication
        total_bytes = sum(
            int(item.get("estimated_payload_bytes") or 0)
            for item in self.candidates
        )
        lines = [
            "Eligible legacy PBP import preview (read-only)",
            f"Batches: {len(self.candidates):,}",
            f"Estimated duplicated payload: {self._mb(total_bytes)} MB ({total_bytes:,} bytes)",
            "",
            self._table_text(),
            "",
            "No batches were selected or modified by generating this preview.",
        ]
        QApplication.clipboard().setText("\n".join(lines))
        QMessageBox.information(
            self, "Preview Summary Copied",
            "The summary and full batch breakdown have been copied to your clipboard.",
        )


class _SourceArchiveMaintenanceWorker(QObject):
    progress = Signal(str)
    diagnostic = Signal(str)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, connection_factory, organization_id, batch_ids):
        super().__init__()
        self.connection_factory = connection_factory
        self.organization_id = organization_id
        self.batch_ids = list(batch_ids)
        self.cancel_event = threading.Event()
        self.current_phase = "Not started"
        self.current_batch_id = None

    def _log(self, message):
        self.diagnostic.emit(str(message))

    def _set_phase(self, phase, batch_id=None):
        self.current_phase = str(phase)
        if batch_id is not None:
            self.current_batch_id = batch_id
        batch_text = (
            f" | batch {self.current_batch_id}"
            if self.current_batch_id is not None else ""
        )
        self._log(f"PHASE: {self.current_phase}{batch_text}")

    def _report_storage_progress(self, message):
        self.progress.emit(str(message))
        self._log(str(message))

    def _report_progress(self, totals, batch_id):
        phase = totals.get("phase")
        if phase:
            self._set_phase(phase, batch_id)
        else:
            self.current_batch_id = batch_id
        self.progress.emit(
            f"{totals['records_compacted']:,} records compacted across "
            f"{totals['batches_processed']:,} imports; current batch {batch_id}."
        )

    def run(self):
        totals = {
            "batches_processed": 0,
            "records_compacted": 0,
            "documents_archived": 0,
            "original_bytes": 0,
            "compressed_bytes": 0,
            "batches_skipped_no_source_document": 0,
            "storage_tables_rewritten": [],
            "storage_bytes_reclaimed": 0,
            "storage_reclamation_skipped_reason": "",
            "storage_preserved_skipped_source_records": 0,
            "storage_preserved_skipped_reconciliations": 0,
            "storage_preserved_skipped_actions": 0,
            "cancelled": False,
        }
        try:
            self._set_phase("Creating fresh recovery backup")
            self.progress.emit(
                "Creating and verifying a fresh recovery backup before compaction..."
            )
            self._log(
                "Backup required: compaction will not begin unless a fresh dump "
                "is created and passes pg_restore --list verification."
            )
            # A previously verified dump may predate newer imports, edits, or
            # reconciliation decisions. Compaction removes recoverable source
            # copies, so only a fresh backup of the current database state is
            # an acceptable recovery point for this operation.
            backup_success, backup_message = create_backup(self.cancel_event)
            if self.cancel_event.is_set():
                totals["cancelled"] = True
                self.completed.emit(totals)
                return
            if backup_success:
                self._log("Fresh recovery backup completed and passed archive readability verification.")
                self._log(str(backup_message or "Backup verification succeeded."))
            if not backup_success:
                raise RuntimeError(
                    "Source compaction was not started because a fresh recovery "
                    "backup could not be created and verified.\n\n"
                    + str(backup_message or "Backup verification failed.")
                )
            self._set_phase("Recovery backup verified; preparing maintenance")
            if self.batch_ids:
                self._log(f"Selected batch IDs: {', '.join(map(str, self.batch_ids))}")
                self.progress.emit(
                    "Recovery backup verified. Compacting only the batches you selected..."
                )
            else:
                self._log("No eligible batch IDs selected; this is a storage-reclamation-only retry.")
                self.progress.emit(
                    "Recovery backup verified. Checking preserved source evidence and reclaiming storage..."
                )
            if self.batch_ids:
                result = backfill_legacy_source_documents(
                    self.connection_factory,
                    batch_limit=min(len(self.batch_ids), 25),
                    record_page_size=50,
                    progress_callback=self._report_progress,
                    cancel_callback=lambda: (
                        self.cancel_event.is_set()
                        or QThread.currentThread().isInterruptionRequested()
                    ),
                    organization_id=self.organization_id,
                    batch_ids=self.batch_ids,
                )
                for key in (
                    "batches_processed", "records_compacted",
                    "documents_archived", "original_bytes", "compressed_bytes",
                    "batches_skipped_no_source_document",
                ):
                    totals[key] += int(result.get(key) or 0)
                totals["cancelled"] = bool(result.get("cancelled"))
            else:
                self._log(
                    "No eligible legacy batches selected. Running the "
                    "backup-verified physical storage reclamation check only."
                )
            if not totals["cancelled"]:
                self._set_phase("Checking whether all eligible legacy batches are complete")
                try:
                    remaining = preview_legacy_source_document_compaction(
                        self.connection_factory,
                        self.organization_id,
                        limit=1,
                    )
                    if remaining:
                        self._set_phase("Logical compaction finished; physical reclaim deferred")
                        self._log(
                            "Eligible batches still remain. No VACUUM FULL was attempted."
                        )
                        totals["storage_reclamation_skipped_reason"] = (
                            "More eligible legacy batches remain. Complete their "
                            "logical compaction before reclaiming PostgreSQL storage."
                        )
                    else:
                        self._set_phase("Verifying remaining payload fields and disk space")
                        self.progress.emit(
                            "All eligible legacy batches are compacted. Verifying "
                            "remaining source fields and available disk space before "
                            "reclaiming PostgreSQL storage..."
                        )
                        storage_result = reclaim_compacted_source_storage(
                            self.connection_factory,
                            organization_id=self.organization_id,
                            progress_callback=self._report_storage_progress,
                            cancel_callback=lambda: (
                                self.cancel_event.is_set()
                                or QThread.currentThread().isInterruptionRequested()
                            ),
                        )
                        totals["storage_tables_rewritten"] = (
                            storage_result.get("tables_rewritten", [])
                        )
                        for total_key, result_key in (
                            (
                                "storage_preserved_skipped_source_records",
                                "preserved_skipped_source_records",
                            ),
                            (
                                "storage_preserved_skipped_reconciliations",
                                "preserved_skipped_reconciliations",
                            ),
                            (
                                "storage_preserved_skipped_actions",
                                "preserved_skipped_actions",
                            ),
                        ):
                            totals[total_key] = int(storage_result.get(result_key) or 0)
                        preserved_evidence = (
                            totals["storage_preserved_skipped_source_records"],
                            totals["storage_preserved_skipped_reconciliations"],
                            totals["storage_preserved_skipped_actions"],
                        )
                        if any(preserved_evidence):
                            self._log(
                                "Preserved no-snapshot evidence remains in the database "
                                "(not deleted or archived): "
                                f"source records={preserved_evidence[0]:,}; "
                                f"reconciliation proposals={preserved_evidence[1]:,}; "
                                f"play actions={preserved_evidence[2]:,}. "
                                "These live rows are retained during VACUUM FULL."
                            )
                        self._log(
                            "Storage rewrite result: "
                            + (", ".join(totals["storage_tables_rewritten"]) or "no tables rewritten")
                            + f"; reclaimed {int(storage_result.get('bytes_reclaimed') or 0):,} bytes."
                        )
                        totals["storage_bytes_reclaimed"] = int(
                            storage_result.get("bytes_reclaimed") or 0
                        )
                        totals["cancelled"] = bool(
                            storage_result.get("cancelled")
                        )
                        if storage_result.get("error"):
                            totals["storage_reclamation_skipped_reason"] = str(
                                storage_result["error"]
                            )
                except Exception as storage_error:
                    self._log(
                        "PHYSICAL STORAGE RECLAMATION ERROR: "
                        f"{type(storage_error).__name__}: {storage_error}\n"
                        + traceback.format_exc()
                    )
                    # Logical compaction is already committed. A failed or
                    # unsafe physical rewrite must not misreport that work
                    # as failed or roll it back.
                    totals["storage_reclamation_skipped_reason"] = str(
                        storage_error
                    )
            self._set_phase("Maintenance finished")
            self.completed.emit(totals)
        except Exception as error:
            detail = (
                f"Compaction failed during phase: {self.current_phase}\n"
                f"Current batch: {self.current_batch_id if self.current_batch_id is not None else 'not assigned'}\n\n"
                f"{type(error).__name__}: {error}\n\n"
                f"Full traceback:\n{traceback.format_exc()}"
            )
            self._log("FATAL ERROR:\n" + detail)
            self.failed.emit(detail)


class PlayByPlayImportDialog(QDialog):
    """Stage source records, review alignment issues, and apply selected changes."""

    def __init__(
        self,
        organization_id,
        game_id,
        get_connection,
        parent=None,
        user_id=None,
        initial_batch_id=None,
    ):
        super().__init__(parent)
        self.organization_id = organization_id
        self.game_id = game_id
        self.get_connection = get_connection
        self.user_id = user_id
        self.batch_id = initial_batch_id
        self.source_intelligence_metadata = {}
        self.pdf_path = None
        self._import_thread = None
        self._import_worker = None
        self._review_thread = None
        self._review_worker = None
        self._archive_thread = None
        self._archive_worker = None

        self.setWindowTitle("Import and Reconcile Play-by-Play")
        self.setMinimumSize(1100, 700)
        self.resize(1450, 900)
        self._build_ui()
        if self.batch_id is not None:
            self.setWindowTitle("Review Staged Play-by-Play")
            for widget in (
                self.source_selector, self.url_input, self.clipboard_input,
                self.pdf_label, self.pdf_button, self.parse_button,
                self.cancel_import_button, self.extraction_report_label,
            ):
                widget.hide()
            try:
                with self.get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            SELECT source_metadata
                            FROM play_import_batches
                            WHERE id = %s AND organization_id = %s
                              AND game_id = %s
                            """,
                            (self.batch_id, self.organization_id, self.game_id),
                        )
                        batch_row = cursor.fetchone()
                if batch_row:
                    batch_metadata = batch_row[0] or {}
                    self.source_intelligence_metadata = (
                        batch_metadata.get("source_intelligence") or {}
                    )
            except Exception as error:
                QMessageBox.warning(
                    self, "Source Intelligence",
                    f"Could not load staged source-intelligence metadata.\\n\\n{error}",
                )
            field_review_count = len(
                self.source_intelligence_metadata.get("review_labels") or []
            )
            stat_review_count = len(
                (self.source_intelligence_metadata.get("stat_intelligence") or {}).get(
                    "review_labels"
                ) or []
            )
            self.review_intelligence_button.setEnabled(
                bool(field_review_count or stat_review_count)
            )
            self.batch_label.setText(f"Staged workbench import #{self.batch_id}")
            self.refresh_review()
            self.tabs.setCurrentWidget(self.review_tab)

    def _start_source_archive_maintenance(self):
        if self._archive_thread is not None and self._archive_thread.isRunning():
            return
        import_running = (
            self._import_thread is not None and self._import_thread.isRunning()
        )
        review_running = (
            self._review_thread is not None and self._review_thread.isRunning()
        )
        if import_running or review_running:
            QMessageBox.information(
                self, "PBP Work in Progress",
                "Wait for the current import or reconciliation review to finish "
                "before compacting older sources.",
            )
            return
        try:
            candidates = preview_legacy_source_document_compaction(
                self.get_connection, self.organization_id, limit=100,
            )
        except Exception as error:
            QMessageBox.critical(
                self, "Could Not Preview Compaction",
                f"No data was changed. The eligible import list could not be read.\n\n{error}",
            )
            return
        reclaim_only = not candidates
        if reclaim_only:
            selected_ids = []
            confirmation_title = "Retry Physical Storage Reclamation"
            confirmation_message = (
                "No eligible legacy import batches remain to compact. This will "
                "create and verify a fresh recovery backup, then recheck whether "
                "all remaining source-document fields are either absent or belong "
                "only to batches explicitly skipped because no recoverable source "
                "snapshot exists. Those skipped rows will remain untouched and "
                "will be retained by PostgreSQL. If the safety checks pass, the "
                "application will run VACUUM FULL on the affected tables. That "
                "step locks each entire table (including other organizations' "
                "rows), needs temporary free disk space, and may take several "
                "minutes. Do not run another app instance or database work during "
                "the rewrite. Continue?"
            )
        else:
            preview_dialog = _LegacyCompactionPreviewDialog(candidates, self)
            preview_dialog.exec()
            selected_text, accepted = QInputDialog.getText(
                self, "Select Import Batches",
                "Batch IDs to compact (comma or space separated):",
            )
            if not accepted:
                return
            try:
                selected_ids = sorted({
                    int(value) for value in selected_text.replace(",", " ").split()
                })
            except ValueError:
                QMessageBox.warning(
                    self, "Invalid Batch IDs",
                    "Enter positive numeric batch IDs separated by commas or spaces.",
                )
                return
            eligible_ids = {int(item["batch_id"]) for item in candidates}
            if not selected_ids or any(
                value <= 0 or value not in eligible_ids for value in selected_ids
            ):
                QMessageBox.warning(
                    self, "Invalid Batch Selection",
                    "Choose one or more IDs from the eligible-batch preview. No data was changed.",
                )
                return
            if len(selected_ids) > 25:
                QMessageBox.warning(
                    self, "Too Many Batches",
                    "Select no more than 25 batches at a time.",
                )
                return

            confirmation_title = "Confirm Source Compaction"
            confirmation_message = (
                "This operation first creates a fresh database backup and verifies "
                "that the backup can be read. Existing backups are never deleted.\n\n"
                "Only these selected batches will be compacted: "
                + ", ".join(str(value) for value in selected_ids)
                + ". Original source documents are archived and verified before "
                "duplicate event-level copies are removed. If this completes all "
                "eligible legacy batches, PostgreSQL will then run VACUUM FULL on "
                "the affected tables to reclaim disk space. That final step locks "
                "each entire table (including other organizations' rows), needs "
                "temporary free disk space, and may take several minutes. Do not "
                "run another app instance or database work during that step. "
                "Cancellation is checked between table rewrites. Continue?"
            )

        answer = QMessageBox.question(
            self,
            confirmation_title,
            confirmation_message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.archive_maintenance_button.setEnabled(False)
        self.cancel_archive_button.setEnabled(True)
        self.parse_button.setEnabled(False)
        self.archive_diagnostics.clear()
        self._append_archive_diagnostic(
            (
                "Physical storage reclamation retry requested (no batches to compact)."
                if reclaim_only else
                "Maintenance requested for batches: " + ", ".join(map(str, selected_ids))
            )
        )
        self.archive_status_label.setText(
            "Starting safe source compaction in the background..."
        )
        self._archive_thread = QThread(self)
        self._archive_worker = _SourceArchiveMaintenanceWorker(
            self.get_connection, self.organization_id, selected_ids
        )
        self._archive_worker.moveToThread(self._archive_thread)
        self._archive_thread.started.connect(self._archive_worker.run)
        self._archive_worker.progress.connect(self.archive_status_label.setText)
        self._archive_worker.diagnostic.connect(self._append_archive_diagnostic)
        self._archive_worker.completed.connect(
            self._source_archive_maintenance_completed
        )
        self._archive_worker.failed.connect(
            self._source_archive_maintenance_failed
        )
        self._archive_worker.completed.connect(self._archive_thread.quit)
        self._archive_worker.failed.connect(self._archive_thread.quit)
        self._archive_thread.finished.connect(self._source_archive_thread_finished)
        self._archive_thread.finished.connect(self._archive_worker.deleteLater)
        self._archive_thread.finished.connect(self._archive_thread.deleteLater)
        self._archive_thread.start()

    def _append_archive_diagnostic(self, message):
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        self.archive_diagnostics.append(f"[{timestamp}] {message}")

    def _copy_archive_diagnostics(self):
        from PySide6.QtWidgets import QApplication

        diagnostic_text = self.archive_diagnostics.toPlainText()
        if not diagnostic_text.strip():
            QMessageBox.information(
                self, "No Diagnostics Yet",
                "There are no compaction diagnostics to copy yet.",
            )
            return
        QApplication.clipboard().setText(diagnostic_text)
        self.archive_status_label.setText(
            "Complete compaction diagnostics copied to the clipboard."
        )

    def _cancel_source_archive_maintenance(self):
        if self._archive_thread is not None and self._archive_thread.isRunning():
            if self._archive_worker is not None:
                self._archive_worker.cancel_event.set()
            self._archive_thread.requestInterruption()
            self.archive_status_label.setText(
                "Cancellation requested; the active batch or table rewrite will finish safely before stopping."
            )

    def _source_archive_maintenance_completed(self, totals):
        self._append_archive_diagnostic(
            "FINAL SUMMARY: "
            f"batches={totals.get('batches_processed', 0)}; "
            f"records_compacted={totals.get('records_compacted', 0)}; "
            f"documents_archived={totals.get('documents_archived', 0)}; "
            f"original_bytes={totals.get('original_bytes', 0)}; "
            f"compressed_bytes={totals.get('compressed_bytes', 0)}; "
            f"batches_skipped_no_snapshot={totals.get('batches_skipped_no_source_document', 0)}; "
            f"preserved_skipped_source_records="
            f"{totals.get('storage_preserved_skipped_source_records', 0)}; "
            f"preserved_skipped_reconciliations="
            f"{totals.get('storage_preserved_skipped_reconciliations', 0)}; "
            f"preserved_skipped_actions="
            f"{totals.get('storage_preserved_skipped_actions', 0)}; "
            f"tables_rewritten={', '.join(totals.get('storage_tables_rewritten') or []) or 'none'}; "
            f"bytes_reclaimed={totals.get('storage_bytes_reclaimed', 0)}; "
            f"cancelled={bool(totals.get('cancelled'))}"
        )
        reclaimed_bytes = int(totals.get("storage_bytes_reclaimed") or 0)
        rewritten_tables = totals.get("storage_tables_rewritten") or []
        skipped_reason = str(
            totals.get("storage_reclamation_skipped_reason") or ""
        ).strip()
        summary = (
            f"Compacted {totals['records_compacted']:,} event records across "
            f"{totals['batches_processed']:,} imports. "
            f"Archived {totals['documents_archived']:,} source documents. "
            f"Skipped {totals.get('batches_skipped_no_source_document', 0):,} "
            "imports without a recoverable document snapshot; their evidence was left untouched."
        )
        if rewritten_tables:
            summary += (
                f" Rewrote {len(rewritten_tables)} PostgreSQL tables and "
                f"reclaimed approximately {reclaimed_bytes / (1024 ** 3):.2f} GB."
            )
        if skipped_reason:
            summary += " Physical storage reclamation stopped or was skipped: " + skipped_reason
        self.archive_status_label.setText(summary)
        if totals.get("cancelled"):
            QMessageBox.information(
                self, "Source Compaction Paused",
                "Completed batches and any completed table rewrites remain committed. "
                "Run compaction again to continue. " + (
                    f"Tables already rewritten: {', '.join(rewritten_tables)}."
                    if rewritten_tables else ""
                ),
            )
        elif skipped_reason:
            QMessageBox.warning(
                self, "Logical Compaction Complete — Storage Reclamation Skipped",
                "Legacy source payloads were compacted and original source snapshots "
                "remain archived. PostgreSQL did not rewrite its tables.\n\n"
                + skipped_reason,
            )
        else:
            QMessageBox.information(
                self, "Source Compaction Complete",
                "Legacy source payloads have been compacted. Original source snapshots "
                "remain available in the compressed archive. "
                + (
                    f"PostgreSQL reclaimed approximately {reclaimed_bytes / (1024 ** 3):.2f} GB "
                    f"across {len(rewritten_tables)} tables."
                    if rewritten_tables else
                    "No physical storage rewrite was necessary."
                ),
            )

    def _source_archive_maintenance_failed(self, message):
        self.archive_status_label.setText("Source compaction stopped because an error occurred.")
        self._append_archive_diagnostic("Worker reported a fatal maintenance error. Full details are shown below.")
        QMessageBox.critical(
            self, "Source Compaction Error",
            f"Completed batches remain committed and safe.\n\n{message}",
        )

    def _source_archive_thread_finished(self):
        self._archive_thread = None
        self._archive_worker = None
        self.archive_maintenance_button.setEnabled(True)
        self.cancel_archive_button.setEnabled(False)
        if self._import_thread is None or not self._import_thread.isRunning():
            self.parse_button.setEnabled(True)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Import website, clipboard, or PDF play-by-play. Original source "
            "documents are archived once; proposed changes are not applied until reviewed."
        ))

        archive_row = QHBoxLayout()
        self.archive_maintenance_button = QPushButton("Review / Compact Existing Imports")
        self.archive_maintenance_button.setToolTip(
            "Preview eligible legacy imports, choose exact batch IDs, archive and compact them, then reclaim PostgreSQL storage only when all eligible batches are complete."
        )
        self.archive_maintenance_button.clicked.connect(
            self._start_source_archive_maintenance
        )
        archive_row.addWidget(self.archive_maintenance_button)
        self.cancel_archive_button = QPushButton("Cancel Maintenance")
        self.cancel_archive_button.setEnabled(False)
        self.cancel_archive_button.clicked.connect(
            self._cancel_source_archive_maintenance
        )
        archive_row.addWidget(self.cancel_archive_button)
        self.archive_status_label = QLabel(
            "Existing imports have not been compacted yet."
        )
        archive_row.addWidget(self.archive_status_label, 1)
        layout.addLayout(archive_row)
        diagnostics_row = QHBoxLayout()
        self.archive_diagnostics = QTextEdit()
        self.archive_diagnostics.setReadOnly(True)
        self.archive_diagnostics.setMaximumHeight(170)
        self.archive_diagnostics.setPlaceholderText(
            "Compaction diagnostics will appear here, including each phase, "
            "batch progress, database errors, and full Python traceback."
        )
        diagnostics_row.addWidget(self.archive_diagnostics, 1)
        diagnostics_actions = QVBoxLayout()
        copy_diagnostics_button = QPushButton("Copy Diagnostics")
        copy_diagnostics_button.setToolTip(
            "Copy the complete timestamped compaction log, including any traceback."
        )
        copy_diagnostics_button.clicked.connect(self._copy_archive_diagnostics)
        diagnostics_actions.addWidget(copy_diagnostics_button)
        select_diagnostics_button = QPushButton("Select All")
        select_diagnostics_button.setToolTip(
            "Select all diagnostic text so you can copy only the portion you need."
        )
        select_diagnostics_button.clicked.connect(
            self.archive_diagnostics.selectAll
        )
        diagnostics_actions.addWidget(select_diagnostics_button)
        diagnostics_actions.addStretch()
        diagnostics_row.addLayout(diagnostics_actions)
        layout.addLayout(diagnostics_row)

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
            "Paste play-by-play rows or copied source content here..."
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
        self.cancel_import_button = QPushButton("Cancel Extraction")
        self.cancel_import_button.setEnabled(False)
        self.cancel_import_button.clicked.connect(self._cancel_import)
        action_row.addWidget(self.cancel_import_button)
        self.batch_label = QLabel("No import staged")
        action_row.addWidget(self.batch_label, 1)
        self.review_intelligence_button = QPushButton("Review Source Intelligence")
        self.review_intelligence_button.setEnabled(False)
        self.review_intelligence_button.clicked.connect(
            self._review_source_intelligence
        )
        action_row.addWidget(self.review_intelligence_button)
        layout.addLayout(action_row)
        self.extraction_report_label = QLabel(
            "Extraction diagnostics will appear after a source is staged."
        )
        self.extraction_report_label.setWordWrap(True)
        self.extraction_report_label.setMaximumHeight(72)
        layout.addWidget(self.extraction_report_label)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        layout.addWidget(self.tabs, 1)

        self.review_tab = QWidget()
        review_layout = QVBoxLayout(self.review_tab)
        self.table = QTableWidget(0, 19)
        self.table.setHorizontalHeaderLabels([
            "Source #", "Event", "Qtr", "Clock", "Down", "To Go", "Ball Spot",
            "Play Type", "Possession", "Ball Carrier", "Passer", "Receiver",
            "Tacklers", "Yards", "Outcome", "Proposed Action", "Issue",
            "Existing Play", "Decision",
        ])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._show_selected_detail)
        review_layout.addWidget(self.table, 1)

        self.detail_preview = QTextEdit()
        self.detail_preview.setReadOnly(True)
        self.detail_preview.setMaximumHeight(160)
        self.detail_preview.setPlaceholderText(
            "Select a reconciliation row to inspect structured before/after fields and player identity resolutions."
        )
        review_layout.addWidget(self.detail_preview)
        self.apply_participants_check = QCheckBox(
            "Apply matched player roles and stat credits when accepting events"
        )
        self.apply_participants_check.setChecked(True)
        review_layout.addWidget(self.apply_participants_check)
        self.overwrite_check = QCheckBox(
            "Allow corrected imports to replace already populated play fields"
        )
        self.overwrite_check.setChecked(False)
        review_layout.addWidget(self.overwrite_check)

        review_row = QHBoxLayout()
        self.accept_button = QPushButton("Accept Selected")
        self.reject_button = QPushButton("Reject Selected")
        self.correct_button = QPushButton("Correct Selected")
        self.refresh_button = QPushButton("Refresh Review")
        self.resolve_player_button = QPushButton("Resolve / Create Missing Player")
        self.correct_participant_role_button = QPushButton("Correct Participant Role")
        self.accept_button.clicked.connect(lambda: self._apply_selected("accepted"))
        self.reject_button.clicked.connect(lambda: self._apply_selected("rejected"))
        self.correct_button.clicked.connect(self._correct_selected)
        self.refresh_button.clicked.connect(self.refresh_review)
        self.resolve_player_button.clicked.connect(self._resolve_selected_player)
        self.correct_participant_role_button.clicked.connect(
            self._correct_selected_participant_role
        )
        for button in (
            self.accept_button, self.reject_button, self.correct_button,
            self.refresh_button, self.resolve_player_button,
            self.correct_participant_role_button,
        ):
            review_row.addWidget(button)
        review_layout.addLayout(review_row)
        self.tabs.addTab(self.review_tab, "Plays & Events")

        self.statistics_tab = QWidget()
        statistics_layout = QVBoxLayout(self.statistics_tab)
        statistics_layout.addWidget(QLabel(
            "Source-reported team and player statistics are reference observations. "
            "They remain separate from calculated values and coach-owned statistics."
        ))
        self.stat_observation_table = QTableWidget(0, 7)
        self.stat_observation_table.setHorizontalHeaderLabels([
            "Scope", "Player / Team", "Source Statistic", "Observed Value",
            "Mapped Statistic", "Identity", "Review",
        ])
        self.stat_observation_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.stat_observation_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.stat_observation_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.stat_observation_table.setAlternatingRowColors(True)
        self.stat_observation_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.stat_observation_table.horizontalHeader().setStretchLastSection(True)
        self.stat_observation_table.itemSelectionChanged.connect(self._show_selected_stat_detail)
        statistics_layout.addWidget(self.stat_observation_table, 1)
        self.stat_detail_preview = QTextEdit()
        self.stat_detail_preview.setReadOnly(True)
        self.stat_detail_preview.setMaximumHeight(150)
        self.stat_detail_preview.setPlaceholderText("Select a source statistic to inspect its original table row and mapping evidence.")
        statistics_layout.addWidget(self.stat_detail_preview)

        source_stat_review_row = QHBoxLayout()
        self.resolve_source_stat_button = QPushButton("Resolve Source Stat Identity")
        self.resolve_source_stat_button.clicked.connect(self._resolve_selected_source_stat_identity)
        self.accept_source_stats_button = QPushButton("Accept Selected Statistics")
        self.accept_source_stats_button.clicked.connect(lambda: self._apply_selected_source_stats("accepted"))
        self.reject_source_stats_button = QPushButton("Reject Selected Statistics")
        self.reject_source_stats_button.clicked.connect(lambda: self._apply_selected_source_stats("rejected"))
        source_stat_review_row.addWidget(self.resolve_source_stat_button)
        source_stat_review_row.addWidget(self.accept_source_stats_button)
        source_stat_review_row.addWidget(self.reject_source_stats_button)
        source_stat_review_row.addStretch()
        statistics_layout.addLayout(source_stat_review_row)
        self.tabs.addTab(self.statistics_tab, "Statistics")

        self.evidence_tab = QWidget()
        evidence_layout = QVBoxLayout(self.evidence_tab)
        evidence_note = QLabel(
            "Original provider wording and page payloads are preserved here for verification. "
            "They are evidence, not the primary play or statistics interface."
        )
        evidence_note.setWordWrap(True)
        evidence_layout.addWidget(evidence_note)
        self.source_evidence_preview = QTextEdit()
        self.source_evidence_preview.setReadOnly(True)
        self.source_evidence_preview.setPlaceholderText("Select a reconciliation row to load its original source text and page evidence.")
        evidence_layout.addWidget(self.source_evidence_preview, 1)
        self.tabs.addTab(self.evidence_tab, "Source Evidence")

        footer = QHBoxLayout()
        self.status_label = QLabel("Ready.")
        footer.addWidget(self.status_label, 1)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.accept)
        footer.addWidget(self.close_button)
        layout.addLayout(footer)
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

    def _parse_and_stage(self):
        if (
            (self._import_thread is not None and self._import_thread.isRunning())
            or (self._review_thread is not None and self._review_thread.isRunning())
        ):
            return
        source_type = self.source_selector.currentData()
        if source_type == "website":
            source_value = self.url_input.text().strip()
            if not source_value:
                QMessageBox.warning(self, "Website Required", "Enter a play-by-play URL.")
                return
        elif source_type == "clipboard":
            source_value = self.clipboard_input.toPlainText()
            if not source_value.strip():
                QMessageBox.warning(self, "Clipboard Required", "Paste play-by-play text first.")
                return
        else:
            source_value = self.pdf_path
            if not source_value:
                QMessageBox.warning(self, "PDF Required", "Choose a PDF file first.")
                return

        self.parse_button.setEnabled(False)
        self.cancel_import_button.setEnabled(True)
        self.source_selector.setEnabled(False)
        self.url_input.setEnabled(False)
        self.clipboard_input.setEnabled(False)
        self.pdf_button.setEnabled(False)
        self.close_button.setEnabled(False)
        self.status_label.setText("Preparing import worker...")

        self._import_thread = QThread(self)
        self._import_worker = _PlayByPlayImportWorker(
            source_type,
            source_value,
            self.get_connection,
            self.organization_id,
            self.game_id,
            self.user_id,
        )
        self._import_worker.moveToThread(self._import_thread)
        self._import_thread.started.connect(self._import_worker.run)
        self._import_worker.progress.connect(self.status_label.setText)
        self._import_worker.completed.connect(self._on_import_completed)
        self._import_worker.failed.connect(self._on_import_failed)
        self._import_worker.cancelled.connect(self._on_import_cancelled)
        self._import_worker.completed.connect(self._import_thread.quit)
        self._import_worker.failed.connect(self._import_thread.quit)
        self._import_worker.cancelled.connect(self._import_thread.quit)
        self._import_worker.completed.connect(self._import_worker.deleteLater)
        self._import_worker.failed.connect(self._import_worker.deleteLater)
        self._import_worker.cancelled.connect(self._import_worker.deleteLater)
        self._import_thread.finished.connect(self._on_import_thread_finished)
        self._import_thread.start()

    def _cancel_import(self):
        if self._import_thread is None or not self._import_thread.isRunning():
            return
        self.cancel_import_button.setEnabled(False)
        self.status_label.setText(
            "Cancellation requested. The current extraction step will finish "
            "before database staging is started."
        )
        self._import_thread.requestInterruption()

    def _on_import_completed(self, batch_id, record_count, metadata):
        self.batch_id = batch_id
        self.source_intelligence_metadata = (
            metadata.get("source_intelligence") or {}
        )
        field_review_count = len(
            self.source_intelligence_metadata.get("review_labels") or []
        )
        stat_review_count = len(
            (self.source_intelligence_metadata.get("stat_intelligence") or {}).get(
                "review_labels"
            ) or []
        )
        self.review_intelligence_button.setEnabled(
            bool(field_review_count or stat_review_count)
        )
        detected_names = metadata.get("detected_team_names") or []
        team_summary = (
            "Teams detected: " + " / ".join(detected_names)
            if detected_names
            else "No explicit game-team aliases detected in source text."
        )
        unresolved_team_names = metadata.get("unresolved_team_references") or []
        unresolved_summary = (
            " Unresolved team labels: " + " / ".join(unresolved_team_names)
            + ". Add or correct team aliases in Team Management."
            if unresolved_team_names else ""
        )
        warnings = metadata.get("extraction_warnings") or []
        warning_summary = (
            " Extraction warning: " + " ".join(warnings)
            if warnings else ""
        )
        workbench_review = (
            self.source_intelligence_metadata.get("workbench_review") or {}
        )
        readiness_summary = ""
        if workbench_review:
            readiness_summary = (
                f" Workbench readiness: {workbench_review.get('status', 'unknown')}; "
                "coach approval required; automatic approval disabled."
            )
            readiness_warnings = list(
                workbench_review.get("blocking_issues") or []
            ) + list(workbench_review.get("warnings") or [])
            if readiness_warnings:
                readiness_summary += " Review notes: " + " ".join(readiness_warnings[:4])
        performance = (
            self.source_intelligence_metadata.get("workbench_performance") or {}
        )
        performance_summary = ""
        if performance:
            performance_summary = (
                f" Workbench performance: {performance.get('record_count', 0)} "
                f"records / {performance.get('normalized_event_count', 0)} events; "
                f"normalization {performance.get('normalization_seconds', 'n/a')}s; "
                f"intelligence {performance.get('intelligence_seconds', 'n/a')}s; "
                f"render {performance.get('preview_render_seconds', 'n/a')}s."
            )
        coverage = metadata.get("extraction_coverage") or {}
        if coverage.get("page_count") is not None:
            coverage_summary = (
                f" PDF pages readable: {coverage.get('readable_page_count', 0)}"
                f"/{coverage.get('page_count')}; pages with play rows: "
                f"{len(coverage.get('pages_with_play_rows') or [])}; OCR pages: "
                f"{len(coverage.get('ocr_pages') or [])}."
            )
        elif coverage.get("tables_discovered") is not None:
            provider_label = (
                coverage.get("provider_label")
                or coverage.get("provider_family")
                or "Unknown provider"
            )
            extraction_mode = (
                coverage.get("source_extraction_mode")
                or coverage.get("extraction_mode")
                or "unreported extraction mode"
            )
            coverage_summary = (
                f" Website extraction: {provider_label} via {extraction_mode}; "
                f"tables recognized {coverage.get('tables_recognized', 0)}"
                f"/{coverage.get('tables_discovered', 0)}; "
                f"PBP tables {coverage.get('pbp_tables_recognized', 0)}; "
                f"PBP rows {coverage.get('pbp_rows_extracted', 0)}; "
                f"non-play sections {coverage.get('non_play_sections_extracted', 0)}; "
                f"unclassified tables {coverage.get('unclassified_table_count', 0)}."
            )
            coverage_summary += (
                f" Recognized PBP rows: "
                f"{'complete' if coverage.get('record_coverage_complete') else 'partial'}; "
                f"full-page coverage: "
                f"{'complete' if coverage.get('page_section_coverage_complete') else 'partial'}."
            )
            if coverage.get("frame_url"):
                coverage_summary += (
                    f" Source frame: {coverage.get('frame_kind') or 'embedded'} "
                    f"{coverage.get('frame_url')}."
                )
            elif coverage.get("source_frames"):
                frame_summaries = [
                    f"{item.get('kind') or 'source'}: {item.get('url')}"
                    for item in coverage.get("source_frames")[:3]
                    if item.get("url")
                ]
                if frame_summaries:
                    coverage_summary += " Sources: " + "; ".join(frame_summaries) + "."
        elif coverage.get("source_line_count") is not None:
            coverage_summary = (
                f" Source lines covered: {coverage.get('covered_line_count', 0)}"
                f"/{coverage.get('source_line_count')}; record classification: "
                f"{'complete' if coverage.get('record_coverage_complete') else 'partial'}."
            )
        else:
            coverage_summary = ""
        self.batch_label.setText(
            f"Import #{batch_id} — {record_count} source records staged."
        )
        self.extraction_report_label.setText(
            f"{team_summary}{unresolved_summary}{coverage_summary}{warning_summary}"
            f"{readiness_summary}{performance_summary}"
        )
        self.refresh_review()
        self.tabs.setCurrentWidget(self.review_tab)
        self.status_label.setText("Extraction and staging completed.")

    def _review_source_intelligence(self):
        field_review_count = len(
            self.source_intelligence_metadata.get("review_labels") or []
        )
        stat_review_count = len(
            (self.source_intelligence_metadata.get("stat_intelligence") or {}).get(
                "review_labels"
            ) or []
        )
        if not (field_review_count or stat_review_count):
            QMessageBox.information(
                self, "No Source Intelligence",
                "This import has no unresolved source-field or statistic labels. "
                "Workbench readiness and performance remain available in the staged source metadata.",
            )
            return
        dialog = PbpIntelligenceReviewDialog(
            self.source_intelligence_metadata,
            self.organization_id,
            connection_factory=self.get_connection,
            batch_id=self.batch_id,
            reviewer_user_id=self.user_id,
            parent=self,
        )
        dialog.exec()
        self.refresh_review()

    def _on_import_failed(self, message):
        self.status_label.setText("Import failed; no review batch was completed.")
        QMessageBox.critical(
            self, "Play-by-Play Import Error",
            f"Could not stage this source.\n\n{message}",
        )

    def _on_import_cancelled(self):
        self.status_label.setText(
            "Import cancelled before database staging. No import batch was created."
        )

    def _on_import_thread_finished(self):
        self.parse_button.setEnabled(True)
        self.cancel_import_button.setEnabled(False)
        self.source_selector.setEnabled(True)
        self.url_input.setEnabled(True)
        self.clipboard_input.setEnabled(True)
        self.pdf_button.setEnabled(True)
        self.close_button.setEnabled(True)
        self._import_worker = None
        thread = self._import_thread
        self._import_thread = None
        if thread is not None:
            thread.deleteLater()

    def closeEvent(self, event):
        import_running = (
            self._import_thread is not None and self._import_thread.isRunning()
        )
        review_running = (
            self._review_thread is not None and self._review_thread.isRunning()
        )
        archive_running = (
            self._archive_thread is not None and self._archive_thread.isRunning()
        )
        if import_running or review_running or archive_running:
            if import_running:
                self._cancel_import()
            if review_running:
                self._review_thread.requestInterruption()
                self.status_label.setText(
                    "Stopping after the current review decision finishes..."
                )
            if archive_running:
                self._cancel_source_archive_maintenance()
            event.ignore()
            return
        event.accept()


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
                            r.source_record_id,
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

            source_record_ids = sorted({row[1] for row in rows if row[1] is not None})
            participant_map = {}
            if source_record_ids:
                with self.get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            SELECT source_record_id, source_player_name, role_guess
                            FROM play_import_participant_candidates
                            WHERE organization_id = %s
                              AND source_record_id = ANY(%s)
                            ORDER BY id
                            """,
                            (self.organization_id, source_record_ids),
                        )
                        for source_record_id, player_name, role_guess in cursor.fetchall():
                            if not player_name or not role_guess:
                                continue
                            role_key = str(role_guess).casefold()
                            role_key = {"rusher": "ball_carrier"}.get(role_key, role_key)
                            role_bucket = participant_map.setdefault(source_record_id, {}).setdefault(role_key, [])
                            if player_name not in role_bucket:
                                role_bucket.append(player_name)

            self.table.setRowCount(len(rows))
            pending = 0
            for row_index, row in enumerate(rows):
                (
                    reconciliation_id, source_record_id, source_sequence, event_type,
                    source_text, action, issue, existing_play_id,
                    decision, proposed_payload,
                ) = row
                if decision == "pending":
                    pending += 1
                if isinstance(proposed_payload, str):
                    try:
                        proposed_payload = json.loads(proposed_payload)
                    except (TypeError, ValueError):
                        proposed_payload = {}
                proposed_payload = proposed_payload or {}
                participant_roles = participant_map.get(source_record_id, {})
                values = [
                    str(source_sequence or "—"),
                    str(event_type or "missing source"),
                    str(proposed_payload.get("quarter") or "—"),
                    str(proposed_payload.get("clock") or proposed_payload.get("game_time") or "—"),
                    str(proposed_payload.get("down") or "—"),
                    str(proposed_payload.get("distance") or "—"),
                    str(proposed_payload.get("yardline") or "—"),
                    str(proposed_payload.get("play_type") or proposed_payload.get("rpn") or "—"),
                    str(proposed_payload.get("possession_team_name") or "—"),
                    "; ".join(participant_roles.get("ball_carrier", [])),
                    "; ".join(participant_roles.get("passer", [])),
                    "; ".join(participant_roles.get("receiver", [])),
                    "; ".join(participant_roles.get("tackler", []) + participant_roles.get("assisted_tackler", [])),
                    str(proposed_payload.get("yards_gained") if proposed_payload.get("yards_gained") is not None else "—"),
                    str(proposed_payload.get("result") or "—"),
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

            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            id, stat_scope,
                            COALESCE(source_player_name, source_team_label, 'Unresolved'),
                            source_stat_label, raw_value, stat_code,
                            identity_status, mapping_status, review_status
                        FROM play_import_stat_observations
                        WHERE organization_id = %s AND import_batch_id = %s
                        ORDER BY source_table_index, source_row_index, id
                        """,
                        (self.organization_id, self.batch_id),
                    )
                    stat_rows = cursor.fetchall()
            self.stat_observation_table.setRowCount(len(stat_rows))
            pending_stats = 0
            for row_index, stat_row in enumerate(stat_rows):
                (
                    observation_id, scope, identity, source_label, raw_value,
                    stat_code, identity_status, mapping_status, review_status,
                ) = stat_row
                if review_status == "pending":
                    pending_stats += 1
                values = [
                    str(scope), str(identity), str(source_label), str(raw_value),
                    str(stat_code or "Unmapped"), str(identity_status),
                    str(review_status),
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, observation_id)
                    self.stat_observation_table.setItem(row_index, column, item)

            self.batch_label.setText(
                f"Import #{self.batch_id} — {len(rows)} play reviews; "
                f"{pending} pending; {len(stat_rows)} source-stat values "
                f"({pending_stats} pending)"
            )
            self.status_label.setText("Review loaded.")
        except Exception as error:
            QMessageBox.critical(
                self, "Review Error",
                f"Could not load reconciliation items.\n\n{error}",
            )

    def _selected_source_stat_ids(self):
        selection = self.stat_observation_table.selectionModel().selectedRows()
        observation_ids = []
        for selected in selection:
            item = self.stat_observation_table.item(selected.row(), 0)
            if item is None:
                continue
            observation_id = item.data(Qt.ItemDataRole.UserRole)
            if observation_id is not None:
                observation_ids.append(int(observation_id))
        return observation_ids

    def _show_selected_stat_detail(self):
        observation_ids = self._selected_source_stat_ids()
        if len(observation_ids) != 1:
            self.stat_detail_preview.clear()
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            o.source_section_type, o.stat_group, o.stat_scope,
                            o.source_team_label, o.team_id, o.source_player_name,
                            o.source_jersey_number, o.source_stat_label,
                            o.stat_code, o.raw_value, o.numeric_value,
                            o.identity_status, o.mapping_status, o.review_status,
                            o.source_row_payload, o.source_locator, o.notes,
                            s.title, s.headers, s.rows,
                            o.import_batch_id
                        FROM play_import_stat_observations o
                        LEFT JOIN play_import_source_sections s
                          ON s.id = o.source_section_id
                         AND s.organization_id = o.organization_id
                        WHERE o.id = %s AND o.organization_id = %s
                        """,
                        (observation_ids[0], self.organization_id),
                    )
                    row = cursor.fetchone()
            if row is None:
                self.stat_detail_preview.clear()
                return
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT source_metadata
                        FROM play_import_batches
                        WHERE id = %s AND organization_id = %s
                        """,
                        (row[20], self.organization_id),
                    )
                    batch_row = cursor.fetchone()
            batch_metadata = batch_row[0] if batch_row else {}
            if isinstance(batch_metadata, str):
                try:
                    batch_metadata = json.loads(batch_metadata)
                except (TypeError, ValueError):
                    batch_metadata = {}
            if not isinstance(batch_metadata, dict):
                batch_metadata = {}
            raw_review_history = batch_metadata.get("review_history")
            matching_review_history = []
            if isinstance(raw_review_history, list):
                for history_item in raw_review_history:
                    if not isinstance(history_item, dict):
                        continue
                    after_payload = history_item.get("after_payload")
                    if not isinstance(after_payload, dict):
                        after_payload = {}
                    mapped_ids = after_payload.get("mapped_observation_ids") or []
                    if (
                        history_item.get("item_id") == observation_ids[0]
                        or (
                            isinstance(mapped_ids, list)
                            and observation_ids[0] in mapped_ids
                        )
                    ):
                        matching_review_history.append(history_item)
            detail = {
                "section_type": row[0], "stat_group": row[1],
                "scope": row[2], "source_team": row[3], "team_id": row[4],
                "source_player": row[5], "source_jersey": row[6],
                "source_stat_label": row[7], "mapped_stat_code": row[8],
                "raw_value": row[9], "numeric_value": row[10],
                "identity_status": row[11], "mapping_status": row[12],
                "review_status": row[13], "source_row": row[14],
                "source_locator": row[15], "notes": row[16],
                "section_title": row[17], "section_headers": row[18],
                "section_rows": row[19],
                "review_history": matching_review_history,
            }
            self.stat_detail_preview.setPlainText(
                json.dumps(detail, indent=2, ensure_ascii=False, default=str)
            )
        except Exception as error:
            self.stat_detail_preview.setPlainText(
                f"Could not load source-stat details: {error}"
            )

    def _resolve_selected_source_stat_identity(self):
        observation_ids = self._selected_source_stat_ids()
        if len(observation_ids) != 1:
            QMessageBox.information(
                self, "Select One Source Statistic",
                "Select exactly one source-stat row to resolve.",
            )
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT o.game_id, o.stat_scope, o.source_player_name,
                               o.source_jersey_number, o.team_id,
                               t.name
                        FROM play_import_stat_observations o
                        LEFT JOIN teams t
                          ON t.id = o.team_id
                         AND t.organization_id = o.organization_id
                        WHERE o.id = %s AND o.organization_id = %s
                        """,
                        (observation_ids[0], self.organization_id),
                    )
                    observation = cursor.fetchone()
                    if observation is None:
                        raise ValueError("Source-stat observation was not found.")
                    game_id, scope, player_name, jersey, current_team_id, current_team_name = observation
                    cursor.execute(
                        """
                        SELECT t.id, t.name
                        FROM games g
                        JOIN teams t
                          ON t.organization_id = g.organization_id
                         AND t.id IN (g.home_team_id, g.away_team_id)
                        WHERE g.organization_id = %s AND g.id = %s
                        ORDER BY t.name
                        """,
                        (self.organization_id, game_id),
                    )
                    teams = cursor.fetchall()
            if not teams:
                raise ValueError("This game has no assigned home/away teams.")
            labels = [item[1] for item in teams]
            default_index = next(
                (index for index, item in enumerate(teams)
                 if item[0] == current_team_id),
                0,
            )
            selected_name, accepted = QInputDialog.getItem(
                self, "Resolve Source Statistic",
                (
                    f"Choose the team for {player_name or 'this team statistic'}"
                    + (f" (#{jersey})" if jersey else "") + ":"
                ),
                labels, default_index, False,
            )
            if not accepted:
                return
            team_id = next(item[0] for item in teams if item[1] == selected_name)
            result = resolve_source_stat_observation_identity(
                self.get_connection, self.organization_id,
                observation_ids[0], team_id, reviewer_user_id=self.user_id,
            )
            message = "Source-stat identity resolved."
            if result.get("created_new_identity"):
                message += (
                    " A player record was created and flagged for identity verification."
                )
            self.status_label.setText(message)
            self.refresh_review()
        except Exception as error:
            QMessageBox.warning(self, "Could Not Resolve Source Statistic", str(error))

    def _apply_selected_source_stats(self, decision):
        observation_ids = self._selected_source_stat_ids()
        if not observation_ids:
            QMessageBox.information(
                self, "No Source Statistics Selected",
                "Select one or more source-stat rows first.",
            )
            return
        applied = 0
        errors = []
        for observation_id in observation_ids:
            try:
                apply_source_stat_observation_decision(
                    self.get_connection,
                    self.organization_id,
                    observation_id,
                    decision,
                    reviewer_user_id=self.user_id,
                )
                applied += 1
            except Exception as error:
                errors.append(f"Observation #{observation_id}: {error}")
        self.refresh_review()
        summary = f"{applied} source-stat observation(s) {decision}."
        if errors:
            summary += "\n\nNot applied:\n" + "\n".join(errors[:12])
            QMessageBox.warning(self, "Source Statistics Review", summary)
        else:
            self.status_label.setText(summary)

    def _show_selected_detail(self):
        selected = self._selected_reconciliation_ids()
        if len(selected) != 1:
            self.detail_preview.clear()
            self.source_evidence_preview.clear()
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            r.conflict_type, r.decision_status,
                            r.before_payload, r.proposed_payload,
                            r.source_record_id, s.source_sequence,
                            s.source_text, s.normalized_event_type,
                            s.source_fingerprint, s.raw_payload,
                            b.source_type, b.source_reference, b.source_url,
                            b.source_file_name, b.created_at,
                            b.source_metadata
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
                self.source_evidence_preview.clear()
                return
            (
                conflict, decision, before, proposed, source_record_id,
                source_sequence, source_text, normalized_type, fingerprint,
                raw_payload, source_type, source_reference, source_url,
                source_file_name, imported_at, batch_source_metadata,
            ) = row
            if isinstance(batch_source_metadata, str):
                try:
                    batch_source_metadata = json.loads(batch_source_metadata)
                except (TypeError, ValueError):
                    batch_source_metadata = {}
            batch_source_metadata = batch_source_metadata or {}
            if not isinstance(batch_source_metadata, dict):
                batch_source_metadata = {}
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
                        SELECT source_jersey_number, source_player_name,
                               role_guess, side_of_ball, match_status,
                               confidence, player_id, team_id, notes
                        FROM play_import_participant_candidates
                        WHERE organization_id = %s
                          AND source_record_id = %s
                        ORDER BY id
                        """,
                        (self.organization_id, source_record_id),
                    )
                    current_candidates = cursor.fetchall()
            interpreted_event = dict(proposed or {})
            for key in (
                "description", "source_text", "source_record", "raw_payload",
                "source_html", "source_document_text", "source_page_text",
            ):
                interpreted_event.pop(key, None)
            review_detail = {
                "issue": conflict,
                "decision": decision,
                "existing_play": before or {},
                "interpreted_source_event": interpreted_event,
                "player_resolutions": [
                    {
                        "jersey": item[0], "player": item[1], "role": item[2],
                        "side": item[3], "match_status": item[4],
                        "confidence": float(item[5]), "player_id": item[6],
                        "team_id": item[7], "notes": item[8],
                    }
                    for item in current_candidates
                ],
            }
            raw_reconciliation_history = batch_source_metadata.get(
                "reconciliation_review_history"
            )
            reconciliation_history = [
                item for item in raw_reconciliation_history
                if isinstance(item, dict)
                and item.get("reconciliation_id") == selected[0]
            ] if isinstance(raw_reconciliation_history, list) else []
            raw_batch_history = batch_source_metadata.get("review_history")
            batch_review_history = [
                item for item in raw_batch_history if isinstance(item, dict)
            ] if isinstance(raw_batch_history, list) else []
            reconstructed_intelligence = batch_source_metadata.get(
                "game_source_document"
            )
            if not isinstance(reconstructed_intelligence, dict):
                reconstructed_intelligence = {}
            evidence_detail = {
                "source_type": source_type,
                "source_reference": source_reference,
                "source_url": source_url,
                "source_file_name": source_file_name,
                "imported_at": imported_at,
                "source_sequence": source_sequence,
                "normalized_event_type": normalized_type,
                "source_fingerprint": fingerprint,
                "original_source_text": source_text,
                "source_document_text_excerpt": str(
                    raw_payload.get("source_document_text")
                    or raw_payload.get("source_page_text") or ""
                )[:8000],
                "source_page_text_excerpt": str(
                    raw_payload.get("source_page_text") or ""
                )[:5000],
                "original_html_excerpt": str(
                    raw_payload.get("source_html")
                    or raw_payload.get("source_static_html")
                    or raw_payload.get("source_rendered_html") or ""
                )[:5000],
                "source_metadata": {
                    key: value for key, value in raw_payload.items()
                    if key not in {
                        "source_document_text", "source_page_text",
                        "source_html", "source_static_html", "source_rendered_html",
                    }
                },
                "reconstructed_game_intelligence": reconstructed_intelligence,
                "reconciliation_review_history": reconciliation_history,
                "other_batch_review_history": batch_review_history[-100:],
                "batch_review_history_total": len(batch_review_history),
            }
            self.detail_preview.setPlainText(
                json.dumps(review_detail, indent=2, ensure_ascii=False, default=str)
            )
            self.source_evidence_preview.setPlainText(
                json.dumps(evidence_detail, indent=2, ensure_ascii=False, default=str)
            )
        except Exception as error:
            self.detail_preview.setPlainText(f"Could not load review details: {error}")
            self.source_evidence_preview.clear()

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

    def _apply_selected(self, decision):
        selected = self._selected_reconciliation_ids()
        if not selected:
            QMessageBox.information(
                self, "Nothing Selected", "Select one or more review rows first."
            )
            return
        if (
            (self._import_thread is not None and self._import_thread.isRunning())
            or (self._review_thread is not None and self._review_thread.isRunning())
        ):
            return

        self.parse_button.setEnabled(False)
        self.source_selector.setEnabled(False)
        self.url_input.setEnabled(False)
        self.clipboard_input.setEnabled(False)
        self.pdf_button.setEnabled(False)
        self.accept_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        self.correct_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.resolve_player_button.setEnabled(False)
        self.correct_participant_role_button.setEnabled(False)
        self.close_button.setEnabled(False)

        self._review_thread = QThread(self)
        self._review_worker = _PlayByPlayReconciliationWorker(
            self.get_connection,
            self.organization_id,
            selected,
            decision,
            self.user_id,
            self.apply_participants_check.isChecked(),
        )
        self._review_worker.moveToThread(self._review_thread)
        self._review_thread.started.connect(self._review_worker.run)
        self._review_worker.progress.connect(self.status_label.setText)
        self._review_worker.completed.connect(self._on_reconciliation_completed)
        self._review_worker.completed.connect(self._review_thread.quit)
        self._review_worker.completed.connect(self._review_worker.deleteLater)
        self._review_thread.finished.connect(self._on_review_thread_finished)
        self._review_thread.start()

    def _on_reconciliation_completed(self, applied, errors):
        self.refresh_review()
        self.status_label.setText(
            f"{applied} item(s) applied; {len(errors)} need additional review."
        )
        if errors:
            QMessageBox.warning(
                self, "Some Items Need More Review",
                "\n\n".join(errors[:5]),
            )

    def _on_review_thread_finished(self):
        self.parse_button.setEnabled(True)
        self.source_selector.setEnabled(True)
        self.url_input.setEnabled(True)
        self.clipboard_input.setEnabled(True)
        self.pdf_button.setEnabled(True)
        self.accept_button.setEnabled(True)
        self.reject_button.setEnabled(True)
        self.correct_button.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.resolve_player_button.setEnabled(True)
        self.correct_participant_role_button.setEnabled(True)
        self.close_button.setEnabled(True)
        self._review_worker = None
        thread = self._review_thread
        self._review_thread = None
        if thread is not None:
            thread.deleteLater()


    def _correct_selected_participant_role(self):
        selected = self._selected_reconciliation_ids()
        if len(selected) != 1:
            QMessageBox.information(
                self, "Select One Event",
                "Select one play-by-play event before correcting a participant role.",
            )
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT source_record_id, decision_status
                        FROM play_import_reconciliations
                        WHERE id = %s AND organization_id = %s
                        """,
                        (selected[0], self.organization_id),
                    )
                    reconciliation = cursor.fetchone()
                    if reconciliation is None or reconciliation[0] is None:
                        raise ValueError("This review item has no source participant records.")
                    source_record_id, decision_status = reconciliation
                    if decision_status != "pending":
                        raise ValueError(
                            "Participant roles can only be corrected before the play is accepted or rejected."
                        )
                    cursor.execute(
                        """
                        SELECT id, source_jersey_number, source_player_name,
                               role_guess, side_of_ball, match_status
                        FROM play_import_participant_candidates
                        WHERE organization_id = %s
                          AND source_record_id = %s
                          AND match_status <> 'rejected'
                        ORDER BY id
                        """,
                        (self.organization_id, source_record_id),
                    )
                    candidates = cursor.fetchall()
            if not candidates:
                QMessageBox.information(
                    self, "No Participant Candidates",
                    "No correctable participant candidates were extracted for this play.",
                )
                return
            labels = [
                f"#{row[1] or '?'} {row[2] or '[name not supplied]'} — "
                f"{row[3] or 'unclassified'} ({row[5]})"
                for row in candidates
            ]
            candidate_label, accepted = QInputDialog.getItem(
                self, "Select Participant",
                "Choose the participant whose action role needs correction:",
                labels, 0, False,
            )
            if not accepted:
                return
            candidate = candidates[labels.index(candidate_label)]
            options = participant_role_options()
            role_labels = [label for label, _code in options]
            current_index = next(
                (index for index, (_label, code) in enumerate(options)
                 if code == candidate[3]),
                0,
            )
            role_label, accepted = QInputDialog.getItem(
                self, "Correct Participant Role",
                f"Select the correct football action role for {candidate[2]}:",
                role_labels, current_index, False,
            )
            if not accepted:
                return
            role_code = options[role_labels.index(role_label)][1]
            result = correct_participant_candidate_role(
                self.get_connection,
                self.organization_id,
                candidate[0],
                role_code,
                reviewer_user_id=self.user_id,
            )
            self.refresh_review()
            self._show_selected_detail()
            if result["changed"]:
                self.status_label.setText(
                    f"Participant role corrected: {result['previous_role']} → {result['role']}. "
                    "No coach-owned statistics were changed."
                )
            else:
                self.status_label.setText("The participant already has that role.")
        except Exception as error:
            QMessageBox.warning(
                self, "Participant Role Correction",
                f"Could not correct this participant role.\n\n{error}",
            )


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
                    f"Could not parse the separate play rows.\n\n{error}",
                )
                return
            if len(corrected_event) < 2:
                QMessageBox.warning(
                    self, "More Plays Required",
                    "Enter at least two separate play descriptions, one per line.",
                )
                return
        else:
            correction_dialog = QDialog(self)
            correction_dialog.setWindowTitle("Correct Structured Play Fields")
            correction_dialog.setMinimumWidth(480)
            correction_layout = QVBoxLayout(correction_dialog)
            correction_layout.addWidget(QLabel(
                "Correct the interpreted football fields below. The original provider wording "
                "is preserved separately and is not edited here."
            ))
            correction_form = QFormLayout()
            editors = {}
            for field, label in (
                ("quarter", "Quarter"), ("clock", "Game Clock"),
                ("down", "Down"), ("distance", "To Go"),
                ("yardline", "Ball Spot"), ("play_type", "Play Type"),
                ("yards_gained", "Yards Gained"), ("result", "Outcome"),
            ):
                editor = QLineEdit(str(payload.get(field) or ""))
                editors[field] = editor
                correction_form.addRow(label, editor)
            event_type_editor = QComboBox()
            event_type_editor.addItems(sorted(EVENT_TYPES))
            event_type_editor.setCurrentText(payload.get("event_type") or "unknown")
            correction_form.addRow("Event Classification", event_type_editor)
            correction_layout.addLayout(correction_form)
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok
                | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.accepted.connect(correction_dialog.accept)
            buttons.rejected.connect(correction_dialog.reject)
            correction_layout.addWidget(buttons)
            if correction_dialog.exec() != QDialog.DialogCode.Accepted:
                return
            corrections = {}
            try:
                for field, editor in editors.items():
                    value = editor.text().strip()
                    if field in {"quarter", "down", "distance", "yards_gained"}:
                        corrections[field] = int(value) if value else None
                    else:
                        corrections[field] = value or None
            except ValueError:
                QMessageBox.warning(
                    self, "Invalid Structured Correction",
                    "Quarter, down, distance, and yards gained must be whole numbers or blank.",
                )
                return
            corrections["event_type"] = event_type_editor.currentText()
            corrected_event = normalize_event({
                **payload,
                **corrections,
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
                f"This item still needs a valid correction.\n\n{error}",
            )