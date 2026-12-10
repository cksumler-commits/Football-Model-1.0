import traceback

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel,
    QLineEdit, QPushButton, QCheckBox, QTableWidget,
    QTableWidgetItem, QMessageBox,
)

from player_names import (
    build_full_name,
    clean_name_part,
    confirm_exact_duplicate,
    find_exact_player_duplicates,
    format_player_name,
)


class PlayerManagementDialog(QDialog):

    def __init__(self, organization_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.get_connection = get_connection
        self.selected_player_id = None
        self.setWindowTitle("Player Management")
        self.resize(1100, 720)
        self.build_ui()
        self.refresh_players()

    def build_ui(self):
        main_layout = QVBoxLayout(self)

        title = QLabel("Player Management")
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        main_layout.addWidget(title)
        description = QLabel(
            "Manage legal player identities and preferred display names "
            "independently of teams and seasons."
        )
        description.setStyleSheet("color: gray;")
        main_layout.addWidget(description)

        search_layout = QHBoxLayout()
        search_layout.addWidget(QLabel("Search:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Search legal, middle, suffix, or preferred name..."
        )
        self.search_input.textChanged.connect(self.refresh_players)
        search_layout.addWidget(self.search_input)
        self.show_archived_checkbox = QCheckBox("Show archived players")
        self.show_archived_checkbox.toggled.connect(self.refresh_players)
        search_layout.addWidget(self.show_archived_checkbox)
        main_layout.addLayout(search_layout)

        self.player_table = QTableWidget(0, 5)
        self.player_table.setHorizontalHeaderLabels(
            ["Player ID", "Roster Display Name", "Legal Full Name", "Status", "Identity Review"]
        )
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
        self.player_table.horizontalHeader().setStretchLastSection(True)
        self.player_table.cellClicked.connect(self.load_selected_player)
        main_layout.addWidget(self.player_table)

        form = QFormLayout()
        self.full_name_input = QLineEdit()
        self.full_name_input.setPlaceholderText(
            "Legal full name (required; can be built from components)"
        )
        self.first_name_input = QLineEdit()
        self.middle_name_input = QLineEdit()
        self.last_name_input = QLineEdit()
        self.suffix_input = QLineEdit()
        self.preferred_name_input = QLineEdit()
        form.addRow("Legal Full Name:", self.full_name_input)
        form.addRow("First Name:", self.first_name_input)
        form.addRow("Middle Name / Initial:", self.middle_name_input)
        form.addRow("Last Name:", self.last_name_input)
        form.addRow("Suffix:", self.suffix_input)
        form.addRow("Preferred Name:", self.preferred_name_input)
        main_layout.addLayout(form)

        button_layout = QHBoxLayout()
        self.new_button = QPushButton("New Player")
        self.new_button.clicked.connect(self.clear_form)
        self.save_button = QPushButton("Save Player")
        self.save_button.clicked.connect(self.save_player)
        self.archive_button = QPushButton("Archive Selected Player")
        self.archive_button.clicked.connect(self.archive_or_restore_player)
        self.verify_button = QPushButton("Mark Identity Verified")
        self.verify_button.setEnabled(False)
        self.verify_button.clicked.connect(self.mark_identity_verified)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_players)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        for button in (
            self.new_button, self.save_button, self.archive_button,
            self.verify_button, self.refresh_button,
        ):
            button_layout.addWidget(button)
        button_layout.addStretch()
        button_layout.addWidget(close_button)
        main_layout.addLayout(button_layout)

        self.status_label = QLabel("Ready.")
        main_layout.addWidget(self.status_label)

    def _identity_from_form(self):
        identity = {
            "first_name": clean_name_part(self.first_name_input.text()),
            "middle_name": clean_name_part(self.middle_name_input.text()),
            "last_name": clean_name_part(self.last_name_input.text()),
            "suffix": clean_name_part(self.suffix_input.text()),
            "preferred_name": clean_name_part(self.preferred_name_input.text()),
            "full_name": clean_name_part(self.full_name_input.text()),
        }
        if not identity["full_name"]:
            identity["full_name"] = build_full_name(
                identity["first_name"], identity["middle_name"],
                identity["last_name"], identity["suffix"],
            )
        return identity

    def refresh_players(self, *args, select_player_id=None):
        search_text = self.search_input.text().strip()
        show_archived = self.show_archived_checkbox.isChecked()
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    query = """
                        SELECT id, full_name, first_name, middle_name,
                               last_name, suffix, preferred_name, archived_at,
                               needs_identity_review, identity_review_notes
                        FROM players
                        WHERE organization_id = %s
                    """
                    parameters = [self.organization_id]
                    if not show_archived:
                        query += " AND archived_at IS NULL"
                    if search_text:
                        query += """
                            AND (
                                full_name ILIKE %s OR first_name ILIKE %s
                                OR middle_name ILIKE %s OR last_name ILIKE %s
                                OR suffix ILIKE %s OR preferred_name ILIKE %s
                            )
                        """
                        parameters.extend([f"%{search_text}%"] * 6)
                    query += """
                        ORDER BY LOWER(COALESCE(preferred_name, full_name)), id
                    """
                    cur.execute(query, parameters)
                    players = cur.fetchall()

            self.player_table.setRowCount(0)
            for player in players:
                (
                    player_id, full_name, first_name, middle_name,
                    last_name, suffix, preferred_name, archived_at,
                    needs_identity_review, identity_review_notes,
                ) = player
                display_name = format_player_name(
                    full_name, first_name, middle_name, last_name,
                    suffix, preferred_name,
                )
                status = "Archived" if archived_at is not None else "Active"
                review_status = "Needs Review" if needs_identity_review else "Verified"
                row = self.player_table.rowCount()
                self.player_table.insertRow(row)
                for column, value in enumerate(
                    (str(player_id), display_name, full_name, status, review_status)
                ):
                    item = QTableWidgetItem(str(value or ""))
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, player_id)
                    self.player_table.setItem(row, column, item)

            self.player_table.resizeColumnsToContents()
            if select_player_id is not None:
                for row in range(self.player_table.rowCount()):
                    item = self.player_table.item(row, 0)
                    if item and item.data(Qt.ItemDataRole.UserRole) == select_player_id:
                        self.player_table.selectRow(row)
                        self.load_selected_player(row, 0)
                        break
            self.status_label.setText(f"{len(players)} player(s) loaded.")
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Player Load Error",
                f"Could not load players:\\n\\n{error}",
            )

    def load_selected_player(self, row, column=0):
        item = self.player_table.item(row, 0)
        if item is None:
            return
        player_id = item.data(Qt.ItemDataRole.UserRole)
        if player_id is None:
            return
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT full_name, first_name, middle_name, last_name,
                               suffix, preferred_name, archived_at,
                               needs_identity_review, identity_review_notes
                        FROM players
                        WHERE id = %s AND organization_id = %s
                        """,
                        (player_id, self.organization_id),
                    )
                    player = cur.fetchone()
            if player is None:
                return
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Player Load Error",
                f"Could not load selected player:\\n\\n{error}",
            )
            return

        self.selected_player_id = player_id
        (
            full_name, first_name, middle_name, last_name,
            suffix, preferred_name, archived_at,
            needs_identity_review, identity_review_notes,
        ) = player
        self.full_name_input.setText(full_name or "")
        self.first_name_input.setText(first_name or "")
        self.middle_name_input.setText(middle_name or "")
        self.last_name_input.setText(last_name or "")
        self.suffix_input.setText(suffix or "")
        self.preferred_name_input.setText(preferred_name or "")
        self.archive_button.setText(
            "Restore Selected Player"
            if archived_at is not None
            else "Archive Selected Player"
        )
        self.verify_button.setEnabled(bool(needs_identity_review))
        review_note = (
            f" Identity note: {identity_review_notes}"
            if needs_identity_review and identity_review_notes else ""
        )
        self.status_label.setText(
            f"Editing player ID {player_id}.{review_note}"
        )

    def clear_form(self):
        self.selected_player_id = None
        self.verify_button.setEnabled(False)
        self.player_table.clearSelection()
        for field in (
            self.full_name_input, self.first_name_input,
            self.middle_name_input, self.last_name_input,
            self.suffix_input, self.preferred_name_input,
        ):
            field.clear()
        self.archive_button.setText("Archive Selected Player")
        self.full_name_input.setFocus()
        self.status_label.setText(
            "New player. Enter identity information and save."
        )

    def mark_identity_verified(self):
        if self.selected_player_id is None:
            return
        answer = QMessageBox.question(
            self,
            "Verify Player Identity",
            "Confirm that this player's legal name and identity have been reviewed?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE players
                        SET needs_identity_review = FALSE,
                            identity_review_notes = NULL
                        WHERE id = %s AND organization_id = %s
                        """,
                        (self.selected_player_id, self.organization_id),
                    )
            selected_id = self.selected_player_id
            self.refresh_players(select_player_id=selected_id)
            self.status_label.setText("Player identity marked as verified.")
        except Exception as error:
            traceback.print_exc()
            QMessageBox.warning(
                self,
                "Identity Verification Error",
                f"Could not update the identity review status.\\n\\n{error}",
            )

    def save_player(self):
        identity = self._identity_from_form()
        if not identity["full_name"]:
            QMessageBox.warning(
                self, "Name Required",
                "Enter a legal full name or enough name components to build one.",
            )
            self.full_name_input.setFocus()
            return
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    duplicates = find_exact_player_duplicates(
                        cur, self.organization_id, identity,
                        exclude_player_id=self.selected_player_id,
                    )
                    if not confirm_exact_duplicate(self, duplicates):
                        return

                    if self.selected_player_id is None:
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
                                self.organization_id, identity["full_name"],
                                identity["first_name"], identity["middle_name"],
                                identity["last_name"], identity["suffix"],
                                identity["preferred_name"],
                            ),
                        )
                        player_id = cur.fetchone()[0]
                        message = f"Created player: {identity['full_name']}"
                    else:
                        cur.execute(
                            """
                            UPDATE players
                            SET full_name = %s, first_name = %s,
                                middle_name = %s, last_name = %s,
                                suffix = %s, preferred_name = %s,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s AND organization_id = %s
                            RETURNING id
                            """,
                            (
                                identity["full_name"], identity["first_name"],
                                identity["middle_name"], identity["last_name"],
                                identity["suffix"], identity["preferred_name"],
                                self.selected_player_id, self.organization_id,
                            ),
                        )
                        result = cur.fetchone()
                        if result is None:
                            raise ValueError(
                                "Player not found in your organization."
                            )
                        player_id = result[0]
                        message = f"Updated player: {identity['full_name']}"

            self.refresh_players(select_player_id=player_id)
            self.status_label.setText(message)
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Player Save Error",
                f"Could not save player:\\n\\n{error}",
            )

    def archive_or_restore_player(self):
        if self.selected_player_id is None:
            QMessageBox.information(
                self, "Select a Player", "Select a player first."
            )
            return
        selected_row = self.player_table.currentRow()
        if selected_row < 0:
            return
        status_item = self.player_table.item(selected_row, 3)
        if status_item is None:
            return
        is_archived = status_item.text() == "Archived"
        identity = self._identity_from_form()
        player_name = identity["full_name"] or "this player"
        action = "restore" if is_archived else "archive"
        confirmation_text = (
            f"{'Restore' if is_archived else 'Archive'} {player_name}?\\n\\n"
            + (
                "The player will become active again."
                if is_archived
                else "The player identity and roster history will be preserved."
            )
        )
        answer = QMessageBox.question(
            self, f"Confirm {action.title()}", confirmation_text,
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
                        UPDATE players
                        SET archived_at = CASE WHEN %s THEN NULL ELSE CURRENT_TIMESTAMP END,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s AND organization_id = %s
                        """,
                        (
                            is_archived,
                            self.selected_player_id,
                            self.organization_id,
                        ),
                    )
                    if cur.rowcount != 1:
                        raise ValueError("Player not found or unavailable.")
            self.clear_form()
            self.refresh_players()
            self.status_label.setText(f"{player_name} {action}d.")
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Player Update Error",
                f"Could not {action} player:\\n\\n{error}",
            )
