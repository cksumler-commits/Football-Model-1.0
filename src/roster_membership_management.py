
import json
import re
from pathlib import Path

from PySide6.QtCore import Qt, QEventLoop
from PySide6.QtWidgets import (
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
)


from roster_pdf_reconstruction import analyze_roster_pdf
from roster_import_dialog import RosterImportDialog
from roster_import_mapping import (
    RosterImportMappingDialog,
    build_pdf_mapping_result,
)

from player_names import (
    build_full_name,
    clean_name_part,
    confirm_exact_duplicate,
    find_exact_player_duplicates,
    format_player_name,
)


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

        self.setWindowTitle(
            f"Roster Players - {team_name} ({season})"
        )
        self.resize(1280, 850)

        self.build_ui()
        self.load_players()
        self.refresh_memberships()

    # --------------------------------------------------
    # UI
    # --------------------------------------------------

    def build_ui(self):

        main_layout = QVBoxLayout(self)

        title = QLabel(
            f"{self.team_name} - {self.season} Roster"
        )
        title.setStyleSheet(
            "font-size: 22px; font-weight: bold;"
        )
        main_layout.addWidget(title)

        description = QLabel(
            "Manage players and their season-specific roster information."
        )
        description.setStyleSheet("color: gray;")
        main_layout.addWidget(description)

        # Search and archived filter

        search_layout = QHBoxLayout()

        search_layout.addWidget(QLabel("Search:"))

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Search roster players..."
        )
        self.search_input.textChanged.connect(
            self.refresh_memberships
        )

        search_layout.addWidget(self.search_input)

        self.show_archived_checkbox = QCheckBox(
            "Show archived players"
        )
        self.show_archived_checkbox.toggled.connect(
            self.refresh_memberships
        )

        search_layout.addWidget(
            self.show_archived_checkbox
        )

        main_layout.addLayout(search_layout)

        # Membership table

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
        self.membership_table.setMinimumHeight(300)
        self.membership_table.setShowGrid(True)
        self.membership_table.setWordWrap(False)
        self.membership_table.verticalHeader().setDefaultSectionSize(34)
        self.membership_table.horizontalHeader().setMinimumSectionSize(90)
        self.membership_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.membership_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        for column in range(2, 5):
            self.membership_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.membership_table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.ResizeMode.ResizeToContents
        )

        self.membership_table.cellClicked.connect(
            self.load_selected_membership
        )

        main_layout.addWidget(self.membership_table)

        # Membership editor

        editor_title = QLabel("Roster Membership Editor")
        editor_title.setStyleSheet(
            "font-size: 17px; font-weight: bold;"
        )
        main_layout.addWidget(editor_title)

        form = QFormLayout()

        # Player selection

        player_layout = QHBoxLayout()

        self.player_selector = QComboBox()
        player_layout.addWidget(self.player_selector)

        self.create_player_button = QPushButton(
            "Create New Player"
        )
        self.create_player_button.clicked.connect(
            self.open_new_player_dialog
        )
        player_layout.addWidget(self.create_player_button)

        form.addRow("Player:", player_layout)

        # Jersey number

        self.jersey_input = QLineEdit()
        self.jersey_input.setMaxLength(10)
        self.jersey_input.setPlaceholderText(
            "Example: 00"
        )
        form.addRow("Jersey Number:", self.jersey_input)

        # Height

        height_layout = QHBoxLayout()

        self.height_feet_input = QSpinBox()
        self.height_feet_input.setRange(0, 8)
        self.height_feet_input.setSuffix(" ft")

        self.height_inches_input = QSpinBox()
        self.height_inches_input.setRange(0, 11)
        self.height_inches_input.setSuffix(" in")

        height_layout.addWidget(self.height_feet_input)
        height_layout.addWidget(self.height_inches_input)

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

        main_layout.addLayout(form)

        # Buttons

        button_layout = QHBoxLayout()

        self.new_button = QPushButton("New Membership")
        self.new_button.clicked.connect(
            self.clear_form
        )

        self.save_button = QPushButton("Save Membership")
        self.save_button.clicked.connect(
            self.save_membership
        )

        self.archive_button = QPushButton(
            "Archive Selected Membership"
        )
        self.archive_button.clicked.connect(
            self.archive_or_restore_membership
        )

        self.import_roster_button = QPushButton("Import Roster")
        self.import_roster_button.setMinimumWidth(150)
        self.import_roster_button.setMinimumHeight(36)
        self.import_roster_button.clicked.connect(
            self.open_import_method_dialog
        )

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(
            self.refresh_memberships
        )

        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)

        button_layout.addWidget(self.new_button)
        button_layout.addWidget(self.save_button)
        button_layout.addWidget(self.archive_button)
        button_layout.addWidget(self.import_roster_button)
        button_layout.addWidget(self.refresh_button)
        button_layout.addStretch()
        button_layout.addWidget(close_button)

        main_layout.addLayout(button_layout)

        self.status_label = QLabel("Ready.")
        main_layout.addWidget(self.status_label)

    def open_import_method_dialog(self):
        dialog = RosterImportMethodDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        method = dialog.selected_method
        if method == "url":
            self.import_website_roster()
        elif method == "clipboard":
            self.import_clipboard_roster()
        elif method == "pdf":
            self.import_pdf_roster()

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
                    "Archive Selected Membership"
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
            "Archive Selected Membership"
        )

        self.status_label.setText(
            "New membership. Select a player and enter roster information."
        )

    # --------------------------------------------------
    # PDF ROSTER IMPORT
    # --------------------------------------------------

    @staticmethod
    def _parse_pdf_height_inches(value):
        text = str(value or "").strip()
        if not text:
            return None

        normalized = (
            text.replace("′", "'")
            .replace("’", "'")
            .replace("″", '"')
            .replace("”", '"')
        )

        match = re.search(
            r"(?<!\\d)([4-8])\\s*[-']\\s*(\\d{1,2})",
            normalized,
        )

        if not match:
            return None

        feet = int(match.group(1))
        inches = int(match.group(2))
        if inches > 11:
            return None

        return feet * 12 + inches

    @staticmethod
    def _parse_pdf_weight(value):
        match = re.search(r"\\b(\\d{2,3})\\b", str(value or ""))
        if not match:
            return None

        weight = int(match.group(1))
        return weight if 50 <= weight <= 500 else None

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
            record = dict(source_record)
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
                "Player Names Required",
                "No records with a player name are ready to import. "
                "No database records were changed.",
            )
            return

        missing_count = len(normalized) - named_count
        answer = QMessageBox.question(
            self,
            f"Confirm {source_type.title()} Roster Import",
            (
                f"Import {named_count} named player candidate(s) into "
                f"the {self.team_name} {self.season} roster?\n"
                f"Records missing names and skipped: {missing_count}\n\n"
                "Existing roster memberships will not be overwritten. "
                "Unmapped source values and source evidence will be retained."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            result = self._save_import_roster_records(
                normalized,
                source_type=source_type,
                source_reference=source_reference,
            )
            self.refresh_memberships()
            QMessageBox.information(
                self,
                f"{source_type.title()} Import Complete",
                (
                    f"New roster memberships: {result['imported']}\n"
                    f"Already on roster: {result['already_present']}\n"
                    f"New player records created: {result['new_players']}\n"
                    f"Existing players added to roster: {result['existing_players_added']}\n"
                    f"Ambiguous existing player matches: {result['ambiguous']}\n"
                    f"Skipped (missing name): {result['missing_name']}\n\n"
                    "Existing roster data was not overwritten."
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

    def import_clipboard_roster(self):
        dialog = RosterImportDialog(self)
        dialog.load_clipboard()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._confirm_and_save_import(
            dialog.get_import_records(),
            source_type="clipboard",
            source_reference="Clipboard",
        )

    def import_website_roster(self):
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

        if not player_records:
            QMessageBox.warning(
                self,
                "No Player Records",
                "The website returned staff records but no player records. "
                "Staff entries are not imported as roster players.",
            )
            return

        preview_records = []
        for player in player_records:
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

        dialog = RosterImportDialog(self)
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
                "staff_records_excluded": len(staff_records),
            },
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._confirm_and_save_import(
            dialog.get_import_records(),
            source_type="website",
            source_reference=url,
        )

    def import_pdf_roster(self):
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
            mapping_dialog = RosterImportMappingDialog(
                import_result,
                self,
            )

            if mapping_dialog.exec() != QDialog.DialogCode.Accepted:
                return

            mapped_records = mapping_dialog.import_result.get(
                "records", []
            )
            if not mapped_records:
                QMessageBox.warning(
                    self,
                    "No Player Candidates",
                    "The PDF mapping stage did not produce any player records.",
                )
                return

            # All sources finish in the same review workspace. The PDF-specific
            # reconstruction/mapping stage remains responsible for turning
            # spatial candidates into mapped player records.
            dialog = RosterImportDialog(self)
            dialog.load_records(
                mapped_records,
                source_metadata={
                    "source": "PDF",
                    "source_type": "pdf",
                    "pipeline_type": "PDF reconstruction and column mapping",
                    "source_path": str(pdf_path),
                    "pdf_diagnostics": import_result.get("pdf_diagnostics", {}),
                },
            )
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
        counts = {
            "imported": 0,
            "already_present": 0,
            "ambiguous": 0,
            "missing_name": 0,
            "new_players": 0,
            "existing_players_added": 0,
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

                duplicate_name_counts = {}
                for candidate in records:
                    candidate_name = re.sub(
                        r"\s+",
                        " ",
                        str(candidate.get("full_name") or "").strip(),
                    ).casefold()
                    if candidate_name:
                        duplicate_name_counts[candidate_name] = (
                            duplicate_name_counts.get(candidate_name, 0) + 1
                        )

                for record in records:
                    full_name = str(record.get("full_name") or "").strip()
                    duplicate_key = re.sub(r"\s+", " ", full_name).casefold()
                    if duplicate_name_counts.get(duplicate_key, 0) <= 1:
                        custom_fields = record.get("custom_fields")
                        if isinstance(custom_fields, dict):
                            custom_fields.pop("Import Review: Duplicate Status", None)
                            custom_fields.pop("Import Review: Duplicate Reason", None)
                    if not full_name:
                        counts["missing_name"] += 1
                        continue

                    duplicate_key = re.sub(r"\s+", " ", full_name).casefold()
                    if duplicate_name_counts.get(duplicate_key, 0) > 1:
                        counts["ambiguous"] += 1
                        continue

                    first_name, last_name = self._split_import_name(
                        full_name,
                        record.get("first_name"),
                        record.get("last_name"),
                    )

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
                                last_name
                            )
                            VALUES (%s, %s, %s, %s)
                            RETURNING id
                            """,
                            (
                                self.organization_id,
                                full_name,
                                first_name,
                                last_name,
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
                        record.get("height")
                    )
                    weight_lbs = self._parse_pdf_weight(
                        record.get("weight")
                    )

                    if is_new_membership:
                        if not is_new_player:
                            counts["existing_players_added"] += 1
                        jersey_number = str(
                            record.get("jersey_number") or ""
                        ).strip().lstrip("#").strip() or None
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
                                %s, %s, %s, %s, %s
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
                    else:
                        membership_id = existing_membership[0]
                        counts["already_present"] += 1

                    retained_fields = {}
                    if is_new_player:
                        retained_fields[f"{source_type.title()} Import Status"] = (
                            "New player record created and added to this roster"
                        )
                    elif is_new_membership:
                        retained_fields[f"{source_type.title()} Import Status"] = (
                            "Existing player added to this roster"
                        )

                    for label, value in (record.get("source_values") or {}).items():
                        if value is not None and str(value).strip():
                            retained_fields[f"{source_type.title()} Source: {label}"] = str(value)

                    for label, value in (record.get("custom_fields") or {}).items():
                        if value is not None and str(value).strip():
                            field_key = (
                                str(label)
                                if source_type == "pdf"
                                else f"{source_type.title()} Custom: {label}"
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
                                else f"{source_type.title()} {field_name}"
                            )
                            retained_fields[field_key] = str(value)

                    raw_height = str(record.get("height") or "").strip()
                    if raw_height and height_inches is None:
                        field_key = (
                            "Unparsed Height"
                            if source_type == "pdf"
                            else f"{source_type.title()} Unparsed Height"
                        )
                        retained_fields[field_key] = raw_height

                    raw_weight = str(record.get("weight") or "").strip()
                    if raw_weight and weight_lbs is None:
                        field_key = (
                            "Unparsed Weight"
                            if source_type == "pdf"
                            else f"{source_type.title()} Unparsed Weight"
                        )
                        retained_fields[field_key] = raw_weight

                    source_record_id = str(
                        record.get("source_record_id") or ""
                    ) or None
                    source_page = record.get("source_page")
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
                                str(source_reference) if source_type == "pdf" and source_reference else None,
                                source_type,
                                str(record.get("source_url") or source_reference or "") or None,
                                source_record_id,
                                source_page,
                                confidence,
                                confidence_score,
                            ),
                        )

                    if is_new_membership:
                        counts["imported"] += 1

        return counts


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
                                %s, %s, %s, %s, %s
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
            action = "archive"
            confirmation = (
                f"Archive {player_name} from this roster?\n\n"
                "Their player identity and other roster memberships "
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
