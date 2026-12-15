"""Standalone, database-free PBP data-preparation and review workbench.

Run with: python src/play_by_play_standalone.py

The workbench preserves source evidence, structures extracted football data,
and supports pre-import review. It never writes to Football Model directly;
an authenticated host application must explicitly stage the reviewed payload
through the shared import and reconciliation workflow.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from copy import deepcopy
from collections import Counter
from pathlib import Path

from error_reporting import error_log_path, install_exception_reporting, record_exception, show_exception_dialog

from PySide6.QtCore import QObject, QThread, Signal, Qt
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QMainWindow, QMessageBox, QPushButton, QFormLayout,
    QStackedWidget, QScrollArea, QTabWidget, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout,
    QWidget, QHeaderView,
)

from play_by_play_core import EVENT_TYPES, normalize_event
from play_by_play_import import (
    parse_source, _event_payload, _extract_action_sequence, _name_matches,
    _load_game_participants, _load_game_team_context, stage_reviewed_pbp_preview,
    _HEADER_ALIASES, _header_key, build_reconciliation_plan,
    normalize_import_event_records,
)
from play_by_play_intelligence import (interpret_pbp_source_fields, interpret_pbp_source_stats)
from football_play_language import interpret_football_language
from game_source_reconstruction import (
    apply_source_intelligence_coverage,
    build_game_source_document,
)


def _build_source_field_audit(records):
    """Account for every discovered source column and where its value remains.

    A source field is never called mapped merely because its raw value survived.
    Canonical PBP aliases are marked mapped; other known-section columns are
    identified as structured-but-unmapped; unknown tables/columns stay visible
    as unresolved evidence for future adapter work.
    """
    fields = {}

    def observe(label, section_type, table_index=None, value=None):
        label = str(label or "").strip()
        if not label:
            return
        key = (table_index, section_type or "unknown", label.casefold())
        item = fields.setdefault(key, {
            "source_label": label,
            "section_type": section_type or "unknown",
            "source_table_index": table_index,
            "observed_value_count": 0,
            "sampled_value_count": 0,
            "sample_values": [],
        })
        if value is not None and str(value).strip():
            item["observed_value_count"] += 1
            sample = str(value).strip()[:180]
            if sample not in item["sample_values"] and len(item["sample_values"]) < 4:
                item["sample_values"].append(sample)
            item["sampled_value_count"] = len(item["sample_values"])

    for record in records or []:
        for evidence in record.get("source_field_evidence") or []:
            observe(
                evidence.get("source_label"), "play_by_play",
                evidence.get("source_table_index", record.get("source_table_index")),
            )
            key = (
                evidence.get("source_table_index", record.get("source_table_index")), "play_by_play",
                str(evidence.get("source_label") or "").strip().casefold(),
            )
            if key in fields:
                samples = list(evidence.get("sample_values") or [])[:4]
                fields[key]["sample_values"] = samples
                fields[key]["sampled_value_count"] = len(samples)
                evidence_count = evidence.get("observed_value_count")
                if evidence_count is not None:
                    fields[key]["source_reported_value_count"] = max(
                        fields[key].get("source_reported_value_count", 0),
                        int(evidence_count or 0),
                    )
        for label, value in (record.get("source_field_values") or {}).items():
            observe(label, "play_by_play", record.get("source_table_index"), value)
        for section in record.get("source_sections") or []:
            section_type = section.get("section_type") or "unknown"
            table_index = section.get("source_table_index")
            headers = section.get("headers") or []
            rows = section.get("rows") or []
            for column_index, label in enumerate(headers):
                if not str(label or "").strip():
                    continue
                values = []
                for row in rows:
                    row_values = row.get("values") or []
                    if column_index < len(row_values) and row_values[column_index] not in (None, ""):
                        values.append(row_values[column_index])
                observe(label, section_type, table_index)
                key = (table_index, section_type, str(label).strip().casefold())
                if key in fields:
                    fields[key]["observed_value_count"] = len(values)
                    fields[key]["sample_values"] = list(dict.fromkeys(
                        str(value).strip()[:180] for value in values if str(value).strip()
                    ))[:4]
                    fields[key]["sampled_value_count"] = len(fields[key]["sample_values"])
        # The full inventory is authoritative. The compact coverage summary
        # intentionally limits sample tables, so use inventory headers here to
        # avoid silently omitting unknown columns beyond that display limit.
        for table in record.get("source_table_inventory") or []:
            if table.get("section_type") != "unknown":
                continue
            headers = table.get("unclassified_headers") or table.get("headers") or []
            sample_rows = table.get("unclassified_sample_rows") or []
            for column_index, label in enumerate(headers):
                observe(label, "unknown", table.get("source_table_index"))
                key = (
                    table.get("source_table_index"), "unknown",
                    str(label or "").strip().casefold(),
                )
                if key in fields:
                    samples = [
                        str(row[column_index]).strip()[:180]
                        for row in sample_rows
                        if column_index < len(row) and str(row[column_index]).strip()
                    ]
                    fields[key]["sample_values"] = list(dict.fromkeys(
                        fields[key]["sample_values"] + samples
                    ))[:4]
                    fields[key]["sampled_value_count"] = len(fields[key]["sample_values"])
        for table in (record.get("source_coverage") or {}).get("unclassified_tables") or []:
            for label in table.get("headers") or []:
                observe(label, "unknown", table.get("table_index"))

    results = []
    for item in fields.values():
        item["observed_value_count"] = max(
            item["observed_value_count"],
            item.pop("source_reported_value_count", 0),
        )
        destination = _HEADER_ALIASES.get(_header_key(item["source_label"]))
        section_type = item["section_type"]
        if section_type in {"unknown", "unclassified_embedded_data"}:
            status = "unresolved"
            target = None
        elif section_type != "play_by_play":
            # A familiar label such as "Down" inside a drive, timeline,
            # metadata, or statistics table is not automatically a PBP field.
            # Keep non-play sections typed and prevent false canonical mapping.
            status = "retained_structured"
            target = f"source_sections.{section_type}"
        elif destination:
            status = "mapped"
            target = destination
        else:
            status = "unmapped_play_field"
            target = "source_field_values"
        results.append({
            **item,
            "status": status,
            "destination": target,
        })
    results.sort(key=lambda item: (
        item["status"] not in {"unresolved", "unmapped_play_field"},
        item["section_type"], item["source_label"].casefold(),
    ))
    counts = Counter(item["status"] for item in results)
    return {
        "field_count": len(results),
        "mapped_count": counts["mapped"],
        "retained_structured_count": counts["retained_structured"],
        "unmapped_play_field_count": counts["unmapped_play_field"],
        "unresolved_count": counts["unresolved"],
        "fields": results,
    }


class _LocalOnlyIntelligenceProvider:
    """Disable remote service calls while retaining the shared local rules."""
    def interpret_field(self, *args, **kwargs):
        return None

    def submit_candidate(self, *args, **kwargs):
        return None


def _preview_event_identity(event):
    """Stable identity from immutable source fields, not editable preview values."""
    source = event.get("source_record") or {}
    return (
        source.get("source_event_id") or event.get("source_event_id"),
        source.get("source_sequence") or source.get("sequence")
        or event.get("source_sequence"),
        source.get("source_order") or event.get("source_order"),
        source.get("quarter", event.get("quarter")),
        source.get("clock") or source.get("game_time") or event.get("clock"),
        source.get("description") or source.get("play_description")
        or event.get("description"),
    )


def _aggregate_football_signals(events) -> Counter:
    """Count football signal evidence without treating lists as numeric counts."""
    totals = Counter()
    for event in events:
        signals = event.get("football_signals") or {}
        if not isinstance(signals, dict):
            continue
        for category, evidence in signals.items():
            if isinstance(evidence, (list, tuple, set, frozenset)):
                totals[category] += len(evidence)
            elif isinstance(evidence, (int, float)) and not isinstance(evidence, bool):
                totals[category] += evidence
            elif evidence is not None:
                totals[category] += 1
    return totals


def _reconstruct_explicit_possession_drives(events):
    """Build review-only possession segments from explicit source team labels.

    These are candidates, not official drives. Unknown possession never gets
    filled from keywords, home/away perspective, or an unverified player role.
    """
    ordered = sorted(
        (event for event in events if event.get("event_type") not in {
            "admin", "timeout", "replay",
        }),
        key=lambda event: (
            event.get("source_order")
            if isinstance(event.get("source_order"), int) else 10**9
        ),
    )
    drives = []
    current = None

    def finish(boundary_evidence):
        nonlocal current
        if current is None:
            return
        plays = [
            event for event in current["events"]
            if event.get("event_type") == "scrimmage"
        ]
        current["play_count"] = len(plays)
        current["yards_gained"] = (
            sum(event["yards_gained"] for event in plays
                if isinstance(event.get("yards_gained"), (int, float)))
            if any(isinstance(event.get("yards_gained"), (int, float)) for event in plays)
            else None
        )
        current["start_yardline"] = (
            current["events"][0].get("yardline") if current["events"] else None
        )
        current["end_yardline"] = (
            current["events"][-1].get("yardline") if current["events"] else None
        )
        current["end_boundary_evidence"] = boundary_evidence
        current["review_status"] = "candidate_requires_drive_review"
        current["reconstruction_method"] = "consecutive_explicit_source_possession"
        drives.append(current)
        current = None

    for event in ordered:
        event_type = event.get("event_type")
        possession = event.get("possession_team_name")
        if event_type == "scrimmage":
            if not possession:
                finish("unlabeled_scrimmage_break")
                continue
            if current and current["possession_team_name"] != possession:
                finish("next_play_source_possession_changed")
            if current is None:
                current = {
                    "drive_number": len(drives) + 1,
                    "possession_team_name": possession,
                    "events": [],
                    "source_order_start": event.get("source_order"),
                    "source_order_end": event.get("source_order"),
                    "start_boundary_evidence": "explicit_source_possession_label",
                }
            current["events"].append(event)
            current["source_order_end"] = event.get("source_order")
        elif event_type in {"punt", "field_goal", "try"} and current:
            # A separately represented kick attempt can close the current
            # offense's sequence, but does not independently assign possession.
            current["events"].append(event)
            current["source_order_end"] = event.get("source_order")
            finish("following_special_teams_attempt")
        elif event_type == "kickoff":
            finish("kickoff_marker_after_possession_sequence")
        elif event_type == "quarter_break":
            finish("period_boundary_partial_sequence")
    finish("end_of_available_source")
    for drive in drives:
        for event in drive["events"]:
            event["reconstructed_drive_number"] = drive["drive_number"]
            event["reconstructed_drive_status"] = drive["review_status"]
    return drives


def _football_signals(description: str) -> dict:
    """Preserve legacy summary keys while using the richer language engine."""
    report = interpret_football_language(description)
    grouped = {}
    for item in report.get("evidence", []):
        if not item.get("negated"):
            grouped.setdefault(item["category"], []).append(item["matched_text"].casefold())
    if report["possession_status"] == "possible_change_unconfirmed":
        grouped["possession_status"] = ["possible_change_unconfirmed"]
    elif report["possession_status"] == "change_evidence_with_named_actor":
        grouped["possession_status"] = ["change_evidence_with_named_actor"]
    return grouped

class _PbpPreviewExtractionWorker(QObject):
    completed = Signal(object, str, str, object)
    failed = Signal(str, str)
    cancelled = Signal()

    def __init__(self, source_kind, source_value):
        super().__init__()
        self.source_kind = source_kind
        self.source_value = source_value

    def run(self):
        try:
            kwargs = {"text": self.source_value} if self.source_kind == "clipboard" else (
                {"url": self.source_value} if self.source_kind == "website"
                else {"pdf_path": self.source_value}
            )
            extraction_started = time.perf_counter()
            records = parse_source(
                self.source_kind,
                **kwargs,
                cancel_callback=lambda: QThread.currentThread().isInterruptionRequested(),
            )
            extraction_seconds = time.perf_counter() - extraction_started
            if records:
                records[0].setdefault("standalone_performance", {})[
                    "source_extraction_seconds"
                ] = round(extraction_seconds, 3)
            if QThread.currentThread().isInterruptionRequested():
                self.cancelled.emit()
                return
            source_document_content = None
            if self.source_kind == "clipboard":
                source_document_content = self.source_value
            elif self.source_kind == "pdf":
                source_document_content = Path(self.source_value).read_bytes()
            self.completed.emit(
                records, self.source_kind, self.source_value, source_document_content
            )
        except Exception as error:
            if QThread.currentThread().isInterruptionRequested():
                self.cancelled.emit()
            else:
                import traceback
                report = record_exception(
                    "Standalone PBP source extraction failed",
                    error,
                    traceback.format_exc(),
                )
                self.failed.emit(str(error), report)


class PbpWorkbenchWidget(QWidget):
    preview_updated = Signal(object)
    import_requested = Signal(object)

    PAGES = [
        ("Overview", "Extraction summary, classification totals, and data-quality warnings."),
        ("Plays", "Normalized football plays with source sequence and editable preview corrections."),
        ("Game Events", "Non-scrimmage timeline events, administrative records, penalties, and event review."),
        ("Drives & Possession", "Source-reported drives and evidence-backed reconstructed possession candidates; uncertain transitions remain unresolved."),
        ("Participants", "Player and team references extracted from the source, with identity evidence for later roster matching."),
        ("Statistics", "Source-reported player and team statistics, kept separate from calculated and coach-adjusted values."),
        ("Intelligence", "Observed source labels, field interpretations, statistic mappings, and confidence evidence."),
        ("Source Evidence", "Original extracted records and retained source payloads for traceability."),
        ("System Preview", "A read-only preview of the structured handoff; nothing is committed to Football Model here."),
        ("Reconstructed Game", "A source-faithful reconstruction of game context, source facts, team identities, and player identity evidence."),
        ("Identity & Team Review", "Accept, reject, ignore, or correct proposed player identities and team assignments while retaining original evidence and review history."),
    ]

    def __init__(self):
        super().__init__()
        self.records = []
        # Table population also occurs in isolated review views/tests before
        # extraction has populated an archive. Keep reference indexes valid
        # from widget construction onward.
        self._source_record_refs = {}
        self._source_section_refs = {}
        self._source_row_refs = {}
        self._source_table_refs = {}
        self.events = []
        self.raw_source = ""
        self.source_kind = "clipboard"
        self.source_path = None
        self.intelligence = {}
        self.normalization_errors = []
        self._extract_thread = None
        self._extract_worker = None
        self._pending_source = None
        self._source_document_content = None
        self._host_import_enabled = False
        self.game_participants = []
        self.game_teams = []
        self.reviewer_user_id = None
        self.game_team_labels = []
        self.game_source_document = {}
        self.source_review_history = []
        self._source_review_sessions = {}
        self._build_shell()

    def _build_shell(self):
        outer = QVBoxLayout(self)
        header = QHBoxLayout()
        title = QLabel("PLAY-BY-PLAY WORKBENCH")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        header.addWidget(title)
        self.game_context_label = QLabel("No game context supplied")
        self.game_context_label.setStyleSheet("color: #64748b;")
        header.addWidget(self.game_context_label)
        header.addStretch()
        self.status = QLabel("Source review workspace · Not connected to Football Model")
        self.status.setStyleSheet("color: #16845b; font-weight: 600;")
        header.addWidget(self.status)
        outer.addLayout(header)

        source_bar = QHBoxLayout()
        self.source_type = QComboBox()
        self.source_type.addItem("Website URL", "website")
        self.source_type.addItem("Clipboard text", "clipboard")
        self.source_type.addItem("PDF document", "pdf")
        self.source_type.currentIndexChanged.connect(self._source_changed)
        source_bar.addWidget(self.source_type)
        self.source_input = QLineEdit()
        self.source_input.setPlaceholderText("Paste a public play-by-play URL")
        source_bar.addWidget(self.source_input, 1)
        self.clipboard_input = QTextEdit()
        self.clipboard_input.setPlaceholderText("Paste the complete copied play-by-play, including all rows and line breaks")
        self.clipboard_input.setFixedHeight(76)
        source_bar.addWidget(self.clipboard_input, 1)
        self.choose_pdf = QPushButton("Choose PDF")
        self.choose_pdf.clicked.connect(self._choose_pdf)
        source_bar.addWidget(self.choose_pdf)
        self.extract_button = QPushButton("Extract & Analyze")
        self.extract_button.setDefault(True)
        self.extract_button.clicked.connect(self._extract)
        source_bar.addWidget(self.extract_button)
        self.cancel_extract_button = QPushButton("Cancel")
        self.cancel_extract_button.setEnabled(False)
        self.cancel_extract_button.clicked.connect(self._cancel_extract)
        source_bar.addWidget(self.cancel_extract_button)
        outer.addLayout(source_bar)

        body = QHBoxLayout()
        self.navigation = QListWidget()
        self.navigation.setFixedWidth(205)
        for label, _ in self.PAGES:
            self.navigation.addItem(label)
        self.navigation.setCurrentRow(0)
        self.navigation.currentRowChanged.connect(self.pages_changed)
        body.addWidget(self.navigation)

        self.stack = QStackedWidget()
        self.page_widgets = []
        for name, description in self.PAGES:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(18, 16, 18, 18)
            layout.setSpacing(12)
            heading = QLabel(name.upper())
            heading.setStyleSheet("font-size: 19px; font-weight: 700;")
            heading.setMinimumHeight(28)
            page_description = QLabel(description)
            page_description.setWordWrap(True)
            page_description.setStyleSheet("color: #64748b; padding-bottom: 6px;")
            layout.addWidget(heading)
            layout.addWidget(page_description)
            self.page_widgets.append((page, layout))
            page_scroll = QScrollArea()
            page_scroll.setWidgetResizable(True)
            page_scroll.setFrameShape(QFrame.Shape.NoFrame)
            page_scroll.setWidget(page)
            self.stack.addWidget(page_scroll)
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.addWidget(QLabel(
            "Review first: source evidence is preserved; nothing enters Football Model until explicit approval."
        ))
        footer.addStretch()
        self.copy_error_log_button = QPushButton("Copy Error Log")
        self.copy_error_log_button.clicked.connect(self._copy_error_log)
        footer.addWidget(self.copy_error_log_button)
        self.import_button = QPushButton("Connect / Import to Football Model")
        self.import_button.setEnabled(False)
        self.import_button.clicked.connect(self._request_import)
        self.import_button.setToolTip(
            "System import is intentionally disabled until the reviewed preview is connected "
            "to the existing reconciliation workflow."
        )
        footer.addWidget(self.import_button)
        outer.addLayout(footer)
        self._source_changed()
        self._build_pages()

    def _table(self, layout, headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        self._enable_table_pagination(table, layout)
        layout.addWidget(table, 1)
        return table

    def _enable_table_pagination(self, table, layout, page_size=200):
        table._paged_rows = []
        table._page_size = max(25, int(page_size))
        pager = QHBoxLayout()
        label = QLabel("0 rows")
        selector = QComboBox()
        selector.setMinimumWidth(150)
        pager.addWidget(label)
        pager.addStretch(1)
        pager.addWidget(QLabel("Page"))
        pager.addWidget(selector)
        layout.addLayout(pager)
        table._page_label = label
        table._page_selector = selector
        selector.currentIndexChanged.connect(
            lambda index, target=table: self._render_table_page(target, index)
        )
        self._update_table_pager(table)

    def _update_table_pager(self, table):
        rows = getattr(table, "_paged_rows", None)
        if rows is None:
            return
        page_size = table._page_size
        page_count = max(1, (len(rows) + page_size - 1) // page_size)
        selector = table._page_selector
        current = max(0, min(selector.currentIndex(), page_count - 1))
        selector.blockSignals(True)
        selector.clear()
        for index in range(page_count):
            selector.addItem(f"{index + 1} of {page_count}", index)
        selector.setCurrentIndex(current)
        selector.blockSignals(False)
        self._update_table_page_label(table)

    def _update_table_page_label(self, table):
        rows = table._paged_rows
        total = len(rows)
        page_size = table._page_size
        page_index = max(0, table._page_selector.currentIndex())
        start = min(total, page_index * page_size)
        end = min(total, start + page_size)
        table._page_label.setText(
            f"Showing {start + 1 if total else 0}–{end} of {total} rows "
            f"(up to {page_size} per page)"
        )

    @staticmethod
    def _bounded_table_values(values, limit=10_000):
        """Keep pathological source cells out of Qt while retaining originals in the archive."""
        bounded = []
        for value in values:
            rendered = "" if value is None else str(value)
            if len(rendered) > limit:
                rendered = rendered[:limit] + "… [cell display truncated; full value retained in source evidence]"
            bounded.append(rendered)
        return bounded

    def _insert_table_row(self, table, values, payload):
        values = self._bounded_table_values(values)
        row = table.rowCount()
        table.insertRow(row)
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, payload)
            table.setItem(row, column, item)
        table.item(row, 0).setData(Qt.ItemDataRole.UserRole, payload)

    def _render_table_page(self, table, page_index):
        rows = getattr(table, "_paged_rows", None)
        if rows is None:
            return
        page_size = table._page_size
        page_count = max(1, (len(rows) + page_size - 1) // page_size)
        page_index = max(0, min(int(page_index), page_count - 1))
        table.setRowCount(0)
        start = page_index * page_size
        for values, payload in rows[start:start + page_size]:
            self._insert_table_row(table, values, payload)
        self._update_table_page_label(table)

    def _clear_table(self, table):
        if hasattr(table, "_paged_rows"):
            table._paged_rows.clear()
            table.setRowCount(0)
            self._update_table_pager(table)
        else:
            table.setRowCount(0)

    def _text(self, layout, placeholder=""):
        view = QTextEdit()
        view.setReadOnly(True)
        if placeholder:
            view.setPlaceholderText(placeholder)
        layout.addWidget(view, 1)
        return view

    def _build_pages(self):
        self.overview_text = self._text(self.page_widgets[0][1], "Extract a source to see the game summary.")
        self.plays_table = self._table(self.page_widgets[1][1],
            ["Play #", "Qtr", "Clock", "Down", "To Go", "Ball Spot", "Play Type",
             "Possession", "Ball Carrier", "Passer", "Receiver", "Tacklers",
             "Defensive Playmaker", "Returner", "Yards", "Result", "Review"])
        self.events_table = self._table(self.page_widgets[2][1],
            ["Event #", "Event Type", "Qtr", "Clock", "Team", "Outcome", "Source Seq", "Review"])
        self.event_detail = QLabel("Select an event to inspect structured fields. Original wording is kept in Source Evidence.")
        self.event_detail.setWordWrap(True)
        self.event_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.page_widgets[2][1].addWidget(self.event_detail)
        event_review_form = QFormLayout()
        self.event_review_type = QComboBox()
        self.event_review_type.addItems(sorted(EVENT_TYPES))
        event_review_form.addRow("Event classification", self.event_review_type)
        self.page_widgets[2][1].addLayout(event_review_form)
        self.apply_event_review_button = QPushButton("Apply event correction to preview")
        self.apply_event_review_button.setEnabled(False)
        self.apply_event_review_button.clicked.connect(self._apply_event_review)
        self.page_widgets[2][1].addWidget(self.apply_event_review_button)
        self.drives_table = self._table(self.page_widgets[3][1],
            ["Drive Chart", "Drive #", "Start", "End", "Plays", "Yards", "Result", "Review status"])
        self.drives_detail = self._text(self.page_widgets[3][1], "Source drive evidence; boundaries are not inferred.")
        self.participants_table = self._table(self.page_widgets[4][1],
            ["Source order", "Play / Section", "Player", "Role", "Identity status"])
        self.participants_detail = self._text(self.page_widgets[4][1], "Source names require roster identity review.")
        self.stats_tabs = QTabWidget()
        self.stats_tabs.setDocumentMode(True)
        self.page_widgets[5][1].addWidget(self.stats_tabs, 1)
        initial_stats_page = QWidget()
        initial_stats_layout = QVBoxLayout(initial_stats_page)
        self.stats_table = QTableWidget(0, 3)
        self.stats_table.setHorizontalHeaderLabels(["Source Section", "Statistic", "Value"])
        self.stats_table.setAlternatingRowColors(True)
        self.stats_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.stats_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.stats_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.stats_table.horizontalHeader().setStretchLastSection(True)
        self._enable_table_pagination(self.stats_table, initial_stats_layout)
        initial_stats_layout.addWidget(self.stats_table, 1)
        self.stats_tabs.addTab(initial_stats_page, "Statistics")
        self.stats_detail = self._text(self.page_widgets[5][1], "Source-reported statistics are separate from calculated and coach-adjusted stats.")
        self.intelligence_table = self._table(self.page_widgets[6][1],
            ["Evidence type", "Observed label / term", "Interpretation", "Confidence", "Evidence / Status"])
        self.source_coverage_text = self._text(
            self.page_widgets[7][1],
            "Extraction coverage will appear here after a source is processed.",
        )
        self.source_table = self._table(self.page_widgets[7][1],
            ["Record", "Kind", "Source", "Sections", "Evidence"])
        self.source_detail = self._text(self.page_widgets[7][1], "Select a source record to inspect its complete retained payload.")
        self.system_text = self._text(self.page_widgets[8][1],
            "The reviewed records that would be handed to the Football Model importer.")
        self.game_document_filter = QComboBox()
        self.game_document_filter.addItem("All sections (first 50)", -1)
        self.game_document_filter.currentIndexChanged.connect(
            self._populate_game_document
        )
        self.page_widgets[9][1].addWidget(self.game_document_filter)
        self.game_document_text = self._text(
            self.page_widgets[9][1],
            "Extract a website or PDF to inspect the reconstructed game document and player/team identity evidence."
        )
        review_layout = self.page_widgets[10][1]
        self.source_review_scope_note = QLabel(
            "These are source-document review decisions. They preserve the original source "
            "and are carried into the staged batch's review metadata. They do not write "
            "canonical plays, player credits, roster changes, or automatic possession/team "
            "assignments. Those remain separate host reconciliation decisions."
        )
        self.source_review_scope_note.setWordWrap(True)
        review_layout.addWidget(self.source_review_scope_note)
        self.identity_review_table = self._table(
            review_layout,
            ["Source Player", "Automatic Match", "Candidates", "Roles", "Decision", "Evidence"],
        )
        self.identity_review_detail = self._text(
            review_layout,
            "Select a player identity to inspect the source evidence and available roster candidates.",
        )
        identity_form = QHBoxLayout()
        self.identity_player_choice = QComboBox()
        self.identity_player_choice.addItem("Select a game-roster player", None)
        identity_form.addWidget(QLabel("Player"))
        identity_form.addWidget(self.identity_player_choice, 1)
        review_layout.addLayout(identity_form)
        identity_buttons = QHBoxLayout()
        self.accept_identity_button = QPushButton("Accept Candidate")
        self.reject_identity_button = QPushButton("Reject Identity")
        self.ignore_identity_button = QPushButton("Ignore Mention")
        self.correct_identity_button = QPushButton("Correct to Selected Player")
        for button, action in (
            (self.accept_identity_button, "accepted"),
            (self.reject_identity_button, "rejected"),
            (self.ignore_identity_button, "ignored"),
            (self.correct_identity_button, "corrected"),
        ):
            button.setEnabled(False)
            button.setToolTip({
                "accepted": "Confirm this source-supported player candidate in the source document only.",
                "rejected": "Reject this source-to-roster match; retain the original mention and evidence.",
                "ignored": "Ignore this mention for identity resolution without deleting its source evidence.",
                "corrected": "Assign this source identity to another player on the selected game's roster.",
            }[action])
            button.clicked.connect(
                lambda checked=False, decision=action: self._apply_identity_review(decision)
            )
            identity_buttons.addWidget(button)
        review_layout.addLayout(identity_buttons)
        self.team_review_table = self._table(
            review_layout,
            ["Attribution", "Source Value", "Candidate Teams", "Selected Team", "Decision", "Evidence"],
        )
        self.team_review_detail = self._text(
            review_layout,
            "Select a team attribution to inspect the original source value and candidate teams.",
        )
        team_form = QHBoxLayout()
        self.team_choice = QComboBox()
        self.team_choice.addItem("Select a game team", None)
        team_form.addWidget(QLabel("Team"))
        team_form.addWidget(self.team_choice, 1)
        review_layout.addLayout(team_form)
        team_buttons = QHBoxLayout()
        self.accept_team_button = QPushButton("Accept Candidate")
        self.reject_team_button = QPushButton("Reject Attribution")
        self.ignore_team_button = QPushButton("Ignore Attribution")
        self.correct_team_button = QPushButton("Correct Team")
        for button, action in (
            (self.accept_team_button, "accepted"),
            (self.reject_team_button, "rejected"),
            (self.ignore_team_button, "ignored"),
            (self.correct_team_button, "corrected"),
        ):
            button.setEnabled(False)
            button.setToolTip({
                "accepted": "Confirm this source-supported team candidate for this attribution only.",
                "rejected": "Reject this source-to-team match while retaining the source value.",
                "ignored": "Ignore this attribution for team resolution without deleting its evidence.",
                "corrected": "Assign this source attribution to another team participating in this game.",
            }[action])
            button.clicked.connect(
                lambda checked=False, decision=action: self._apply_team_review(decision)
            )
            team_buttons.addWidget(button)
        review_layout.addLayout(team_buttons)
        self.identity_review_table.itemSelectionChanged.connect(
            self._show_identity_review_detail
        )
        self.team_review_table.itemSelectionChanged.connect(
            self._show_team_review_detail
        )
        for table in (self.plays_table, self.events_table, self.intelligence_table):
            table.itemSelectionChanged.connect(lambda t=table: self._show_row_detail(t))
        for table, view in ((self.drives_table, self.drives_detail),
                            (self.participants_table, self.participants_detail),
                            (self.stats_table, self.stats_detail),
                            (self.source_table, self.source_detail)):
            table.itemSelectionChanged.connect(
                lambda t=table, v=view: self._show_structured_detail(t, v)
            )
        self.detail = QLabel("Select a row to inspect its full normalized and source evidence.")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.page_widgets[1][1].addWidget(self.detail)
        review_form = QFormLayout()
        self.review_fields = {
            "quarter": QLineEdit(), "clock": QLineEdit(), "down": QLineEdit(),
            "distance": QLineEdit(), "yardline": QLineEdit(), "yards_gained": QLineEdit(),
            "result": QLineEdit(), "possession_team_name": QLineEdit(),
        }
        for field, editor in self.review_fields.items():
            editor.setPlaceholderText("Leave blank if unknown")
            review_form.addRow(field.replace("_", " ").title(), editor)
        self.review_event_type = QComboBox()
        self.review_event_type.addItems(sorted(EVENT_TYPES))
        review_form.addRow("Event classification", self.review_event_type)
        self.page_widgets[1][1].addLayout(review_form)
        self.apply_review_button = QPushButton("Apply correction to preview")
        self.apply_review_button.setEnabled(False)
        self.apply_review_button.clicked.connect(self._apply_play_review)
        self.page_widgets[1][1].addWidget(self.apply_review_button)
        self.selected_play = None
        self.selected_event = None

    def set_game_context(
        self, context, participants=None, teams=None, reviewer_user_id=None
    ):
        """Accept read-only game context supplied by the authenticated host."""
        self.game_context_label.setText(str(context or "No game context supplied"))
        self.game_participants = [dict(item) for item in (participants or [])]
        self.game_teams = [dict(item) for item in (teams or [])]
        self.reviewer_user_id = reviewer_user_id
        labels = []
        for team in self.game_teams:
            labels.extend([
                team.get("name"),
                team.get("abbreviation"),
                *(team.get("aliases") or []),
            ])
        self.game_team_labels = list(dict.fromkeys(
            str(value).strip() for value in labels if value not in (None, "")
        ))

    def _analysis_participants(self):
        """Combine game identities with source-only names without duplicating matches."""
        participants = list(self.game_participants)
        for source_candidate in self._source_player_candidates():
            if any(
                _name_matches(source_candidate.get("full_name", ""), participant)
                or _name_matches(
                    participant.get("full_name", ""), source_candidate
                )
                for participant in participants
            ):
                continue
            participants.append(source_candidate)
        return participants

    def _match_game_roster_participant(self, source_name):
        """Resolve a source name only when it uniquely matches this game's roster."""
        if not source_name:
            return None, "Unmatched · roster review required"
        matches = [
            participant for participant in self.game_participants
            if _name_matches(str(source_name), participant)
        ]
        if len(matches) > 1:
            return None, "Ambiguous · multiple game-roster matches"
        if not matches:
            return None, "Unmatched · roster review required"
        participant = matches[0]
        jersey = participant.get("jersey_number_snapshot")
        jersey_label = f" · #{jersey}" if jersey not in (None, "") else ""
        return participant, (
            f"Matched · {participant.get('full_name') or source_name}{jersey_label}"
        )

    def _copy_error_log(self):
        path = error_log_path()
        try:
            contents = path.read_text(encoding="utf-8") if path.exists() else ""
        except OSError as error:
            QMessageBox.warning(self, "Could not read error log", str(error))
            return
        if not contents:
            QMessageBox.information(
                self, "No errors logged",
                "No application errors have been recorded yet.\n\nLog location:\n" + str(path),
            )
            return
        QApplication.clipboard().setText(contents)
        QMessageBox.information(
            self, "Error log copied",
            "The full error log was copied to your clipboard.\n\n" + str(path),
        )

    def pages_changed(self, index):
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)

    def _source_changed(self, *_):
        kind = self.source_type.currentData()
        self.choose_pdf.setVisible(kind == "pdf")
        self.source_input.setVisible(kind == "website")
        self.clipboard_input.setVisible(kind == "clipboard")

    def _choose_pdf(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose play-by-play PDF", "", "PDF files (*.pdf)")
        if path:
            self.source_path = path
            self.source_input.setText(Path(path).name)

    def _extract(self):
        if self._extract_thread is not None and self._extract_thread.isRunning():
            return
        kind = self.source_type.currentData()
        if kind == "website":
            value = self.source_input.text().strip()
            if not value:
                QMessageBox.warning(self, "Source required", "Enter a public play-by-play URL.")
                return
        elif kind == "clipboard":
            # Keep the complete multiline clipboard payload unchanged for parsing
            # and source-document provenance; only use strip() for emptiness.
            value = self.clipboard_input.toPlainText()
            if not value.strip():
                QMessageBox.warning(self, "Source required", "Paste the complete play-by-play text.")
                return
        else:
            value = self.source_path
            if not value:
                QMessageBox.warning(self, "PDF required", "Choose a PDF before extracting.")
                return
        self._pending_source = (kind, value)
        self.extract_button.setEnabled(False)
        self.import_button.setEnabled(False)
        self.source_type.setEnabled(False)
        self.source_input.setEnabled(False)
        self.clipboard_input.setEnabled(False)
        self.choose_pdf.setEnabled(False)
        self.cancel_extract_button.setEnabled(True)
        self.status.setText("Extracting source in the background…")
        self._extract_thread = QThread(self)
        self._extract_worker = _PbpPreviewExtractionWorker(kind, value)
        self._extract_worker.moveToThread(self._extract_thread)
        self._extract_thread.started.connect(self._extract_worker.run)
        self._extract_worker.completed.connect(self._on_extraction_completed)
        self._extract_worker.failed.connect(self._on_extraction_failed)
        self._extract_worker.cancelled.connect(self._on_extraction_cancelled)
        self._extract_worker.completed.connect(self._extract_thread.quit)
        self._extract_worker.failed.connect(self._extract_thread.quit)
        self._extract_worker.cancelled.connect(self._extract_thread.quit)
        self._extract_worker.completed.connect(self._extract_worker.deleteLater)
        self._extract_worker.failed.connect(self._extract_worker.deleteLater)
        self._extract_worker.cancelled.connect(self._extract_worker.deleteLater)
        self._extract_thread.finished.connect(self._on_extraction_thread_finished)
        self._extract_thread.finished.connect(self._extract_thread.deleteLater)
        self._extract_thread.start()

    def _cancel_extract(self):
        if self._extract_thread is None or not self._extract_thread.isRunning():
            return
        self.cancel_extract_button.setEnabled(False)
        self.status.setText("Cancellation requested; waiting for extraction to stop…")
        self._extract_thread.requestInterruption()

    def _on_extraction_completed(self, extracted, kind, value, source_document_content):
        self._source_document_content = source_document_content
        try:
            self._load_preview(kind, value, extracted)
            self.status.setText(
                f"Review workspace · {len(self.events)} records analyzed · source remains uncommitted"
            )
        except Exception as error:
            import traceback
            report = record_exception(
                "Standalone PBP preview analysis failed", error, traceback.format_exc()
            )
            self.status.setText("Preview analysis failed · traceback saved")
            app = QApplication.instance()
            # A modal dialog cannot be dismissed in headless CI/offscreen runs.
            # Keep the traceback in the persistent log and stderr instead.
            if app is not None and app.platformName() == "offscreen":
                print(report, file=sys.stderr)
            else:
                show_exception_dialog(self, "PBP analysis failed", str(error), report)

    def _on_extraction_failed(self, message, report):
        self.status.setText("Extraction failed · traceback saved")
        show_exception_dialog(self, "PBP extraction failed", message, report)

    def _on_extraction_cancelled(self):
        self.status.setText("Extraction cancelled · no database writes")

    def _on_extraction_thread_finished(self):
        self._extract_thread = None
        self._extract_worker = None
        self._pending_source = None
        self.extract_button.setEnabled(True)
        self.source_type.setEnabled(True)
        self.source_input.setEnabled(True)
        self.clipboard_input.setEnabled(True)
        self.choose_pdf.setEnabled(True)
        self.cancel_extract_button.setEnabled(False)
        self._source_changed()
    def closeEvent(self, event):
        """Do not destroy a live QThread when the user closes the workbench."""
        thread = self._extract_thread
        if thread is not None and thread.isRunning():
            self.cancel_extract_button.setEnabled(False)
            self.status.setText(
                "Closing requested; waiting for background extraction to stop…"
            )
            thread.requestInterruption()
            if not thread.wait(5000):
                self.status.setText(
                    "Extraction is still shutting down. Wait for cancellation before closing."
                )
                QMessageBox.warning(
                    self,
                    "Extraction Still Running",
                    "The background extraction has not stopped yet. The workbench "
                    "will remain open so its QThread is not destroyed while running. "
                    "Wait for cancellation to finish, then close again.",
                )
                event.ignore()
                return
            self._extract_thread = None
            self._extract_worker = None
            self._pending_source = None
        event.accept()

    def _load_preview(self, kind, value, extracted):
        source_identity = (
            kind,
            hashlib.sha256(
                str(value).encode("utf-8", errors="replace")
            ).hexdigest(),
        )
        previous_source_identity = getattr(self, "_last_loaded_source_identity", None)
        if previous_source_identity is not None:
            previous_history = deepcopy(
                (self.game_source_document or {}).get("review_history")
                or self.source_review_history
            )
            self._source_review_sessions[previous_source_identity] = previous_history
        preserved_source_reviews = deepcopy(
            self._source_review_sessions.get(
                source_identity,
                self.source_review_history
                if previous_source_identity == source_identity else [],
            )
        )
        preserved_corrections = {}
        if getattr(self, "_last_loaded_source_identity", None) == source_identity:
            for previous_event in self.events:
                changes = previous_event.get("review_changes") or []
                if changes:
                    preserved_corrections[_preview_event_identity(previous_event)] = deepcopy(changes)
        self.source_kind = kind
        self.raw_source = value if kind == "clipboard" else ""
        self.records = [dict(item) for item in extracted]
        self._index_source_evidence()
        self.events = []
        self.selected_play = None
        self.selected_event = None
        self.apply_review_button.setEnabled(False)
        self.apply_event_review_button.setEnabled(False)
        self.normalization_errors = []
        analysis_started = time.perf_counter()
        normalization_started = time.perf_counter()
        participant_candidates = self._analysis_participants()
        for index, record in enumerate(self.records, start=1):
            # Preserve statistics/drive-chart context for source intelligence,
            # but do not turn a non-play context record into an UNKNOWN play.
            if record.get("record_kind") == "source_page_context":
                continue
            try:
                normalized_event = normalize_event(record, source_order=index)
                shared_payload = _event_payload(
                    normalized_event, team_labels=self.game_team_labels,
                    participants=participant_candidates,
                )
                normalized = normalized_event.to_dict()
                for field in ("fingerprint", "combined_event_suspected", "action_sequence", "sentence_structure"):
                    normalized[field] = shared_payload.get(field)
                normalized["football_language"] = interpret_football_language(normalized.get("description", ""))
                normalized["football_signals"] = _football_signals(normalized.get("description", ""))
                # The complete record remains once in self.records. Event views
                # retain only fields used for role/drive interpretation, avoiding
                # per-event copies of page HTML, tables, and archive payloads.
                normalized.pop("raw_payload", None)
                normalized["source_record"] = {
                    key: value for key, value in record.items()
                    if key not in {
                        "source_sections", "source_table_inventory", "source_coverage",
                        "source_rendered_html", "source_document_text", "document_text",
                        "source_text", "raw_html", "html", "proposed_events",
                    }
                }
                prior_changes = preserved_corrections.get(
                    _preview_event_identity(normalized), []
                )
                for change_set in prior_changes:
                    for field, change in change_set.items():
                        if isinstance(change, dict) and "after" in change:
                            normalized[field] = change["after"]
                    normalized.setdefault("review_changes", []).append(deepcopy(change_set))
                if prior_changes:
                    normalized["review_status"] = "corrected_in_preview"
                self.events.append(normalized)
            except Exception as error:
                self.normalization_errors.append({
                    "source_order": index, "error": str(error), "source_record": record,
                })
        self.reconstructed_drives = _reconstruct_explicit_possession_drives(self.events)
        self.game_source_document = build_game_source_document(
            self.records, self.events, teams=self.game_teams,
            # Only host/game roster identities count as canonical matches.
            # Source-only names remain evidence candidates, not fake player IDs.
            participants=self.game_participants, drives=self.reconstructed_drives,
            source_kind=self.source_kind,
        )
        self.source_review_history = preserved_source_reviews
        self.game_source_document["review_history"] = self.source_review_history
        self._reapply_source_review_history()
        normalization_seconds = time.perf_counter() - normalization_started
        intelligence_started = time.perf_counter()
        self._run_intelligence()
        intelligence_seconds = time.perf_counter() - intelligence_started
        preview_started = time.perf_counter()
        self._refresh_views()
        preview_seconds = time.perf_counter() - preview_started
        self._last_loaded_source_identity = source_identity
        self.performance_timings = {
            "normalization_seconds": round(normalization_seconds, 3),
            "intelligence_seconds": round(intelligence_seconds, 3),
            "preview_render_seconds": round(preview_seconds, 3),
            "analysis_total_seconds": round(time.perf_counter() - analysis_started, 3),
        }
        # The first render happens before its duration is known. Publish the
        # completed timing snapshot once the render has finished.
        self.system_text.setPlainText(self._system_preview_text())
        self.preview_updated.emit(self._system_preview_payload())
        self.navigation.setCurrentRow(0)
        self.import_button.setEnabled(self._host_import_enabled and bool(self.records))

    def _run_intelligence(self):
        source_url = self.source_input.text().strip() if self.source_kind == "website" else None
        provider = _LocalOnlyIntelligenceProvider()
        self.intelligence = {
            "fields": interpret_pbp_source_fields(
                self.records, source_type=self.source_kind,
                source_url=source_url, provider=provider,
            ),
            "stats": interpret_pbp_source_stats(
                self.records, source_type=self.source_kind,
                source_url=source_url, provider=provider,
            ),
        }
        self.game_source_document = apply_source_intelligence_coverage(
            self.game_source_document, self.intelligence
        )

    def _refresh_views(self):
        # Drive candidates depend on coach corrections to explicit possession
        # labels. Rebuild them on every refresh so the review view never shows
        # stale boundaries after a correction.
        self.reconstructed_drives = _reconstruct_explicit_possession_drives(self.events)
        plays = [event for event in self.events if event["event_type"] in {
            "scrimmage", "kickoff", "punt", "field_goal", "try",
        }]
        timeline = [event for event in self.events if event not in plays]
        participant_candidates = self._analysis_participants()
        self._clear_table(self.plays_table)
        for event in plays:
            roles = self._participant_roles_for_event(event, participant_candidates)
            tacklers = roles.get("tackler", []) + roles.get("assisted_tackler", []) + roles.get("sack_player", [])
            defensive_playmakers = roles.get("interceptor", []) + roles.get("forced_fumble", []) + roles.get("pass_defender", [])
            returners = roles.get("defensive_returner", []) + roles.get("punt_returner", []) + roles.get("kick_returner", []) + roles.get("returner", [])
            self._add_row(self.plays_table, [
                event.get("source_order"), event.get("quarter"), event.get("clock"),
                event.get("down"), event.get("distance"), event.get("yardline"),
                event.get("play_type") or event.get("event_type"),
                event.get("possession_team_name"),
                "; ".join(roles.get("ball_carrier", [])),
                "; ".join(roles.get("passer", [])),
                "; ".join(roles.get("receiver", [])),
                "; ".join(tacklers),
                "; ".join(defensive_playmakers),
                "; ".join(returners),
                event.get("yards_gained"), event.get("result"),
                event.get("review_status") or "Needs review",
            ], event)
        self._clear_table(self.events_table)
        for event in timeline:
            self._add_row(self.events_table, [
                event.get("source_order"), event.get("event_type"), event.get("quarter"),
                event.get("clock"), event.get("possession_team_name"),
                event.get("result"), event.get("source_sequence"),
                event.get("review_status") or "Needs review",
            ], event)

        types = Counter(event["event_type"] for event in self.events)
        signals = _aggregate_football_signals(self.events)
        self.overview_text.setPlainText(
            "GAME / SOURCE OVERVIEW\n\n"
            f"Source type: {self.source_kind}\n"
            f"Records extracted: {len(self.records)}\n"
            f"Source context records: {sum(1 for record in self.records if record.get('record_kind') == 'source_page_context')}\n"
            f"Records normalized: {len(self.events)}\n"
            f"Normalization errors: {len(self.normalization_errors)}\n\n"
            "EVENT CLASSIFICATION\n" +
            "\n".join(f"  {key}: {value}" for key, value in sorted(types.items())) +
            "\n\nFOOTBALL INTELLIGENCE SIGNALS\n" +
            ("\n".join(f"  {key}: {value}" for key, value in sorted(signals.items())) or "  No recognized vocabulary signals.") +
            "\n\nUnknown fields remain unknown. Possession is not assigned from keywords alone."
        )
        self._populate_structured_tables()
        self._populate_intelligence()
        self._populate_game_document()
        self._populate_identity_team_review()
        self.system_text.setPlainText(self._system_preview_text())
        self.preview_updated.emit(self._system_preview_payload())

    def set_import_enabled(self, enabled, tooltip=None):
        """Enable the host application's explicit import handoff when connected."""
        self._host_import_enabled = bool(enabled)
        self.import_button.setEnabled(self._host_import_enabled and bool(self.records))
        if tooltip:
            self.import_button.setToolTip(str(tooltip))

    def _request_import(self):
        if self.import_button.isEnabled() and self.records:
            payload = self._system_preview_payload(include_source_records=True)
            payload["source_document_content"] = self._source_document_content
            self.import_requested.emit(payload)
    def _index_source_evidence(self):
        """Index the retained archive once so Qt rows can hold small integer references."""
        self._source_record_refs = {}
        self._source_section_refs = {}
        self._source_row_refs = {}
        self._source_table_refs = {}
        for record_index, record in enumerate(self.records):
            self._source_record_refs[id(record)] = record_index
            for section_index, section in enumerate(record.get("source_sections") or []):
                self._source_section_refs[id(section)] = (record_index, section_index)
                for row_index, source_row in enumerate(section.get("rows") or []):
                    self._source_row_refs[id(source_row)] = (record_index, section_index, row_index)
            for table_index, source_table in enumerate(record.get("source_table_inventory") or []):
                self._source_table_refs[id(source_table)] = (record_index, table_index)

    def _compact_table_payload(self, payload):
        """Replace archive objects in Qt item data with stable references."""
        if not isinstance(payload, dict):
            return payload
        direct_record_index = self._source_record_refs.get(id(payload))
        if direct_record_index is not None:
            return {"source_record_ref": direct_record_index}
        if not any(key in payload for key in (
            "source_record", "section", "row", "source_table",
        )):
            # Normalized event/identity payloads are already bounded and must
            # retain their editable fields and action sequences.
            return payload
        compact = {}
        record = payload.get("source_record")
        if isinstance(record, dict):
            record_index = self._source_record_refs.get(id(record))
            if record_index is not None:
                compact["source_record_ref"] = record_index
        section = payload.get("section")
        if isinstance(section, dict):
            section_ref = self._source_section_refs.get(id(section))
            if section_ref is not None:
                compact["section_ref"] = section_ref
        source_row = payload.get("row")
        if isinstance(source_row, dict):
            row_ref = self._source_row_refs.get(id(source_row))
            if row_ref is not None:
                compact["row_ref"] = row_ref
        source_table = payload.get("source_table")
        if isinstance(source_table, dict):
            table_ref = self._source_table_refs.get(id(source_table))
            if table_ref is not None:
                compact["source_table_ref"] = table_ref
        # Keep only small, display/review-specific values. The original row
        # and its full values remain in self.records and are resolved on demand.
        for key, value in payload.items():
            if key in {"source_record", "section", "row", "source_table", "values"}:
                continue
            if isinstance(value, (str, int, float, bool, type(None))):
                compact[key] = value
        return compact

    def _resolve_table_payload(self, payload):
        """Resolve lightweight table references against the single retained archive."""
        if not isinstance(payload, dict):
            return payload
        resolved = dict(payload)
        record_index = payload.get("source_record_ref")
        if isinstance(record_index, int) and 0 <= record_index < len(self.records):
            resolved["source_record"] = self.records[record_index]
        section_ref = payload.get("section_ref")
        if isinstance(section_ref, (tuple, list)) and len(section_ref) == 2:
            record_index, section_index = section_ref
            if 0 <= record_index < len(self.records):
                sections = self.records[record_index].get("source_sections") or []
                if 0 <= section_index < len(sections):
                    resolved["section"] = sections[section_index]
        row_ref = payload.get("row_ref")
        if isinstance(row_ref, (tuple, list)) and len(row_ref) == 3:
            record_index, section_index, row_index = row_ref
            if 0 <= record_index < len(self.records):
                sections = self.records[record_index].get("source_sections") or []
                if 0 <= section_index < len(sections):
                    rows = sections[section_index].get("rows") or []
                    if 0 <= row_index < len(rows):
                        resolved["row"] = rows[row_index]
        table_ref = payload.get("source_table_ref")
        if isinstance(table_ref, (tuple, list)) and len(table_ref) == 2:
            record_index, table_index = table_ref
            if 0 <= record_index < len(self.records):
                tables = self.records[record_index].get("source_table_inventory") or []
                if 0 <= table_index < len(tables):
                    resolved["source_table"] = tables[table_index]
        if "section" in resolved and "row" in resolved:
            section = resolved["section"]
            source_row = resolved["row"]
            headers = [str(value or "").strip() for value in section.get("headers") or []]
            raw_values = source_row.get("values") if isinstance(source_row, dict) else source_row
            if isinstance(raw_values, dict):
                resolved["values"] = raw_values
            elif isinstance(raw_values, (list, tuple)):
                resolved["values"] = {
                    headers[index] if index < len(headers) and headers[index] else f"Column {index + 1}": value
                    for index, value in enumerate(raw_values)
                }
            else:
                resolved["values"] = {"Value": raw_values}
        return resolved

    def _add_row(self, table, values, payload):
        payload = self._compact_table_payload(payload)
        values = self._bounded_table_values(values)
        if hasattr(table, "_paged_rows"):
            rows = table._paged_rows
            rows.append((values, payload))
            page_size = table._page_size
            if table._page_selector.currentIndex() == 0 and len(rows) <= page_size:
                self._insert_table_row(table, values, payload)
            if len(rows) == 1 or (len(rows) - 1) % page_size == 0:
                self._update_table_pager(table)
            else:
                self._update_table_page_label(table)
            return
        self._insert_table_row(table, values, payload)

    def _show_row_detail(self, table):
        row = table.currentRow()
        if row < 0:
            return
        item = table.item(row, 0)
        payload = item.data(Qt.ItemDataRole.UserRole) if item else None
        if payload:
            rendered = json.dumps(payload, indent=2, ensure_ascii=False, default=str)
            if table is self.plays_table:
                display_payload = {
                    key: payload.get(key)
                    for key in ("source_order", "event_type", "quarter", "clock", "down",
                                "distance", "yardline", "play_type", "possession_team_name",
                                "yards_gained", "result", "review_status")
                }
                self.detail.setText(json.dumps(display_payload, indent=2, ensure_ascii=False))
            else:
                self.detail.setText(rendered)
            if table is self.plays_table:
                self.selected_play = payload
                self.selected_event = None
                self.apply_event_review_button.setEnabled(False)
                for field, editor in self.review_fields.items():
                    value = payload.get(field)
                    editor.setText("" if value is None else str(value))
                self.review_event_type.setCurrentText(payload.get("event_type") or "unknown")
                self.apply_review_button.setEnabled(True)
            elif table is self.events_table:
                self.selected_play = None
                self.selected_event = payload
                self.apply_review_button.setEnabled(False)
                summary = {
                    key: payload.get(key)
                    for key in ("source_order", "event_type", "quarter", "clock",
                                "down", "distance", "yardline", "yards_gained",
                                "result", "source_sequence", "review_status")
                }
                self.event_detail.setText(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
                self.event_review_type.setCurrentText(payload.get("event_type") or "unknown")
                self.apply_event_review_button.setEnabled(True)
            else:
                self.selected_play = None
                self.selected_event = None
                self.apply_review_button.setEnabled(False)
                self.apply_event_review_button.setEnabled(False)

    def _apply_play_review(self):
        if not self.selected_play:
            return
        event = self.selected_play
        integer_fields = {"quarter", "down", "distance", "yards_gained"}
        changes = {}
        try:
            for field, editor in self.review_fields.items():
                raw = editor.text().strip()
                if field in integer_fields:
                    value = int(raw) if raw else None
                else:
                    value = raw or None
                if value != event.get(field):
                    changes[field] = {"before": event.get(field), "after": value}
        except ValueError:
            QMessageBox.warning(
                self, "Invalid correction",
                "Quarter, down, distance, and yards gained must be whole numbers or blank.",
            )
            return
        selected_type = self.review_event_type.currentText()
        if selected_type != event.get("event_type"):
            changes["event_type"] = {"before": event.get("event_type"), "after": selected_type}
        if not changes:
            self.status.setText("No preview corrections were made.")
            return
        event.setdefault("review_changes", []).append(changes)
        for field, change in changes.items():
            event[field] = change["after"]
        event["review_status"] = "corrected_in_preview"
        language = interpret_football_language(event.get("description", ""))
        event["football_language"] = language
        event["football_signals"] = _football_signals(event.get("description", ""))
        self._refresh_views()
        self.status.setText(
            f"Preview correction applied to source record #{event.get('source_order')}; source evidence retained · no database writes"
        )
        self.detail.setText(json.dumps({
            key: event.get(key)
            for key in ("source_order", "event_type", "quarter", "clock", "down",
                        "distance", "yardline", "play_type", "possession_team_name",
                        "yards_gained", "result", "review_status")
        }, indent=2, ensure_ascii=False, default=str))

    def _apply_event_review(self):
        if not self.selected_event:
            return
        event = self.selected_event
        changes = {}
        event_type = self.event_review_type.currentText()
        if event_type != event.get("event_type"):
            changes["event_type"] = {
                "before": event.get("event_type"),
                "after": event_type,
            }
        if not changes:
            self.status.setText("No timeline-event corrections were made.")
            return
        event.setdefault("review_changes", []).append(changes)
        for field, change in changes.items():
            event[field] = change["after"]
        event["review_status"] = "corrected_in_preview"
        event["football_language"] = interpret_football_language(event.get("description", ""))
        event["football_signals"] = _football_signals(event.get("description", ""))
        self._refresh_views()
        self.status.setText(
            f"Timeline event #{event.get('source_order')} corrected in preview · original source retained · no database writes"
        )
        self.event_detail.setText(json.dumps({
            key: event.get(key)
            for key in ("source_order", "event_type", "quarter", "clock",
                        "down", "distance", "yardline", "yards_gained",
                        "result", "source_sequence", "review_status")
        }, indent=2, ensure_ascii=False, default=str))

    def _drive_summary(self):
        # Only display drive/possession facts explicitly supplied by the source.
        # Sequence gaps and turnover words are never enough to create a drive.
        source_sections = []
        source_rows = []
        for record_index, record in enumerate(self.records, start=1):
            for section in record.get("source_sections") or []:
                if section.get("section_type") != "drive_summary":
                    continue
                source_sections.append(section)
                headers = section.get("headers") or []
                for row in section.get("rows") or []:
                    values = row.get("values") if isinstance(row, dict) else row
                    values = values or []
                    pairs = [
                        f"{headers[index]}: {value}" if index < len(headers) and headers[index]
                        else str(value)
                        for index, value in enumerate(values)
                        if value not in (None, "")
                    ]
                    source_rows.append(f"Source record #{record_index} · " + (" | ".join(pairs) or str(row)))

        explicit_contexts = []
        explicit_possessions = []
        for event in self.events:
            source = event.get("source_record") or {}
            drive_context = source.get("drive_context")
            if drive_context not in (None, "", [], {}):
                explicit_contexts.append((event, drive_context))
            possession_name = source.get("possession_team_name") or event.get("possession_team_name")
            if possession_name not in (None, ""):
                explicit_possessions.append((event, possession_name))

        unresolved = [
            event for event in self.events
            if (event.get("football_signals") or {}).get("possession_status") in (
                ["possible_change_unconfirmed"],
                ["change_evidence_with_named_actor"],
            )
        ]
        reconstructed = getattr(self, "reconstructed_drives", [])
        lines = [
            "DRIVE / POSSESSION REVIEW",
            "",
            f"Source drive-chart sections: {len(source_sections)}",
            f"Rows in source drive charts: {len(source_rows)}",
            f"Reconstructed possession-sequence candidates: {len(reconstructed)}",
            f"Plays with explicit drive context: {len(explicit_contexts)}",
            f"Plays with source possession-team labels: {len(explicit_possessions)}",
            f"Possible possession changes awaiting sequence/team evidence: {len(unresolved)}",
            "",
            "SOURCE DRIVE-CHART EVIDENCE",
        ]
        lines.extend(source_rows or ["No structured source drive-chart rows were extracted."])
        lines.extend(["", "EXPLICIT DRIVE CONTEXT"])
        for event, context in explicit_contexts:
            lines.append(
                f"Play #{event.get('source_order')} · "
                f"{json.dumps(context, ensure_ascii=False, default=str)}"
            )
        if not explicit_contexts:
            lines.append("No play-level drive context was explicitly supplied.")

        lines.extend(["", "SOURCE POSSESSION-TEAM LABELS"])
        for event, team_name in explicit_possessions:
            lines.append(
                f"Play #{event.get('source_order')} · Q{event.get('quarter') or '?'} "
                f"{event.get('clock') or '--:--'} · {team_name}"
            )
        if not explicit_possessions:
            lines.append("No play-level possession-team labels were explicitly supplied.")

        lines.extend(["", "UNRESOLVED POSSESSION SIGNALS"])
        for event in unresolved[:30]:
            lines.append(
                f"#{event.get('source_order')} · Q{event.get('quarter') or '?'} "
                f"{event.get('clock') or '--:--'} · {event.get('event_type')} "
                f"· review required"
            )
        lines.extend(["", "RECONSTRUCTED POSSESSION-SEQUENCE CANDIDATES"])
        for drive in reconstructed:
            lines.append(
                f"Candidate drive {drive.get('drive_number')} · "
                f"{drive.get('possession_team_name')} · "
                f"{drive.get('play_count')} scrimmage plays · "
                f"{drive.get('yards_gained') if drive.get('yards_gained') is not None else 'yards unknown'} · "
                f"{drive.get('start_yardline') or 'start unknown'} to "
                f"{drive.get('end_yardline') or 'end unknown'} · "
                f"{drive.get('end_boundary_evidence')}"
            )
        if not reconstructed:
            lines.append("No continuous source-explicit possession sequence was available to reconstruct a candidate drive.")
        lines.extend([
            "",
            "Source drive charts are source-reported evidence. Reconstructed rows are review-only candidates built from consecutive explicit possession labels; they are not official drive boundaries.",
            "Source drive-chart team labels are not treated as verified team possession without play-level corroboration.",
            "Explicit drive context alone does not create drive boundaries; the source sequence must support the start and end.",
            "The workbench does not assign possession from turnover keywords, home/away perspective, or unverified player positions. Uncertain transitions remain unresolved.",
            "Coach review and game-context reconciliation are required before candidates become system game state.",
        ])
        return "\n".join(lines)

    def _participant_summary(self):
        role_fields = {
            "passer": "passer", "rusher": "ball_carrier",
            "receiver": "receiver", "tackler": "tackler",
            "interceptor": "interceptor", "kicker": "kicker",
            "punter": "punter", "returner": "returner",
            "player_name": "unspecified_source_identity",
        }
        lines = ["STRUCTURED PARTICIPANT EVIDENCE", ""]
        explicit_count = 0
        for event in self.events:
            record = event.get("source_record") or {}
            for source_field, role in role_fields.items():
                value = record.get(source_field)
                if not value:
                    continue
                names = value if isinstance(value, (list, tuple)) else [value]
                for name in names:
                    explicit_count += 1
                    lines.append(
                        f"Play #{event.get('source_order')} | {name} | {role} "
                        f"| explicit source field: {source_field}"
                    )

        lines.extend(["", "SOURCE PLAYER / PARTICIPANT TABLES", ""])
        table_count = 0
        for record_index, record in enumerate(self.records, start=1):
            for section in record.get("source_sections") or []:
                section_type = str(section.get("section_type") or "").casefold()
                if not any(token in section_type for token in ("player", "participant")):
                    continue
                table_count += 1
                headers = section.get("headers") or []
                lines.append(
                    f"Source record #{record_index} · {section.get('title') or section_type or 'Untitled section'}"
                )
                if headers:
                    lines.append("Columns: " + " | ".join(str(value) for value in headers))
                for row in section.get("rows") or []:
                    values = row.get("values") if isinstance(row, dict) else row
                    if isinstance(values, dict):
                        rendered = " | ".join(f"{key}: {value}" for key, value in values.items())
                    elif isinstance(values, (list, tuple)):
                        rendered = " | ".join(str(value) for value in values if value not in (None, ""))
                    else:
                        rendered = str(values or row)
                    if rendered:
                        lines.append(rendered)

        if not explicit_count:
            lines.insert(2, "No explicit participant-role fields were supplied by the play records.")
        if not table_count:
            lines.extend(["No source player/participant tables were extracted."])
        lines.extend([
            "",
            "IMPORTANT: Explicit source roles are evidence, not roster identity matches.",
            "Names found only in free text are not assigned roles. Player-stat table rows remain source-reported data.",
        ])
        return "\n".join(lines)

    def _stat_summary(self):
        sections = []
        seen = set()
        for record_index, record in enumerate(self.records, start=1):
            for key in ("source_sections", "source_table_inventory"):
                value = record.get(key)
                if not value:
                    continue
                candidates = value if isinstance(value, list) else [value]
                for section in candidates:
                    marker = json.dumps(section, sort_keys=True, default=str)
                    if marker in seen:
                        continue
                    seen.add(marker)
                    sections.append((record_index, key, section))

        stat_intelligence = (self.intelligence or {}).get("stats") or {}
        recognized = stat_intelligence.get("recognized_mappings") or []
        review = stat_intelligence.get("review_labels") or []
        lines = [
            "SOURCE-REPORTED STATISTICS",
            "",
            f"Extracted source table/section records: {len(sections)}",
            f"Recognized statistic labels: {len(recognized)}",
            f"Statistic labels needing review: {len(review)}",
            "",
        ]
        for record_index, origin, section in sections:
            if not isinstance(section, dict):
                lines.append(f"Source record #{record_index} · {origin}: {section}")
                continue
            section_type = section.get("section_type") or section.get("title") or "Unclassified section"
            lines.append(f"SOURCE RECORD #{record_index} · {section_type} ({origin})")
            headers = section.get("headers") or []
            if headers:
                lines.append("Columns: " + " | ".join(str(value) for value in headers))
            for row in section.get("rows") or []:
                values = row.get("values") if isinstance(row, dict) else row
                if isinstance(values, dict):
                    rendered = " | ".join(f"{key}: {value}" for key, value in values.items())
                elif isinstance(values, (list, tuple)):
                    rendered = " | ".join(str(value) for value in values if value not in (None, ""))
                else:
                    rendered = str(values or row)
                if rendered:
                    lines.append(rendered)
            lines.append("")

        if recognized:
            lines.extend(["RECOGNIZED SOURCE STAT LABELS"])
            for item in recognized:
                lines.append(
                    f"{item.get('source_label')} → {item.get('canonical_stat_code')} "
                    f"(confidence: {item.get('confidence', 'not supplied')})"
                )
        if review:
            lines.extend(["", "STAT LABELS NEEDING REVIEW"])
            for item in review:
                lines.append(
                    f"{item.get('source_label')} · {item.get('status') or 'unresolved'}"
                )
        lines.extend([
            "",
            "Source-reported statistics are evidence only. They are not applied as coach-owned game stats.",
            "A missing source table does not mean the game had no statistics.",
        ])
        return "\n".join(lines)


    def _source_player_candidates(self):
        candidates = []
        seen = set()
        for record in self.records:
            for section in record.get("source_sections") or []:
                kind = str(section.get("section_type") or "").casefold()
                if "player" not in kind and "participant" not in kind and "participation" not in kind and "roster" not in kind:
                    continue
                headers = section.get("headers") or []
                for row in section.get("rows") or []:
                    values = row.get("values") if isinstance(row, dict) else row
                    if isinstance(values, dict):
                        mapped = values
                    elif isinstance(values, (list, tuple)):
                        mapped = {str(headers[i]): value for i, value in enumerate(values) if i < len(headers)}
                    else:
                        continue
                    name = next((str(value).strip() for key, value in mapped.items()
                                 if any(token in str(key).casefold() for token in ("player", "athlete", "name"))
                                 and value not in (None, "")), "")
                    if not name or name.casefold() in seen:
                        continue
                    seen.add(name.casefold())
                    if "," in name:
                        last, first = [part.strip() for part in name.split(",", 1)]
                    else:
                        parts = name.split()
                        first = parts[0] if parts else ""
                        last = parts[-1] if len(parts) > 1 else ""
                    candidates.append({
                        "player_id": f"source:{len(candidates) + 1}",
                        "full_name": name,
                        "first_name": first,
                        "last_name": last,
                    })
        return candidates

    def _participant_roles_for_event(self, event, candidates):
        """Render participant roles from the shared import action interpretation."""
        source = event.get("source_record") or {}
        explicit = {
            "passer": source.get("passer"),
            "ball_carrier": source.get("rusher") or source.get("ball_carrier"),
            "receiver": source.get("receiver"),
            "tackler": source.get("tackler"),
            "interceptor": source.get("interceptor"),
            "defensive_returner": source.get("returner"),
            "kicker": source.get("kicker"),
            "punter": source.get("punter"),
        }
        roles = {key: [str(value)] if value not in (None, "") else [] for key, value in explicit.items()}
        for role in (
            "target", "target_candidate", "post_catch_carrier",
            "assisted_tackler", "sack_player", "pass_defender",
            "punt_returner", "kick_returner", "returner", "fumble_recovery",
            "forced_fumble", "lateral_passer", "lateral_receiver", "kickoff_kicker",
            "kick_blocker", "kick_recovery", "holder", "long_snapper", "punter",
        ):
            roles.setdefault(role, [])
        actions = event.get("action_sequence") or []
        if not actions:
            # Keep the review table useful for records supplied by callers
            # that have not already passed through the standalone normalizer.
            description = event.get("description") or source.get("description") or ""
            actions = _extract_action_sequence(
                description, team_labels=self.game_team_labels,
                participants=candidates
            )
        for action in actions:
            role = action.get("participant_role")
            name = action.get("source_player_name") or action.get("participant_reference")
            if not role or not name:
                continue
            name = str(name)
            if name not in roles.setdefault(role, []):
                roles[role].append(name)
            # Incomplete-pass targets belong in the familiar Receiver column,
            # while retaining their distinct target role in the action payload.
            if role in {"target", "target_candidate"} and name not in roles.setdefault("receiver", []):
                roles["receiver"].append(name)
            if role == "post_catch_carrier" and name not in roles.setdefault("ball_carrier", []):
                roles["ball_carrier"].append(name)
        return roles

    def _populate_structured_tables(self):
        """Render source tables as coach-readable rows, not label/value prose."""
        for table in (self.drives_table, self.participants_table, self.source_table):
            self._clear_table(table)
        self.source_coverage_text.setPlainText(self._source_coverage_report())

        section_rows = []
        stat_headers = []
        participant_candidates = self._analysis_participants()
        for record_index, record in enumerate(self.records, start=1):
            sections = record.get("source_sections") or []
            for section in sections:
                kind = str(section.get("section_type") or "unknown").casefold()
                headers = [str(value or "").strip() for value in section.get("headers") or []]
                for source_row in section.get("rows") or []:
                    raw_values = source_row.get("values") if isinstance(source_row, dict) else source_row
                    if isinstance(raw_values, dict):
                        mapped = {str(key): value for key, value in raw_values.items()}
                    elif isinstance(raw_values, (list, tuple)):
                        mapped = {
                            headers[index] if index < len(headers) and headers[index] else f"Column {index + 1}": value
                            for index, value in enumerate(raw_values)
                        }
                    else:
                        mapped = {"Value": raw_values}
                    section_rows.append((record_index, record, section, source_row, kind, mapped))
                    if any(token in kind for token in ("stat", "box", "scoring", "team", "player", "participation")):
                        for label in mapped:
                            if label and label not in stat_headers:
                                stat_headers.append(label)

                if "drive" in kind:
                    for source_row in section.get("rows") or []:
                        raw_values = source_row.get("values") if isinstance(source_row, dict) else source_row
                        if isinstance(raw_values, dict):
                            mapped = raw_values
                        elif isinstance(raw_values, (list, tuple)):
                            mapped = {
                                headers[index] if index < len(headers) and headers[index] else f"Column {index + 1}": value
                                for index, value in enumerate(raw_values)
                            }
                        else:
                            mapped = {"Value": raw_values}
                        def pick(*needles):
                            return next((value for key, value in mapped.items()
                                         if any(needle in str(key).casefold() for needle in needles)), None)
                        self._add_row(self.drives_table, [
                            section.get("source_table_heading") or section.get("title") or "Drive chart",
                            pick("drive", "number", "no."),
                            pick("start"),
                            pick("end"),
                            pick("plays"),
                            pick("yards", "yds"),
                            pick("result", "how", "obtained", "lost"),
                            "Source-reported · sequence verification required",
                        ], {"source_record": record, "section": section, "row": source_row, "values": mapped})

                if "player" in kind or "participant" in kind or "participation" in kind or "roster" in kind:
                    for source_row in section.get("rows") or []:
                        raw_values = source_row.get("values") if isinstance(source_row, dict) else source_row
                        if isinstance(raw_values, dict):
                            mapped = raw_values
                        elif isinstance(raw_values, (list, tuple)):
                            mapped = {
                                headers[index] if index < len(headers) and headers[index] else f"Column {index + 1}": value
                                for index, value in enumerate(raw_values)
                            }
                        else:
                            mapped = {"Value": raw_values}
                        identity = next((value for key, value in mapped.items()
                                         if any(token in str(key).casefold()
                                                for token in ("player", "athlete", "name"))), None)
                        matched_participant, identity_status = self._match_game_roster_participant(identity)
                        self._add_row(self.participants_table, [
                            source_row.get("source_row_index") if isinstance(source_row, dict) else None,
                            section.get("stat_group") or section.get("source_table_heading") or kind,
                            identity,
                            "Source statistical roster row",
                            identity_status,
                        ], {
                            "source_record": record, "section": section,
                            "row": source_row, "values": mapped,
                            "matched_game_player_id": (
                                matched_participant.get("player_id")
                                if matched_participant else None
                            ),
                        })

            self._add_row(self.source_table, [
                record_index,
                record.get("record_kind") or "event",
                record.get("source_provider_label") or record.get("source_provider_family") or self.source_kind,
                len(sections),
                "Original source evidence retained",
            ], record)

        for drive in getattr(self, "reconstructed_drives", []):
            self._add_row(self.drives_table, [
                "Reconstructed candidate",
                drive.get("drive_number"),
                drive.get("start_yardline"),
                drive.get("end_yardline"),
                drive.get("play_count"),
                drive.get("yards_gained"),
                drive.get("end_boundary_evidence"),
                "Candidate · explicit possession evidence · coach review required",
            ], drive)

        # Separate statistical domains into their own tables. Within each
        # table, preserve the source's row/column structure instead of
        # exploding every metric into a label/value paragraph.
        grouped_sections = {}
        for record_index, record, section, source_row, kind, mapped in section_rows:
            if not any(token in kind for token in ("stat", "box", "scoring", "team", "player", "participation")):
                continue
            stat_group = str(section.get("stat_group") or "").casefold()
            if kind == "team_statistics":
                group_key, group_label = "team_statistics", "Team"
            elif kind == "scoring_summary":
                group_key, group_label = "scoring_summary", "Scoring"
            elif kind == "player_statistics" and stat_group:
                group_key, group_label = "player_" + stat_group, stat_group.replace("_", " ").title()
            else:
                group_key = kind
                group_label = kind.replace("_", " ").title()
            group = grouped_sections.setdefault(group_key, {
                "label": group_label, "headers": [], "rows": [],
            })
            headers = [str(value or "").strip() for value in section.get("headers") or []]
            for header in headers:
                if header and header not in group["headers"]:
                    group["headers"].append(header)
            group["rows"].append((
                section.get("source_table_heading") or section.get("title") or group_label,
                headers, mapped, {
                    "source_record": record, "section": section,
                    "row": source_row, "values": mapped,
                },
            ))

        self.stats_tabs.clear()
        created_tables = []
        for group_key, group in grouped_sections.items():
            headers = group["headers"] or ["Value"]
            page = QWidget()
            page_layout = QVBoxLayout(page)
            table = QTableWidget(0, 1 + len(headers))
            table.setHorizontalHeaderLabels(["Source Section"] + headers)
            table.setAlternatingRowColors(True)
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            table.horizontalHeader().setStretchLastSection(True)
            self._enable_table_pagination(table, page_layout)
            page_layout.addWidget(table, 1)
            for section_title, source_headers, mapped, payload in group["rows"]:
                self._add_row(table, [section_title] + [mapped.get(header, "") for header in headers], payload)
            table.itemSelectionChanged.connect(
                lambda t=table: self._show_structured_detail(t, self.stats_detail)
            )
            self.stats_tabs.addTab(page, group["label"])
            created_tables.append(table)
        if created_tables:
            self.stats_table = created_tables[0]
        else:
            empty_stats_page = QWidget()
            empty_stats_layout = QVBoxLayout(empty_stats_page)
            self.stats_table = QTableWidget(0, 3)
            self.stats_table.setHorizontalHeaderLabels(["Source Section", "Statistic", "Value"])
            self._enable_table_pagination(self.stats_table, empty_stats_layout)
            empty_stats_layout.addWidget(self.stats_table, 1)
            self.stats_tabs.addTab(empty_stats_page, "Statistics")
        

        # Keep non-statistical structured sections (game metadata, venue,
        # weather, officials, provider summaries) visible as coach-readable
        # rows instead of retaining them only in the source archive.
        standard_section_kinds = {
            "team_statistics", "scoring_summary", "player_statistics",
            "drive_summary", "participation", "roster",
        }
        other_sections = [
            item for item in section_rows
            if item[4] not in standard_section_kinds
            and item[4] != "unclassified_embedded_data"
        ]
        if other_sections:
            other_page = QWidget()
            other_layout = QVBoxLayout(other_page)
            other_table = QTableWidget(0, 4)
            other_table.setHorizontalHeaderLabels([
                "Section", "Source Row", "Field", "Source Value",
            ])
            other_table.setAlternatingRowColors(True)
            other_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            other_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            other_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.ResizeToContents
            )
            other_table.horizontalHeader().setStretchLastSection(True)
            self._enable_table_pagination(other_table, other_layout)
            other_layout.addWidget(other_table, 1)
            for record_index, record, section, source_row, kind, mapped in other_sections:
                heading = (
                    section.get("source_table_heading")
                    or section.get("title")
                    or kind.replace("_", " ").title()
                )
                row_index = (
                    source_row.get("source_row_index")
                    if isinstance(source_row, dict) else None
                )
                for label, value in mapped.items():
                    self._add_row(other_table, [heading, row_index, label, value], {
                        "source_record": record, "section": section,
                        "row": source_row, "field": label, "value": value,
                    })
            other_table.itemSelectionChanged.connect(
                lambda t=other_table: self._show_structured_detail(t, self.stats_detail)
            )
            self.stats_tabs.addTab(other_page, "Game / Other")

        # Unknown tables remain inspectable even when their meaning cannot
        # yet be classified. Display source headers and actual sample rows.
        unknown_inventory = []
        seen_unknown = set()
        for record in self.records:
            for item in record.get("source_table_inventory") or []:
                if item.get("section_type") != "unknown":
                    continue
                identity = (
                    item.get("source_table_index"), item.get("source_table_id"),
                    item.get("source_table_heading"),
                )
                if identity in seen_unknown:
                    continue
                seen_unknown.add(identity)
                unknown_inventory.append((record, item))
        if unknown_inventory:
            unknown_page = QWidget()
            unknown_layout = QVBoxLayout(unknown_page)
            unknown_table = QTableWidget(0, 5)
            unknown_table.setHorizontalHeaderLabels([
                "Source Table", "Rows", "Columns", "Headers", "Sample Rows",
            ])
            unknown_table.setAlternatingRowColors(True)
            unknown_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            unknown_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            unknown_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.ResizeToContents
            )
            unknown_table.horizontalHeader().setStretchLastSection(True)
            self._enable_table_pagination(unknown_table, unknown_layout)
            unknown_layout.addWidget(unknown_table, 1)
            for record, item in unknown_inventory:
                label = (
                    item.get("source_table_heading")
                    or item.get("source_table_caption")
                    or item.get("source_table_id")
                    or f"Table {item.get('source_table_index')}"
                )
                headers = item.get("unclassified_headers") or []
                samples = item.get("unclassified_sample_rows") or []
                self._add_row(unknown_table, [
                    label, item.get("row_count", 0), item.get("column_count", 0),
                    " | ".join(str(value) for value in headers),
                    " / ".join(" | ".join(str(value) for value in row) for row in samples),
                ], {"source_record": record, "source_table": item})
            unknown_table.itemSelectionChanged.connect(
                lambda t=unknown_table: self._show_structured_detail(t, self.stats_detail)
            )
            self.stats_tabs.addTab(unknown_page, "Unclassified Source")

        # Embedded JSON arrays with unknown semantics are shown separately
        # from classified statistical sections; their rows remain source evidence,
        # not approved plays or canonical statistics.
        unknown_embedded = []
        seen_embedded = set()
        for record in self.records:
            for item in record.get("source_sections") or []:
                if item.get("section_type") != "unclassified_embedded_data":
                    continue
                identity = (
                    item.get("source_json_script_index"),
                    tuple(item.get("source_json_path") or ()),
                )
                if identity in seen_embedded:
                    continue
                seen_embedded.add(identity)
                unknown_embedded.append((record, item))
        if unknown_embedded:
            embedded_page = QWidget()
            embedded_layout = QVBoxLayout(embedded_page)
            embedded_table = QTableWidget(0, 5)
            embedded_table.setHorizontalHeaderLabels([
                "Embedded Section", "Rows", "Fields", "Field Names", "Sample Rows",
            ])
            embedded_table.setAlternatingRowColors(True)
            embedded_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            embedded_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            embedded_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.ResizeToContents
            )
            embedded_table.horizontalHeader().setStretchLastSection(True)
            self._enable_table_pagination(embedded_table, embedded_layout)
            embedded_layout.addWidget(embedded_table, 1)
            for record, item in unknown_embedded:
                headers = item.get("headers") or []
                samples = []
                for row in (item.get("rows") or [])[:3]:
                    values = row.get("values") or []
                    samples.append(" | ".join(
                        str(value)[:100] for value in values[:10]
                        if value not in (None, "")
                    ))
                self._add_row(embedded_table, [
                    item.get("title") or ".".join(
                        str(part) for part in item.get("source_json_path") or []
                    ),
                    item.get("row_count", len(item.get("rows") or [])),
                    len(headers), " | ".join(str(value) for value in headers[:16]),
                    " / ".join(samples),
                ], {"source_record": record, "section": item})
            embedded_table.itemSelectionChanged.connect(
                lambda t=embedded_table: self._show_structured_detail(t, self.stats_detail)
            )
            self.stats_tabs.addTab(embedded_page, "Unclassified Embedded Data")

        role_labels = {
            "passer": "Passer", "ball_carrier": "Ball carrier", "receiver": "Receiver",
            "target": "Intended target", "target_candidate": "Possible intended target",
            "post_catch_carrier": "Post-catch ball carrier",
            "tackler": "Tackler", "assisted_tackler": "Assisted tackler",
            "sack_player": "Sack", "pass_defender": "Pass defender", "interceptor": "Interceptor",
            "defensive_returner": "Defensive returner", "punt_returner": "Punt returner",
            "kick_returner": "Kick returner", "returner": "Returner",
            "kicker": "Kicker", "punter": "Punter", "fumble_recovery": "Fumble recovery",
            "forced_fumble": "Forced fumble",
        }
        for event in self.events:
            roles = self._participant_roles_for_event(event, participant_candidates)
            for role_code, names in roles.items():
                for name in names:
                    matched_participant, identity_status = self._match_game_roster_participant(name)
                    self._add_row(self.participants_table, [
                        event.get("source_order"), event.get("event_type"), name,
                        role_labels.get(role_code, role_code.replace("_", " ").title()),
                        identity_status,
                    ], {
                        "event": event, "name": name, "role": role_code,
                        "matched_game_player_id": (
                            matched_participant.get("player_id")
                            if matched_participant else None
                        ),
                    })

        self.drives_detail.setPlainText(self._drive_summary())
        if not self.drives_table.rowCount():
            self.drives_detail.setPlainText("No source drive chart or evidence-backed possession sequence was available. Drive boundaries remain unresolved; none are invented.")
        if not self.participants_table.rowCount():
            self.participants_detail.setPlainText("No structured participant identities or player-stat rows were extracted. Names are not guessed from free text.")
        if not self.stats_table.rowCount():
            self.stats_detail.setPlainText("No structured statistical rows were extracted. Absence of a table does not mean zero statistics.")
        if not self.source_table.rowCount():
            self.source_detail.setPlainText("Extract a source to inspect its record inventory.")

    @staticmethod
    def _bounded_evidence_for_display(value, max_string=8_000, max_items=100, depth=0):
        """Bound nested evidence before serialization, not after allocating it."""
        if isinstance(value, str):
            if len(value) > max_string:
                return value[:max_string] + "… [display truncated; full value remains in source archive]"
            return value
        if depth >= 8:
            return "[nested evidence omitted from detail view; retained in source archive]"
        if isinstance(value, dict):
            items = list(value.items())
            bounded = {
                str(key): PbpWorkbenchWidget._bounded_evidence_for_display(
                    item, max_string=max_string, max_items=max_items, depth=depth + 1
                )
                for key, item in items[:max_items]
            }
            if len(items) > max_items:
                bounded["_display_omitted_key_count"] = len(items) - max_items
            return bounded
        if isinstance(value, (list, tuple)):
            bounded = [
                PbpWorkbenchWidget._bounded_evidence_for_display(
                    item, max_string=max_string, max_items=max_items, depth=depth + 1
                )
                for item in value[:max_items]
            ]
            if len(value) > max_items:
                bounded.append(f"[display omitted {len(value) - max_items} additional items]")
            return bounded
        return value

    def _show_structured_detail(self, table, view):
        row = table.currentRow()
        if row < 0:
            return
        item = table.item(row, 0)
        payload = item.data(Qt.ItemDataRole.UserRole) if item else None
        if payload is None:
            return
        payload = self._resolve_table_payload(payload)
        if table is self.source_table:
            # The Source Evidence page resolves the selected record on demand.
            # Other tables never retain this complete archive object in Qt.
            display_payload = payload.get("source_record", payload)
        else:
            display_payload = {
                key: payload.get(key)
                for key in ("section", "row", "values", "name", "role", "source_field")
                if key in payload
            }
            for key in ("event", "source_record"):
                source_event = payload.get(key)
                if not isinstance(source_event, dict):
                    continue
                display_payload[key] = {
                    field: source_event.get(field)
                    for field in (
                        "source_order", "event_type", "quarter", "clock", "down",
                        "distance", "yardline", "play_type", "possession_team_name",
                        "yards_gained", "result", "review_status",
                    )
                }
        display_payload = self._bounded_evidence_for_display(display_payload)
        rendered = json.dumps(
            display_payload, indent=2, ensure_ascii=False, default=str
        )
        # Full evidence remains in self.records. Keep the Qt detail widget
        # bounded so selecting a record with megabytes of embedded HTML/text
        # cannot allocate another equally large display string.
        detail_limit = 250_000
        if len(rendered) > detail_limit:
            rendered = (
                rendered[:detail_limit]
                + "\\n\\n[Display truncated for UI safety; complete evidence remains retained in the source archive.]"
            )
        view.setPlainText(rendered)

    @staticmethod
    def _source_review_key(item_type, item):
        """Stable key for a review decision, tied to source evidence rather than row order."""
        if item_type == "player_identity":
            evidence = sorted(str(value) for value in item.get("evidence_refs") or [])
            fallback = json.dumps({
                "roles": sorted(str(value) for value in item.get("roles") or []),
                "candidates": sorted({
                    str(value)
                    for field in (
                        "candidate_player_ids", "name_match_candidate_player_ids",
                        "near_name_candidate_player_ids",
                        "source_identifier_candidate_player_ids",
                    )
                    for value in item.get(field) or []
                }),
            }, sort_keys=True)
            return "player:" + json.dumps([
                str(item.get("source_name") or "").strip().casefold(),
                evidence or [fallback],
            ], ensure_ascii=False, separators=(",", ":"))
        if item_type == "team_attribution":
            return "team:" + json.dumps([
                str(item.get("attribution_type") or ""),
                str(item.get("evidence_ref") or ""),
                str(item.get("source_label") or ""),
                str(item.get("source_value") or ""),
            ], ensure_ascii=False, separators=(",", ":"))
        raise ValueError("Unsupported source review item type.")

    @staticmethod
    def _source_review_snapshot(item_type, item):
        if item_type == "player_identity":
            return {
                "source_name": item.get("source_name"),
                "evidence_refs": sorted(str(value) for value in item.get("evidence_refs") or []),
                "candidate_player_ids": sorted(
                    str(value) for value in item.get("candidate_player_ids") or []
                ),
                "name_match_candidate_player_ids": sorted(
                    str(value) for value in item.get("name_match_candidate_player_ids") or []
                ),
                "near_name_candidate_player_ids": sorted(
                    str(value) for value in item.get("near_name_candidate_player_ids") or []
                ),
                "source_identifier_candidate_player_ids": sorted(
                    str(value) for value in item.get("source_identifier_candidate_player_ids") or []
                ),
                "source_player_ids": sorted(
                    str(value) for value in item.get("source_player_ids") or []
                ),
                "roles": sorted(str(value) for value in item.get("roles") or []),
                "jersey_numbers": sorted(str(value) for value in item.get("jersey_numbers") or []),
                "source_evidence_fingerprint": (
                    item.get("source_evidence_fingerprint")
                    or hashlib.sha256(
                        json.dumps(
                            item.get("source_evidence") or [],
                            sort_keys=True,
                            ensure_ascii=False,
                            default=str,
                        ).encode("utf-8", errors="replace")
                    ).hexdigest()
                ),
            }
        return {
            "attribution_type": item.get("attribution_type"),
            "source_label": item.get("source_label"),
            "source_value": item.get("source_value"),
            "source_excerpt": item.get("source_excerpt"),
            "evidence_ref": item.get("evidence_ref"),
            "candidate_team_ids": sorted(
                str(value) for value in item.get("candidate_team_ids") or []
            ),
            "candidate_teams": sorted(
                str(value) for value in item.get("candidate_teams") or []
            ),
        }

    def _refresh_source_review_coverage(self):
        document = self.game_source_document or {}
        coverage = document.setdefault("coverage", {})
        identities = document.get("player_identities") or []
        attributions = document.get("team_attributions") or []
        coverage["identity_review_statuses"] = {
            status: sum(
                1 for item in identities
                if item.get("identity_review_status", "not_reviewed") == status
            )
            for status in ("not_reviewed", "accepted", "rejected", "ignored", "corrected")
        }
        coverage["team_attribution_coverage_statuses"] = {
            "source_reported": len(attributions),
            "candidate": sum(
                1 for item in attributions
                if item.get("team_assignment_status") == "candidate"
            ),
            "resolved": sum(
                1 for item in attributions
                if item.get("team_assignment_status") == "resolved"
                and item.get("selected_team_id") is not None
                and item.get("review_status") in {"accepted", "corrected", "confirmed"}
            ),
            "unresolved": sum(
                1 for item in attributions
                if item.get("team_assignment_status") == "unresolved"
            ),
            "rejected": sum(
                1 for item in attributions
                if item.get("team_assignment_status") == "rejected"
            ),
            "ignored": sum(
                1 for item in attributions
                if item.get("team_assignment_status") == "ignored"
            ),
            "semantics": (
                "A source team match is a candidate, not a resolved assignment. "
                "Accepted or corrected assignments are resolved only after an explicit human decision."
            ),
        }
        document["review_history"] = self.source_review_history

    def _reapply_source_review_history(self):
        """Reapply decisions only when the same source evidence is still present."""
        document = self.game_source_document or {}
        collections = {
            "player_identity": document.get("player_identities") or [],
            "team_attribution": document.get("team_attributions") or [],
        }
        indexed = {}
        for item_type, items in collections.items():
            for item in items:
                indexed[(item_type, self._source_review_key(item_type, item))] = item
        latest = {}
        for entry in self.source_review_history:
            key = (entry.get("item_type"), entry.get("item_key"))
            if key in indexed:
                latest[key] = entry
        participants = {
            str(person.get("player_id", person.get("id"))): person
            for person in self.game_participants
            if person.get("player_id", person.get("id")) is not None
        }
        teams = {
            str(team.get("id")): team for team in self.game_teams
            if team.get("id") is not None
        }
        for key, entry in latest.items():
            item_type = key[0]
            item = indexed[key]
            if entry.get("source_snapshot") != self._source_review_snapshot(item_type, item):
                continue
            after = entry.get("after_payload")
            action = str(entry.get("action") or "").casefold()
            if not isinstance(after, dict):
                continue
            if item_type == "player_identity":
                selected_id = after.get("selected_player_id")
                if action in {"accepted", "corrected"}:
                    selected_key = str(selected_id) if selected_id is not None else ""
                    if selected_key not in participants:
                        continue
                    candidate_ids = {
                        str(value)
                        for field in (
                            "candidate_player_ids", "name_match_candidate_player_ids",
                            "near_name_candidate_player_ids",
                            "source_identifier_candidate_player_ids",
                        )
                        for value in item.get(field) or []
                    }
                    if action == "accepted" and selected_key not in candidate_ids:
                        continue
                elif action in {"rejected", "ignored"}:
                    if selected_id is not None:
                        continue
                else:
                    continue
                allowed_fields = {
                    "selected_player_id", "resolved_player_name",
                    "identity_resolution_status", "identity_review_status",
                    "review_status",
                }
            else:
                selected_id = after.get("selected_team_id")
                if action in {"accepted", "corrected"}:
                    selected_key = str(selected_id) if selected_id is not None else ""
                    if selected_key not in teams:
                        continue
                    candidate_ids = {
                        str(value) for value in item.get("candidate_team_ids") or []
                    }
                    if action == "accepted" and selected_key not in candidate_ids:
                        continue
                elif action in {"rejected", "ignored"}:
                    if selected_id is not None:
                        continue
                else:
                    continue
                allowed_fields = {
                    "selected_team_id", "selected_team_name",
                    "team_assignment_status", "review_status",
                }
            item.update({
                field: deepcopy(value)
                for field, value in after.items()
                if field in allowed_fields
            })
        document["review_history"] = self.source_review_history
        self._refresh_source_review_coverage()

    def _record_source_review_decision(self, item_type, item_key, action, selected_id=None):
        """Apply a local preview decision and append an auditable before/after event."""
        action = str(action or "").casefold()
        if action not in {"accepted", "rejected", "ignored", "corrected"}:
            raise ValueError("Choose Accept, Reject, Ignore, or Correct.")
        document = self.game_source_document or {}
        collection_key = (
            "player_identities" if item_type == "player_identity"
            else "team_attributions" if item_type == "team_attribution"
            else None
        )
        if collection_key is None:
            raise ValueError("Unsupported source review item type.")
        item = next((
            candidate for candidate in document.get(collection_key) or []
            if self._source_review_key(item_type, candidate) == item_key
        ), None)
        if item is None:
            raise ValueError("The selected source evidence is no longer present.")
        source_snapshot = self._source_review_snapshot(item_type, item)
        before = {
            key: deepcopy(item.get(key))
            for key in (
                ("selected_player_id", "resolved_player_name", "identity_resolution_status",
                 "identity_review_status", "review_status")
                if item_type == "player_identity"
                else ("selected_team_id", "selected_team_name", "team_assignment_status",
                      "review_status", "status")
            )
        }
        if item_type == "player_identity":
            participants = {
                str(person.get("player_id", person.get("id"))): person
                for person in self.game_participants
                if person.get("player_id", person.get("id")) is not None
            }
            if action in {"accepted", "corrected"}:
                selected_key = str(selected_id) if selected_id is not None else ""
                person = participants.get(selected_key)
                if person is None:
                    raise ValueError("Choose a player from this game's roster.")
                candidate_ids = {
                    str(value)
                    for field in (
                        "candidate_player_ids", "name_match_candidate_player_ids",
                        "near_name_candidate_player_ids",
                        "source_identifier_candidate_player_ids",
                    )
                    for value in item.get(field) or []
                }
                if action == "accepted" and selected_key not in candidate_ids:
                    raise ValueError(
                        "Accept is limited to a player already listed as a source-supported candidate. "
                        "Use Correct to choose a different game-roster player."
                    )
                after = {
                    "selected_player_id": person.get("player_id", person.get("id")),
                    "resolved_player_name": person.get("full_name") or " ".join(filter(
                        None, (person.get("first_name"), person.get("last_name"))
                    )),
                    "identity_resolution_status": action,
                    "identity_review_status": action,
                    "review_status": action,
                }
            else:
                after = {
                    "selected_player_id": None,
                    "resolved_player_name": None,
                    "identity_resolution_status": action,
                    "identity_review_status": action,
                    "review_status": action,
                }
        else:
            teams = {
                str(team.get("id")): team for team in self.game_teams
                if team.get("id") is not None
            }
            if action in {"accepted", "corrected"}:
                selected_key = str(selected_id) if selected_id is not None else ""
                team = teams.get(selected_key)
                if team is None:
                    raise ValueError("Choose a team from this game's home/away team context.")
                candidate_ids = {
                    str(value) for value in item.get("candidate_team_ids") or []
                }
                if action == "accepted" and selected_key not in candidate_ids:
                    raise ValueError(
                        "Accept is limited to a source-supported team candidate. "
                        "Use Correct to choose a different game team."
                    )
                after = {
                    "selected_team_id": team.get("id"),
                    "selected_team_name": team.get("name"),
                    "team_assignment_status": "resolved",
                    "review_status": action,
                }
            else:
                after = {
                    "selected_team_id": None,
                    "selected_team_name": None,
                    "team_assignment_status": action,
                    "review_status": action,
                }
        item.update(deepcopy(after))
        entry = {
            "item_type": item_type,
            "item_key": item_key,
            "action": action,
            "reviewed_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "reviewer_user_id": self.reviewer_user_id,
            "source_snapshot": source_snapshot,
            "before_payload": before,
            "after_payload": deepcopy(after),
        }
        self.source_review_history.append(entry)
        document["review_history"] = self.source_review_history
        current_source_identity = getattr(self, "_last_loaded_source_identity", None)
        if current_source_identity is not None:
            self._source_review_sessions[current_source_identity] = deepcopy(
                self.source_review_history
            )
        self._refresh_source_review_coverage()
        return entry

    def _populate_identity_team_review(self):
        document = self.game_source_document or {}
        self._clear_table(self.identity_review_table)
        self._clear_table(self.team_review_table)
        participants = {
            str(person.get("player_id", person.get("id"))): person
            for person in self.game_participants
            if person.get("player_id", person.get("id")) is not None
        }
        participant_labels = {}
        for player_id, person in participants.items():
            label = person.get("full_name") or " ".join(filter(
                None, (person.get("first_name"), person.get("last_name"))
            )) or f"Player {player_id}"
            team_name = person.get("team_name")
            jersey = person.get("jersey_number_snapshot")
            if team_name:
                label += f" · {team_name}"
            if jersey not in (None, ""):
                label += f" · #{jersey}"
            participant_labels[player_id] = label
        label_counts = {
            label: sum(1 for value in participant_labels.values() if value == label)
            for label in participant_labels.values()
        }
        self.identity_player_choice.blockSignals(True)
        self.identity_player_choice.clear()
        self.identity_player_choice.addItem("Select a game-roster player", None)
        for player_id, label in participant_labels.items():
            if label_counts[label] > 1:
                label += f" · Player ID {player_id}"
            self.identity_player_choice.addItem(label, player_id)
        self.identity_player_choice.blockSignals(False)

        for identity in document.get("player_identities") or []:
            exact_candidate_ids = list(dict.fromkeys(
                list(identity.get("candidate_player_ids") or [])
                + list(identity.get("name_match_candidate_player_ids") or [])
            ))
            source_id_candidate_ids = list(
                identity.get("source_identifier_candidate_player_ids") or []
            )
            spelling_candidate_ids = list(
                identity.get("near_name_candidate_player_ids") or []
            )
            candidate_ids = list(dict.fromkeys(
                exact_candidate_ids + source_id_candidate_ids + spelling_candidate_ids
            ))
            candidate_names = list(identity.get("candidate_names") or [])
            candidate_labels = []
            for candidate_index, player_id in enumerate(candidate_ids):
                person = participants.get(str(player_id), {})
                label = person.get("full_name") or " ".join(filter(
                    None, (person.get("first_name"), person.get("last_name"))
                ))
                if not label and candidate_index < len(candidate_names):
                    label = candidate_names[candidate_index]
                label = label or str(player_id)
                if player_id in source_id_candidate_ids and player_id not in exact_candidate_ids:
                    label += " · source ID suggestion"
                elif player_id in spelling_candidate_ids and player_id not in exact_candidate_ids:
                    label += " · possible spelling"
                if person.get("team_name"):
                    label += f" · {person['team_name']}"
                if person.get("jersey_number_snapshot") not in (None, ""):
                    label += f" · #{person['jersey_number_snapshot']}"
                candidate_labels.append(label)
            roles = ", ".join(identity.get("roles") or []) or "not specified"
            decision = identity.get("identity_review_status") or "not_reviewed"
            key = self._source_review_key("player_identity", identity)
            self._add_row(self.identity_review_table, [
                identity.get("source_name"),
                identity.get("status"),
                ", ".join(str(value) for value in candidate_labels) or "No roster candidate",
                roles,
                decision,
                "; ".join(identity.get("evidence_refs") or [])[:240],
            ], {"item_type": "player_identity", "item_key": key})
        self.accept_identity_button.setEnabled(False)
        self.reject_identity_button.setEnabled(False)
        self.ignore_identity_button.setEnabled(False)
        self.correct_identity_button.setEnabled(False)

        self.team_choice.blockSignals(True)
        self.team_choice.clear()
        self.team_choice.addItem("Select a game team", None)
        for team in self.game_teams:
            if team.get("id") is not None:
                team_label = team.get("name") or f"Team {team.get('id')}"
                if team.get("abbreviation"):
                    team_label += f" ({team['abbreviation']})"
                if team.get("game_role"):
                    team_label += f" · {team['game_role']}"
                self.team_choice.addItem(team_label, team.get("id"))
        self.team_choice.blockSignals(False)
        all_attributions = document.get("team_attributions") or []
        for attribution in all_attributions[:200]:
            key = self._source_review_key("team_attribution", attribution)
            self._add_row(self.team_review_table, [
                attribution.get("attribution_type"),
                attribution.get("source_value"),
                ", ".join(attribution.get("candidate_teams") or []) or "No team candidate",
                attribution.get("selected_team_name") or attribution.get("selected_team_id") or "None",
                attribution.get("review_status") or "not_reviewed",
                attribution.get("evidence_ref"),
            ], {"item_type": "team_attribution", "item_key": key})
        self.accept_team_button.setEnabled(False)
        self.reject_team_button.setEnabled(False)
        self.ignore_team_button.setEnabled(False)
        self.correct_team_button.setEnabled(False)

    def _show_identity_review_detail(self):
        row = self.identity_review_table.currentRow()
        selected = self.identity_review_table.item(row, 0) if row >= 0 else None
        payload = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        identity = next((
            item for item in (self.game_source_document or {}).get("player_identities") or []
            if payload and self._source_review_key("player_identity", item) == payload.get("item_key")
        ), None)
        if identity is None:
            self.identity_review_detail.clear()
            for button in (self.accept_identity_button, self.reject_identity_button,
                           self.ignore_identity_button, self.correct_identity_button):
                button.setEnabled(False)
            return
        identity_detail = deepcopy(identity)
        identity_detail["review_history"] = [
            entry for entry in self.source_review_history
            if isinstance(entry, dict)
            and entry.get("item_type") == "player_identity"
            and entry.get("item_key") == payload.get("item_key")
        ]
        self.identity_review_detail.setPlainText(
            json.dumps(identity_detail, indent=2, ensure_ascii=False, default=str)
        )
        exact_candidate_ids = list(dict.fromkeys(
            list(identity.get("candidate_player_ids") or [])
            + list(identity.get("name_match_candidate_player_ids") or [])
        ))
        all_candidate_ids = list(dict.fromkeys(
            exact_candidate_ids
            + list(identity.get("source_identifier_candidate_player_ids") or [])
            + list(identity.get("near_name_candidate_player_ids") or [])
        ))
        candidate_ids = {str(value) for value in all_candidate_ids}
        preferred = (
            str(exact_candidate_ids[0])
            if len(exact_candidate_ids) == 1 else None
        )
        index = self.identity_player_choice.findData(preferred)
        self.identity_player_choice.setCurrentIndex(index if index >= 0 else 0)
        self.accept_identity_button.setEnabled(bool(candidate_ids))
        self.reject_identity_button.setEnabled(True)
        self.ignore_identity_button.setEnabled(True)
        self.correct_identity_button.setEnabled(bool(self.game_participants))

    def _show_team_review_detail(self):
        row = self.team_review_table.currentRow()
        selected = self.team_review_table.item(row, 0) if row >= 0 else None
        payload = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        attribution = next((
            item for item in (self.game_source_document or {}).get("team_attributions") or []
            if payload and self._source_review_key("team_attribution", item) == payload.get("item_key")
        ), None)
        if attribution is None:
            self.team_review_detail.clear()
            for button in (self.accept_team_button, self.reject_team_button,
                           self.ignore_team_button, self.correct_team_button):
                button.setEnabled(False)
            return
        team_detail = deepcopy(attribution)
        team_detail["review_history"] = [
            entry for entry in self.source_review_history
            if isinstance(entry, dict)
            and entry.get("item_type") == "team_attribution"
            and entry.get("item_key") == payload.get("item_key")
        ]
        self.team_review_detail.setPlainText(
            json.dumps(team_detail, indent=2, ensure_ascii=False, default=str)
        )
        candidate_ids = {str(value) for value in attribution.get("candidate_team_ids") or []}
        preferred = next(iter(candidate_ids), None) if len(candidate_ids) == 1 else None
        index = self.team_choice.findData(preferred)
        self.team_choice.setCurrentIndex(index if index >= 0 else 0)
        self.accept_team_button.setEnabled(bool(candidate_ids))
        self.reject_team_button.setEnabled(True)
        self.ignore_team_button.setEnabled(True)
        self.correct_team_button.setEnabled(bool(self.game_teams))

    def _apply_identity_review(self, action):
        row = self.identity_review_table.currentRow()
        selected = self.identity_review_table.item(row, 0) if row >= 0 else None
        payload = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        if not payload:
            return
        try:
            self._record_source_review_decision(
                "player_identity", payload["item_key"], action,
                self.identity_player_choice.currentData(),
            )
        except ValueError as error:
            QMessageBox.warning(self, "Player Identity Review", str(error))
            return
        self._refresh_views()

    def _apply_team_review(self, action):
        row = self.team_review_table.currentRow()
        selected = self.team_review_table.item(row, 0) if row >= 0 else None
        payload = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        if not payload:
            return
        try:
            self._record_source_review_decision(
                "team_attribution", payload["item_key"], action,
                self.team_choice.currentData(),
            )
        except ValueError as error:
            QMessageBox.warning(self, "Team Attribution Review", str(error))
            return
        self._refresh_views()

    def _populate_game_document(self):
        document = self.game_source_document or {}
        coverage = document.get("coverage") or {}
        lines = [
            "RECONSTRUCTED GAME DOCUMENT",
            "",
            f"Source: {document.get('source_kind', self.source_kind)}",
            f"Source records: {coverage.get('source_record_count', 0)}",
            f"Reconstructed sections: {coverage.get('reconstructed_section_count', 0)}",
            f"Source facts retained: {coverage.get('source_fact_count', 0)}",
            f"Tables discovered / recognized / unclassified: "
            f"{coverage.get('discovered_table_count', 0)} / "
            f"{coverage.get('recognized_table_count', 0)} / "
            f"{coverage.get('unclassified_table_count', 0)}",
            f"Pages discovered: {', '.join(coverage.get('discovered_pages') or []) or 'Not reported'}",
            f"Unavailable pages: {', '.join(coverage.get('unavailable_pages') or []) or 'None reported'}",
            f"Extraction warnings: {coverage.get('extraction_warning_count', 0)}",
            "",
            "SOURCE COVERAGE STATES",
        ]
        for status, count in sorted((coverage.get("coverage_statuses") or {}).items()):
            lines.append(f"{status.replace('_', ' ').title()}: {count}")
        not_assessable = coverage.get("coverage_statuses_not_assessable") or []
        if not_assessable:
            lines.append(
                "Not assessable without a source-specific expected-field manifest: "
                + ", ".join(not_assessable)
            )
        lines.extend(["", "TABLE COVERAGE STATES"])
        for status, count in sorted((coverage.get("table_coverage_statuses") or {}).items()):
            lines.append(f"{status.replace('_', ' ').title()}: {count}")
        row_stages = coverage.get("table_processing_stages") or {}
        lines.extend(["", "ROW AND FIELD PROCESSING COVERAGE"])
        for key in (
            "rows_discovered", "rows_extracted", "rows_with_extracted_fields",
            "rows_with_interpreted_fields", "rows_with_mapped_fields",
            "rows_with_unresolved_fields", "rows_with_excluded_fields",
        ):
            if key in row_stages:
                lines.append(f"{key.replace('_', ' ').title()}: {row_stages[key]}")
        field_stages = row_stages.get("field_processing_stages") or {}
        for key, count in sorted(field_stages.items()):
            lines.append(f"Fields {key.replace('_', ' ')}: {count}")
        if row_stages.get("row_metric_semantics"):
            lines.append(str(row_stages["row_metric_semantics"]))
        lines.extend(["", "PAGE COVERAGE STATES"])
        for status, count in sorted((coverage.get("page_coverage_statuses") or {}).items()):
            lines.append(f"{status.replace('_', ' ').title()}: {count}")
        lines.extend(["", "PLAYER IDENTITY COVERAGE STATES"])
        for status, count in sorted((coverage.get("identity_coverage_statuses") or {}).items()):
            lines.append(f"{status.replace('_', ' ').title()}: {count}")
        lines.extend(["", "TEAM ATTRIBUTION COVERAGE STATES"])
        for status, count in sorted((coverage.get("team_attribution_coverage_statuses") or {}).items()):
            lines.append(f"{status.replace('_', ' ').title()}: {count}")
        game_identity = coverage.get("game_identity_validation") or {}
        lines.extend(["", "SOURCE GAME IDENTITY VALIDATION"])
        lines.append(f"Overall: {game_identity.get('status', 'not assessed')}")
        for role in ("home_team", "away_team"):
            role_result = game_identity.get(role) or {}
            lines.append(
                f"{role.replace('_', ' ').title()}: expected "
                f"{role_result.get('expected_team_name') or 'not supplied'} · "
                f"source {', '.join(str(value) for value in role_result.get('source_values') or []) or 'not provided'} · "
                f"{role_result.get('status', 'not assessed')}"
            )
        if game_identity.get("unresolved_attributions"):
            lines.append(
                f"Unresolved source team labels: {len(game_identity['unresolved_attributions'])}"
            )
        if game_identity.get("semantics"):
            lines.append(str(game_identity["semantics"]))
        lines.extend(["", "TABLE INVENTORY COVERAGE"])
        inventory = document.get("table_inventory") or []
        for table in inventory[:100]:
            lines.append(
                f"Table {table.get('source_table_index')} · page {table.get('source_page')} · "
                f"{table.get('title') or 'Untitled'} · {table.get('section_type')} · "
                f"{table.get('coverage_status', 'status unavailable')} · "
                f"{table.get('matched_section_count', 0)} extracted section(s)"
            )
        if len(inventory) > 100:
            lines.append(
                f"Showing first 100 of {len(inventory)} discovered tables in this view."
            )
        lines.extend(["", "GAME TEAMS"])
        for team in document.get("teams") or []:
            lines.append(
                f"{team.get('name') or 'Unknown team'}"
                + (f" ({team.get('abbreviation')})" if team.get("abbreviation") else "")
                + (f" · aliases: {', '.join(team.get('aliases') or [])}" if team.get("aliases") else "")
            )
        if not document.get("teams"):
            lines.append("No host game teams supplied; source team labels remain evidence until resolved.")
        lines.extend(["", "EXPLICIT TEAM ATTRIBUTION EVIDENCE"])
        all_attributions = document.get("team_attributions") or []
        for attribution in all_attributions[:200]:
            candidates = ", ".join(attribution.get("candidate_teams") or []) or "not resolved to a host team"
            confidence = attribution.get("confidence")
            confidence_label = (
                f"{confidence:.2f}" if isinstance(confidence, (int, float))
                else "not calibrated"
            )
            lines.append(
                f"{attribution.get('attribution_type')} · "
                f"{attribution.get('source_label')}: {attribution.get('source_value')} · "
                f"{attribution.get('status')} · assignment "
                f"{attribution.get('team_assignment_status', 'unresolved')} · confidence "
                f"{confidence_label} ({attribution.get('confidence_basis')}) · "
                f"candidates: {candidates} · "
                f"selected team {attribution.get('selected_team_name') or attribution.get('selected_team_id') or 'none'} · "
                f"review {attribution.get('review_status', 'not_reviewed')} · "
                f"{attribution.get('evidence_ref')}"
            )
        lines.append(
            f"Human team-attribution decisions recorded: "
            f"{sum(1 for item in document.get('team_attributions') or [] if item.get('review_status') not in (None, 'not_reviewed'))}"
        )
        if len(all_attributions) > 200:
            lines.append(
                f"Showing first 200 of {len(all_attributions)} team attributions; "
                "use the paginated Source Review table for individual decisions."
            )
        if not all_attributions:
            lines.append("No explicit team-attribution fields were exposed by the source adapters.")
        if coverage.get("extraction_warnings"):
            lines.extend(["", "SOURCE EXTRACTION WARNINGS"])
            lines.extend("• " + str(item) for item in coverage.get("extraction_warnings") or [])
        page_diagnostics = coverage.get("page_extraction_diagnostics") or []
        if page_diagnostics:
            lines.extend(["", "PDF PAGE EXTRACTION DIAGNOSTICS"])
            for item in page_diagnostics[:200]:
                lines.append(
                    f"Page {item.get('page_number')} · selectable text "
                    f"{item.get('selectable_text_status')} "
                    f"({item.get('selectable_word_count', 0)} words) · "
                    f"OCR attempted {item.get('ocr_attempted')} · "
                    f"OCR status {item.get('ocr_status')} · "
                    f"OCR-added lines {item.get('ocr_added_line_count', 0)}"
                    + (f" · {item.get('error')}" if item.get("error") else "")
                )
        lines.extend(["", "PLAYER IDENTITY RESOLUTION",
                      f"Matched: {coverage.get('matched_player_count', 0)} · "
                      f"Ambiguous: {coverage.get('ambiguous_player_count', 0)} · "
                      f"Unmatched / team-only: {coverage.get('unmatched_player_count', 0)}", ""])
        all_identities = document.get("player_identities") or []
        lines.append(
            f"Human identity decisions recorded: "
            f"{sum(1 for item in document.get('player_identities') or [] if item.get('identity_review_status') not in (None, 'not_reviewed'))}"
        )
        for player in all_identities[:200]:
            teams = ", ".join(player.get("candidate_teams") or []) or "team unresolved"
            candidates = ", ".join(player.get("candidate_names") or []) or "no roster match"
            identity_confidence = player.get("confidence")
            confidence_label = (
                f"{identity_confidence:.2f}"
                if isinstance(identity_confidence, (int, float))
                else "not calibrated"
            )
            lines.append(
                f"{player.get('source_name')} · {player.get('status')} · "
                f"confidence {confidence_label} "
                f"({player.get('confidence_basis')}) · "
                f"candidate: {candidates} · team: {teams} · "
                f"roles: {', '.join(player.get('roles') or []) or 'not specified'} · "
                f"decision: {player.get('identity_review_status', 'not_reviewed')} · "
                f"selected: {player.get('resolved_player_name') or player.get('selected_player_id') or 'none'}"
            )
            if player.get("drive_context"):
                for drive in player["drive_context"]:
                    lines.append(
                        f"  Drive context only: #{drive.get('drive_number')} · "
                        f"{drive.get('possession_team_name') or 'possession unknown'} · "
                        f"{drive.get('status')}"
                    )
        if len(all_identities) > 200:
            lines.append(
                f"Showing first 200 of {len(all_identities)} player identities; "
                "use the paginated Source Review table for individual decisions."
            )
        all_sections = document.get("sections") or []
        selected_section_index = self.game_document_filter.currentData()
        self.game_document_filter.blockSignals(True)
        self.game_document_filter.clear()
        self.game_document_filter.addItem("All sections (first 50)", -1)
        for section_index, section in enumerate(all_sections):
            self.game_document_filter.addItem(
                f"{section_index + 1}: {section.get('title')} · "
                f"{section.get('section_type')} · {section.get('row_count')} rows",
                section_index,
            )
        selected_combo_index = self.game_document_filter.findData(selected_section_index)
        self.game_document_filter.setCurrentIndex(
            selected_combo_index if selected_combo_index >= 0 else 0
        )
        self.game_document_filter.blockSignals(False)
        selected_section_index = self.game_document_filter.currentData()
        if selected_section_index == -1:
            visible_sections = all_sections[:50]
            if len(all_sections) > len(visible_sections):
                lines.append(
                    f"Showing first {len(visible_sections)} of {len(all_sections)} sections. "
                    "Choose a section above to inspect it individually."
                )
        elif isinstance(selected_section_index, int) and 0 <= selected_section_index < len(all_sections):
            visible_sections = [all_sections[selected_section_index]]
        else:
            visible_sections = []
        lines.extend(["", "RECONSTRUCTED SOURCE SECTIONS"])
        for section in visible_sections:
            lines.extend([
                f"{section.get('title')} · {section.get('section_type')} · "
                f"{section.get('row_count')} source rows · {section.get('evidence_ref')}",
                f"  Table: {section.get('source_table_index')} · Page: {section.get('source_page')} · "
                f"Table ID: {section.get('source_table_id') or 'not supplied'} · "
                f"Caption: {section.get('source_table_caption') or 'not supplied'}",
                "  Columns: " + " | ".join(str(value) for value in section.get("headers") or []),
            ])
            section_rows = section.get("rows") or []
            visible_rows = section_rows[:200]
            if len(section_rows) > len(visible_rows):
                lines.append(
                    f"  Showing first {len(visible_rows)} of {len(section_rows)} rows in this view."
                )
            for row in visible_rows:
                values = row.get("values") or []
                rendered_parts = []
                for item in values:
                    confidence = item.get("confidence")
                    confidence_label = (
                        f"{confidence:.2f}"
                        if isinstance(confidence, (int, float))
                        else "not scored"
                    )
                    rendered_parts.append(
                        f"{item.get('source_label')} [column {item.get('source_column_index', '?')}]: "
                        f"{item.get('source_value')} · confidence {confidence_label} "
                        f"({item.get('confidence_basis')}) · extraction {item.get('extraction_status')} · "
                        f"interpretation {item.get('interpretation_status')} · mapping {item.get('mapping_status')} · "
                        f"review {item.get('review_status')} · {item.get('evidence_ref')}"
                    )
                rendered = " | ".join(rendered_parts)
                if rendered:
                    lines.append("  " + rendered[:1200])
        lines.extend(["", "IMPORTANT INTERPRETATION RULES"])
        lines.extend("• " + item for item in document.get("limitations") or [])
        lines.extend([
            "",
            "Source facts remain source-reported. Player identity confidence does not equal approval.",
            "The full raw source remains available under Source Evidence; this page is the structured, readable reconstruction.",
        ])
        self.game_document_text.setPlainText("\n".join(lines))

    def _populate_intelligence(self):
        self._clear_table(self.intelligence_table)
        report = self.intelligence or {}
        field_report = report.get("fields") or {}
        stat_report = report.get("stats") or {}
        for item in field_report.get("recognized_mappings") or []:
            self._add_row(self.intelligence_table, [
                "Source field", item.get("source_label"),
                item.get("canonical_field"), item.get("confidence"),
                item.get("explanation") or item.get("source"),
            ], item)
        for item in field_report.get("review_labels") or []:
            self._add_row(self.intelligence_table, [
                "Source field", item.get("source_label"), "Needs review",
                item.get("confidence"), item.get("status") or "unresolved",
            ], item)
        for item in stat_report.get("recognized_mappings") or []:
            self._add_row(self.intelligence_table, [
                "Source statistic", item.get("source_label"),
                item.get("canonical_stat_code"), item.get("confidence"),
                item.get("source") or "Recognized against stat catalog",
            ], item)
        for item in stat_report.get("review_labels") or []:
            self._add_row(self.intelligence_table, [
                "Source statistic", item.get("source_label"), "Needs review",
                item.get("confidence"), item.get("status") or "unresolved",
            ], item)
        for event in self.events:
            language = event.get("football_language") or {}
            for evidence in language.get("evidence") or []:
                negated = bool(evidence.get("negated"))
                possession_signal = (
                    evidence.get("category") == "turnover_evidence"
                    or evidence.get("code") == "interception"
                )
                explanation = (
                    "Negated phrase retained for audit; excluded from active interpretation."
                    if negated else
                    "Exact source-span match only; validate the play outcome and surrounding context."
                )
                if possession_signal:
                    explanation += " This does not assign the next possession or recovery team."
                self._add_row(self.intelligence_table, [
                    "Football language",
                    f"#{event.get('source_order')}: {evidence.get('matched_text')}",
                    f"{evidence.get('phase')} / {evidence.get('code')}",
                    evidence.get("status") or "evidence",
                    explanation,
                ], {"event": event, "evidence": evidence, "explanation": explanation})


    def _source_coverage_report(self):
        """Summarize what the source exposed, what was extracted, and what remains unknown."""
        first = self.records[0] if self.records else {}
        coverage = first.get("source_coverage") or {}
        inventory = first.get("source_table_inventory") or []
        sections_by_type = {}
        section_row_counts = {}
        for record in self.records:
            for section in record.get("source_sections") or []:
                kind = str(section.get("section_type") or "unknown")
                sections_by_type[kind] = sections_by_type.get(kind, 0) + 1
                section_row_counts[kind] = (
                    section_row_counts.get(kind, 0)
                    + len(section.get("rows") or [])
                )
        provider = (
            first.get("source_provider_label")
            or first.get("source_provider_family")
            or coverage.get("provider_family")
            or "Not identified"
        )
        discovered = coverage.get("tables_discovered", len(inventory))
        recognized = coverage.get("tables_recognized")
        unclassified = coverage.get(
            "unclassified_table_count",
            sum(1 for item in inventory if item.get("section_type") == "unknown"),
        )
        pbp_rows = coverage.get("pbp_rows_extracted", len(self.events))
        field_audit = _build_source_field_audit(self.records)
        sequence_non_play_indices = [
            index for index, record in enumerate(self.records)
            if record.get("record_kind") in {
                "source_page_context", "source_stat_row", "source_section_context",
            }
        ]
        sequence_plan = build_reconciliation_plan(
            normalize_import_event_records(self.records), [],
            non_play_source_indices=sequence_non_play_indices,
        )
        sequence_anomalies = sequence_plan.get("sequence_anomalies") or []
        lines = [
            "SOURCE EXTRACTION COVERAGE",
            "",
            f"Provider: {provider}",
            f"Extraction method: {coverage.get('extraction_mode') or first.get('source_extraction_mode') or self.source_kind}",
            f"Source records retained: {len(self.records)}",
            f"Play/event records normalized: {len(self.events)}",
            f"Source sequence anomalies: {len(sequence_anomalies)}",
            "",
            "DISCOVERY AND EXTRACTION",
            f"Tables discovered: {discovered if discovered is not None else 'Not reported'}",
            f"Tables recognized: {recognized if recognized is not None else 'Not reported'}",
            f"Unclassified tables: {unclassified if unclassified is not None else 'Not reported'}",
            f"Embedded structured-data scripts discovered: {coverage.get('embedded_data_discovered', len(first.get('embedded_data_inventory') or []))}",
            f"Plays extracted from embedded JSON: {coverage.get('embedded_json_play_rows_extracted', 0)}",
            f"PBP rows extracted: {pbp_rows if pbp_rows is not None else 'Not reported'}",
            f"Non-play sections extracted: {coverage.get('non_play_sections_extracted', sum(sections_by_type.values()))}",
            f"Source lines covered: {coverage.get('covered_line_count', 'Not reported')} / {coverage.get('source_line_count', 'Not reported')}",
            f"Record coverage complete: {coverage.get('record_coverage_complete', coverage.get('coverage_complete', 'Not reported'))}",
            f"Page/section coverage complete: {coverage.get('page_section_coverage_complete', 'Not reported')}",
            "",
            "EXTRACTED SECTION CONTENT",
        ]
        if sections_by_type:
            lines.extend(
                f"{kind.replace('_', ' ').title()}: {count} section(s), {section_row_counts.get(kind, 0)} row(s)"
                for kind, count in sorted(sections_by_type.items())
            )
        else:
            lines.append("No structured non-play sections were extracted.")
        lines.extend([
            "",
            "SOURCE FIELD DESTINATIONS",
            f"Distinct source columns observed: {field_audit['field_count']}",
            f"Mapped to canonical PBP fields: {field_audit['mapped_count']}",
            f"Retained in typed non-play sections: {field_audit['retained_structured_count']}",
            f"Raw PBP fields retained but not mapped: {field_audit['unmapped_play_field_count']}",
            f"Unresolved fields from unclassified tables: {field_audit['unresolved_count']}",
        ])
        unresolved_fields = [
            item for item in field_audit["fields"]
            if item["status"] in {"unresolved", "unmapped_play_field"}
        ]
        if unresolved_fields:
            lines.append("Fields requiring mapping/classification review:")
            for item in unresolved_fields[:30]:
                samples = " | ".join(item["sample_values"][:2])
                lines.append(
                    f"• {item['source_label']} [{item['section_type']}] → "
                    f"{item['status']}" + (f" — {samples}" if samples else "")
                )
        unknown_examples = coverage.get("unclassified_tables") or []
        if unknown_examples:
            lines.extend(["", "UNCLASSIFIED TABLES TO REVIEW"])
            for item in unknown_examples:
                label = item.get("heading") or item.get("caption") or item.get("table_id") or f"Table {item.get('table_index')}"
                lines.append(
                    f"{label}: {item.get('row_count', 0)} rows × {item.get('column_count', 0)} columns"
                )
                if item.get("headers"):
                    lines.append("  Headers: " + " | ".join(map(str, item["headers"][:10])))
        source_performance = first.get("standalone_performance") or {}
        stage_timings = getattr(self, "performance_timings", {})
        lines.extend(["", "PROCESSING TIME"])
        if source_performance:
            lines.append(
                f"Source retrieval/extraction: {source_performance.get('source_extraction_seconds', 'Not measured')} seconds"
            )
        for key, label in (
            ("normalization_seconds", "Normalization and participant/action interpretation"),
            ("intelligence_seconds", "Source/statistic intelligence"),
            ("preview_render_seconds", "Preview table and UI population"),
            ("analysis_total_seconds", "Total standalone analysis"),
        ):
            if key in stage_timings:
                lines.append(f"{label}: {stage_timings[key]} seconds")
        warnings = coverage.get("extraction_warnings") or []
        lines.extend(["", "SEQUENCE ANOMALIES"])
        if sequence_anomalies:
            for anomaly in sequence_anomalies:
                lines.append(
                    f"• {anomaly.get('anomaly_type')} · source row "
                    f"{anomaly.get('source_index')} · related row "
                    f"{anomaly.get('related_source_index')} · "
                    f"sequence {anomaly.get('source_sequence')}"
                )
        else:
            lines.append("No duplicate or out-of-order numeric source sequences were detected.")
        lines.extend(["", "WARNINGS"])
        lines.extend(f"• {warning}" for warning in warnings)
        if not warnings:
            lines.append("No extraction warnings were reported.")
        if not coverage:
            lines.extend([
                "",
                "This source did not provide structured coverage metadata. Counts above are based only on records retained by the standalone.",
            ])
        lines.extend([
            "",
            "Interpretation and reconciliation are separate from extraction. A discovered table is not automatically a successfully interpreted statistic or a verified game fact.",
        ])
        return "\n".join(lines)

    def _source_summary(self):
        details = [
            f"Source mode: {self.source_kind}",
            f"Extracted records: {len(self.records)}",
            f"Normalized records: {len(self.events)}",
            "",
            "EXTRACTION METADATA",
        ]
        for record in self.records[:1]:
            for key in ("source_url", "source_provider_family", "source_provider_label",
                        "source_extraction_mode", "source_coverage", "source_sections",
                        "source_table_inventory", "embedded_data_inventory"):
                if record.get(key) is not None:
                    details.append(f"{key}:\n{json.dumps(record[key], indent=2, ensure_ascii=False, default=str)}")
        details += ["", "ORIGINAL SOURCE / FIRST RECORD SAMPLES"]
        if self.source_kind == "clipboard":
            details.append(self.raw_source[:30000])
        else:
            details.append("The source adapter retained per-record source text and payload evidence.")
        for index, record in enumerate(self.records[:5], start=1):
            details.append(f"\nRecord {index}:\n{json.dumps(record, indent=2, ensure_ascii=False, default=str)}")
        return "\n".join(details)

    def _reviewed_source_records(self):
        events_by_order = {
            int(event.get("source_order")): event
            for event in self.events
            if event.get("source_order") is not None
        }
        reviewed_records = []
        for source_order, source_record in enumerate(self.records, start=1):
            # A shallow top-level copy is sufficient: review edits replace
            # selected top-level fields, while nested original evidence stays
            # shared with the single retained archive instead of being copied
            # wholesale (HTML/PDF text can be megabytes per source).
            record = dict(source_record)
            event = events_by_order.get(source_order)
            changes = (event or {}).get("review_changes") or []
            if changes:
                for change_set in changes:
                    for field in change_set:
                        record[field] = deepcopy(event.get(field))
                record["preview_review_changes"] = deepcopy(changes)
                record["preview_review_status"] = event.get("review_status")
            reviewed_records.append(record)
        return reviewed_records

    def _source_intelligence_metadata(self):
        metadata = deepcopy(self.intelligence.get("fields") or {})
        metadata["stat_intelligence"] = deepcopy(self.intelligence.get("stats") or {})
        # These audit records travel with the staged batch through the
        # existing JSON source-metadata contract; no schema migration is
        # required and the intelligence reviewer can safely ignore them.
        metadata["workbench_review"] = self._review_readiness()
        metadata["workbench_performance"] = self._performance_summary()
        # Persist a compact index; the original source archive already retains
        # full evidence, so duplicating every reconstructed row in batch JSONB
        # would inflate storage and repeat the previous memory-pressure issue.
        document = self.game_source_document or {}
        metadata["game_source_document"] = {
            "schema_version": document.get("schema_version"),
            "source_kind": document.get("source_kind"),
            "teams": deepcopy(document.get("teams") or []),
            "team_attributions": deepcopy(document.get("team_attributions") or []),
            "player_identities": deepcopy(document.get("player_identities") or []),
            "review_history": deepcopy(document.get("review_history") or []),
            "drive_context": deepcopy(document.get("drive_context") or []),
            "coverage": deepcopy(document.get("coverage") or {}),
            "fact_count": len(document.get("facts") or []),
            "section_count": len(document.get("sections") or []),
            "table_inventory_count": len(document.get("table_inventory") or []),
        }
        return metadata
    def _system_preview_payload(self, include_source_records=False):
        payload = {
            "mode": "preview_only",
            "database_writes": False,
            "source_type": self.source_kind,
            "source_reference": (
                "clipboard paste" if self.source_kind == "clipboard"
                else self.source_path if self.source_kind == "pdf"
                else self.source_input.text().strip()
            ),
            "source_url": self.source_input.text().strip() if self.source_kind == "website" else None,
            "source_file_name": Path(self.source_path).name if self.source_kind == "pdf" and self.source_path else None,
            "source_record_count": len(self.records),
            "event_record_count": len(self.events),
            "source_intelligence_metadata": self._source_intelligence_metadata(),
            "source_field_audit": _build_source_field_audit(self.records),
            "source_context_record_count": sum(
                1 for record in self.records
                if record.get("record_kind") == "source_page_context"
            ),
            "reviewed_event_count": sum(
                1 for event in self.events if event.get("review_changes")
            ),
            "review_readiness": self._review_readiness(),
            "standalone_performance": self._performance_summary(),
            "normalization_errors": [
                {key: value for key, value in error.items() if key != "source_record"}
                for error in self.normalization_errors
            ],
            "proposed_events": self.events,
            "intelligence": self.intelligence,
            # The original source archive and reviewed source records retain
            # the complete evidence. Avoid duplicating every reconstructed
            # row/cell a second time in the serialized system-preview payload.
            "game_source_document": {
                "schema_version": self.game_source_document.get("schema_version"),
                "source_kind": self.game_source_document.get("source_kind"),
                "teams": deepcopy(self.game_source_document.get("teams") or []),
                "team_attributions": deepcopy(
                    self.game_source_document.get("team_attributions") or []
                ),
                "player_identities": deepcopy(
                    self.game_source_document.get("player_identities") or []
                ),
                "review_history": deepcopy(
                    self.game_source_document.get("review_history") or []
                ),
                "drive_context": deepcopy(
                    self.game_source_document.get("drive_context") or []
                ),
                "coverage": deepcopy(
                    self.game_source_document.get("coverage") or {}
                ),
                "fact_count": len(self.game_source_document.get("facts") or []),
                "section_count": len(self.game_source_document.get("sections") or []),
                "table_inventory_count": len(
                    self.game_source_document.get("table_inventory") or []
                ),
            },
            "commit_status": "not_connected",
            "reviewed_corrections_are_preview_only": True,
        }
        if include_source_records:
            # Build the full archive handoff only after the coach explicitly
            # requests import; never emit/copy it during routine UI refreshes.
            payload["reviewed_source_records"] = self._reviewed_source_records()
            payload["source_context_records"] = [
                record for record in self.records
                if record.get("record_kind") == "source_page_context"
            ]
        return payload

    def _performance_summary(self):
        source_performance = (
            (self.records[0].get("standalone_performance") or {})
            if self.records else {}
        )
        return {
            **source_performance,
            **deepcopy(getattr(self, "performance_timings", {})),
            "record_count": len(self.records),
            "normalized_event_count": len(self.events),
        }

    def _review_readiness(self):
        """Report extraction/review risks without promoting candidates to facts."""
        blocking = []
        warnings = []
        if not self.records:
            blocking.append("No source records were extracted.")
        if self.records and not self.events:
            blocking.append("No records were normalized into reviewable events.")

        if self.normalization_errors:
            warnings.append(
                f"{len(self.normalization_errors)} source record(s) failed normalization "
                "and remain available only as source evidence."
            )

        first = self.records[0] if self.records else {}
        coverage = first.get("source_coverage") or {}
        if self.source_kind == "website":
            if not coverage:
                warnings.append("The website adapter did not provide structured coverage metadata.")
            elif not coverage.get("page_section_coverage_complete", False):
                warnings.append(
                    "The adapter did not verify that the complete chronological PBP page section was bounded."
                )
        if coverage and not coverage.get(
            "record_coverage_complete", coverage.get("coverage_complete", False)
        ):
            warnings.append(
                "Source record coverage is incomplete or unverified; compare the extraction against the original source."
            )

        field_audit = _build_source_field_audit(self.records)
        unresolved_fields = (
            field_audit["unresolved_count"] + field_audit["unmapped_play_field_count"]
        )
        if unresolved_fields:
            warnings.append(
                f"{unresolved_fields} source field(s) remain unmapped or unclassified."
            )

        document = self.game_source_document or {}
        pending_identities = sum(
            1 for item in document.get("player_identities") or []
            if item.get("identity_review_status", "not_reviewed") == "not_reviewed"
        )
        pending_team_attributions = sum(
            1 for item in document.get("team_attributions") or []
            if item.get("review_status", "not_reviewed") == "not_reviewed"
            and item.get("team_assignment_status") == "candidate"
        )
        if pending_identities:
            warnings.append(
                f"{pending_identities} player identity candidate(s) have not received a human decision."
            )
        if pending_team_attributions:
            warnings.append(
                f"{pending_team_attributions} team attribution candidate(s) have not received a human decision."
            )

        field_report = (self.intelligence.get("fields") or {})
        stat_report = (self.intelligence.get("stats") or {})
        unresolved_intelligence = (
            len(field_report.get("review_labels") or [])
            + len(stat_report.get("review_labels") or [])
        )
        if unresolved_intelligence:
            warnings.append(
                f"{unresolved_intelligence} source/statistic intelligence label(s) need review."
            )

        if not any(
            section.get("section_type") == "drive_summary"
            for record in self.records
            for section in record.get("source_sections") or []
        ) and not getattr(self, "reconstructed_drives", []):
            warnings.append(
                "No source drive chart or explicit-possession candidate was available; drive boundaries remain unresolved."
            )

        status = "blocked" if blocking else (
            "review_required" if warnings else "coach_review_required"
        )
        return {
            "status": status,
            "blocking_issues": blocking,
            "warnings": warnings,
            "automatic_approval": False,
            "coach_approval_required": True,
        }

    def _system_preview_text(self):
        plays = [
            event for event in self.events
            if event.get("event_type") in {
                "scrimmage", "kickoff", "punt", "field_goal", "try",
            }
        ]
        timeline = len(self.events) - len(plays)
        fields = self.intelligence.get("fields") or {}
        stats = self.intelligence.get("stats") or {}
        unresolved_fields = len(fields.get("review_labels") or [])
        unresolved_stats = len(stats.get("review_labels") or [])
        readiness = self._review_readiness()
        performance = self._performance_summary()

        def total_rows(table):
            return len(table._paged_rows) if hasattr(table, "_paged_rows") else table.rowCount()

        statistic_rows = 0
        for index in range(self.stats_tabs.count()):
            tab = self.stats_tabs.widget(index)
            table = tab.findChild(QTableWidget) if tab is not None else None
            if table is not None:
                statistic_rows += total_rows(table)
        source_context_count = sum(
            1 for record in self.records
            if record.get("record_kind") == "source_page_context"
        )
        reviewed_count = sum(
            1 for event in self.events if event.get("review_changes")
        )
        source_document = self.game_source_document or {}
        lines = [
            "MODEL PREPARATION SUMMARY",
            "",
            f"Review readiness: {readiness.get('status', 'unknown')}",
            f"Automatic approval: {'No' if not readiness.get('automatic_approval') else 'Yes'}",
            f"Coach approval required: {'Yes' if readiness.get('coach_approval_required', True) else 'No'}",
            f"Performance: {performance.get('record_count', 0)} source records / "
            f"{performance.get('normalized_event_count', 0)} normalized events",
            "",
            f"Source type: {self.source_kind}",
            f"Extracted source records: {len(self.records)}",
            f"Normalized play candidates: {len(plays)}",
            f"Timeline / administrative events: {timeline}",
            f"Source-only context records: {source_context_count}",
            f"Preview corrections: {reviewed_count}",
            f"Normalization errors: {len(self.normalization_errors)}",
            f"Participant evidence rows: {total_rows(self.participants_table)}",
            f"Source statistic rows: {statistic_rows}",
            f"Source drive rows: {total_rows(self.drives_table)}",
            f"Player identity decisions: {len(source_document.get('review_history') or [])}",
            f"Unresolved source-field labels: {unresolved_fields}",
            f"Unresolved statistic labels: {unresolved_stats}",
            "",
            "IMPORT STATE",
            "No database writes have occurred in this workbench preview.",
            "Staging creates a review batch; it does not automatically accept plays or statistics.",
            "Insert/update/reject counts become available only after comparison with the selected game's existing records.",
            "The full reviewed payload is passed directly to the explicit staging action; it is not duplicated into this large-source text view.",
            "",
            "REVIEW WARNINGS",
        ]
        warnings = list(readiness.get("blocking_issues") or [])
        warnings.extend(readiness.get("warnings") or [])
        if not total_rows(self.participants_table):
            warnings.append("No structured participant identities were extracted.")
        if not total_rows(self.drives_table):
            warnings.append("No source drive chart was extracted; drive boundaries remain unresolved.")
        if not warnings:
            warnings.append("No extraction-level warnings were recorded; this does not replace coach review.")
        lines.extend(f"• {warning}" for warning in warnings)
        return "\n".join(lines)

    def _system_preview(self):
        return json.dumps(
            self._system_preview_payload(),
            indent=2,
            ensure_ascii=False,
            default=str,
        )


