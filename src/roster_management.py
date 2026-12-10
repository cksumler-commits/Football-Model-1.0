import traceback

from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QComboBox,
    QSpinBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QMessageBox,
)

from PySide6.QtCore import Qt

from PySide6.QtWidgets import QTableWidgetItem

from roster_membership_management import (
    RosterMembershipManagementDialog,
)



class RosterManagementDialog(QDialog):

    def __init__(self, organization_id, get_connection, parent=None):
        super().__init__(parent)

        self.organization_id = organization_id
        self.get_connection = get_connection

        self.setWindowTitle("Roster Management")
        self.resize(900, 600)

        self.build_ui()
        self.load_teams()

    # --------------------------------------------------
    # UI
    # --------------------------------------------------

    def build_ui(self):
        main_layout = QVBoxLayout(self)

        title = QLabel("Roster Management")
        title.setStyleSheet(
            "font-size: 22px; font-weight: bold;"
        )
        main_layout.addWidget(title)

        description = QLabel(
            "Create and manage team rosters by season."
        )
        description.setStyleSheet("color: gray;")
        main_layout.addWidget(description)

        # Team and season selection
        selection_layout = QHBoxLayout()

        selection_layout.addWidget(QLabel("Team:"))

        self.team_selector = QComboBox()
        self.team_selector.currentIndexChanged.connect(
            self.refresh_rosters
        )
        selection_layout.addWidget(self.team_selector)

        selection_layout.addWidget(QLabel("Season:"))

        self.season_input = QSpinBox()
        self.season_input.setRange(1900, 2200)
        self.season_input.setValue(2026)
        selection_layout.addWidget(self.season_input)

        self.create_roster_button = QPushButton(
            "Create Roster"
        )
        self.create_roster_button.clicked.connect(
            self.create_roster
        )
        selection_layout.addWidget(
            self.create_roster_button
        )

        selection_layout.addStretch()

        main_layout.addLayout(selection_layout)

        # Roster table
        self.roster_table = QTableWidget(0, 3)

        self.roster_table.setHorizontalHeaderLabels(
            ["Season", "Status", "Created"]
        )

        self.roster_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )

        self.roster_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )

        self.roster_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )

        self.roster_table.setAlternatingRowColors(True)

        self.roster_table.horizontalHeader().setStretchLastSection(
            True
        )

        main_layout.addWidget(self.roster_table)
        self.roster_table.itemSelectionChanged.connect(
            self.update_manage_members_button
            )

        # Actions
        # Actions

        action_layout = QHBoxLayout()

        self.manage_members_button = QPushButton(
                "Manage Roster Members"
        )

        self.manage_members_button.clicked.connect(
        self.manage_roster_members
                )

        self.manage_members_button.setEnabled(False)

        self.archive_button = QPushButton(
            "Archive Selected Roster"
            )
        self.archive_button.clicked.connect(self.archive_roster)

        self.delete_button = QPushButton("Delete Archived Roster")
        self.delete_button.setEnabled(False)
        self.delete_button.setToolTip(
            "Permanently delete an archived seasonal roster and its roster-specific records. "
            "Player and staff identities are retained."
        )
        self.delete_button.clicked.connect(self.delete_archived_roster)

        self.refresh_button = QPushButton("Refresh")

        self.refresh_button.clicked.connect(
            self.refresh_rosters
                )

        close_button = QPushButton("Close")

        close_button.clicked.connect(
            self.accept
                )

        action_layout.addWidget(
            self.manage_members_button
                )

        action_layout.addWidget(
            self.archive_button
                )
        action_layout.addWidget(self.delete_button)

        action_layout.addWidget(
            self.refresh_button
                )

        action_layout.addStretch()

        action_layout.addWidget(
            close_button
                )

        main_layout.addLayout(action_layout)

        self.status_label = QLabel("Ready.")
        main_layout.addWidget(self.status_label)

    # --------------------------------------------------
    # Load Teams
    # --------------------------------------------------

    def load_teams(self):
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, name
                        FROM teams
                        WHERE organization_id = %s
                          AND archived_at IS NULL
                        ORDER BY name
                        """,
                        (self.organization_id,),
                    )

                    teams = cur.fetchall()

            self.team_selector.clear()

            for team_id, team_name in teams:
                self.team_selector.addItem(
                    team_name,
                    team_id,
                )

            if not teams:
                self.status_label.setText(
                    "No teams found. Create a team first."
                )

            else:
                self.refresh_rosters()

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Team Load Error",
                f"Could not load teams:\n\n{error}",
            )

    # --------------------------------------------------
    # Refresh Rosters
    # --------------------------------------------------

    def refresh_rosters(self, *args):
        team_id = self.team_selector.currentData()

        self.roster_table.setRowCount(0)

        if team_id is None:
            return

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            id,
                            season,
                            status,
                            created_at
                        FROM team_rosters
                        WHERE organization_id = %s
                          AND team_id = %s
                        ORDER BY season DESC
                        """,
                        (
                            self.organization_id,
                            team_id,
                        ),
                    )

                    rosters = cur.fetchall()

            for roster in rosters:
                roster_id, season, status, created_at = roster

                row = self.roster_table.rowCount()
                self.roster_table.insertRow(row)

                values = [
                    str(season),
                    status.title(),
                    str(created_at),
                ]

                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)

                    if column == 0:
                        item.setData(
                             Qt.ItemDataRole.UserRole,
                            roster_id,
                        )

                    self.roster_table.setItem(
                        row,
                        column,
                        item,
                    )

            self.roster_table.resizeColumnsToContents()

            self.status_label.setText(
                f"{len(rosters)} roster(s) loaded."
            )

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Roster Load Error",
                f"Could not load rosters:\n\n{error}",
            )

    # --------------------------------------------------
    # Create Roster
    # --------------------------------------------------

    def create_roster(self):
        team_id = self.team_selector.currentData()
        season = self.season_input.value()

        if team_id is None:
            QMessageBox.warning(
                self,
                "Team Required",
                "Select a team before creating a roster.",
            )
            return

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO team_rosters (
                            organization_id,
                            team_id,
                            season,
                            status
                        )
                        VALUES (%s, %s, %s, 'active')
                        ON CONFLICT ON CONSTRAINT team_rosters_team_season_unique
                        DO NOTHING
                        RETURNING id
                        """,
                        (
                            self.organization_id,
                            team_id,
                            season,
                        ),
                    )

                    created_row = cur.fetchone()
                    created = created_row is not None

                    if created:
                        roster_id = created_row[0]
                    else:
                        # A roster already exists for this team/season.
                        # Reuse it rather than attempting a duplicate insert
                        # or changing its active/archived status implicitly.
                        cur.execute(
                            """
                            SELECT id
                            FROM team_rosters
                            WHERE organization_id = %s
                              AND team_id = %s
                              AND season = %s
                            """,
                            (
                                self.organization_id,
                                team_id,
                                season,
                            ),
                        )
                        existing_row = cur.fetchone()

                        if existing_row is None:
                            raise RuntimeError(
                                "The team/season roster already exists, "
                                "but it does not belong to the selected organization."
                            )

                        roster_id = existing_row[0]

            self.refresh_rosters()

            # Select the created or existing roster so the next action
            # (such as managing its members) operates on the right record.
            for row in range(self.roster_table.rowCount()):
                item = self.roster_table.item(row, 0)
                if (
                    item is not None
                    and item.data(Qt.ItemDataRole.UserRole) == roster_id
                ):
                    self.roster_table.selectRow(row)
                    break

            if created:
                self.status_label.setText(
                    f"Created roster for {season}."
                )
            else:
                self.status_label.setText(
                    f"A roster for {season} already exists; selected the existing roster."
                )

        except Exception as error:
            traceback.print_exc()
            QMessageBox.warning(
                self,
                "Roster Creation Error",
                (
                    "Could not create or locate this roster.\n\n"
                    f"Details: {error}"
                ),
            )

    # --------------------------------------------------
    # Archive Roster
    # --------------------------------------------------

    def archive_roster(self):
        selected_row = self.roster_table.currentRow()

        if selected_row < 0:
            QMessageBox.information(
                self,
                "Select a Roster",
                "Select a roster before archiving it.",
            )
            return

        item = self.roster_table.item(selected_row, 0)

        if item is None:
            return

        roster_id = item.data(
            Qt.ItemDataRole.UserRole
        )

        season = item.text()

        answer = QMessageBox.question(
            self,
            "Confirm Archive",
            (
                f"Archive the {season} roster?\n\n"
                "The roster will remain in the database "
                "but will no longer be active."
            ),
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE team_rosters
                        SET status = 'archived',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                          AND organization_id = %s
                        """,
                        (
                            roster_id,
                            self.organization_id,
                        ),
                    )

                    if cur.rowcount != 1:
                        raise ValueError(
                            "Roster not found or no longer available."
                        )

            self.refresh_rosters()

            self.status_label.setText(
                f"Archived the {season} roster."
            )

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Roster Archive Error",
                f"Could not archive roster:\n\n{error}",
            )

    # --------------------------------------------------
