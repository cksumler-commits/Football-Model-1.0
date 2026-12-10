
import json
import re
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, QEventLoop
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QComboBox,
    QSpinBox,
    QCheckBox,
    QTableWidget,
    QTableWidgetItem,
    QMessageBox,
    QInputDialog,
    QProgressDialog,
    QHeaderView,
    QTextBrowser,
    QTabWidget,
    QWidget,
)


from roster_pdf_reconstruction import analyze_roster_pdf
from roster_import_dialog import RosterImportDialog
from roster_import_verification import RosterImportVerificationDialog
from roster_import_mapping import build_pdf_mapping_result
from roster_field_normalization import (
    normalize_roster_import_record,
    parse_height_inches,
    parse_weight_lbs,
    standard_roster_field_for_label,
)

from player_names import (
    build_full_name,
    clean_name_part,
    confirm_exact_duplicate,
    find_exact_player_duplicates,
    format_player_name,
)


class RosterSheetTable(QTableWidget):
    """Spreadsheet-style roster grid with rectangular TSV copy/paste."""

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Paste):
            matrix = [
                line.split("\t")
                for line in QApplication.clipboard().text().splitlines()
            ]
            if not matrix:
                return
            start_row = max(0, self.currentRow())
            start_column = max(0, self.currentColumn())
            required_rows = start_row + len(matrix)
            if required_rows > self.rowCount():
                self.setRowCount(required_rows)
            for row_offset, values in enumerate(matrix):
                for column_offset, value in enumerate(values):
                    column = start_column + column_offset
                    if column >= self.columnCount() - 1:
                        continue
                    self.setItem(
                        start_row + row_offset,
                        column,
                        QTableWidgetItem(value.strip()),
                    )
            event.accept()
            return

        if event.matches(QKeySequence.StandardKey.Copy):
            ranges = self.selectedRanges()
            if ranges:
                selected = ranges[0]
                lines = []
                for row in range(selected.topRow(), selected.bottomRow() + 1):
                    values = []
                    for column in range(selected.leftColumn(), selected.rightColumn() + 1):
                        item = self.item(row, column)
                        values.append(item.text() if item else "")
                    lines.append("\t".join(values))
                QApplication.clipboard().setText("\n".join(lines))
                event.accept()
                return

        super().keyPressEvent(event)


class NewRosterPlayerDialog(QDialog):

    def __init__(self, organization_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.get_connection = get_connection
        self.player_id = None
        self.setWindowTitle("Create New Player")
        self.resize(520, 360)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.full_name_input = QLineEdit()
        self.first_name_input = QLineEdit()
        self.middle_name_input = QLineEdit()
        self.last_name_input = QLineEdit()
        self.suffix_input = QLineEdit()
        self.preferred_name_input = QLineEdit()
        self.full_name_input.setPlaceholderText(
            "Legal full name (required; can be built from components)"
        )
        form.addRow("Legal Full Name:", self.full_name_input)
        form.addRow("First Name:", self.first_name_input)
        form.addRow("Middle Name / Initial:", self.middle_name_input)
        form.addRow("Last Name:", self.last_name_input)
        form.addRow("Suffix:", self.suffix_input)
        form.addRow("Preferred Name:", self.preferred_name_input)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        save_button = QPushButton("Create Player")
        save_button.clicked.connect(self.create_player)
        cancel_button = QPushButton("Cancel")
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(save_button)
        buttons.addWidget(cancel_button)
        layout.addLayout(buttons)

    def create_player(self):
        first_name = clean_name_part(self.first_name_input.text())
        middle_name = clean_name_part(self.middle_name_input.text())
        last_name = clean_name_part(self.last_name_input.text())
        suffix = clean_name_part(self.suffix_input.text())
        preferred_name = clean_name_part(self.preferred_name_input.text())
        full_name = clean_name_part(self.full_name_input.text())
        if not full_name:
            full_name = build_full_name(
                first_name, middle_name, last_name, suffix
            )
        if not full_name:
            QMessageBox.warning(
                self, "Name Required",
                "Enter the player's legal full name or provide name components.",
            )
            return

        identity = {
            "full_name": full_name,
            "first_name": first_name,
            "middle_name": middle_name,
            "last_name": last_name,
            "suffix": suffix,
            "preferred_name": preferred_name,
        }
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    duplicates = find_exact_player_duplicates(
                        cur, self.organization_id, identity
                    )
                    if not confirm_exact_duplicate(self, duplicates):
                        return
                    cur.execute(
                        """
                        INSERT INTO players (
                            organization_id, full_name, first_name,
                            middle_name, last_name, suffix, preferred_name
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            self.organization_id, full_name, first_name,
                            middle_name, last_name, suffix, preferred_name,
                        ),
                    )
                    self.player_id = cur.fetchone()[0]
            self.accept()
        except Exception as error:
            QMessageBox.critical(
                self, "Player Creation Error",
                f"Could not create player:\\n\\n{error}",
            )


class RosterImportMethodDialog(QDialog):
    """Small source chooser for the single roster-import entry point."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.selected_method = None
        self.setWindowTitle("Choose Roster Import Method")
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        heading = QLabel("How would you like to import the roster?")
        heading.setStyleSheet("font-size: 18px; font-weight: bold;")
        layout.addWidget(heading)

        description = QLabel(
            "Choose a source. Every method will continue into the same "
            "roster review workspace."
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        choices = (
            ("Website URL", "Import directly from a roster webpage.", "url"),
            ("Clipboard", "Read roster information you copied.", "clipboard"),
            ("PDF Document", "Select and reconstruct a roster PDF.", "pdf"),
        )
        for title, detail, method in choices:
            button = QPushButton(f"{title}\n{detail}")
            button.setMinimumHeight(64)
            button.setStyleSheet(
                "QPushButton { text-align: left; padding: 10px 14px; "
                "font-size: 14px; font-weight: 600; }"
                "QPushButton:hover { border: 1px solid palette(highlight); }"
            )
            button.clicked.connect(
                lambda checked=False, value=method: self.choose(value)
            )
            layout.addWidget(button)

        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)

    def choose(self, method):
        self.selected_method = method
        self.accept()


class RosterImportUpdateReviewDialog(QDialog):
    """Let users explicitly approve imported changes to existing memberships."""

    def __init__(self, changes, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Review Existing Roster Updates")
        self.resize(1000, 620)
        self.changes = list(changes or [])
        self.accepted_updates = {}
        layout = QVBoxLayout(self)
        note = QLabel(
            "These imported values differ from information already saved on this season's roster. "
            "Nothing below will change unless you check its Apply box."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.table = QTableWidget(len(self.changes), 5)
        self.table.setHorizontalHeaderLabels([
            "Apply", "Player / Staff Member", "Field", "Current Value", "Imported Value",
        ])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )
        self.table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.Stretch
        )
        self.checkboxes = []
        for row, change in enumerate(self.changes):
            checkbox = QCheckBox("Apply")
            self.checkboxes.append(checkbox)
            self.table.setCellWidget(row, 0, checkbox)
            for column, key in enumerate(("player_name", "field_label", "current_value", "imported_value"), start=1):
                self.table.setItem(row, column, QTableWidgetItem(str(change.get(key) or "")))
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        save_button = QPushButton("Save Import with Selected Updates")
        save_button.clicked.connect(self.accept_selected)
        cancel_button = QPushButton("Cancel Import")
        cancel_button.clicked.connect(self.reject)
        buttons.addStretch()
        buttons.addWidget(save_button)
        buttons.addWidget(cancel_button)
        layout.addLayout(buttons)

    def accept_selected(self):
        selected = {}
        for checkbox, change in zip(self.checkboxes, self.changes):
            if checkbox.isChecked():
                record_index = change["record_index"]
                field_name = change["field_name"]
                selected.setdefault(record_index, {})[field_name] = change["imported_value_raw"]
        self.accepted_updates = selected
        self.accept()


class RosterMembershipManagementDialog(QDialog):

    def __init__(
        self,
        organization_id,
        roster_id,
        team_name,
        season,
        get_connection,
        parent=None,
    ):
        super().__init__(parent)

        self.organization_id = organization_id
        self.roster_id = roster_id
        self.team_name = team_name
        self.season = season
        self.get_connection = get_connection

        self.selected_membership_id = None
        self.selected_staff_membership_id = None
        self.ensure_roster_support_schema()

        self.setWindowTitle(
            f"Roster Players - {team_name} ({season})"
        )
        self.setMinimumSize(760, 560)
        self.resize(1100, 720)

        self.build_ui()
        self.load_players()
        self.refresh_memberships()
        self.refresh_staff_memberships()


    def ensure_roster_support_schema(self):
        """Apply safe, additive schema support for roster identities and imports."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                # These identity components are already used by the player UI.
                # Add them when an older local database has not been upgraded.
                cur.execute("ALTER TABLE players ADD COLUMN IF NOT EXISTS middle_name VARCHAR")
                cur.execute("ALTER TABLE players ADD COLUMN IF NOT EXISTS suffix VARCHAR")
                cur.execute("ALTER TABLE players ADD COLUMN IF NOT EXISTS preferred_name VARCHAR")
                cur.execute("ALTER TABLE roster_memberships ADD COLUMN IF NOT EXISTS position VARCHAR")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS staff (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id INTEGER NOT NULL REFERENCES organizations(id),
                        full_name VARCHAR NOT NULL,
                        first_name VARCHAR,
                        last_name VARCHAR,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        archived_at TIMESTAMPTZ
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS roster_staff_memberships (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id INTEGER NOT NULL REFERENCES organizations(id),
                        roster_id INTEGER NOT NULL REFERENCES team_rosters(id),
                        staff_id BIGINT NOT NULL REFERENCES staff(id),
                        role_title VARCHAR,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        archived_at TIMESTAMPTZ,
                        UNIQUE (organization_id, roster_id, staff_id)
                    )
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_roster_staff_memberships_roster
                    ON roster_staff_memberships (organization_id, roster_id, archived_at)
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS roster_membership_import_sources (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id INTEGER NOT NULL,
                        roster_id INTEGER NOT NULL,
                        membership_id INTEGER NOT NULL,
                        source_id INTEGER,
                        source_type TEXT NOT NULL,
                        source_reference TEXT,
                        source_record_id TEXT,
                        source_page INTEGER,
                        source_metadata JSONB NOT NULL DEFAULT '{}'::JSONB,
                        import_batch_id UUID,
                        imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cur.execute("""
                    ALTER TABLE roster_membership_import_sources
                    ADD COLUMN IF NOT EXISTS import_batch_id UUID
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS roster_staff_import_sources (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id INTEGER NOT NULL,
                        roster_id INTEGER NOT NULL,
                        staff_membership_id BIGINT NOT NULL REFERENCES roster_staff_memberships(id),
                        source_id INTEGER,
                        source_type TEXT NOT NULL,
                        source_reference TEXT,
                        source_record_id TEXT,
                        source_metadata JSONB NOT NULL DEFAULT '{}'::JSONB,
                        import_batch_id UUID,
                        imported_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cur.execute("""
                    ALTER TABLE roster_staff_import_sources
                    ADD COLUMN IF NOT EXISTS import_batch_id UUID
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS organization_roster_custom_fields (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id INTEGER NOT NULL REFERENCES organizations(id),
                        field_key TEXT NOT NULL,
                        display_name TEXT NOT NULL,
                        data_type TEXT NOT NULL DEFAULT 'text',
                        applies_to TEXT NOT NULL DEFAULT 'both',
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (organization_id, field_key)
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS roster_membership_custom_field_values (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id INTEGER NOT NULL,
                        roster_id INTEGER NOT NULL,
                        membership_id INTEGER NOT NULL REFERENCES roster_memberships(id),
                        field_id BIGINT NOT NULL REFERENCES organization_roster_custom_fields(id),
                        field_value TEXT,
                        source_type TEXT,
                        source_reference TEXT,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (membership_id, field_id)
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS roster_staff_custom_field_values (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id INTEGER NOT NULL,
                        roster_id INTEGER NOT NULL,
                        staff_membership_id BIGINT NOT NULL REFERENCES roster_staff_memberships(id),
                        field_id BIGINT NOT NULL REFERENCES organization_roster_custom_fields(id),
                        field_value TEXT,
                        source_type TEXT,
                        source_reference TEXT,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (staff_membership_id, field_id)
                    )
                """)

    # --------------------------------------------------
    # UI
    # --------------------------------------------------

    
    def build_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(8)

    # --------------------------------------------------
    # Header
    # --------------------------------------------------

        title = QLabel(
            f"{self.team_name} - {self.season} Roster"
        )
        title.setStyleSheet(
        "font-size: 20px; font-weight: bold;"
        )
        main_layout.addWidget(title)

        description = QLabel(
        "Manage players, seasonal staff, and roster memberships."
        )
        description.setStyleSheet("color: gray;")
        main_layout.addWidget(description)

    # --------------------------------------------------
    # Shared search and archive filter
    # --------------------------------------------------

        search_layout = QHBoxLayout()
        search_layout.setSpacing(8)

        search_layout.addWidget(QLabel("Search:"))

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Search players and staff..."
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(
            self.refresh_memberships
        )
        self.search_input.textChanged.connect(
            self.refresh_staff_memberships
        )
        search_layout.addWidget(self.search_input, 1)

        self.show_archived_checkbox = QCheckBox(
            "Show removed players and staff"
        )
        self.show_archived_checkbox.toggled.connect(
            self.refresh_memberships
     )
        self.show_archived_checkbox.toggled.connect(
            self.refresh_staff_memberships
        )
        search_layout.addWidget(self.show_archived_checkbox)

        main_layout.addLayout(search_layout)

    # --------------------------------------------------
    # Main workspace tabs
    # --------------------------------------------------

        self.workspace_tabs = QTabWidget()
        self.workspace_tabs.setDocumentMode(True)

        self.players_tab = QWidget()
        self.staff_tab = QWidget()
        self.editor_tab = QWidget()

        self.sheet_tab = QWidget()
        self.workspace_tabs.addTab(self.sheet_tab, "Roster Sheet")
        self.workspace_tabs.addTab(
            self.players_tab,
            "Players",
        )
        self.workspace_tabs.addTab(
            self.staff_tab,
            "Staff",
        )
        self.workspace_tabs.addTab(
            self.editor_tab,
            "Membership Editor",
        )

        main_layout.addWidget(self.workspace_tabs, 1)

    # --------------------------------------------------
    # PLAYERS TAB
    # --------------------------------------------------

        players_layout = QVBoxLayout(self.players_tab)
        players_layout.setContentsMargins(6, 8, 6, 6)
        players_layout.setSpacing(6)

        players_description = QLabel(
            "Select a player to load their season membership "
            "into the Membership Editor tab."
        )
        players_description.setStyleSheet("color: gray;")
        players_layout.addWidget(players_description)

        self.membership_table = QTableWidget(0, 6)
        self.membership_table.setHorizontalHeaderLabels([
            "Jersey",
            "Player",
            "Height",
            "Weight",
            "Classification",
            "Status",
        ])

        self.membership_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
     )
        self.membership_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.membership_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
    )
        self.membership_table.setAlternatingRowColors(True)
        self.membership_table.setShowGrid(True)
        self.membership_table.setWordWrap(False)
        self.membership_table.setMinimumHeight(0)
        self.membership_table.verticalHeader().setDefaultSectionSize(32)
        self.membership_table.horizontalHeader().setMinimumSectionSize(70)

        self.membership_table.horizontalHeader().setSectionResizeMode(
            0,
            QHeaderView.ResizeMode.ResizeToContents,
        )
        self.membership_table.horizontalHeader().setSectionResizeMode(
            1,
            QHeaderView.ResizeMode.Stretch,
        )

        for column in range(2, 5):
            self.membership_table.horizontalHeader().setSectionResizeMode(
                column,
                QHeaderView.ResizeMode.ResizeToContents,
            )

        self.membership_table.horizontalHeader().setSectionResizeMode(
            5,
            QHeaderView.ResizeMode.ResizeToContents,
    )

        self.membership_table.cellClicked.connect(
            self.load_selected_membership
        )

        players_layout.addWidget(self.membership_table, 1)

        # --------------------------------------------------
        # DIRECT SPREADSHEET WORKSPACE
        # --------------------------------------------------
        sheet_layout = QVBoxLayout(self.sheet_tab)
        sheet_layout.setContentsMargins(6, 8, 6, 6)
        sheet_layout.setSpacing(6)
        sheet_description = QLabel(
            "Paste rows directly from Excel or Google Sheets. The column order is "
            "Jersey, Player Name, Position, Height, Weight, Class, Hometown, "
            "High School, Previous School, Major. No roster parser is required."
        )
        sheet_description.setWordWrap(True)
        sheet_layout.addWidget(sheet_description)

        sheet_actions = QHBoxLayout()
        add_sheet_row_button = QPushButton("Add Blank Row")
        add_sheet_row_button.clicked.connect(self.add_roster_sheet_row)
        save_sheet_button = QPushButton("Save Roster Sheet")
        save_sheet_button.clicked.connect(self.save_roster_sheet)
        reload_sheet_button = QPushButton("Reload Sheet")
        reload_sheet_button.clicked.connect(self.refresh_roster_sheet)
        sheet_actions.addWidget(add_sheet_row_button)
        sheet_actions.addWidget(save_sheet_button)
        sheet_actions.addWidget(reload_sheet_button)
        sheet_actions.addStretch()
        sheet_layout.addLayout(sheet_actions)

        self.roster_sheet_table = RosterSheetTable(0, 11)
        self.roster_sheet_columns = [
            "Jersey", "Player Name", "Position", "Height", "Weight",
            "Class", "Hometown", "High School", "Previous School", "Major",
            "Status",
        ]
        self.roster_sheet_table.setHorizontalHeaderLabels(self.roster_sheet_columns)
        self.roster_sheet_table.setAlternatingRowColors(True)
        self.roster_sheet_table.setShowGrid(True)
        self.roster_sheet_table.setWordWrap(False)
        self.roster_sheet_table.setSelectionMode(
            QTableWidget.SelectionMode.ContiguousSelection
        )
        self.roster_sheet_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectItems
        )
        self.roster_sheet_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.roster_sheet_table.horizontalHeader().setStretchLastSection(True)
        self.roster_sheet_table.verticalHeader().setDefaultSectionSize(28)
        sheet_layout.addWidget(self.roster_sheet_table, 1)

    # --------------------------------------------------
    # STAFF TAB
    # --------------------------------------------------

        staff_layout = QVBoxLayout(self.staff_tab)
        staff_layout.setContentsMargins(6, 8, 6, 6)
        staff_layout.setSpacing(6)

        staff_description = QLabel(
            "Manage staff identities and their membership "
            "in this season's roster."
        )
        staff_description.setStyleSheet("color: gray;")
        staff_layout.addWidget(staff_description)

        self.staff_membership_table = QTableWidget(0, 3)
        self.staff_membership_table.setHorizontalHeaderLabels([
        "Staff Member",
        "Role / Title",
        "Status",
        ])

        self.staff_membership_table.setSelectionBehavior(
        QTableWidget.SelectionBehavior.SelectRows
    )
        self.staff_membership_table.setSelectionMode(
        QTableWidget.SelectionMode.SingleSelection
    )
        self.staff_membership_table.setEditTriggers(
        QTableWidget.EditTrigger.NoEditTriggers
    )
        self.staff_membership_table.setAlternatingRowColors(True)
        self.staff_membership_table.setMinimumHeight(0)
        self.staff_membership_table.verticalHeader().setDefaultSectionSize(32)

        self.staff_membership_table.horizontalHeader().setSectionResizeMode(
        0,
        QHeaderView.ResizeMode.Stretch,
    )
        self.staff_membership_table.horizontalHeader().setSectionResizeMode(
        1,
        QHeaderView.ResizeMode.Stretch,
    )
        self.staff_membership_table.horizontalHeader().setSectionResizeMode(
        2,
        QHeaderView.ResizeMode.ResizeToContents,
    )

        self.staff_membership_table.itemSelectionChanged.connect(
            self.update_staff_archive_button
        )

        staff_layout.addWidget(self.staff_membership_table, 1)

        self.staff_archive_button = QPushButton(
        "Remove Selected Staff from This Season"
    )
        self.staff_archive_button.setEnabled(False)
        self.staff_archive_button.clicked.connect(
            self.archive_or_restore_staff_membership
    )
        staff_layout.addWidget(self.staff_archive_button)

    # --------------------------------------------------
    # MEMBERSHIP EDITOR TAB
    # --------------------------------------------------

        editor_layout = QVBoxLayout(self.editor_tab)
        editor_layout.setContentsMargins(10, 10, 10, 8)
        editor_layout.setSpacing(10)

        editor_description = QLabel(
            "Create or update a player's membership information "
            "for the selected season."
        )
        editor_description.setStyleSheet("color: gray;")
        editor_layout.addWidget(editor_description)

        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(9)
        form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow
        )

    # Player selection

        player_layout = QHBoxLayout()
        player_layout.setSpacing(8)

        self.player_selector = QComboBox()
        player_layout.addWidget(self.player_selector, 1)

        self.create_player_button = QPushButton(
        "Create New Player"
    )
        self.create_player_button.clicked.connect(
            self.open_new_player_dialog
        )
        player_layout.addWidget(self.create_player_button)

        form.addRow("Player:", player_layout)

    # Position

        self.position_input = QLineEdit()
        self.position_input.setPlaceholderText("Example: QB, WR, LB")
        form.addRow("Position:", self.position_input)

    # Jersey number

        self.jersey_input = QLineEdit()
        self.jersey_input.setMaxLength(10)
        self.jersey_input.setPlaceholderText("Example: 00")
        form.addRow("Jersey Number:", self.jersey_input)

    # Height

        height_layout = QHBoxLayout()
        height_layout.setSpacing(8)

        self.height_feet_input = QSpinBox()
        self.height_feet_input.setRange(0, 8)
        self.height_feet_input.setSuffix(" ft")

        self.height_inches_input = QSpinBox()
        self.height_inches_input.setRange(0, 11)
        self.height_inches_input.setSuffix(" in")

        height_layout.addWidget(self.height_feet_input)
        height_layout.addWidget(self.height_inches_input)
        height_layout.addStretch()

        form.addRow("Height:", height_layout)

    # Weight

        self.weight_input = QSpinBox()
        self.weight_input.setRange(0, 500)
        self.weight_input.setSpecialValueText("Not entered")
        self.weight_input.setSuffix(" lbs")
        form.addRow("Weight:", self.weight_input)

    # Classification

        self.classification_input = QComboBox()
        self.classification_input.setEditable(True)
        self.classification_input.addItems([
        "Freshman",
        "Redshirt Freshman",
        "Sophomore",
        "Redshirt Sophomore",
        "Junior",
        "Redshirt Junior",
        "Senior",
        "Redshirt Senior",
        "Graduate",
    ])
        self.classification_input.setCurrentIndex(-1)

        form.addRow(
            "Classification:",
            self.classification_input,
        )

    # Optional information

        self.major_input = QLineEdit()
        self.hometown_input = QLineEdit()
        self.high_school_input = QLineEdit()
        self.previous_school_input = QLineEdit()

        form.addRow("Major:", self.major_input)
        form.addRow("Hometown:", self.hometown_input)
        form.addRow("High School:", self.high_school_input)
        form.addRow("Previous School:", self.previous_school_input)

        editor_layout.addLayout(form)
        editor_layout.addStretch(1)

    # Membership-specific actions

        editor_buttons = QHBoxLayout()
        editor_buttons.setSpacing(8)

        self.new_button = QPushButton("New Membership")
        self.new_button.clicked.connect(
            self.clear_form
        )

        self.save_button = QPushButton("Save Membership")
        self.save_button.clicked.connect(
            self.save_membership
        )

        self.archive_button = QPushButton(
        "Remove Selected Player from This Season"
    )
        self.archive_button.clicked.connect(
            self.archive_or_restore_membership
    )

        editor_buttons.addWidget(self.new_button)
        editor_buttons.addWidget(self.save_button)
        editor_buttons.addWidget(self.archive_button)

        editor_layout.addLayout(editor_buttons)

    # --------------------------------------------------
    # Persistent footer
    # --------------------------------------------------

        footer_separator = QLabel()
        footer_separator.setFixedHeight(1)
        footer_separator.setStyleSheet(
        "background-color: palette(mid);"
        )
        main_layout.addWidget(footer_separator)

        self.status_label = QLabel("Ready.")
        self.status_label.setWordWrap(True)
        main_layout.addWidget(self.status_label)

        footer_layout = QHBoxLayout()
        footer_layout.setSpacing(8)

        self.import_roster_button = QPushButton("Import Roster")
        self.import_roster_button.setMinimumWidth(130)
        self.import_roster_button.setMinimumHeight(36)
        self.import_roster_button.clicked.connect(
            self.open_import_method_dialog
    )

        self.source_intelligence_button = QPushButton(
        "Source Intelligence"
    )
        self.source_intelligence_button.clicked.connect(
            self.open_roster_source_intelligence
    )

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(
            self.refresh_memberships
    )
        self.refresh_button.clicked.connect(
            self.refresh_staff_memberships
    )

        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)

        footer_layout.addWidget(self.import_roster_button)
        footer_layout.addWidget(self.source_intelligence_button)
        footer_layout.addWidget(self.refresh_button)
        footer_layout.addStretch(1)
        footer_layout.addWidget(close_button)

        main_layout.addLayout(footer_layout)


    def open_import_method_dialog(self):
        dialog = RosterImportMethodDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        method = dialog.selected_method
        import_dialog = RosterImportDialog(self)
        if method == "url":
            self.import_website_roster(target_dialog=import_dialog)
        elif method == "clipboard":
            self.import_clipboard_roster(target_dialog=import_dialog)
        elif method == "pdf":
            self.import_pdf_roster(target_dialog=import_dialog)

        if import_dialog.exec() == QDialog.DialogCode.Accepted:
            self._confirm_and_save_import(
                import_dialog.get_import_records(),
                source_type="multi-source",
                source_reference=None,
            )

    # --------------------------------------------------
    # Load Available Players
    # --------------------------------------------------

    def load_players(self, select_player_id=None):

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, full_name, first_name, middle_name,
                               last_name, suffix, preferred_name
                        FROM players
                        WHERE organization_id = %s
                          AND archived_at IS NULL
                        ORDER BY LOWER(COALESCE(preferred_name, full_name)), id
                        """,
                        (self.organization_id,),
                    )
                    players = cur.fetchall()

            self.player_selector.clear()
            self.player_selector.addItem("Select a player...", None)

            display_rows = []
            display_counts = {}
            for (
                player_id, full_name, first_name, middle_name,
                last_name, suffix, preferred_name,
            ) in players:
                display_name = format_player_name(
                    full_name, first_name, middle_name, last_name,
                    suffix, preferred_name,
                )
                display_rows.append((player_id, display_name))
                key = display_name.casefold()
                display_counts[key] = display_counts.get(key, 0) + 1

            for player_id, display_name in display_rows:
                if display_counts[display_name.casefold()] > 1:
                    display_name = f"{display_name} (Player ID: {player_id})"
                self.player_selector.addItem(display_name, player_id)

        # Select a specific player when requested
            if select_player_id is not None:
                index = self.player_selector.findData(
                    select_player_id
                )

                if index >= 0:
                    self.player_selector.setCurrentIndex(index)

            else:
                self.player_selector.setCurrentIndex(0)

        except Exception as error:
            QMessageBox.critical(
                self,
                "Player Load Error",
                f"Could not load players:\n\n{error}",
            )


    # --------------------------------------------------
    # Create Player Without Leaving Roster
    # --------------------------------------------------

    def open_new_player_dialog(self):

        dialog = NewRosterPlayerDialog(
            self.organization_id,
            self.get_connection,
            self,
        )

        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.load_players(
                select_player_id=dialog.player_id
            )

            self.player_selector.setEnabled(True)

            self.status_label.setText(
                "New player created and selected."
            )

    # --------------------------------------------------
    # Refresh Memberships
    # --------------------------------------------------

    def refresh_memberships(
        self,
        *args,
        select_membership_id=None,
    ):

        search_text = self.search_input.text().strip()
        show_archived = self.show_archived_checkbox.isChecked()

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:

                    query = """
                        SELECT
                            rm.id,
                            rm.player_id,
                            rm.jersey_number,
                            p.full_name,
                            p.first_name,
                            p.middle_name,
                            p.last_name,
                            p.suffix,
                            p.preferred_name,
                            rm.height_inches,
                            rm.weight_lbs,
                            rm.classification,
                            rm.archived_at
                        FROM roster_memberships rm
                        JOIN players p
                          ON p.id = rm.player_id
                         AND p.organization_id = rm.organization_id
                        WHERE rm.organization_id = %s
                          AND rm.roster_id = %s
                    """

                    parameters = [
                        self.organization_id,
                        self.roster_id,
                    ]

                    if not show_archived:
                        query += """
                            AND rm.archived_at IS NULL
                        """

                    if search_text:
                        query += """
                            AND (
                                p.full_name ILIKE %s
                                OR p.first_name ILIKE %s
                                OR p.middle_name ILIKE %s
                                OR p.last_name ILIKE %s
                                OR p.suffix ILIKE %s
                                OR p.preferred_name ILIKE %s
                                OR rm.jersey_number ILIKE %s
                                OR rm.classification ILIKE %s
                            )
                        """

                        pattern = f"%{search_text}%"
                        parameters.extend([pattern] * 8)

                    query += """
                        ORDER BY
                            CASE
                                WHEN rm.jersey_number ~ '^[0-9]+$'
                                THEN CAST(rm.jersey_number AS INTEGER)
                                ELSE NULL
                            END NULLS LAST,
                            LOWER(COALESCE(p.preferred_name, p.full_name)),
                            p.last_name,
                            p.full_name
                    """

                    cur.execute(query, parameters)
                    memberships = cur.fetchall()

            self.membership_table.setRowCount(0)

            for membership in memberships:

                (
                    membership_id,
                    player_id,
                    jersey_number,
                    full_name,
                    first_name,
                    middle_name,
                    last_name,
                    suffix,
                    preferred_name,
                    height_inches,
                    weight_lbs,
                    classification,
                    archived_at,
                ) = membership

                row = self.membership_table.rowCount()
                self.membership_table.insertRow(row)

                if height_inches:
                    height_text = (
                        f"{height_inches // 12}'"
                        f"{height_inches % 12}\""
                    )
                else:
                    height_text = ""

                status = (
                    "Archived"
                    if archived_at is not None
                    else "Active"
                )

                display_name = format_player_name(
                    full_name, first_name, middle_name, last_name,
                    suffix, preferred_name,
                )
                values = [
                    jersey_number or "",
                    display_name,
                    height_text,
                    str(weight_lbs) if weight_lbs else "",
                    classification or "",
                    status,
                ]

                for column, value in enumerate(values):

                    item = QTableWidgetItem(str(value))

                    if column == 0:
                        item.setData(
                            Qt.ItemDataRole.UserRole,
                            membership_id,
                        )

                    if column == 1:
                        item.setData(
                            Qt.ItemDataRole.UserRole,
                            player_id,
                        )

                    self.membership_table.setItem(
                        row,
                        column,
                        item,
                    )

            self.membership_table.resizeColumnsToContents()

            if select_membership_id is not None:

                for row in range(
                    self.membership_table.rowCount()
                ):

                    item = self.membership_table.item(row, 0)

                    if (
                        item
                        and item.data(Qt.ItemDataRole.UserRole)
                        == select_membership_id
                    ):
                        self.membership_table.selectRow(row)
                        self.load_selected_membership(row, 0)
                        break

            self.status_label.setText(
                f"{len(memberships)} roster membership(s) loaded."
            )
            self.refresh_roster_sheet()

        except Exception as error:
            QMessageBox.critical(
                self,
                "Roster Load Error",
                f"Could not load roster memberships:\n\n{error}",
            )

    # --------------------------------------------------
    # Load Selected Membership
    # --------------------------------------------------

    def load_selected_membership(self, row, column=0):

        item = self.membership_table.item(row, 0)

        if item is None:
            return

        membership_id = item.data(
            Qt.ItemDataRole.UserRole
        )

        player_item = self.membership_table.item(row, 1)

        if membership_id is None or player_item is None:
            return

        player_id = player_item.data(
            Qt.ItemDataRole.UserRole
        )

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            jersey_number,
                            position,
                            height_inches,
                            weight_lbs,
                            classification,
                            major,
                            hometown,
                            high_school,
                            previous_school
                        FROM roster_memberships
                        WHERE id = %s
                          AND organization_id = %s
                          AND roster_id = %s
                        """,
                        (
                            membership_id,
                            self.organization_id,
                            self.roster_id,
                        ),
                    )

                    membership = cur.fetchone()

            if membership is None:
                return

            self.selected_membership_id = membership_id

            (
                jersey_number,
                position,
                height_inches,
                weight_lbs,
                classification,
                major,
                hometown,
                high_school,
                previous_school,
            ) = membership

            # Preserve the full player list while editing.