class PbpWorkbenchHostDialog(QDialog):
    """Connect the database-free workbench to one selected game through an explicit handoff."""

    def __init__(
        self,
        organization_id,
        game_id,
        connection_factory,
        user_id=None,
        parent=None,
    ):
        super().__init__(parent)
        self.organization_id = organization_id
        self.game_id = game_id
        self.connection_factory = connection_factory
        self.user_id = user_id
        self.staged_batch_id = None

        with connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT name, opponent, season, game_date
                    FROM games
                    WHERE organization_id = %s AND id = %s
                    """,
                    (organization_id, game_id),
                )
                game = cursor.fetchone()
                if game is None:
                    raise ValueError("The selected game is no longer available.")
                participants = _load_game_participants(
                    cursor, organization_id, game_id
                )
                teams = _load_game_team_context(
                    cursor, organization_id, game_id
                )

        game_name, opponent, season, game_date = game
        context = (
            f"Game #{game_id} · {game_name} vs {opponent or 'Opponent not set'}"
            f" · {season or 'Season n/a'} · {game_date or 'Date n/a'}"
        )
        self.setWindowTitle("Football Model — PBP Workbench")
        self.setMinimumSize(1200, 760)
        self.resize(1500, 940)

        layout = QVBoxLayout(self)
        self.workbench = PbpWorkbenchWidget()
        self.workbench.set_game_context(
            context, participants=participants, teams=teams,
            reviewer_user_id=user_id,
        )
        self.workbench.set_import_enabled(
            True,
            "Send this reviewed preview to the selected game's normal "
            "reconciliation workflow. A staged batch is created only after "
            "you explicitly click this button.",
        )
        self.workbench.import_requested.connect(self._stage_reviewed_preview)
        layout.addWidget(self.workbench)

    def _stage_reviewed_preview(self, payload):
        try:
            batch_id = stage_reviewed_pbp_preview(
                self.connection_factory,
                self.organization_id,
                self.game_id,
                payload,
                created_by_user_id=self.user_id,
            )
        except Exception as error:
            record_exception("Could not stage reviewed standalone PBP preview", error)
            QMessageBox.critical(
                self,
                "Could Not Stage PBP Preview",
                "The preview remains unchanged and no successful handoff was "
                f"reported.\n\n{error}",
            )
            return

        self.staged_batch_id = int(batch_id)
        self.accept()


def main():
    install_exception_reporting("Standalone PBP Workbench")
    app = QApplication(sys.argv)
    window = QMainWindow()
    window.setWindowTitle("Standalone PBP Testing Workbench")
    window.setMinimumSize(1200, 760)
    window.resize(1440, 900)
    window.setCentralWidget(PbpWorkbenchWidget())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