# Manage Roster Members
# --------------------------------------------------

    def update_manage_members_button(self):
        selected_row = self.roster_table.currentRow()
        has_selection = selected_row >= 0
        self.manage_members_button.setEnabled(has_selection)

        status_item = (
            self.roster_table.item(selected_row, 1)
            if has_selection else None
        )
        is_archived = bool(
            status_item and status_item.text().strip().casefold() == "archived"
        )
        self.delete_button.setEnabled(is_archived)
        self.archive_button.setEnabled(has_selection and not is_archived)

    def delete_archived_roster(self):
        selected_row = self.roster_table.currentRow()
        if selected_row < 0:
            QMessageBox.information(
                self, "Select a Roster",
                "Select an archived roster before deleting it.",
            )
            return

        roster_item = self.roster_table.item(selected_row, 0)
        status_item = self.roster_table.item(selected_row, 1)
        if roster_item is None or status_item is None:
            return
        if status_item.text().strip().casefold() != "archived":
            QMessageBox.warning(
                self, "Roster Must Be Archived",
                "Only archived rosters can be permanently deleted.",
            )
            return

        roster_id = roster_item.data(Qt.ItemDataRole.UserRole)
        season = roster_item.text()
        answer = QMessageBox.question(
            self,
            "Permanently Delete Archived Roster",
            (
                f"Permanently delete the archived {season} roster?\n\n"
                "This removes that season's roster memberships, staff memberships, "
                "custom roster values, and import-source records. Player and staff "
                "identities, other seasons, games, and historical game participation "
                "are not deleted. This cannot be undone."
            ),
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
                        SELECT status
                        FROM team_rosters
                        WHERE id = %s AND organization_id = %s
                        FOR UPDATE
                        """,
                        (roster_id, self.organization_id),
                    )
                    roster = cur.fetchone()
                    if roster is None:
                        raise ValueError("The selected roster no longer exists.")
                    if str(roster[0]).casefold() != "archived":
                        raise ValueError("The roster must be archived before deletion.")

                    # These evidence/value tables intentionally do not cascade
                    # through every legacy schema, so remove their scoped rows first.
                    for table_name in (
                        "roster_membership_import_sources",
                        "roster_staff_import_sources",
                        "roster_membership_import_fields",
                        "roster_membership_custom_field_values",
                        "roster_staff_custom_field_values",
                    ):
                        cur.execute("SELECT to_regclass(%s)", (table_name,))
                        if cur.fetchone()[0] is not None:
                            cur.execute(
                                f"DELETE FROM {table_name} "
                                "WHERE organization_id = %s AND roster_id = %s",
                                (self.organization_id, roster_id),
                            )

                    cur.execute("SELECT to_regclass('roster_staff_memberships')")
                    if cur.fetchone()[0] is not None:
                        cur.execute(
                            """
                            DELETE FROM roster_staff_memberships
                        WHERE organization_id = %s AND roster_id = %s
                            """,
                            (self.organization_id, roster_id),
                        )
                    cur.execute(
                        "ALTER TABLE roster_memberships ADD COLUMN IF NOT EXISTS position VARCHAR"
                    )
                    cur.execute("SELECT to_regclass('game_player_participation')")
                    if cur.fetchone()[0] is not None:
                        # Preserve historical game participation while detaching
                        # the seasonal membership that is about to be deleted.
                        cur.execute(
                            """
                            UPDATE game_player_participation gpp
                            SET roster_membership_id = NULL,
                                jersey_number_snapshot = COALESCE(
                                    gpp.jersey_number_snapshot, rm.jersey_number
                                ),
                                position_snapshot = COALESCE(
                                    gpp.position_snapshot, rm.position
                                )
                            FROM roster_memberships rm
                            WHERE gpp.roster_membership_id = rm.id
                              AND rm.organization_id = %s
                              AND rm.roster_id = %s
                            """,
                            (self.organization_id, roster_id),
                        )

                    cur.execute(
                        """
                        DELETE FROM roster_memberships
                        WHERE organization_id = %s AND roster_id = %s
                        """,
                        (self.organization_id, roster_id),
                    )
                    cur.execute(
                        """
                        DELETE FROM team_rosters
                        WHERE id = %s AND organization_id = %s
                          AND status = 'archived'
                        """,
                        (roster_id, self.organization_id),
                    )
                    if cur.rowcount != 1:
                        raise ValueError("The archived roster could not be deleted.")

            self.refresh_rosters()
            self.status_label.setText(
                f"Permanently deleted the archived {season} roster. Player and staff identities were retained."
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Roster Deletion Failed",
                f"Could not delete the archived roster. No partial deletion was committed.\n\n{type(error).__name__}: {error}",
            )


    def manage_roster_members(self):

        selected_row = self.roster_table.currentRow()

        if selected_row < 0:
            QMessageBox.information(
                self,
                "Select a Roster",
                "Select a roster before managing its members.",
            )
            return

        roster_item = self.roster_table.item(
            selected_row,
            0,
        )

        if roster_item is None:
            return

        roster_id = roster_item.data(
            Qt.ItemDataRole.UserRole
        )

        season = int(roster_item.text())

        team_name = self.team_selector.currentText()

        if roster_id is None:
            QMessageBox.warning(
                self,
                "Roster Error",
                "Could not determine the selected roster.",
            )
            return

        dialog = RosterMembershipManagementDialog(
            self.organization_id,
            roster_id,
            team_name,
            season,
            self.get_connection,
            self,
        )

        dialog.exec()