# Select the player belonging to this membership.

            player_index = self.player_selector.findData(
                player_id
                )

            if player_index >= 0:
                self.player_selector.setCurrentIndex(
                    player_index
                    )

            self.player_selector.setEnabled(False)
            self.create_player_button.setEnabled(False)

            self.position_input.setText(position or "")
            self.jersey_input.setText(
                jersey_number or ""
            )

            height_inches = height_inches or 0

            self.height_feet_input.setValue(
                height_inches // 12
            )

            self.height_inches_input.setValue(
                height_inches % 12
            )

            self.weight_input.setValue(
                weight_lbs or 0
            )

            self.classification_input.setCurrentText(
                classification or ""
            )

            self.major_input.setText(major or "")
            self.hometown_input.setText(hometown or "")
            self.high_school_input.setText(high_school or "")
            self.previous_school_input.setText(
                previous_school or ""
            )

            status = self.membership_table.item(row, 5).text()

            if status == "Archived":
                self.archive_button.setText(
                    "Restore Selected Membership"
                )
            else:
                self.archive_button.setText(
                    "Remove Selected Player from This Season"
                )

            self.status_label.setText(
                f"Editing membership ID {membership_id}."
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Membership Load Error",
                f"Could not load membership:\n\n{error}",
            )

    # --------------------------------------------------
    # Clear Form
    # --------------------------------------------------

    def clear_form(self):

        self.selected_membership_id = None
        # Reload the complete player list and reset selection
        self.load_players()

        self.membership_table.clearSelection()

        self.player_selector.setEnabled(True)
        self.create_player_button.setEnabled(True)

        self.position_input.clear()
        self.jersey_input.clear()

        self.height_feet_input.setValue(0)
        self.height_inches_input.setValue(0)
        self.weight_input.setValue(0)

        self.classification_input.setCurrentIndex(-1)
        self.classification_input.setEditText("")

        self.major_input.clear()
        self.hometown_input.clear()
        self.high_school_input.clear()
        self.previous_school_input.clear()

        self.archive_button.setText(
            "Remove Selected Player from This Season"
        )

        self.status_label.setText(
            "New membership. Select a player and enter roster information."
        )

    def add_roster_sheet_row(self):
        row = self.roster_sheet_table.rowCount()
        self.roster_sheet_table.insertRow(row)
        for column in range(self.roster_sheet_table.columnCount() - 1):
            self.roster_sheet_table.setItem(row, column, QTableWidgetItem(""))
        self.roster_sheet_table.setCurrentCell(row, 0)
        self.roster_sheet_table.editItem(self.roster_sheet_table.item(row, 0))

    def refresh_roster_sheet(self):
        if not hasattr(self, "roster_sheet_table"):
            return

        search_text = self.search_input.text().strip()
        show_archived = self.show_archived_checkbox.isChecked()

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, display_name, data_type
                        FROM organization_roster_custom_fields
                        WHERE organization_id = %s
                          AND is_active = TRUE
                          AND applies_to IN ('player', 'both')
                        ORDER BY display_name, id
                        """,
                        (self.organization_id,),
                    )
                    self.roster_sheet_custom_fields = cur.fetchall()

                    query = """
                        SELECT
                            rm.id,
                            rm.player_id,
                            rm.jersey_number,
                            p.full_name,
                            rm.position,
                            rm.height_inches,
                            rm.weight_lbs,
                            rm.classification,
                            rm.hometown,
                            rm.high_school,
                            rm.previous_school,
                            rm.major,
                            rm.archived_at
                        FROM roster_memberships rm
                        JOIN players p
                          ON p.id = rm.player_id
                         AND p.organization_id = rm.organization_id
                        WHERE rm.organization_id = %s
                          AND rm.roster_id = %s
                    """

                    params = [
                        self.organization_id,
                        self.roster_id,
                    ]

                    if not show_archived:
                        query += """
                            AND rm.archived_at IS NULL
                        """

                    if search_text:
                        query += """
                            AND (
                                p.full_name ILIKE %s
                                OR rm.jersey_number ILIKE %s
                                OR rm.position ILIKE %s
                                OR rm.classification ILIKE %s
                            )
                        """
                        pattern = f"%{search_text}%"
                        params.extend([pattern] * 4)

                    query += """
                        ORDER BY
                            CASE
                                WHEN rm.jersey_number ~ '^[0-9]+$'
                                THEN CAST(rm.jersey_number AS INTEGER)
                            END NULLS LAST,
                            LOWER(p.full_name),
                            rm.id
                    """

                    cur.execute(query, params)
                    records = cur.fetchall()
                    custom_values = {}
                    if records and self.roster_sheet_custom_fields:
                        membership_ids = [record[0] for record in records]
                        cur.execute(
                            """
                            SELECT membership_id, field_id, field_value
                            FROM roster_membership_custom_field_values
                            WHERE organization_id = %s
                              AND roster_id = %s
                              AND membership_id = ANY(%s)
                            """,
                            (self.organization_id, self.roster_id, membership_ids),
                        )
                        for membership_id, field_id, field_value in cur.fetchall():
                            custom_values.setdefault(membership_id, {})[field_id] = field_value

            table = self.roster_sheet_table
            headers = (
                self.roster_sheet_columns[:10]
                + [field[1] for field in self.roster_sheet_custom_fields]
                + [self.roster_sheet_columns[-1]]
            )
            table.setColumnCount(len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.setRowCount(len(records) + 5)

            for row, record in enumerate(records):
                (
                    membership_id,
                    player_id,
                    jersey,
                    full_name,
                    position,
                    height_inches,
                    weight,
                    classification,
                    hometown,
                    high_school,
                    previous_school,
                    major,
                    archived_at,
                ) = record

                height = (
                    f"{height_inches // 12}'{height_inches % 12}\""
                    if height_inches else ""
                )

                values = [
                    jersey or "",
                    full_name or "",
                    position or "",
                    height,
                    weight or "",
                    classification or "",
                    hometown or "",
                    high_school or "",
                    previous_school or "",
                    major or "",
                ]
                membership_custom_values = custom_values.get(membership_id, {})
                values.extend(
                    membership_custom_values.get(field_id) or ""
                    for field_id, _display_name, _data_type
                    in self.roster_sheet_custom_fields
                )
                values.append("Archived" if archived_at else "Active")
                status_column = len(values) - 1

                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))

                    if column == status_column:
                        item.setFlags(
                            Qt.ItemFlag.ItemIsEnabled
                            | Qt.ItemFlag.ItemIsSelectable
                        )

                    table.setItem(row, column, item)

                header_item = QTableWidgetItem(str(row + 1))
                header_item.setData(
                    Qt.ItemDataRole.UserRole,
                    membership_id,
                )
                header_item.setData(
                    Qt.ItemDataRole.UserRole + 1,
                    player_id,
                )
                table.setVerticalHeaderItem(row, header_item)

            for row in range(len(records), table.rowCount()):
                for column in range(table.columnCount() - 1):
                    if table.item(row, column) is None:
                        table.setItem(
                            row,
                            column,
                            QTableWidgetItem(""),
                        )

                header_item = QTableWidgetItem(str(row + 1))
                header_item.setData(Qt.ItemDataRole.UserRole, None)
                header_item.setData(Qt.ItemDataRole.UserRole + 1, None)
                table.setVerticalHeaderItem(row, header_item)

                status_item = QTableWidgetItem("")
                status_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                table.setItem(row, table.columnCount() - 1, status_item)

            table.resizeColumnsToContents()
            table.setCurrentCell(len(records), 0)

        except Exception as error:
            QMessageBox.critical(
                self,
                "Roster Sheet Load Error",
                f"Could not load the editable roster sheet:\n\n{error}",
            )

    @staticmethod
    def _parse_pdf_height_inches(value):
        # Kept as a compatibility wrapper for the existing PDF import path.
        return parse_height_inches(value)

    @staticmethod
    def _parse_pdf_weight(value):
        # The same normalizer is used for website, clipboard, and PDF sources.
        return parse_weight_lbs(value)

    @staticmethod
    def _split_import_name(full_name, first_name=None, last_name=None):
        first = str(first_name or "").strip()
        last = str(last_name or "").strip()

        if first or last:
            return first or None, last or None

        parts = str(full_name or "").strip().split()
        if len(parts) < 2:
            return None, None

        return " ".join(parts[:-1]), parts[-1]

    def _confirm_and_save_import(self, records, source_type, source_reference=None):
        """Confirm and persist one preview through the shared roster importer."""
        normalized = []
        for source_record in records or []:
            record = normalize_roster_import_record(source_record)
            full_name = str(
                record.get("full_name") or record.get("name") or ""
            ).strip()
            if full_name:
                record["full_name"] = full_name
            normalized.append(record)

        named_count = sum(
            bool(str(record.get("full_name") or "").strip())
            for record in normalized
        )
        if named_count == 0:
            QMessageBox.warning(
                self,
                "Names Required",
                "No named player or staff records are ready to import. "
                "No database records were changed.",
            )
            return

        player_count = sum(
            str(record.get("record_type") or "player").casefold() != "staff"
            and bool(str(record.get("full_name") or "").strip())
            for record in normalized
        )
        staff_count = sum(
            str(record.get("record_type") or "").casefold() == "staff"
            and bool(str(record.get("full_name") or "").strip())
            for record in normalized
        )
        missing_count = len(normalized) - named_count
        answer = QMessageBox.question(
            self,
            f"Confirm {source_type.title()} Roster Import",
            (
                f"Import {player_count} player and {staff_count} staff candidate(s) "
                f"into the {self.team_name} {self.season} roster?\n"
                f"Records missing names and skipped: {missing_count}\n\n"
                "Existing values change only when you explicitly approve them in the update review. "
                "Missing source values are ignored, and source evidence is retained."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        verification_dialog = RosterImportVerificationDialog(normalized, self)
        if verification_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        normalized = verification_dialog.get_records()

        if not self.review_existing_player_updates(normalized):
            return

        try:
            result = self._save_import_roster_records(
                normalized,
                source_type=source_type,
                source_reference=source_reference,
            )
            self.refresh_memberships()
            self.refresh_staff_memberships()
            QMessageBox.information(
                self,
                f"{source_type.title()} Import Complete",
                (
                    f"New player roster memberships: {result['imported']}\n"
                    f"Players already on roster: {result['already_present']}\n"
                    f"New player records created: {result['new_players']}\n"
                    f"New staff identities: {result['new_staff']}\n"
                    f"New staff season memberships: {result['staff_imported']}\n"
                    f"Staff already on roster: {result['staff_already_present']}\n"
                    f"Existing players added to roster: {result['existing_players_added']}\n"
                    f"Existing player fields updated by approval: {result['updated_fields']}\n"
                    f"Existing staff roles updated by approval: {result['updated_staff_roles']}\n"
                    f"Ambiguous player/staff matches: {result['ambiguous']}\n"
                    f"Skipped (missing name): {result['missing_name']}\n\n"
                    "Unselected existing values were left unchanged."
                ),
            )
            self.status_label.setText(
                f"{source_type.title()} import complete: "
                f"{result['imported']} new memberships."
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                f"{source_type.title()} Import Failed",
                f"{type(error).__name__}: {error}\n\n"
                "The database transaction was rolled back.",
            )

    def _append_custom_field_update_candidates(
        self, cur, record, record_index, full_name, membership_id, is_staff, changes
    ):
        """Add review rows when an organization custom field already has a different value."""
        table_name = (
            "roster_staff_custom_field_values"
            if is_staff else "roster_membership_custom_field_values"
        )
        membership_column = (
            "staff_membership_id" if is_staff else "membership_id"
        )
        cur.execute(
            f"""
            SELECT d.display_name, v.field_value
            FROM organization_roster_custom_fields d
            JOIN {table_name} v
              ON v.field_id = d.id
             AND v.{membership_column} = %s
            WHERE d.organization_id = %s AND d.is_active = TRUE
            """,
            (membership_id, self.organization_id),
        )
        existing_values = {
            str(name): value for name, value in cur.fetchall()
        }
        for display_name, imported_value in (record.get("mapped_custom_fields") or {}).items():
            imported_value = str(imported_value or "").strip()
            if (
                not imported_value
                or standard_roster_field_for_label(display_name)
            ):
                continue
            current_value = existing_values.get(str(display_name))
            if current_value is None or not str(current_value).strip():
                record.setdefault("accepted_updates", {})[
                    f"custom_field::{display_name}"
                ] = imported_value
                continue
            if str(current_value) == imported_value:
                continue
            changes.append({
                "record_index": record_index,
                "membership_id": membership_id,
                "player_name": full_name,
                "field_name": f"custom_field::{display_name}",
                "field_label": f"Custom: {display_name}",
                "current_value": str(current_value),
                "imported_value": imported_value,
                "imported_value_raw": imported_value,
            })

    def review_existing_player_updates(self, records):
        """Compare incoming player and staff values with saved seasonal memberships."""
        for record_index, record in enumerate(records or []):
            records[record_index] = normalize_roster_import_record(record)
        changes = []
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    for record_index, record in enumerate(records or []):
                        if record.get("duplicate_status"):
                            continue
                        full_name = str(record.get("full_name") or "").strip()
                        if not full_name:
                            continue
                        is_staff = str(record.get("record_type") or "player").casefold() == "staff"
                        if is_staff:
                            cur.execute(
                                """
                                SELECT rsm.id, rsm.role_title
                                FROM staff s
                                JOIN roster_staff_memberships rsm
                                  ON rsm.staff_id = s.id
                                 AND rsm.organization_id = s.organization_id
                                WHERE s.organization_id = %s
                                  AND s.archived_at IS NULL
                                  AND rsm.roster_id = %s
                                  AND rsm.archived_at IS NULL
                                  AND LOWER(TRIM(s.full_name)) = LOWER(TRIM(%s))
                                ORDER BY rsm.id LIMIT 2
                                """,
                                (self.organization_id, self.roster_id, full_name),
                            )
                            staff_matches = cur.fetchall()
                            if len(staff_matches) == 1:
                                current_role = staff_matches[0][1]
                                incoming_role = str(record.get("staff_role") or "").strip()
                                if incoming_role and incoming_role != str(current_role or ""):
                                    if current_role is None or not str(current_role).strip():
                                        records[record_index].setdefault("accepted_updates", {})["role_title"] = incoming_role
                                    else:
                                        changes.append({
                                            "record_index": record_index,
                                            "membership_id": staff_matches[0][0],
                                            "player_name": full_name,
                                            "field_name": "role_title",
                                            "field_label": "Staff Role / Title",
                                            "current_value": str(current_role or ""),
                                            "imported_value": incoming_role,
                                            "imported_value_raw": incoming_role,
                                        })
                                self._append_custom_field_update_candidates(
                                    cur, record, record_index, full_name,
                                    staff_matches[0][0], True, changes,
                                )
                            continue
                        cur.execute(
                            """
                            SELECT rm.id, rm.jersey_number, rm.position, rm.height_inches,
                                   rm.weight_lbs, rm.classification, rm.major,
                                   rm.hometown, rm.high_school, rm.previous_school
                            FROM players p
                            JOIN roster_memberships rm
                              ON rm.player_id = p.id
                             AND rm.organization_id = p.organization_id
                            WHERE p.organization_id = %s
                              AND p.archived_at IS NULL
                              AND rm.roster_id = %s
                              AND rm.archived_at IS NULL
                              AND LOWER(TRIM(p.full_name)) = LOWER(TRIM(%s))
                            ORDER BY rm.id
                            LIMIT 2
                            """,
                            (self.organization_id, self.roster_id, full_name),
                        )
                        matches = cur.fetchall()
                        if len(matches) != 1:
                            continue
                        membership = matches[0]
                        membership_id = membership[0]
                        existing = {
                            "jersey_number": membership[1],
                            "position": membership[2],
                            "height_inches": membership[3],
                            "weight_lbs": membership[4],
                            "classification": membership[5],
                            "major": membership[6],
                            "hometown": membership[7],
                            "high_school": membership[8],
                            "previous_school": membership[9],
                        }
                        incoming = {
                            "jersey_number": str(record.get("jersey_number") or "").strip() or None,
                            "position": str(record.get("position") or "").strip() or None,
                            "height_inches": self._parse_pdf_height_inches(record.get("height") or record.get("height_inches")),
                            "weight_lbs": self._parse_pdf_weight(record.get("weight") or record.get("weight_lbs")),
                            "classification": str(record.get("classification") or "").strip() or None,
                            "major": str(record.get("major") or "").strip() or None,
                            "hometown": str(record.get("hometown") or "").strip() or None,
                            "high_school": str(record.get("high_school") or "").strip() or None,
                            "previous_school": str(record.get("previous_school") or "").strip() or None,
                        }
                        labels = {
                            "jersey_number": "Jersey Number",
                            "position": "Position",
                            "height_inches": "Height",
                            "weight_lbs": "Weight",
                            "classification": "Classification",
                            "major": "Major",
                            "hometown": "Hometown",
                            "high_school": "High School",
                            "previous_school": "Previous School",
                        }
                        for field_name, imported_value in incoming.items():
                            if imported_value is None or imported_value == "":
                                continue
                            current_value = existing.get(field_name)
                            if str(current_value or "") == str(imported_value):
                                continue
                            if current_value is None or not str(current_value).strip():
                                records[record_index].setdefault("accepted_updates", {})[field_name] = imported_value
                                continue
                            if field_name == "height_inches":
                                current_display = (
                                    f"{current_value // 12}'{current_value % 12}\""
                                    if current_value else ""
                                )
                                imported_display = (
                                    f"{imported_value // 12}'{imported_value % 12}\""
                                )
                            elif field_name == "weight_lbs":
                                current_display = str(current_value or "")
                                imported_display = str(imported_value)
                            else:
                                current_display = str(current_value or "")
                                imported_display = str(imported_value)
                            changes.append({
                                "record_index": record_index,
                                "membership_id": membership_id,
                                "player_name": full_name,
                                "field_name": field_name,
                                "field_label": labels[field_name],
                                "current_value": current_display,
                                "imported_value": imported_display,
                                "imported_value_raw": imported_value,
                            })
                        self._append_custom_field_update_candidates(
                            cur, record, record_index, full_name,
                            membership_id, False, changes,
                        )
            if not changes:
                return True
            dialog = RosterImportUpdateReviewDialog(changes, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            for record_index, updates in dialog.accepted_updates.items():
                records[record_index].setdefault("accepted_updates", {}).update(updates)
            return True
        except Exception as error:
            QMessageBox.critical(
                self, "Update Review Failed",
                f"Could not compare imported values with the selected roster:\n\n{error}\n\n"
                "The import was stopped so existing data is not overwritten.",
            )
            return False

    def import_clipboard_roster(self, target_dialog=None):
        dialog = target_dialog or RosterImportDialog(self)
        dialog.load_clipboard()
        if target_dialog is not None:
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._confirm_and_save_import(
            dialog.get_import_records(),
            source_type="clipboard",
            source_reference="Clipboard",
        )

    def import_website_roster(self, target_dialog=None):
        # Load the web extraction stack only when the user chooses this path.
        from roster_extractor import ExtractionWorker

        url, accepted = QInputDialog.getText(
            self,
            "Import Website Roster",
            "Paste the team's roster URL:",
        )
        url = str(url or "").strip()
        if not accepted or not url:
            return

        progress = QProgressDialog(
            "Extracting roster from website...",
            "",
            0,
            0,
            self,
        )
        progress.setWindowTitle("Website Roster Import")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setCancelButton(None)
        progress.show()

        loop = QEventLoop(self)
        outcome = {"players": [], "failures": [], "error": None}
        worker = ExtractionWorker([{
            "url": url,
            "school": self.team_name,
            "season": str(self.season),
        }])

        def extraction_completed(players, failures):
            outcome["players"] = players
            outcome["failures"] = failures
            loop.quit()

        def extraction_failed(message):
            outcome["error"] = message
            loop.quit()

        worker.completed.connect(extraction_completed)
        worker.failed.connect(extraction_failed)
        worker.start()
        loop.exec()
        worker.wait()
        progress.close()

        if outcome["error"]:
            QMessageBox.critical(
                self,
                "Website Extraction Failed",
                outcome["error"],
            )
            return

        if not outcome["players"]:
            details = "\n".join(
                f"{item.get('url', 'Source')}: {item.get('error', 'No records')}"
                for item in outcome["failures"]
            )
            QMessageBox.warning(
                self,
                "No Website Players Found",
                details or "The website extractor did not return any player records.",
            )
            return

        staff_records = [
            player for player in outcome["players"]
            if str(player.get("record_type") or "").casefold() == "staff"
        ]
        player_records = [
            player for player in outcome["players"]
            if str(player.get("record_type") or "player").casefold() != "staff"
        ]
        if not player_records and not staff_records:
            QMessageBox.warning(
                self, "No Roster Records",
                "The website did not return player or staff records.",
            )
            return

        preview_records = []
        for player in list(player_records) + list(staff_records):
            record = dict(player)
            record["full_name"] = str(
                player.get("name")
                or player.get("full_name")
                or " ".join(
                    part for part in (
                        player.get("first_name"),
                        player.get("last_name"),
                    )
                    if part
                )
            ).strip()
            record["record_type"] = (
                "staff" if str(player.get("record_type") or "").casefold() == "staff"
                else "player"
            )
            record["staff_role"] = str(
                player.get("staff_role") or player.get("title") or player.get("role") or ""
            ).strip()
            record["classification"] = (
                player.get("class_year")
                or player.get("classification")
                or ""
            )
            source_values = {}
            for label, value in (player.get("raw_fields") or {}).items():
                if value is not None and str(value).strip():
                    source_values[str(label)] = str(value)
            record["source_values"] = source_values
            custom_fields = dict(player.get("custom_fields") or {})
            for label, value in (player.get("raw_fields") or {}).items():
                if value is not None and str(value).strip():
                    custom_fields[f"Source: {label}"] = str(value)
            for key in (
                "warnings",
                "source_conflicts",
                "rejected_fields",
                "source_evidence",
                "evidence_decisions",
                "central_evidence_ids",
            ):
                value = player.get(key)
                if value:
                    custom_fields[f"Source {key.replace('_', ' ').title()}"] = (
                        json.dumps(value, ensure_ascii=False, sort_keys=True)
                        if isinstance(value, (dict, list))
                        else str(value)
                    )
            if player.get("duplicate_status"):
                custom_fields["Import Review: Duplicate Status"] = str(
                    player.get("duplicate_status")
                )
                custom_fields["Import Review: Duplicate Reason"] = str(
                    player.get("duplicate_reason") or ""
                )
            record["custom_fields"] = custom_fields
            record["source_record_id"] = (
                player.get("profile_url") or player.get("source_record_id")
            )
            preview_records.append(record)

        dialog = target_dialog or RosterImportDialog(self)
        dialog.load_records(
            preview_records,
            source_metadata={
                "source": "Website",
                "source_type": "url",
                "pipeline_type": "RosterEngine website extraction",
                "source_url": url,
                "source_title": next((str(player.get("source_title")) for player in player_records if player.get("source_title")), None),
                "retrieval_method": next((str(player.get("retrieval_method")) for player in player_records if player.get("retrieval_method")), None),
                "extraction_method": next((str(player.get("extraction_method")) for player in player_records if player.get("extraction_method")), None),
                "failure_count": len(outcome["failures"]),
                "staff_records_included": len(staff_records),
            },
        )
        if target_dialog is not None:
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._confirm_and_save_import(
            dialog.get_import_records(),
            source_type="website",
            source_reference=url,
        )

    def import_pdf_roster(self, target_dialog=None):
        pdf_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select roster PDF",
            str(Path.home()),
            "PDF Files (*.pdf)",
        )
        if not pdf_path:
            return

        self.import_roster_button.setEnabled(False)
        self.import_roster_button.setText("Analyzing PDF...")

        try:
            analysis = analyze_roster_pdf(pdf_path)

            if not analysis.get("records"):
                total_words = analysis.get("diagnostics", {}).get(
                    "total_words", 0
                )
                detail = (
                    "No selectable text was found. This PDF may be scanned "
                    "and require OCR."
                    if total_words == 0
                    else
                    "Text was extracted, but no sufficiently supported "
                    "player candidates were reconstructed. Review the PDF "
                    "diagnostics before trying again."
                )
                QMessageBox.warning(
                    self,
                    "No Player Candidates",
                    detail,
                )
                return

            import_result = build_pdf_mapping_result(analysis)
            dialog = target_dialog or RosterImportDialog(self)
            dialog.load_pdf_import_result(
                import_result,
                source_metadata={
                    "source": "PDF",
                    "source_type": "pdf",
                    "pipeline_type": "PDF reconstruction",
                    "source_path": str(pdf_path),
                    "pdf_diagnostics": import_result.get("pdf_diagnostics", {}),
                    "pdf_analysis": analysis,
                },
            )
            if target_dialog is not None:
                return
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return

            self._confirm_and_save_import(
                dialog.get_import_records(),
                source_type="pdf",
                source_reference=str(pdf_path),
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "PDF Roster Import Failed",
                f"{type(error).__name__}: {error}\\n\\n"
                "The database transaction was rolled back.",
            )

        finally:
            self.import_roster_button.setEnabled(True)
            self.import_roster_button.setText("Import Roster")

    def _save_pdf_roster_records(self, records, pdf_path):
        """Keep the existing PDF import path on the shared persistence routine."""
        return self._save_import_roster_records(
            records,
            source_type="pdf",
            source_reference=str(pdf_path),
        )

    def _save_mapped_organization_custom_fields(
        self,
        cur,
        record,
        source_type,
        source_reference,
        membership_id=None,
        staff_membership_id=None,
    ):
        """Create org-scoped field definitions and preserve first imported values."""
        for display_name, value in (record.get("mapped_custom_fields") or {}).items():
            display_name = str(display_name or "").strip()
            field_value = str(value or "").strip()
            if (
                not display_name
                or not field_value
                or standard_roster_field_for_label(display_name)
            ):
                continue
            field_key = re.sub(r"[^a-z0-9]+", "_", display_name.casefold()).strip("_")
            if not field_key:
                continue
            cur.execute(
                """
                INSERT INTO organization_roster_custom_fields (
                    organization_id, field_key, display_name, data_type, applies_to
                ) VALUES (%s, %s, %s, 'text', 'both')
                ON CONFLICT (organization_id, field_key)
                DO UPDATE SET display_name = EXCLUDED.display_name,
                              updated_at = CURRENT_TIMESTAMP
                RETURNING id
                """,
                (self.organization_id, field_key, display_name),
            )
            field_id = cur.fetchone()[0]
            accepted_updates = record.get("accepted_updates") or {}
            custom_update_key = f"custom_field::{display_name}"
            allow_custom_update = custom_update_key in accepted_updates
            conflict_action = (
                "DO UPDATE SET field_value = EXCLUDED.field_value, "
                "source_type = EXCLUDED.source_type, "
                "source_reference = EXCLUDED.source_reference, "
                "updated_at = CURRENT_TIMESTAMP"
                if allow_custom_update else "DO NOTHING"
            )
            if staff_membership_id is not None:
                cur.execute(
                    f"""
                    INSERT INTO roster_staff_custom_field_values (
                        organization_id, roster_id, staff_membership_id,
                        field_id, field_value, source_type, source_reference
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (staff_membership_id, field_id) {conflict_action}
                    """,
                    (
                        self.organization_id, self.roster_id, staff_membership_id,
                        field_id, field_value, source_type, source_reference,
                    ),
                )
            elif membership_id is not None:
                cur.execute(
                    f"""
                    INSERT INTO roster_membership_custom_field_values (
                        organization_id, roster_id, membership_id,
                        field_id, field_value, source_type, source_reference
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (membership_id, field_id) {conflict_action}
                    """,
                    (
                        self.organization_id, self.roster_id, membership_id,
                        field_id, field_value, source_type, source_reference,
                    ),
                )

    def _save_import_roster_records(
        self,
        records,
        source_type,
        source_reference=None,
    ):
        """
        Save mapped source records to the selected roster in one transaction.

        Player identity and roster membership use the existing PostgreSQL
        tables. Imported source evidence is retained separately and never
        overwrites an existing coach-maintained membership.
        """
        records = [
            normalize_roster_import_record(record)
            for record in (records or [])
        ]
        import_batch_id = str(uuid4())
        counts = {
            "imported": 0,
            "already_present": 0,
            "ambiguous": 0,
            "missing_name": 0,
            "new_players": 0,
            "existing_players_added": 0,
            "new_staff": 0,
            "staff_imported": 0,
            "staff_already_present": 0,
            "updated_fields": 0,
            "updated_staff_roles": 0,
        }

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS roster_membership_import_fields (
                        organization_id BIGINT NOT NULL,
                        roster_id BIGINT NOT NULL,
                        membership_id BIGINT NOT NULL,
                        field_name TEXT NOT NULL,
                        field_value TEXT NOT NULL,
                        source_pdf TEXT,
                        source_type TEXT,
                        source_reference TEXT,
                        source_record_id TEXT,
                        source_page INTEGER,
                        source_confidence TEXT,
                        source_confidence_score DOUBLE PRECISION,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (membership_id, field_name)
                    )
                    """
                )
                cur.execute("""
                    ALTER TABLE roster_membership_import_fields
                    ADD COLUMN IF NOT EXISTS source_type TEXT
                """)
                cur.execute("""
                    ALTER TABLE roster_membership_import_fields
                    ADD COLUMN IF NOT EXISTS source_reference TEXT
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS roster_membership_import_sources (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id BIGINT NOT NULL,
                        roster_id BIGINT NOT NULL,
                        membership_id BIGINT NOT NULL,
                        source_id INTEGER,
                        source_type TEXT NOT NULL,
                        source_reference TEXT,
                        source_record_id TEXT,
                        source_page INTEGER,
                        source_metadata JSONB NOT NULL DEFAULT '{}'::JSONB,
                        imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cur.execute("""
                    ALTER TABLE roster_membership_import_sources
                    ADD COLUMN IF NOT EXISTS import_batch_id UUID
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_roster_membership_import_sources_membership
                    ON roster_membership_import_sources (organization_id, roster_id, membership_id)
                """)

                duplicate_name_counts = {}
                for candidate in records:
                    candidate_name = re.sub(
                        r"\s+",
                        " ",
                        str(candidate.get("full_name") or "").strip(),
                    ).casefold()
                    candidate_type = (
                        "staff" if str(candidate.get("record_type") or "").casefold() == "staff"
                        else "player"
                    )
                    duplicate_key = (
                        candidate_type,
                        candidate.get("active_import_source_id"),
                        candidate_name,
                    )
                    if candidate_name:
                        duplicate_name_counts[duplicate_key] = (
                            duplicate_name_counts.get(duplicate_key, 0) + 1
                        )

                for record in records:
                    record_source_type = str(
                        record.get("active_import_source_type") or source_type
                    )
                    record_source_reference = (
                        record.get("active_import_source_reference") or source_reference
                    )
                    full_name = str(record.get("full_name") or "").strip()
                    record_type = (
                        "staff" if str(record.get("record_type") or "").casefold() == "staff"
                        else "player"
                    )
                    duplicate_name = re.sub(r"\s+", " ", full_name).casefold()
                    duplicate_key = (
                        record_type,
                        record.get("active_import_source_id"),
                        duplicate_name,
                    )
                    if record_type == "staff":
                        if not full_name:
                            counts["missing_name"] += 1
                            continue
                        if duplicate_name_counts.get(duplicate_key, 0) > 1:
                            counts["ambiguous"] += 1
                            continue
                        first_name, last_name = self._split_import_name(
                            full_name, record.get("first_name"), record.get("last_name")
                        )
                        cur.execute(
                            """
                            SELECT id FROM staff
                            WHERE organization_id = %s
                              AND archived_at IS NULL
                              AND LOWER(TRIM(full_name)) = LOWER(TRIM(%s))
                            ORDER BY id LIMIT 2
                            """,
                            (self.organization_id, full_name),
                        )
                        staff_matches = cur.fetchall()
                        if len(staff_matches) > 1:
                            counts["ambiguous"] += 1
                            continue
                        is_new_staff = not staff_matches
                        if is_new_staff:
                            cur.execute(
                                """
                                INSERT INTO staff (organization_id, full_name, first_name, last_name)
                                VALUES (%s, %s, %s, %s) RETURNING id
                                """,
                                (self.organization_id, full_name, first_name, last_name),
                            )
                            staff_id = cur.fetchone()[0]
                            counts["new_staff"] += 1
                        else:
                            staff_id = staff_matches[0][0]
                        cur.execute(
                            """
                            SELECT id FROM roster_staff_memberships
                            WHERE organization_id = %s AND roster_id = %s AND staff_id = %s
                            LIMIT 1
                            """,
                            (self.organization_id, self.roster_id, staff_id),
                        )
                        existing_staff_membership = cur.fetchone()
                        role_title = str(record.get("staff_role") or "").strip() or None
                        if existing_staff_membership:
                            staff_membership_id = existing_staff_membership[0]
                            counts["staff_already_present"] += 1
                            accepted_staff_updates = record.get("accepted_updates") or {}
                            if accepted_staff_updates.get("role_title"):
                                cur.execute(
                                    """
                                    UPDATE roster_staff_memberships
                                    SET role_title = %s, updated_at = CURRENT_TIMESTAMP
                                    WHERE id = %s AND organization_id = %s AND roster_id = %s
                                    """,
                                    (
                                        accepted_staff_updates["role_title"],
                                        staff_membership_id,
                                        self.organization_id,
                                        self.roster_id,
                                    ),
                                )
                                counts["updated_staff_roles"] += 1
                        else:
                            cur.execute(
                                """
                                INSERT INTO roster_staff_memberships
                                    (organization_id, roster_id, staff_id, role_title)
                                VALUES (%s, %s, %s, %s) RETURNING id
                                """,
                                (self.organization_id, self.roster_id, staff_id, role_title),
                            )
                            staff_membership_id = cur.fetchone()[0]
                            counts["staff_imported"] += 1
                        provenance_items = list(record.get("source_provenance") or [])
                        if not provenance_items:
                            provenance_items = [{
                                "source_id": None,
                                "source_type": record_source_type,
                                "source_reference": record_source_reference,
                                "metadata": {},
                            }]
                        for provenance in provenance_items:
                            provenance = provenance if isinstance(provenance, dict) else {}
                            metadata = provenance.get("metadata") or {}
                            if not isinstance(metadata, dict):
                                metadata = {"raw_metadata": str(metadata)}
                            metadata = {
                                **metadata,
                                "record_source_values": record.get("source_values") or {},
                                "record_custom_fields": record.get("custom_fields") or {},
                                "source_record": record.get("source_record") or {},
                            }
                            reference = (
                                provenance.get("source_url")
                                or provenance.get("source_path")
                                or provenance.get("source_reference")
                                or source_reference
                            )
                            cur.execute(
                                """
                                INSERT INTO roster_staff_import_sources (
                                    organization_id, roster_id, staff_membership_id,
                                    source_id, source_type, source_reference,
                                    source_record_id, source_metadata, import_batch_id
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::JSONB, %s)
                                """,
                                (
                                    self.organization_id, self.roster_id, staff_membership_id,
                                    provenance.get("source_id"),
                                    str(provenance.get("source_type") or record_source_type),
                                    str(reference or record_source_reference) if (reference or record_source_reference) else None,
                                    str(record.get("source_record_id") or "") or None,
                                    json.dumps(metadata, ensure_ascii=False, default=str),
                                    import_batch_id,
                                ),
                            )
                        self._save_mapped_organization_custom_fields(
                            cur, record, record_source_type, record_source_reference,
                            staff_membership_id=staff_membership_id,
                        )
                        continue

                    if duplicate_name_counts.get(duplicate_key, 0) <= 1:
                        custom_fields = record.get("custom_fields")
                        if isinstance(custom_fields, dict):
                            custom_fields.pop("Import Review: Duplicate Status", None)
                            custom_fields.pop("Import Review: Duplicate Reason", None)
                    if not full_name:
                        counts["missing_name"] += 1
                        continue

                    duplicate_key = (
                        record_type,
                        record.get("active_import_source_id"),
                        duplicate_name,
                    )
                    if duplicate_name_counts.get(duplicate_key, 0) > 1:
                        counts["ambiguous"] += 1
                        continue

                    first_name, last_name = self._split_import_name(
                        full_name,
                        record.get("first_name"),
                        record.get("last_name"),
                    )
                    middle_name = str(record.get("middle_name") or "").strip() or None
                    suffix = str(record.get("suffix") or "").strip() or None
                    preferred_name = str(record.get("preferred_name") or "").strip() or None

                    cur.execute(
                        """
                        SELECT id
                        FROM players
                        WHERE organization_id = %s
                          AND archived_at IS NULL
                          AND LOWER(TRIM(full_name)) = LOWER(TRIM(%s))
                        ORDER BY id
                        LIMIT 2
                        """,
                        (self.organization_id, full_name),
                    )
                    player_matches = cur.fetchall()

                    if len(player_matches) > 1:
                        counts["ambiguous"] += 1
                        continue

                    is_new_player = not player_matches
                    if player_matches:
                        player_id = player_matches[0][0]
                    else:
                        cur.execute(
                            """
                            INSERT INTO players (
                                organization_id,
                                full_name,
                                first_name,
                                middle_name,
                                last_name,
                                suffix,
                                preferred_name
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            RETURNING id
                            """,
                            (
                                self.organization_id,
                                full_name,
                                first_name,
                                middle_name,
                                last_name,
                                suffix,
                                preferred_name,
                            ),
                        )
                        player_id = cur.fetchone()[0]
                        counts["new_players"] += 1

                    cur.execute(
                        """
                        SELECT id
                        FROM roster_memberships
                        WHERE organization_id = %s
                          AND roster_id = %s
                          AND player_id = %s
                        LIMIT 1
                        """,
                        (
                            self.organization_id,
                            self.roster_id,
                            player_id,
                        ),
                    )
                    existing_membership = cur.fetchone()
                    is_new_membership = existing_membership is None
                    height_inches = self._parse_pdf_height_inches(
                        record.get("height") or record.get("height_inches")
                    )
                    weight_lbs = self._parse_pdf_weight(
                        record.get("weight") or record.get("weight_lbs")
                    )

                    if is_new_membership:
                        if not is_new_player:
                            counts["existing_players_added"] += 1
                        jersey_number = str(
                            record.get("jersey_number") or ""
                        ).strip().lstrip("#").strip() or None
                        position = str(record.get("position") or "").strip() or None
                        classification = str(
                            record.get("classification") or ""
                        ).strip() or None
                        major = str(record.get("major") or "").strip() or None
                        hometown = str(record.get("hometown") or "").strip() or None
                        high_school = str(record.get("high_school") or "").strip() or None
                        previous_school = str(
                            record.get("previous_school") or ""
                        ).strip() or None

                        cur.execute(
                            """
                            INSERT INTO roster_memberships (
                                organization_id,
                                roster_id,
                                player_id,
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s
                            )
                            RETURNING id
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                player_id,
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school,
                            ),
                        )
                        membership_id = cur.fetchone()[0]
                    else:
                        membership_id = existing_membership[0]
                        counts["already_present"] += 1
                        accepted_updates = record.get("accepted_updates") or {}
                        allowed_update_fields = {
                            "jersey_number", "position", "height_inches", "weight_lbs",
                            "classification", "major", "hometown",
                            "high_school", "previous_school",
                        }
                        safe_updates = {
                            field: value
                            for field, value in accepted_updates.items()
                            if field in allowed_update_fields
                        }
                        if safe_updates:
                            assignments = ", ".join(
                                f"{field} = %s" for field in safe_updates
                            )
                            cur.execute(
                                f"""
                                UPDATE roster_memberships
                                SET {assignments}, updated_at = CURRENT_TIMESTAMP
                                WHERE id = %s AND organization_id = %s AND roster_id = %s
                                """,
                                (
                                    *safe_updates.values(), membership_id,
                                    self.organization_id, self.roster_id,
                                ),
                            )
                            counts["updated_fields"] += len(safe_updates)

                    retained_fields = {}
                    if is_new_player:
                        retained_fields[f"{record_source_type.title()} Import Status"] = (
                            "New player record created and added to this roster"
                        )
                    elif is_new_membership:
                        retained_fields[f"{source_type.title()} Import Status"] = (
                            "Existing player added to this roster"
                        )

                    for label, value in (record.get("source_values") or {}).items():
                        if value is not None and str(value).strip():
                            retained_fields[f"{record_source_type.title()} Source: {label}"] = str(value)

                    for label, value in (record.get("custom_fields") or {}).items():
                        if value is not None and str(value).strip():
                            field_key = (
                                str(label)
                                if record_source_type == "pdf"
                                else f"{record_source_type.title()} Custom: {label}"
                            )
                            retained_fields[field_key] = str(value)

                    for field_name in (
                        "position",
                        "transfer_status",
                        "experience",
                        "social_links",
                    ):
                        value = record.get(field_name)
                        if value is not None and str(value).strip():
                            field_key = (
                                field_name
                                if source_type == "pdf"
                                else f"{record_source_type.title()} {field_name}"
                            )
                            retained_fields[field_key] = str(value)

                    raw_height = str(record.get("height") or "").strip()
                    if raw_height and height_inches is None:
                        field_key = (
                            "Unparsed Height"
                            if source_type == "pdf"
                            else f"{record_source_type.title()} Unparsed Height"
                        )
                        retained_fields[field_key] = raw_height

                    raw_weight = str(record.get("weight") or "").strip()
                    if raw_weight and weight_lbs is None:
                        field_key = (
                            "Unparsed Weight"
                            if source_type == "pdf"
                            else f"{record_source_type.title()} Unparsed Weight"
                        )
                        retained_fields[field_key] = raw_weight

                    source_record_id = str(
                        record.get("source_record_id") or ""
                    ) or None
                    source_page = record.get("source_page")
                    provenance_items = list(record.get("source_provenance") or [])
                    if not provenance_items:
                        provenance_items = [{
                            "source_id": None,
                            "source_type": source_type,
                            "source_reference": source_reference,
                            "metadata": {},
                        }]
                    for provenance in provenance_items:
                        provenance = provenance if isinstance(provenance, dict) else {}
                        source_metadata = provenance.get("metadata") or {}
                        if not isinstance(source_metadata, dict):
                            source_metadata = {"raw_metadata": str(source_metadata)}
                        source_metadata = {
                            **source_metadata,
                            "record_source_values": record.get("source_values") or {},
                            "record_custom_fields": record.get("custom_fields") or {},
                            "source_record": record.get("source_record") or {},
                        }
                        record_reference = (
                            provenance.get("source_url")
                            or provenance.get("source_path")
                            or source_metadata.get("source_url")
                            or source_metadata.get("source_path")
                            or provenance.get("source_reference")
                            or source_reference
                        )
                        cur.execute(
                            """
                            INSERT INTO roster_membership_import_sources (
                                organization_id, roster_id, membership_id,
                                source_id, source_type, source_reference,
                                source_record_id, source_page, source_metadata, import_batch_id
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::JSONB, %s)
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                membership_id,
                                provenance.get("source_id"),
                                str(provenance.get("source_type") or record_source_type),
                                str(record_reference or record_source_reference) if (record_reference or record_source_reference) else None,
                                source_record_id,
                                source_page,
                                json.dumps(source_metadata, ensure_ascii=False, default=str),
                                import_batch_id,
                            ),
                        )
                    confidence = record.get("source_confidence")
                    confidence_score = record.get("source_confidence_score")

                    for field_name, field_value in retained_fields.items():
                        cur.execute(
                            """
                            INSERT INTO roster_membership_import_fields (
                                organization_id,
                                roster_id,
                                membership_id,
                                field_name,
                                field_value,
                                source_pdf,
                                source_type,
                                source_reference,
                                source_record_id,
                                source_page,
                                source_confidence,
                                source_confidence_score
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (membership_id, field_name)
                            DO UPDATE SET
                                field_value = EXCLUDED.field_value,
                                source_pdf = EXCLUDED.source_pdf,
                                source_type = EXCLUDED.source_type,
                                source_reference = EXCLUDED.source_reference,
                                source_record_id = EXCLUDED.source_record_id,
                                source_page = EXCLUDED.source_page,
                                source_confidence = EXCLUDED.source_confidence,
                                source_confidence_score = EXCLUDED.source_confidence_score
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                membership_id,
                                field_name,
                                field_value,
                                str(record_source_reference) if record_source_type == "pdf" and record_source_reference else None,
                                record_source_type,
                                str(record.get("source_url") or record_source_reference or "") or None,
                                source_record_id,
                                source_page,
                                confidence,
                                confidence_score,
                            ),
                        )

                    self._save_mapped_organization_custom_fields(
                        cur, record, record_source_type, record_source_reference,
                        membership_id=membership_id,
                    )
                    if is_new_membership:
                        counts["imported"] += 1

        return counts


    def open_roster_source_intelligence(self):
        """Browse persisted source history for the selected seasonal roster."""
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            import_batch_id::text,
                            source_id,
                            source_type,
                            source_reference,
                            MIN(imported_at::timestamptz),
                            COUNT(DISTINCT member_id),
                            jsonb_agg(DISTINCT source_metadata)
                        FROM (
                            SELECT import_batch_id, source_id, source_type,
                                   source_reference, imported_at,
                                   ('player:' || membership_id::text) AS member_id,
                                   source_metadata
                            FROM roster_membership_import_sources
                            WHERE organization_id = %s AND roster_id = %s
                            UNION ALL
                            SELECT import_batch_id, source_id, source_type,
                                   source_reference, imported_at,
                                   ('staff:' || staff_membership_id::text) AS member_id,
                                   source_metadata
                            FROM roster_staff_import_sources
                            WHERE organization_id = %s AND roster_id = %s
                        ) source_rows
                        GROUP BY import_batch_id, source_id, source_type, source_reference
                        ORDER BY MIN(imported_at::timestamptz) DESC
                        """,
                        (
                            self.organization_id, self.roster_id,
                            self.organization_id, self.roster_id,
                        ),
                    )
                    source_rows = cur.fetchall()
            viewer = QDialog(self)
            viewer.setWindowTitle(
                f"Source Intelligence — {self.team_name} ({self.season})"
            )
            viewer.resize(1100, 700)
            layout = QVBoxLayout(viewer)
            heading = QLabel(
                "Saved source history for this team's selected season"
            )
            heading.setStyleSheet("font-size: 17px; font-weight: bold;")
            layout.addWidget(heading)
            table = QTableWidget(0, 5, viewer)
            table.setHorizontalHeaderLabels([
                "Import Batch", "Source Type", "Records", "Imported", "Source Reference",
            ])
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            for column, mode in enumerate((
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.Stretch,
            )):
                table.horizontalHeader().setSectionResizeMode(column, mode)
            for batch_id, source_id, source_type, reference, imported_at, count, metadata in source_rows:
                row = table.rowCount()
                table.insertRow(row)
                values = [
                    str(batch_id or "Legacy import"),
                    str(source_type or "unknown"),
                    str(count or 0),
                    str(imported_at or ""),
                    str(reference or "Clipboard / no external reference"),
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(
                            Qt.ItemDataRole.UserRole,
                            metadata if isinstance(metadata, list) else [metadata],
                        )
                    table.setItem(row, column, item)
            layout.addWidget(table, 1)
            details = QTextBrowser(viewer)
            details.setOpenExternalLinks(True)
            layout.addWidget(details, 2)

            def show_source_details():
                row = table.currentRow()
                if row < 0:
                    details.clear()
                    return
                item = table.item(row, 0)
                metadata = item.data(Qt.ItemDataRole.UserRole) if item else []
                details.setPlainText(
                    json.dumps(metadata or [], ensure_ascii=False, indent=2, default=str)
                )

            table.itemSelectionChanged.connect(show_source_details)
            close_button = QPushButton("Close")
            close_button.clicked.connect(viewer.accept)
            layout.addWidget(close_button)
            if table.rowCount():
                table.selectRow(0)
            else:
                details.setPlainText(
                    "No saved import sources exist for this roster yet."
                )
            viewer.exec()
        except Exception as error:
            QMessageBox.critical(
                self, "Source Intelligence Error",
                f"Could not load saved source history:\n\n{error}",
            )

    def refresh_staff_memberships(self, *args):
        """Load staff attached to this team roster and season only."""
        search_text = self.search_input.text().strip()
        show_archived = self.show_archived_checkbox.isChecked()
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    query = """
                        SELECT rsm.id, s.full_name, rsm.role_title, rsm.archived_at
                        FROM roster_staff_memberships rsm
                        JOIN staff s
                          ON s.id = rsm.staff_id
                         AND s.organization_id = rsm.organization_id
                        WHERE rsm.organization_id = %s
                          AND rsm.roster_id = %s
                    """
                    params = [self.organization_id, self.roster_id]
                    if not show_archived:
                        query += " AND rsm.archived_at IS NULL"
                    if search_text:
                        query += " AND (s.full_name ILIKE %s OR rsm.role_title ILIKE %s)"
                        params.extend([f"%{search_text}%"] * 2)
                    query += " ORDER BY LOWER(s.full_name), rsm.role_title"
                    cur.execute(query, params)
                    rows = cur.fetchall()
            self.staff_membership_table.setRowCount(0)
            for membership_id, full_name, role_title, archived_at in rows:
                row = self.staff_membership_table.rowCount()
                self.staff_membership_table.insertRow(row)
                values = [
                    full_name or "",
                    role_title or "",
                    "Archived" if archived_at else "Active",
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, membership_id)
                    self.staff_membership_table.setItem(row, column, item)
            self.staff_membership_table.resizeRowsToContents()
            self.update_staff_archive_button()
        except Exception as error:
            QMessageBox.critical(
                self, "Staff Load Error",
                f"Could not load seasonal staff:\n\n{error}",
            )

    def update_staff_archive_button(self):
        row = self.staff_membership_table.currentRow()
        if row < 0:
            self.selected_staff_membership_id = None
            self.staff_archive_button.setEnabled(False)
            return
        item = self.staff_membership_table.item(row, 0)
        self.selected_staff_membership_id = (
            item.data(Qt.ItemDataRole.UserRole) if item else None
        )
        status = self.staff_membership_table.item(row, 2)
        action = "Restore" if status and status.text() == "Archived" else "Remove"
        self.staff_archive_button.setText(
            f"{action} Selected Staff {'to' if action == 'Restore' else 'from'} This Season"
        )
        self.staff_archive_button.setEnabled(
            self.selected_staff_membership_id is not None
        )

    def archive_or_restore_staff_membership(self):
        membership_id = self.selected_staff_membership_id
        row = self.staff_membership_table.currentRow()
        if membership_id is None or row < 0:
            return
        name = self.staff_membership_table.item(row, 0).text()
        status = self.staff_membership_table.item(row, 2).text()
        is_archived = status == "Archived"
        action = "restore" if is_archived else "remove"
        message = (
            f"Restore {name} to this season's staff list?"
            if is_archived else
            f"Remove {name} from the {self.season} staff list?\n\n"
            "Their staff identity and other seasons' memberships will remain unchanged."
        )
        answer = QMessageBox.question(
            self, f"Confirm {action.title()}", message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE roster_staff_memberships
                        SET archived_at = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s AND organization_id = %s AND roster_id = %s
                        """,
                        (
                            None if is_archived else __import__("datetime").datetime.now().astimezone(),
                            membership_id, self.organization_id, self.roster_id,
                        ),
                    )
                    if cur.rowcount != 1:
                        raise ValueError("Seasonal staff membership was not found.")
            self.refresh_staff_memberships()
        except Exception as error:
            QMessageBox.critical(
                self, "Staff Membership Update Error",
                f"Could not {action} staff membership:\n\n{error}",
            )

    # --------------------------------------------------
    # Save Membership
    # --------------------------------------------------

    def save_membership(self):

        player_id = self.player_selector.currentData()

        if player_id is None:
            QMessageBox.warning(
                self,
                "Player Required",
                "Select or create a player first.",
            )
            return

        position = self.position_input.text().strip() or None
        jersey_number = (
            self.jersey_input.text().strip() or None
        )

        height_inches = (
            self.height_feet_input.value() * 12
            + self.height_inches_input.value()
        )

        height_inches = height_inches or None

        weight_lbs = self.weight_input.value() or None

        classification = (
            self.classification_input.currentText().strip()
            or None
        )

        major = self.major_input.text().strip() or None
        hometown = self.hometown_input.text().strip() or None
        high_school = self.high_school_input.text().strip() or None
        previous_school = (
            self.previous_school_input.text().strip() or None
        )

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:

                    if self.selected_membership_id is None:

                        cur.execute(
                            """
                            SELECT id, archived_at
                            FROM roster_memberships
                            WHERE organization_id = %s
                              AND roster_id = %s
                              AND player_id = %s
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                player_id,
                            ),
                        )

                        existing = cur.fetchone()

                        if existing is not None:
                            if existing[1] is not None:
                                raise ValueError(
                                    "This player already has an archived "
                                    "membership in this roster. Enable "
                                    "'Show archived players' and restore "
                                    "that membership instead."
                                )

                            raise ValueError(
                                "This player is already on this roster."
                            )

                        cur.execute(
                            """
                            INSERT INTO roster_memberships (
                                organization_id,
                                roster_id,
                                player_id,
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s
                            )
                            RETURNING id
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                player_id,
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school,
                            ),
                        )

                        membership_id = cur.fetchone()[0]
                        message = "Roster membership created."

                    else:

                        cur.execute(
                            """
                            UPDATE roster_memberships
                            SET
                                jersey_number = %s,
                                position = %s,
                                height_inches = %s,
                                weight_lbs = %s,
                                classification = %s,
                                major = %s,
                                hometown = %s,
                                high_school = %s,
                                previous_school = %s,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                              AND organization_id = %s
                              AND roster_id = %s
                            RETURNING id
                            """,
                            (
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school,
                                self.selected_membership_id,
                                self.organization_id,
                                self.roster_id,
                            ),
                        )

                        result = cur.fetchone()

                        if result is None:
                            raise ValueError(
                                "Roster membership not found."
                            )

                        membership_id = result[0]
                        message = "Roster membership updated."

            self.refresh_memberships(
                select_membership_id=membership_id
            )

            self.status_label.setText(message)

        except Exception as error:
            QMessageBox.critical(
                self,
                "Membership Save Error",
                f"Could not save membership:\n\n{error}",
            )

    # --------------------------------------------------
    # Archive / Restore Membership
    # --------------------------------------------------

    def archive_or_restore_membership(self):

        if self.selected_membership_id is None:
            QMessageBox.information(
                self,
                "Select a Membership",
                "Select a roster membership first.",
            )
            return

        selected_row = self.membership_table.currentRow()

        if selected_row < 0:
            return

        status_item = self.membership_table.item(
            selected_row,
            5,
        )

        if status_item is None:
            return

        is_archived = status_item.text() == "Archived"

        player_name = self.membership_table.item(
            selected_row,
            1,
        ).text()

        if is_archived:
            action = "restore"
            confirmation = (
                f"Restore {player_name} to this roster?"
            )
        else:
            action = "remove"
            confirmation = (
                f"Remove {player_name} from the {self.season} roster?\n\n"
                "Their player identity, history, and other seasonal memberships "
                "will remain unchanged."
            )

        answer = QMessageBox.question(
            self,
            f"Confirm {action.title()}",
            confirmation,
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:

                    if is_archived:
                        cur.execute(
                            """
                            UPDATE roster_memberships
                            SET archived_at = NULL,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                              AND organization_id = %s
                              AND roster_id = %s
                            """,
                            (
                                self.selected_membership_id,
                                self.organization_id,
                                self.roster_id,
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE roster_memberships
                            SET archived_at = CURRENT_TIMESTAMP,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                              AND organization_id = %s
                              AND roster_id = %s
                            """,
                            (
                                self.selected_membership_id,
                                self.organization_id,
                                self.roster_id,
                            ),
                        )

                    if cur.rowcount != 1:
                        raise ValueError(
                            "Membership not found or unavailable."
                        )

            self.clear_form()
            self.refresh_memberships()

            self.status_label.setText(
                f"{player_name} membership {action}d."
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Membership Update Error",
                f"Could not {action} membership:\n\n{error}",
            )


    def save_roster_sheet(self):
        table = self.roster_sheet_table
        saved = 0
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    for row in range(table.rowCount()):
                        values = [
                            table.item(row, column).text().strip()
                            if table.item(row, column) else ""
                            for column in range(10)
                        ]
                        jersey, full_name, position, height_text, weight_text, classification, hometown, high_school, previous_school, major = values
                        if not any(values):
                            continue
                        if full_name.casefold() in {"player name", "name", "player"}:
                            continue
                        if not full_name:
                            raise ValueError(
                                f"Row {row + 1} has roster data but no player name."
                            )
                        height_inches = parse_height_inches(height_text) if height_text else None
                        weight_lbs = parse_weight_lbs(weight_text) if weight_text else None
                        if height_text and height_inches is None:
                            raise ValueError(f"Row {row + 1}: invalid height '{height_text}'.")
                        if weight_text and weight_lbs is None:
                            raise ValueError(f"Row {row + 1}: invalid weight '{weight_text}'.")

                        jersey = jersey.lstrip("#").strip() or None
                        position = position or None
                        classification = classification or None
                        hometown = hometown or None
                        high_school = high_school or None
                        previous_school = previous_school or None
                        major = major or None

                        header_item = table.verticalHeaderItem(row)
                        membership_id = (
                            header_item.data(Qt.ItemDataRole.UserRole)
                            if header_item else None
                        )
                        player_id = (
                            header_item.data(Qt.ItemDataRole.UserRole + 1)
                            if header_item else None
                        )
                        status_item = table.item(row, table.columnCount() - 1)
                        if status_item and status_item.text().strip().casefold() == "archived":
                            continue

                        if membership_id:
                            if not player_id:
                                raise ValueError(f"Row {row + 1}: existing membership has no player identity.")
                            first_name, last_name = self._split_import_name(full_name)
                            cur.execute(
                                """
                                UPDATE players
                                SET full_name = %s, first_name = %s, last_name = %s
                                WHERE id = %s AND organization_id = %s
                                """,
                                (full_name, first_name, last_name, player_id, self.organization_id),
                            )
                        else:
                            cur.execute(
                                """
                                SELECT id FROM players
                                WHERE organization_id = %s AND archived_at IS NULL
                                  AND LOWER(TRIM(full_name)) = LOWER(TRIM(%s))
                                ORDER BY id LIMIT 2
                                """,
                                (self.organization_id, full_name),
                            )
                            matches = cur.fetchall()
                            if len(matches) > 1:
                                raise ValueError(
                                    f"Row {row + 1}: '{full_name}' matches multiple player identities."
                                )
                            if matches:
                                player_id = matches[0][0]
                            else:
                                first_name, last_name = self._split_import_name(full_name)
                                cur.execute(
                                    """
                                    INSERT INTO players (
                                        organization_id, full_name, first_name, last_name
                                    ) VALUES (%s, %s, %s, %s)
                                    RETURNING id
                                    """,
                                    (self.organization_id, full_name, first_name, last_name),
                                )
                                player_id = cur.fetchone()[0]

                            cur.execute(
                                """
                                SELECT id, archived_at FROM roster_memberships
                                WHERE organization_id = %s AND roster_id = %s AND player_id = %s
                                """,
                                (self.organization_id, self.roster_id, player_id),
                            )
                            existing = cur.fetchone()
                            if existing:
                                if existing[1] is not None:
                                    raise ValueError(
                                        f"Row {row + 1}: '{full_name}' already has an archived membership; restore it first."
                                    )
                                membership_id = existing[0]
                            else:
                                cur.execute(
                                    """
                                    INSERT INTO roster_memberships (
                                        organization_id, roster_id, player_id, jersey_number,
                                        position, height_inches, weight_lbs, classification,
                                        hometown, high_school, previous_school, major
                                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                    RETURNING id
                                    """,
                                    (
                                        self.organization_id, self.roster_id, player_id,
                                        jersey, position, height_inches, weight_lbs,
                                        classification, hometown, high_school,
                                        previous_school, major,
                                    ),
                                )
                                membership_id = cur.fetchone()[0]

                        cur.execute(
                            """
                            UPDATE roster_memberships
                            SET jersey_number = %s, position = %s, height_inches = %s,
                                weight_lbs = %s, classification = %s, hometown = %s,
                                high_school = %s, previous_school = %s, major = %s,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s AND organization_id = %s AND roster_id = %s
                            """,
                            (
                                jersey, position, height_inches, weight_lbs,
                                classification, hometown, high_school,
                                previous_school, major, membership_id,
                                self.organization_id, self.roster_id,
                            ),
                        )
                        for offset, (field_id, _display_name, _data_type) in enumerate(
                            self.roster_sheet_custom_fields
                        ):
                            custom_column = 10 + offset
                            custom_value = (
                                table.item(row, custom_column).text().strip()
                                if table.item(row, custom_column) else ""
                            )
                            if custom_value:
                                cur.execute(
                                    """
                                    INSERT INTO roster_membership_custom_field_values (
                                        organization_id, roster_id, membership_id,
                                        field_id, field_value, source_type, source_reference
                                    ) VALUES (%s, %s, %s, %s, %s, 'manual', NULL)
                                    ON CONFLICT (membership_id, field_id)
                                    DO UPDATE SET
                                        field_value = EXCLUDED.field_value,
                                        source_type = 'manual',
                                        source_reference = NULL,
                                        updated_at = CURRENT_TIMESTAMP
                                    """,
                                    (
                                        self.organization_id, self.roster_id,
                                        membership_id, field_id, custom_value,
                                    ),
                                )
                            else:
                                cur.execute(
                                    """
                                    DELETE FROM roster_membership_custom_field_values
                                    WHERE organization_id = %s
                                      AND roster_id = %s
                                      AND membership_id = %s
                                      AND field_id = %s
                                    """,
                                    (
                                        self.organization_id, self.roster_id,
                                        membership_id, field_id,
                                    ),
                                )
                        saved += 1
            self.refresh_memberships()
            self.status_label.setText(f"Saved {saved} roster row(s).")
            QMessageBox.information(
                self, "Roster Sheet Saved",
                f"Saved {saved} roster row(s). Player identities and seasonal memberships were preserved.",
            )
        except Exception as error:
            QMessageBox.critical(
                self, "Roster Sheet Save Failed",
                f"No roster-sheet changes were committed.\n\n{type(error).__name__}: {error}",
            )

    # --------------------------------------------------
    # PDF ROSTER IMPORT
    # --------------------------------------------------

    @staticmethod
    def _parse_pdf_height_inches(value):
        # Kept as a compatibility wrapper for the existing PDF import path.
        return parse_height_inches(value)

    @staticmethod
    def _parse_pdf_weight(value):
        # The same normalizer is used for website, clipboard, and PDF sources.
        return parse_weight_lbs(value)

    @staticmethod
    def _split_import_name(full_name, first_name=None, last_name=None):
        first = str(first_name or "").strip()
        last = str(last_name or "").strip()

        if first or last:
            return first or None, last or None

        parts = str(full_name or "").strip().split()
        if len(parts) < 2:
            return None, None

        return " ".join(parts[:-1]), parts[-1]

    def _confirm_and_save_import(self, records, source_type, source_reference=None):
        """Confirm and persist one preview through the shared roster importer."""
        normalized = []
        for source_record in records or []:
            record = normalize_roster_import_record(source_record)
            full_name = str(
                record.get("full_name") or record.get("name") or ""
            ).strip()
            if full_name:
                record["full_name"] = full_name
            normalized.append(record)

        named_count = sum(
            bool(str(record.get("full_name") or "").strip())
            for record in normalized
        )
        if named_count == 0:
            QMessageBox.warning(
                self,
                "Names Required",
                "No named player or staff records are ready to import. "
                "No database records were changed.",
            )
            return

        player_count = sum(
            str(record.get("record_type") or "player").casefold() != "staff"
            and bool(str(record.get("full_name") or "").strip())
            for record in normalized
        )
        staff_count = sum(
            str(record.get("record_type") or "").casefold() == "staff"
            and bool(str(record.get("full_name") or "").strip())
            for record in normalized
        )
        missing_count = len(normalized) - named_count
        answer = QMessageBox.question(
            self,
            f"Confirm {source_type.title()} Roster Import",
            (
                f"Import {player_count} player and {staff_count} staff candidate(s) "
                f"into the {self.team_name} {self.season} roster?\n"
                f"Records missing names and skipped: {missing_count}\n\n"
                "Existing values change only when you explicitly approve them in the update review. "
                "Missing source values are ignored, and source evidence is retained."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        verification_dialog = RosterImportVerificationDialog(normalized, self)
        if verification_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        normalized = verification_dialog.get_records()

        if not self.review_existing_player_updates(normalized):
            return

        try:
            result = self._save_import_roster_records(
                normalized,
                source_type=source_type,
                source_reference=source_reference,
            )
            self.refresh_memberships()
            self.refresh_staff_memberships()
            QMessageBox.information(
                self,
                f"{source_type.title()} Import Complete",
                (
                    f"New player roster memberships: {result['imported']}\n"
                    f"Players already on roster: {result['already_present']}\n"
                    f"New player records created: {result['new_players']}\n"
                    f"New staff identities: {result['new_staff']}\n"
                    f"New staff season memberships: {result['staff_imported']}\n"
                    f"Staff already on roster: {result['staff_already_present']}\n"
                    f"Existing players added to roster: {result['existing_players_added']}\n"
                    f"Existing player fields updated by approval: {result['updated_fields']}\n"
                    f"Existing staff roles updated by approval: {result['updated_staff_roles']}\n"
                    f"Ambiguous player/staff matches: {result['ambiguous']}\n"
                    f"Skipped (missing name): {result['missing_name']}\n\n"
                    "Unselected existing values were left unchanged."
                ),
            )
            self.status_label.setText(
                f"{source_type.title()} import complete: "
                f"{result['imported']} new memberships."
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                f"{source_type.title()} Import Failed",
                f"{type(error).__name__}: {error}\n\n"
                "The database transaction was rolled back.",
            )

    def _append_custom_field_update_candidates(
        self, cur, record, record_index, full_name, membership_id, is_staff, changes
    ):
        """Add review rows when an organization custom field already has a different value."""
        table_name = (
            "roster_staff_custom_field_values"
            if is_staff else "roster_membership_custom_field_values"
        )
        membership_column = (
            "staff_membership_id" if is_staff else "membership_id"
        )
        cur.execute(
            f"""
            SELECT d.display_name, v.field_value
            FROM organization_roster_custom_fields d
            JOIN {table_name} v
              ON v.field_id = d.id
             AND v.{membership_column} = %s
            WHERE d.organization_id = %s AND d.is_active = TRUE
            """,
            (membership_id, self.organization_id),
        )
        existing_values = {
            str(name): value for name, value in cur.fetchall()
        }
        for display_name, imported_value in (record.get("mapped_custom_fields") or {}).items():
            imported_value = str(imported_value or "").strip()
            if not imported_value:
                continue
            current_value = existing_values.get(str(display_name))
            if current_value is None or str(current_value) == imported_value:
                continue
            changes.append({
                "record_index": record_index,
                "membership_id": membership_id,
                "player_name": full_name,
                "field_name": f"custom_field::{display_name}",
                "field_label": f"Custom: {display_name}",
                "current_value": str(current_value),
                "imported_value": imported_value,
                "imported_value_raw": imported_value,
            })

    def review_existing_player_updates(self, records):
        """Compare incoming player and staff values with saved seasonal memberships."""
        records = [
            normalize_roster_import_record(record)
            for record in (records or [])
        ]
        changes = []
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    for record_index, record in enumerate(records or []):
                        if record.get("duplicate_status"):
                            continue
                        full_name = str(record.get("full_name") or "").strip()
                        if not full_name:
                            continue
                        is_staff = str(record.get("record_type") or "player").casefold() == "staff"
                        if is_staff:
                            cur.execute(
                                """
                                SELECT rsm.id, rsm.role_title
                                FROM staff s
                                JOIN roster_staff_memberships rsm
                                  ON rsm.staff_id = s.id
                                 AND rsm.organization_id = s.organization_id
                                WHERE s.organization_id = %s
                                  AND s.archived_at IS NULL
                                  AND rsm.roster_id = %s
                                  AND rsm.archived_at IS NULL
                                  AND LOWER(TRIM(s.full_name)) = LOWER(TRIM(%s))
                                ORDER BY rsm.id LIMIT 2
                                """,
                                (self.organization_id, self.roster_id, full_name),
                            )
                            staff_matches = cur.fetchall()
                            if len(staff_matches) == 1:
                                current_role = staff_matches[0][1]
                                incoming_role = str(record.get("staff_role") or "").strip()
                                if incoming_role and incoming_role != str(current_role or ""):
                                    changes.append({
                                        "record_index": record_index,
                                        "membership_id": staff_matches[0][0],
                                        "player_name": full_name,
                                        "field_name": "role_title",
                                        "field_label": "Staff Role / Title",
                                        "current_value": str(current_role or ""),
                                        "imported_value": incoming_role,
                                        "imported_value_raw": incoming_role,
                                    })
                                self._append_custom_field_update_candidates(
                                    cur, record, record_index, full_name,
                                    staff_matches[0][0], True, changes,
                                )
                            continue
                        cur.execute(
                            """
                            SELECT rm.id, rm.jersey_number, rm.position, rm.height_inches,
                                   rm.weight_lbs, rm.classification, rm.major,
                                   rm.hometown, rm.high_school, rm.previous_school
                            FROM players p
                            JOIN roster_memberships rm
                              ON rm.player_id = p.id
                             AND rm.organization_id = p.organization_id
                            WHERE p.organization_id = %s
                              AND p.archived_at IS NULL
                              AND rm.roster_id = %s
                              AND rm.archived_at IS NULL
                              AND LOWER(TRIM(p.full_name)) = LOWER(TRIM(%s))
                            ORDER BY rm.id
                            LIMIT 2
                            """,
                            (self.organization_id, self.roster_id, full_name),
                        )
                        matches = cur.fetchall()
                        if len(matches) != 1:
                            continue
                        membership = matches[0]
                        membership_id = membership[0]
                        existing = {
                            "jersey_number": membership[1],
                            "position": membership[2],
                            "height_inches": membership[3],
                            "weight_lbs": membership[4],
                            "classification": membership[5],
                            "major": membership[6],
                            "hometown": membership[7],
                            "high_school": membership[8],
                            "previous_school": membership[9],
                        }
                        incoming = {
                            "jersey_number": str(record.get("jersey_number") or "").strip() or None,
                            "position": str(record.get("position") or "").strip() or None,
                            "height_inches": self._parse_pdf_height_inches(record.get("height") or record.get("height_inches")),
                            "weight_lbs": self._parse_pdf_weight(record.get("weight") or record.get("weight_lbs")),
                            "classification": str(record.get("classification") or "").strip() or None,
                            "major": str(record.get("major") or "").strip() or None,
                            "hometown": str(record.get("hometown") or "").strip() or None,
                            "high_school": str(record.get("high_school") or "").strip() or None,
                            "previous_school": str(record.get("previous_school") or "").strip() or None,
                        }
                        labels = {
                            "jersey_number": "Jersey Number",
                            "position": "Position",
                            "height_inches": "Height",
                            "weight_lbs": "Weight",
                            "classification": "Classification",
                            "major": "Major",
                            "hometown": "Hometown",
                            "high_school": "High School",
                            "previous_school": "Previous School",
                        }
                        for field_name, imported_value in incoming.items():
                            if imported_value is None or imported_value == "":
                                continue
                            current_value = existing.get(field_name)
                            if str(current_value or "") == str(imported_value):
                                continue
                            if field_name == "height_inches":
                                current_display = (
                                    f"{current_value // 12}'{current_value % 12}\""
                                    if current_value else ""
                                )
                                imported_display = (
                                    f"{imported_value // 12}'{imported_value % 12}\""
                                )
                            elif field_name == "weight_lbs":
                                current_display = str(current_value or "")
                                imported_display = str(imported_value)
                            else:
                                current_display = str(current_value or "")
                                imported_display = str(imported_value)
                            changes.append({
                                "record_index": record_index,
                                "membership_id": membership_id,
                                "player_name": full_name,
                                "field_name": field_name,
                                "field_label": labels[field_name],
                                "current_value": current_display,
                                "imported_value": imported_display,
                                "imported_value_raw": imported_value,
                            })
                        self._append_custom_field_update_candidates(
                            cur, record, record_index, full_name,
                            membership_id, False, changes,
                        )
            if not changes:
                return True
            dialog = RosterImportUpdateReviewDialog(changes, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            for record_index, updates in dialog.accepted_updates.items():
                records[record_index]["accepted_updates"] = updates
            return True
        except Exception as error:
            QMessageBox.critical(
                self, "Update Review Failed",
                f"Could not compare imported values with the selected roster:\n\n{error}\n\n"
                "The import was stopped so existing data is not overwritten.",
            )
            return False

    def import_clipboard_roster(self, target_dialog=None):
        dialog = target_dialog or RosterImportDialog(self)
        dialog.load_clipboard()
        if target_dialog is not None:
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._confirm_and_save_import(
            dialog.get_import_records(),
            source_type="clipboard",
            source_reference="Clipboard",
        )

    def import_website_roster(self, target_dialog=None):
        # Load the web extraction stack only when the user chooses this path.
        from roster_extractor import ExtractionWorker

        url, accepted = QInputDialog.getText(
            self,
            "Import Website Roster",
            "Paste the team's roster URL:",
        )
        url = str(url or "").strip()
        if not accepted or not url:
            return

        progress = QProgressDialog(
            "Extracting roster from website...",
            "",
            0,
            0,
            self,
        )
        progress.setWindowTitle("Website Roster Import")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setCancelButton(None)
        progress.show()

        loop = QEventLoop(self)
        outcome = {"players": [], "failures": [], "error": None}
        worker = ExtractionWorker([{
            "url": url,
            "school": self.team_name,
            "season": str(self.season),
        }])

        def extraction_completed(players, failures):
            outcome["players"] = players
            outcome["failures"] = failures
            loop.quit()

        def extraction_failed(message):
            outcome["error"] = message
            loop.quit()

        worker.completed.connect(extraction_completed)
        worker.failed.connect(extraction_failed)
        worker.start()
        loop.exec()
        worker.wait()
        progress.close()

        if outcome["error"]:
            QMessageBox.critical(
                self,
                "Website Extraction Failed",
                outcome["error"],
            )
            return

        if not outcome["players"]:
            details = "\n".join(
                f"{item.get('url', 'Source')}: {item.get('error', 'No records')}"
                for item in outcome["failures"]
            )
            QMessageBox.warning(
                self,
                "No Website Players Found",
                details or "The website extractor did not return any player records.",
            )
            return

        staff_records = [
            player for player in outcome["players"]
            if str(player.get("record_type") or "").casefold() == "staff"
        ]
        player_records = [
            player for player in outcome["players"]
            if str(player.get("record_type") or "player").casefold() != "staff"
        ]
        if not player_records and not staff_records:
            QMessageBox.warning(
                self, "No Roster Records",
                "The website did not return player or staff records.",
            )
            return

        preview_records = []
        for player in list(player_records) + list(staff_records):
            record = dict(player)
            record["full_name"] = str(
                player.get("name")
                or player.get("full_name")
                or " ".join(
                    part for part in (
                        player.get("first_name"),
                        player.get("last_name"),
                    )
                    if part
                )
            ).strip()
            record["record_type"] = (
                "staff" if str(player.get("record_type") or "").casefold() == "staff"
                else "player"
            )
            record["staff_role"] = str(
                player.get("staff_role") or player.get("title") or player.get("role") or ""
            ).strip()
            record["classification"] = (
                player.get("class_year")
                or player.get("classification")
                or ""
            )
            source_values = {}
            for label, value in (player.get("raw_fields") or {}).items():
                if value is not None and str(value).strip():
                    source_values[str(label)] = str(value)
            record["source_values"] = source_values
            custom_fields = dict(player.get("custom_fields") or {})
            for label, value in (player.get("raw_fields") or {}).items():
                if value is not None and str(value).strip():
                    custom_fields[f"Source: {label}"] = str(value)
            for key in (
                "warnings",
                "source_conflicts",
                "rejected_fields",
                "source_evidence",
                "evidence_decisions",
                "central_evidence_ids",
            ):
                value = player.get(key)
                if value:
                    custom_fields[f"Source {key.replace('_', ' ').title()}"] = (
                        json.dumps(value, ensure_ascii=False, sort_keys=True)
                        if isinstance(value, (dict, list))
                        else str(value)
                    )
            if player.get("duplicate_status"):
                custom_fields["Import Review: Duplicate Status"] = str(
                    player.get("duplicate_status")
                )
                custom_fields["Import Review: Duplicate Reason"] = str(
                    player.get("duplicate_reason") or ""
                )
            record["custom_fields"] = custom_fields
            record["source_record_id"] = (
                player.get("profile_url") or player.get("source_record_id")
            )
            preview_records.append(record)

        dialog = target_dialog or RosterImportDialog(self)
        dialog.load_records(
            preview_records,
            source_metadata={
                "source": "Website",
                "source_type": "url",
                "pipeline_type": "RosterEngine website extraction",
                "source_url": url,
                "source_title": next((str(player.get("source_title")) for player in player_records if player.get("source_title")), None),
                "retrieval_method": next((str(player.get("retrieval_method")) for player in player_records if player.get("retrieval_method")), None),
                "extraction_method": next((str(player.get("extraction_method")) for player in player_records if player.get("extraction_method")), None),
                "failure_count": len(outcome["failures"]),
                "staff_records_included": len(staff_records),
            },
        )
        if target_dialog is not None:
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._confirm_and_save_import(
            dialog.get_import_records(),
            source_type="website",
            source_reference=url,
        )

    def import_pdf_roster(self, target_dialog=None):
        pdf_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select roster PDF",
            str(Path.home()),
            "PDF Files (*.pdf)",
        )
        if not pdf_path:
            return

        self.import_roster_button.setEnabled(False)
        self.import_roster_button.setText("Analyzing PDF...")

        try:
            analysis = analyze_roster_pdf(pdf_path)

            if not analysis.get("records"):
                total_words = analysis.get("diagnostics", {}).get(
                    "total_words", 0
                )
                detail = (
                    "No selectable text was found. This PDF may be scanned "
                    "and require OCR."
                    if total_words == 0
                    else
                    "Text was extracted, but no sufficiently supported "
                    "player candidates were reconstructed. Review the PDF "
                    "diagnostics before trying again."
                )
                QMessageBox.warning(
                    self,
                    "No Player Candidates",
                    detail,
                )
                return

            import_result = build_pdf_mapping_result(analysis)
            dialog = target_dialog or RosterImportDialog(self)
            dialog.load_pdf_import_result(
                import_result,
                source_metadata={
                    "source": "PDF",
                    "source_type": "pdf",
                    "pipeline_type": "PDF reconstruction",
                    "source_path": str(pdf_path),
                    "pdf_diagnostics": import_result.get("pdf_diagnostics", {}),
                    "pdf_analysis": analysis,
                },
            )
            if target_dialog is not None:
                return
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return

            self._confirm_and_save_import(
                dialog.get_import_records(),
                source_type="pdf",
                source_reference=str(pdf_path),
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "PDF Roster Import Failed",
                f"{type(error).__name__}: {error}\\n\\n"
                "The database transaction was rolled back.",
            )

        finally:
            self.import_roster_button.setEnabled(True)
            self.import_roster_button.setText("Import Roster")

    def _save_pdf_roster_records(self, records, pdf_path):
        """Keep the existing PDF import path on the shared persistence routine."""
        return self._save_import_roster_records(
            records,
            source_type="pdf",
            source_reference=str(pdf_path),
        )

    def _save_mapped_organization_custom_fields(
        self,
        cur,
        record,
        source_type,
        source_reference,
        membership_id=None,
        staff_membership_id=None,
    ):
        """Create org-scoped field definitions and preserve first imported values."""
        for display_name, value in (record.get("mapped_custom_fields") or {}).items():
            display_name = str(display_name or "").strip()
            field_value = str(value or "").strip()
            if not display_name or not field_value:
                continue
            field_key = re.sub(r"[^a-z0-9]+", "_", display_name.casefold()).strip("_")
            if not field_key:
                continue
            cur.execute(
                """
                INSERT INTO organization_roster_custom_fields (
                    organization_id, field_key, display_name, data_type, applies_to
                ) VALUES (%s, %s, %s, 'text', 'both')
                ON CONFLICT (organization_id, field_key)
                DO UPDATE SET display_name = EXCLUDED.display_name,
                              updated_at = CURRENT_TIMESTAMP
                RETURNING id
                """,
                (self.organization_id, field_key, display_name),
            )
            field_id = cur.fetchone()[0]
            accepted_updates = record.get("accepted_updates") or {}
            custom_update_key = f"custom_field::{display_name}"
            allow_custom_update = custom_update_key in accepted_updates
            conflict_action = (
                "DO UPDATE SET field_value = EXCLUDED.field_value, "
                "source_type = EXCLUDED.source_type, "
                "source_reference = EXCLUDED.source_reference, "
                "updated_at = CURRENT_TIMESTAMP"
                if allow_custom_update else "DO NOTHING"
            )
            if staff_membership_id is not None:
                cur.execute(
                    f"""
                    INSERT INTO roster_staff_custom_field_values (
                        organization_id, roster_id, staff_membership_id,
                        field_id, field_value, source_type, source_reference
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (staff_membership_id, field_id) {conflict_action}
                    """,
                    (
                        self.organization_id, self.roster_id, staff_membership_id,
                        field_id, field_value, source_type, source_reference,
                    ),
                )
            elif membership_id is not None:
                cur.execute(
                    f"""
                    INSERT INTO roster_membership_custom_field_values (
                        organization_id, roster_id, membership_id,
                        field_id, field_value, source_type, source_reference
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (membership_id, field_id) {conflict_action}
                    """,
                    (
                        self.organization_id, self.roster_id, membership_id,
                        field_id, field_value, source_type, source_reference,
                    ),
                )

    def _save_import_roster_records(
        self,
        records,
        source_type,
        source_reference=None,
    ):
        """
        Save mapped source records to the selected roster in one transaction.

        Player identity and roster membership use the existing PostgreSQL
        tables. Imported source evidence is retained separately and never
        overwrites an existing coach-maintained membership.
        """
        records = [
            normalize_roster_import_record(record)
            for record in (records or [])
        ]
        import_batch_id = str(uuid4())
        counts = {
            "imported": 0,
            "already_present": 0,
            "ambiguous": 0,
            "missing_name": 0,
            "new_players": 0,
            "existing_players_added": 0,
            "new_staff": 0,
            "staff_imported": 0,
            "staff_already_present": 0,
            "updated_fields": 0,
            "updated_staff_roles": 0,
        }

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS roster_membership_import_fields (
                        organization_id BIGINT NOT NULL,
                        roster_id BIGINT NOT NULL,
                        membership_id BIGINT NOT NULL,
                        field_name TEXT NOT NULL,
                        field_value TEXT NOT NULL,
                        source_pdf TEXT,
                        source_type TEXT,
                        source_reference TEXT,
                        source_record_id TEXT,
                        source_page INTEGER,
                        source_confidence TEXT,
                        source_confidence_score DOUBLE PRECISION,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (membership_id, field_name)
                    )
                    """
                )
                cur.execute("""
                    ALTER TABLE roster_membership_import_fields
                    ADD COLUMN IF NOT EXISTS source_type TEXT
                """)
                cur.execute("""
                    ALTER TABLE roster_membership_import_fields
                    ADD COLUMN IF NOT EXISTS source_reference TEXT
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS roster_membership_import_sources (
                        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        organization_id BIGINT NOT NULL,
                        roster_id BIGINT NOT NULL,
                        membership_id BIGINT NOT NULL,
                        source_id INTEGER,
                        source_type TEXT NOT NULL,
                        source_reference TEXT,
                        source_record_id TEXT,
                        source_page INTEGER,
                        source_metadata JSONB NOT NULL DEFAULT '{}'::JSONB,
                        imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cur.execute("""
                    ALTER TABLE roster_membership_import_sources
                    ADD COLUMN IF NOT EXISTS import_batch_id UUID
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_roster_membership_import_sources_membership
                    ON roster_membership_import_sources (organization_id, roster_id, membership_id)
                """)

                duplicate_name_counts = {}
                for candidate in records:
                    candidate_name = re.sub(
                        r"\s+",
                        " ",
                        str(candidate.get("full_name") or "").strip(),
                    ).casefold()
                    candidate_type = (
                        "staff" if str(candidate.get("record_type") or "").casefold() == "staff"
                        else "player"
                    )
                    duplicate_key = (
                        candidate_type,
                        candidate.get("active_import_source_id"),
                        candidate_name,
                    )
                    if candidate_name:
                        duplicate_name_counts[duplicate_key] = (
                            duplicate_name_counts.get(duplicate_key, 0) + 1
                        )

                for record in records:
                    record_source_type = str(
                        record.get("active_import_source_type") or source_type
                    )
                    record_source_reference = (
                        record.get("active_import_source_reference") or source_reference
                    )
                    full_name = str(record.get("full_name") or "").strip()
                    record_type = (
                        "staff" if str(record.get("record_type") or "").casefold() == "staff"
                        else "player"
                    )
                    duplicate_name = re.sub(r"\s+", " ", full_name).casefold()
                    duplicate_key = (
                        record_type,
                        record.get("active_import_source_id"),
                        duplicate_name,
                    )
                    if record_type == "staff":
                        if not full_name:
                            counts["missing_name"] += 1
                            continue
                        if duplicate_name_counts.get(duplicate_key, 0) > 1:
                            counts["ambiguous"] += 1
                            continue
                        first_name, last_name = self._split_import_name(
                            full_name, record.get("first_name"), record.get("last_name")
                        )
                        cur.execute(
                            """
                            SELECT id FROM staff
                            WHERE organization_id = %s
                              AND archived_at IS NULL
                              AND LOWER(TRIM(full_name)) = LOWER(TRIM(%s))
                            ORDER BY id LIMIT 2
                            """,
                            (self.organization_id, full_name),
                        )
                        staff_matches = cur.fetchall()
                        if len(staff_matches) > 1:
                            counts["ambiguous"] += 1
                            continue
                        is_new_staff = not staff_matches
                        if is_new_staff:
                            cur.execute(
                                """
                                INSERT INTO staff (organization_id, full_name, first_name, last_name)
                                VALUES (%s, %s, %s, %s) RETURNING id
                                """,
                                (self.organization_id, full_name, first_name, last_name),
                            )
                            staff_id = cur.fetchone()[0]
                            counts["new_staff"] += 1
                        else:
                            staff_id = staff_matches[0][0]
                        cur.execute(
                            """
                            SELECT id FROM roster_staff_memberships
                            WHERE organization_id = %s AND roster_id = %s AND staff_id = %s
                            LIMIT 1
                            """,
                            (self.organization_id, self.roster_id, staff_id),
                        )
                        existing_staff_membership = cur.fetchone()
                        role_title = str(record.get("staff_role") or "").strip() or None
                        if existing_staff_membership:
                            staff_membership_id = existing_staff_membership[0]
                            counts["staff_already_present"] += 1
                            accepted_staff_updates = record.get("accepted_updates") or {}
                            if accepted_staff_updates.get("role_title"):
                                cur.execute(
                                    """
                                    UPDATE roster_staff_memberships
                                    SET role_title = %s, updated_at = CURRENT_TIMESTAMP
                                    WHERE id = %s AND organization_id = %s AND roster_id = %s
                                    """,
                                    (
                                        accepted_staff_updates["role_title"],
                                        staff_membership_id,
                                        self.organization_id,
                                        self.roster_id,
                                    ),
                                )
                                counts["updated_staff_roles"] += 1
                        else:
                            cur.execute(
                                """
                                INSERT INTO roster_staff_memberships
                                    (organization_id, roster_id, staff_id, role_title)
                                VALUES (%s, %s, %s, %s) RETURNING id
                                """,
                                (self.organization_id, self.roster_id, staff_id, role_title),
                            )
                            staff_membership_id = cur.fetchone()[0]
                            counts["staff_imported"] += 1
                        provenance_items = list(record.get("source_provenance") or [])
                        if not provenance_items:
                            provenance_items = [{
                                "source_id": None,
                                "source_type": record_source_type,
                                "source_reference": record_source_reference,
                                "metadata": {},
                            }]
                        for provenance in provenance_items:
                            provenance = provenance if isinstance(provenance, dict) else {}
                            metadata = provenance.get("metadata") or {}
                            if not isinstance(metadata, dict):
                                metadata = {"raw_metadata": str(metadata)}
                            metadata = {
                                **metadata,
                                "record_source_values": record.get("source_values") or {},
                                "record_custom_fields": record.get("custom_fields") or {},
                                "source_record": record.get("source_record") or {},
                            }
                            reference = (
                                provenance.get("source_url")
                                or provenance.get("source_path")
                                or provenance.get("source_reference")
                                or source_reference
                            )
                            cur.execute(
                                """
                                INSERT INTO roster_staff_import_sources (
                                    organization_id, roster_id, staff_membership_id,
                                    source_id, source_type, source_reference,
                                    source_record_id, source_metadata, import_batch_id
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::JSONB, %s)
                                """,
                                (
                                    self.organization_id, self.roster_id, staff_membership_id,
                                    provenance.get("source_id"),
                                    str(provenance.get("source_type") or record_source_type),
                                    str(reference or record_source_reference) if (reference or record_source_reference) else None,
                                    str(record.get("source_record_id") or "") or None,
                                    json.dumps(metadata, ensure_ascii=False, default=str),
                                    import_batch_id,
                                ),
                            )
                        self._save_mapped_organization_custom_fields(
                            cur, record, record_source_type, record_source_reference,
                            staff_membership_id=staff_membership_id,
                        )
                        continue

                    if duplicate_name_counts.get(duplicate_key, 0) <= 1:
                        custom_fields = record.get("custom_fields")
                        if isinstance(custom_fields, dict):
                            custom_fields.pop("Import Review: Duplicate Status", None)
                            custom_fields.pop("Import Review: Duplicate Reason", None)
                    if not full_name:
                        counts["missing_name"] += 1
                        continue

                    duplicate_key = (
                        record_type,
                        record.get("active_import_source_id"),
                        duplicate_name,
                    )
                    if duplicate_name_counts.get(duplicate_key, 0) > 1:
                        counts["ambiguous"] += 1
                        continue

                    first_name, last_name = self._split_import_name(
                        full_name,
                        record.get("first_name"),
                        record.get("last_name"),
                    )
                    middle_name = str(record.get("middle_name") or "").strip() or None
                    suffix = str(record.get("suffix") or "").strip() or None
                    preferred_name = str(record.get("preferred_name") or "").strip() or None

                    cur.execute(
                        """
                        SELECT id
                        FROM players
                        WHERE organization_id = %s
                          AND archived_at IS NULL
                          AND LOWER(TRIM(full_name)) = LOWER(TRIM(%s))
                        ORDER BY id
                        LIMIT 2
                        """,
                        (self.organization_id, full_name),
                    )
                    player_matches = cur.fetchall()

                    if len(player_matches) > 1:
                        counts["ambiguous"] += 1
                        continue

                    is_new_player = not player_matches
                    if player_matches:
                        player_id = player_matches[0][0]
                    else:
                        cur.execute(
                            """
                            INSERT INTO players (
                                organization_id,
                                full_name,
                                first_name,
                                middle_name,
                                last_name,
                                suffix,
                                preferred_name
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            RETURNING id
                            """,
                            (
                                self.organization_id,
                                full_name,
                                first_name,
                                middle_name,
                                last_name,
                                suffix,
                                preferred_name,
                            ),
                        )
                        player_id = cur.fetchone()[0]
                        counts["new_players"] += 1

                    cur.execute(
                        """
                        SELECT id
                        FROM roster_memberships
                        WHERE organization_id = %s
                          AND roster_id = %s
                          AND player_id = %s
                        LIMIT 1
                        """,
                        (
                            self.organization_id,
                            self.roster_id,
                            player_id,
                        ),
                    )
                    existing_membership = cur.fetchone()
                    is_new_membership = existing_membership is None
                    height_inches = self._parse_pdf_height_inches(
                        record.get("height") or record.get("height_inches")
                    )
                    weight_lbs = self._parse_pdf_weight(
                        record.get("weight") or record.get("weight_lbs")
                    )

                    if is_new_membership:
                        if not is_new_player:
                            counts["existing_players_added"] += 1
                        jersey_number = str(
                            record.get("jersey_number") or ""
                        ).strip().lstrip("#").strip() or None
                        position = str(record.get("position") or "").strip() or None
                        classification = str(
                            record.get("classification") or ""
                        ).strip() or None
                        major = str(record.get("major") or "").strip() or None
                        hometown = str(record.get("hometown") or "").strip() or None
                        high_school = str(record.get("high_school") or "").strip() or None
                        previous_school = str(
                            record.get("previous_school") or ""
                        ).strip() or None

                        cur.execute(
                            """
                            INSERT INTO roster_memberships (
                                organization_id,
                                roster_id,
                                player_id,
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s
                            )
                            RETURNING id
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                player_id,
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school,
                            ),
                        )
                        membership_id = cur.fetchone()[0]
                    else:
                        membership_id = existing_membership[0]
                        counts["already_present"] += 1
                        accepted_updates = record.get("accepted_updates") or {}
                        allowed_update_fields = {
                            "jersey_number", "position", "height_inches", "weight_lbs",
                            "classification", "major", "hometown",
                            "high_school", "previous_school",
                        }
                        safe_updates = {
                            field: value
                            for field, value in accepted_updates.items()
                            if field in allowed_update_fields
                        }
                        if safe_updates:
                            assignments = ", ".join(
                                f"{field} = %s" for field in safe_updates
                            )
                            cur.execute(
                                f"""
                                UPDATE roster_memberships
                                SET {assignments}, updated_at = CURRENT_TIMESTAMP
                                WHERE id = %s AND organization_id = %s AND roster_id = %s
                                """,
                                (
                                    *safe_updates.values(), membership_id,
                                    self.organization_id, self.roster_id,
                                ),
                            )
                            counts["updated_fields"] += len(safe_updates)

                    retained_fields = {}
                    if is_new_player:
                        retained_fields[f"{record_source_type.title()} Import Status"] = (
                            "New player record created and added to this roster"
                        )
                    elif is_new_membership:
                        retained_fields[f"{source_type.title()} Import Status"] = (
                            "Existing player added to this roster"
                        )

                    for label, value in (record.get("source_values") or {}).items():
                        if value is not None and str(value).strip():
                            retained_fields[f"{record_source_type.title()} Source: {label}"] = str(value)

                    for label, value in (record.get("custom_fields") or {}).items():
                        if value is not None and str(value).strip():
                            field_key = (
                                str(label)
                                if record_source_type == "pdf"
                                else f"{record_source_type.title()} Custom: {label}"
                            )
                            retained_fields[field_key] = str(value)

                    for field_name in (
                        "position",
                        "transfer_status",
                        "experience",
                        "social_links",
                    ):
                        value = record.get(field_name)
                        if value is not None and str(value).strip():
                            field_key = (
                                field_name
                                if source_type == "pdf"
                                else f"{record_source_type.title()} {field_name}"
                            )
                            retained_fields[field_key] = str(value)

                    raw_height = str(record.get("height") or "").strip()
                    if raw_height and height_inches is None:
                        field_key = (
                            "Unparsed Height"
                            if source_type == "pdf"
                            else f"{record_source_type.title()} Unparsed Height"
                        )
                        retained_fields[field_key] = raw_height

                    raw_weight = str(record.get("weight") or "").strip()
                    if raw_weight and weight_lbs is None:
                        field_key = (
                            "Unparsed Weight"
                            if source_type == "pdf"
                            else f"{record_source_type.title()} Unparsed Weight"
                        )
                        retained_fields[field_key] = raw_weight

                    source_record_id = str(
                        record.get("source_record_id") or ""
                    ) or None
                    source_page = record.get("source_page")
                    provenance_items = list(record.get("source_provenance") or [])
                    if not provenance_items:
                        provenance_items = [{
                            "source_id": None,
                            "source_type": source_type,
                            "source_reference": source_reference,
                            "metadata": {},
                        }]
                    for provenance in provenance_items:
                        provenance = provenance if isinstance(provenance, dict) else {}
                        source_metadata = provenance.get("metadata") or {}
                        if not isinstance(source_metadata, dict):
                            source_metadata = {"raw_metadata": str(source_metadata)}
                        source_metadata = {
                            **source_metadata,
                            "record_source_values": record.get("source_values") or {},
                            "record_custom_fields": record.get("custom_fields") or {},
                            "source_record": record.get("source_record") or {},
                        }
                        record_reference = (
                            provenance.get("source_url")
                            or provenance.get("source_path")
                            or source_metadata.get("source_url")
                            or source_metadata.get("source_path")
                            or provenance.get("source_reference")
                            or source_reference
                        )
                        cur.execute(
                            """
                            INSERT INTO roster_membership_import_sources (
                                organization_id, roster_id, membership_id,
                                source_id, source_type, source_reference,
                                source_record_id, source_page, source_metadata, import_batch_id
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::JSONB, %s)
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                membership_id,
                                provenance.get("source_id"),
                                str(provenance.get("source_type") or record_source_type),
                                str(record_reference or record_source_reference) if (record_reference or record_source_reference) else None,
                                source_record_id,
                                source_page,
                                json.dumps(source_metadata, ensure_ascii=False, default=str),
                                import_batch_id,
                            ),
                        )
                    confidence = record.get("source_confidence")
                    confidence_score = record.get("source_confidence_score")

                    for field_name, field_value in retained_fields.items():
                        cur.execute(
                            """
                            INSERT INTO roster_membership_import_fields (
                                organization_id,
                                roster_id,
                                membership_id,
                                field_name,
                                field_value,
                                source_pdf,
                                source_type,
                                source_reference,
                                source_record_id,
                                source_page,
                                source_confidence,
                                source_confidence_score
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (membership_id, field_name)
                            DO UPDATE SET
                                field_value = EXCLUDED.field_value,
                                source_pdf = EXCLUDED.source_pdf,
                                source_type = EXCLUDED.source_type,
                                source_reference = EXCLUDED.source_reference,
                                source_record_id = EXCLUDED.source_record_id,
                                source_page = EXCLUDED.source_page,
                                source_confidence = EXCLUDED.source_confidence,
                                source_confidence_score = EXCLUDED.source_confidence_score
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                membership_id,
                                field_name,
                                field_value,
                                str(record_source_reference) if record_source_type == "pdf" and record_source_reference else None,
                                record_source_type,
                                str(record.get("source_url") or record_source_reference or "") or None,
                                source_record_id,
                                source_page,
                                confidence,
                                confidence_score,
                            ),
                        )

                    self._save_mapped_organization_custom_fields(
                        cur, record, record_source_type, record_source_reference,
                        membership_id=membership_id,
                    )
                    if is_new_membership:
                        counts["imported"] += 1

        return counts


    def open_roster_source_intelligence(self):
        """Browse persisted source history for the selected seasonal roster."""
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            import_batch_id::text,
                            source_id,
                            source_type,
                            source_reference,
                            MIN(imported_at::timestamptz),
                            COUNT(DISTINCT member_id),
                            jsonb_agg(DISTINCT source_metadata)
                        FROM (
                            SELECT import_batch_id, source_id, source_type,
                                   source_reference, imported_at,
                                   ('player:' || membership_id::text) AS member_id,
                                   source_metadata
                            FROM roster_membership_import_sources
                            WHERE organization_id = %s AND roster_id = %s
                            UNION ALL
                            SELECT import_batch_id, source_id, source_type,
                                   source_reference, imported_at,
                                   ('staff:' || staff_membership_id::text) AS member_id,
                                   source_metadata
                            FROM roster_staff_import_sources
                            WHERE organization_id = %s AND roster_id = %s
                        ) source_rows
                        GROUP BY import_batch_id, source_id, source_type, source_reference
                        ORDER BY MIN(imported_at::timestamptz) DESC
                        """,
                        (
                            self.organization_id, self.roster_id,
                            self.organization_id, self.roster_id,
                        ),
                    )
                    source_rows = cur.fetchall()
            viewer = QDialog(self)
            viewer.setWindowTitle(
                f"Source Intelligence — {self.team_name} ({self.season})"
            )
            viewer.resize(1100, 700)
            layout = QVBoxLayout(viewer)
            heading = QLabel(
                "Saved source history for this team's selected season"
            )
            heading.setStyleSheet("font-size: 17px; font-weight: bold;")
            layout.addWidget(heading)
            table = QTableWidget(0, 5, viewer)
            table.setHorizontalHeaderLabels([
                "Import Batch", "Source Type", "Records", "Imported", "Source Reference",
            ])
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            for column, mode in enumerate((
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.ResizeToContents,
                QHeaderView.ResizeMode.Stretch,
            )):
                table.horizontalHeader().setSectionResizeMode(column, mode)
            for batch_id, source_id, source_type, reference, imported_at, count, metadata in source_rows:
                row = table.rowCount()
                table.insertRow(row)
                values = [
                    str(batch_id or "Legacy import"),
                    str(source_type or "unknown"),
                    str(count or 0),
                    str(imported_at or ""),
                    str(reference or "Clipboard / no external reference"),
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(
                            Qt.ItemDataRole.UserRole,
                            metadata if isinstance(metadata, list) else [metadata],
                        )
                    table.setItem(row, column, item)
            layout.addWidget(table, 1)
            details = QTextBrowser(viewer)
            details.setOpenExternalLinks(True)
            layout.addWidget(details, 2)

            def show_source_details():
                row = table.currentRow()
                if row < 0:
                    details.clear()
                    return
                item = table.item(row, 0)
                metadata = item.data(Qt.ItemDataRole.UserRole) if item else []
                details.setPlainText(
                    json.dumps(metadata or [], ensure_ascii=False, indent=2, default=str)
                )

            table.itemSelectionChanged.connect(show_source_details)
            close_button = QPushButton("Close")
            close_button.clicked.connect(viewer.accept)
            layout.addWidget(close_button)
            if table.rowCount():
                table.selectRow(0)
            else:
                details.setPlainText(
                    "No saved import sources exist for this roster yet."
                )
            viewer.exec()
        except Exception as error:
            QMessageBox.critical(
                self, "Source Intelligence Error",
                f"Could not load saved source history:\n\n{error}",
            )

    def refresh_staff_memberships(self, *args):
        """Load staff attached to this team roster and season only."""
        search_text = self.search_input.text().strip()
        show_archived = self.show_archived_checkbox.isChecked()
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    query = """
                        SELECT rsm.id, s.full_name, rsm.role_title, rsm.archived_at
                        FROM roster_staff_memberships rsm
                        JOIN staff s
                          ON s.id = rsm.staff_id
                         AND s.organization_id = rsm.organization_id
                        WHERE rsm.organization_id = %s
                          AND rsm.roster_id = %s
                    """
                    params = [self.organization_id, self.roster_id]
                    if not show_archived:
                        query += " AND rsm.archived_at IS NULL"
                    if search_text:
                        query += " AND (s.full_name ILIKE %s OR rsm.role_title ILIKE %s)"
                        params.extend([f"%{search_text}%"] * 2)
                    query += " ORDER BY LOWER(s.full_name), rsm.role_title"
                    cur.execute(query, params)
                    rows = cur.fetchall()
            self.staff_membership_table.setRowCount(0)
            for membership_id, full_name, role_title, archived_at in rows:
                row = self.staff_membership_table.rowCount()
                self.staff_membership_table.insertRow(row)
                values = [
                    full_name or "",
                    role_title or "",
                    "Archived" if archived_at else "Active",
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, membership_id)
                    self.staff_membership_table.setItem(row, column, item)
            self.staff_membership_table.resizeRowsToContents()
            self.update_staff_archive_button()
        except Exception as error:
            QMessageBox.critical(
                self, "Staff Load Error",
                f"Could not load seasonal staff:\n\n{error}",
            )

    def update_staff_archive_button(self):
        row = self.staff_membership_table.currentRow()
        if row < 0:
            self.selected_staff_membership_id = None
            self.staff_archive_button.setEnabled(False)
            return
        item = self.staff_membership_table.item(row, 0)
        self.selected_staff_membership_id = (
            item.data(Qt.ItemDataRole.UserRole) if item else None
        )
        status = self.staff_membership_table.item(row, 2)
        action = "Restore" if status and status.text() == "Archived" else "Remove"
        self.staff_archive_button.setText(
            f"{action} Selected Staff {'to' if action == 'Restore' else 'from'} This Season"
        )
        self.staff_archive_button.setEnabled(
            self.selected_staff_membership_id is not None
        )

    def archive_or_restore_staff_membership(self):
        membership_id = self.selected_staff_membership_id
        row = self.staff_membership_table.currentRow()
        if membership_id is None or row < 0:
            return
        name = self.staff_membership_table.item(row, 0).text()
        status = self.staff_membership_table.item(row, 2).text()
        is_archived = status == "Archived"
        action = "restore" if is_archived else "remove"
        message = (
            f"Restore {name} to this season's staff list?"
            if is_archived else
            f"Remove {name} from the {self.season} staff list?\n\n"
            "Their staff identity and other seasons' memberships will remain unchanged."
        )
        answer = QMessageBox.question(
            self, f"Confirm {action.title()}", message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE roster_staff_memberships
                        SET archived_at = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s AND organization_id = %s AND roster_id = %s
                        """,
                        (
                            None if is_archived else __import__("datetime").datetime.now().astimezone(),
                            membership_id, self.organization_id, self.roster_id,
                        ),
                    )
                    if cur.rowcount != 1:
                        raise ValueError("Seasonal staff membership was not found.")
            self.refresh_staff_memberships()
        except Exception as error:
            QMessageBox.critical(
                self, "Staff Membership Update Error",
                f"Could not {action} staff membership:\n\n{error}",
            )

    # --------------------------------------------------
    # Save Membership
    # --------------------------------------------------

    def save_membership(self):

        player_id = self.player_selector.currentData()

        if player_id is None:
            QMessageBox.warning(
                self,
                "Player Required",
                "Select or create a player first.",
            )
            return

        position = self.position_input.text().strip() or None
        jersey_number = (
            self.jersey_input.text().strip() or None
        )

        height_inches = (
            self.height_feet_input.value() * 12
            + self.height_inches_input.value()
        )

        height_inches = height_inches or None

        weight_lbs = self.weight_input.value() or None

        classification = (
            self.classification_input.currentText().strip()
            or None
        )

        major = self.major_input.text().strip() or None
        hometown = self.hometown_input.text().strip() or None
        high_school = self.high_school_input.text().strip() or None
        previous_school = (
            self.previous_school_input.text().strip() or None
        )

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:

                    if self.selected_membership_id is None:

                        cur.execute(
                            """
                            SELECT id, archived_at
                            FROM roster_memberships
                            WHERE organization_id = %s
                              AND roster_id = %s
                              AND player_id = %s
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                player_id,
                            ),
                        )

                        existing = cur.fetchone()

                        if existing is not None:
                            if existing[1] is not None:
                                raise ValueError(
                                    "This player already has an archived "
                                    "membership in this roster. Enable "
                                    "'Show archived players' and restore "
                                    "that membership instead."
                                )

                            raise ValueError(
                                "This player is already on this roster."
                            )

                        cur.execute(
                            """
                            INSERT INTO roster_memberships (
                                organization_id,
                                roster_id,
                                player_id,
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s
                            )
                            RETURNING id
                            """,
                            (
                                self.organization_id,
                                self.roster_id,
                                player_id,
                                jersey_number,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school,
                            ),
                        )

                        membership_id = cur.fetchone()[0]
                        message = "Roster membership created."

                    else:

                        cur.execute(
                            """
                            UPDATE roster_memberships
                            SET
                                jersey_number = %s,
                                position = %s,
                                height_inches = %s,
                                weight_lbs = %s,
                                classification = %s,
                                major = %s,
                                hometown = %s,
                                high_school = %s,
                                previous_school = %s,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                              AND organization_id = %s
                              AND roster_id = %s
                            RETURNING id
                            """,
                            (
                                jersey_number,
                                position,
                                height_inches,
                                weight_lbs,
                                classification,
                                major,
                                hometown,
                                high_school,
                                previous_school,
                                self.selected_membership_id,
                                self.organization_id,
                                self.roster_id,
                            ),
                        )

                        result = cur.fetchone()

                        if result is None:
                            raise ValueError(
                                "Roster membership not found."
                            )

                        membership_id = result[0]
                        message = "Roster membership updated."

            self.refresh_memberships(
                select_membership_id=membership_id
            )

            self.status_label.setText(message)

        except Exception as error:
            QMessageBox.critical(
                self,
                "Membership Save Error",
                f"Could not save membership:\n\n{error}",
            )

    # --------------------------------------------------
    # Archive / Restore Membership
    # --------------------------------------------------

    def archive_or_restore_membership(self):

        if self.selected_membership_id is None:
            QMessageBox.information(
                self,
                "Select a Membership",
                "Select a roster membership first.",
            )
            return

        selected_row = self.membership_table.currentRow()

        if selected_row < 0:
            return

        status_item = self.membership_table.item(
            selected_row,
            5,
        )

        if status_item is None:
            return

        is_archived = status_item.text() == "Archived"

        player_name = self.membership_table.item(
            selected_row,
            1,
        ).text()

        if is_archived:
            action = "restore"
            confirmation = (
                f"Restore {player_name} to this roster?"
            )
        else:
            action = "remove"
            confirmation = (
                f"Remove {player_name} from the {self.season} roster?\n\n"
                "Their player identity, history, and other seasonal memberships "
                "will remain unchanged."
            )

        answer = QMessageBox.question(
            self,
            f"Confirm {action.title()}",
            confirmation,
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:

                    if is_archived:
                        cur.execute(
                            """
                            UPDATE roster_memberships
                            SET archived_at = NULL,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                              AND organization_id = %s
                              AND roster_id = %s
                            """,
                            (
                                self.selected_membership_id,
                                self.organization_id,
                                self.roster_id,
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE roster_memberships
                            SET archived_at = CURRENT_TIMESTAMP,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                              AND organization_id = %s
                              AND roster_id = %s
                            """,
                            (
                                self.selected_membership_id,
                                self.organization_id,
                                self.roster_id,
                            ),
                        )

                    if cur.rowcount != 1:
                        raise ValueError(
                            "Membership not found or unavailable."
                        )

            self.clear_form()
            self.refresh_memberships()

            self.status_label.setText(
                f"{player_name} membership {action}d."
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Membership Update Error",
                f"Could not {action} membership:\n\n{error}",
            )
