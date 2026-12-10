"""Primary-team roster spreadsheet workspace and player-statistics workspace."""

import traceback

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

def _is_source_metadata_field(display_name):
    label = str(display_name or "").strip().casefold()
    if label == "profile url":
        return False
    if label in {"table index", "table row", "title"}:
        return True
    return label.startswith((
        "source:", "source ", "website source:", "pdf source:",
        "clipboard source:", "website import status", "pdf import status",
        "clipboard import status", "website custom:", "pdf custom:",
        "clipboard custom:", "website ", "pdf ", "clipboard ", "import review:",
    ))

from player_statistics_page import PlayerStatisticsPage
from roster_field_normalization import parse_height_inches, parse_weight_lbs
from roster_management import RosterManagementDialog
from roster_membership_management import RosterSheetTable


class PrimaryTeamRosterPage(QWidget):
    """Editable roster sheet for the organization's configured primary team."""

    COLUMNS = [
        "Jersey", "Player Name", "Position", "Height", "Weight",
        "Class", "Hometown", "High School", "Previous School", "Major",
        "Status",
    ]

    def __init__(self, organization_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.get_connection = get_connection
        self.primary_team_id = None
        self.primary_team_name = None
        self.roster_id = None
        self.roster_status = None
        self.custom_field_definitions = []
        self._build_ui()
        self.refresh_all()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)

        title = QLabel("Primary Team Roster")
        title.setStyleSheet("font-size: 24px; font-weight: bold;")
        layout.addWidget(title)

        description = QLabel(
            "Paste complete rows directly from Excel or Google Sheets. "
            "No roster parser is required. Columns: Jersey, Player Name, "
            "Position, Height, Weight, Class, Hometown, High School, "
            "Previous School, Major."
        )
        description.setWordWrap(True)
        description.setStyleSheet("color: gray;")
        layout.addWidget(description)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Season:"))
        self.season_selector = QComboBox()
        self.season_selector.currentIndexChanged.connect(self.load_roster_sheet)
        controls.addWidget(self.season_selector)
        self.manage_rosters_button = QPushButton("Manage Rosters")
        self.manage_rosters_button.clicked.connect(self.open_roster_management)
        controls.addWidget(self.manage_rosters_button)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_all)
        controls.addWidget(self.refresh_button)
        controls.addStretch()
        layout.addLayout(controls)

        actions = QHBoxLayout()
        self.add_row_button = QPushButton("Add Blank Row")
        self.add_row_button.clicked.connect(self.add_blank_row)
        self.save_button = QPushButton("Save Roster")
        self.save_button.clicked.connect(self.save_roster_sheet)
        self.reload_button = QPushButton("Reload Sheet")
        self.reload_button.clicked.connect(self.load_roster_sheet)
        actions.addWidget(self.add_row_button)
        actions.addWidget(self.save_button)
        actions.addWidget(self.reload_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.table = RosterSheetTable(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(True)
        self.table.setWordWrap(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ContiguousSelection)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setDefaultSectionSize(28)
        layout.addWidget(self.table, 1)

        self.status_label = QLabel("Loading primary team roster...")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: gray;")
        layout.addWidget(self.status_label)

    def refresh_all(self):
        selected_roster = self.roster_id
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT o.main_team_id, t.name
                        FROM organizations o
                        LEFT JOIN teams t
                          ON t.id = o.main_team_id
                         AND t.organization_id = o.id
                        WHERE o.id = %s
                        """,
                        (self.organization_id,),
                    )
                    primary = cur.fetchone()
                    if primary is None:
                        raise ValueError("Organization was not found.")
                    self.primary_team_id, self.primary_team_name = primary

                    self.season_selector.blockSignals(True)
                    self.season_selector.clear()
                    self.roster_id = None
                    self.roster_status = None
                    if self.primary_team_id is None:
                        self.season_selector.addItem("No primary team selected", None)
                    else:
                        cur.execute(
                            """
                            SELECT id, season, status
                            FROM team_rosters
                            WHERE organization_id = %s AND team_id = %s
                            ORDER BY
                                CASE WHEN LOWER(status) = 'active' THEN 0 ELSE 1 END,
                                season DESC, id DESC
                            """,
                            (self.organization_id, self.primary_team_id),
                        )
                        rosters = cur.fetchall()
                        for roster_id, season, status in rosters:
                            label = f"{season} ({str(status).title()})"
                            self.season_selector.addItem(label, (roster_id, season, status))
                        if rosters:
                            selected_index = 0
                            if selected_roster is not None:
                                for index in range(self.season_selector.count()):
                                    item_data = self.season_selector.itemData(index)
                                    if item_data and item_data[0] == selected_roster:
                                        selected_index = index
                                        break
                            self.season_selector.setCurrentIndex(selected_index)
                    self.season_selector.blockSignals(False)

            if self.primary_team_id is None:
                self.table.setRowCount(0)
                self.save_button.setEnabled(False)
                self.add_row_button.setEnabled(False)
                self.status_label.setText(
                    "No primary team is configured. Set one in Settings, then refresh this page."
                )
                return

            if self.season_selector.count() == 0 or self.season_selector.currentData() is None:
                self.table.setRowCount(0)
                self.save_button.setEnabled(False)
                self.add_row_button.setEnabled(False)
                self.status_label.setText(
                    f"{self.primary_team_name} has no seasonal roster yet. Use Manage Rosters to create one."
                )
                return

            self.load_roster_sheet()
        except Exception as error:
            traceback.print_exc()
            self.table.setRowCount(0)
            self.save_button.setEnabled(False)
            self.add_row_button.setEnabled(False)
            self.status_label.setText(f"Could not load the primary team roster: {error}")

    def load_roster_sheet(self, *args):
        selected = self.season_selector.currentData()
        if not selected:
            self.roster_id = None
            self.roster_status = None
            self.table.setRowCount(0)
            self.save_button.setEnabled(False)
            self.add_row_button.setEnabled(False)
            return

        self.roster_id, season, self.roster_status = selected
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "ALTER TABLE roster_memberships ADD COLUMN IF NOT EXISTS position VARCHAR"
                    )
                    cur.execute(
                        """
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
                        """
                    )
                    cur.execute(
                        """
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
                        """
                    )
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
                    self.custom_field_definitions = [
                        field for field in cur.fetchall()
                        if not _is_source_metadata_field(field[1])
                    ]

                    cur.execute(
                        """
                        SELECT rm.id, rm.player_id, rm.jersey_number, p.full_name,
                               rm.position, rm.height_inches, rm.weight_lbs,
                               rm.classification, rm.hometown, rm.high_school,
                               rm.previous_school, rm.major, rm.archived_at
                        FROM roster_memberships rm
                        JOIN players p
                          ON p.id = rm.player_id
                         AND p.organization_id = rm.organization_id
                        WHERE rm.organization_id = %s AND rm.roster_id = %s
                        ORDER BY
                            CASE WHEN rm.jersey_number ~ '^[0-9]+$'
                                 THEN CAST(rm.jersey_number AS INTEGER) END NULLS LAST,
                            LOWER(p.full_name), rm.id
                        """,
                        (self.organization_id, self.roster_id),
                    )
                    records = cur.fetchall()
                    custom_values = {}
                    if records and self.custom_field_definitions:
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

            headers = (
                self.COLUMNS[:-1]
                + [definition[1] for definition in self.custom_field_definitions]
                + [self.COLUMNS[-1]]
            )
            self.table.setColumnCount(len(headers))
            self.table.setHorizontalHeaderLabels(headers)
            self.table.setRowCount(len(records) + 5)
            for row, record in enumerate(records):
                (
                    membership_id, player_id, jersey, full_name, position,
                    height_inches, weight, classification, hometown,
                    high_school, previous_school, major, archived_at,
                ) = record
                height = (
                    f"{height_inches // 12}'{height_inches % 12}\""
                    if height_inches else ""
                )
                values = [
                    jersey or "", full_name or "", position or "", height,
                    weight or "", classification or "", hometown or "",
                    high_school or "", previous_school or "", major or "",
                ]
                membership_custom_values = custom_values.get(membership_id, {})
                values.extend(
                    membership_custom_values.get(field_id) or ""
                    for field_id, _display_name, _data_type
                    in self.custom_field_definitions
                )
                values.append("Archived" if archived_at else "Active")
                status_column = len(values) - 1
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if column == status_column:
                        item.setFlags(
                            Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                        )
                    self.table.setItem(row, column, item)
                header = QTableWidgetItem(str(row + 1))
                header.setData(Qt.ItemDataRole.UserRole, membership_id)
                header.setData(Qt.ItemDataRole.UserRole + 1, player_id)
                self.table.setVerticalHeaderItem(row, header)

            status_column = self.table.columnCount() - 1
            for row in range(len(records), self.table.rowCount()):
                for column in range(status_column):
                    self.table.setItem(row, column, QTableWidgetItem(""))
                status = QTableWidgetItem("")
                status.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                )
                self.table.setItem(row, status_column, status)
                self.table.setVerticalHeaderItem(row, QTableWidgetItem(str(row + 1)))

            self.table.resizeColumnsToContents()
            self.table.setCurrentCell(len(records), 0)
            editable = str(self.roster_status).casefold() == "active"
            self.save_button.setEnabled(editable)
            self.add_row_button.setEnabled(editable)
            self.status_label.setText(
                f"{self.primary_team_name} — {season} roster loaded "
                f"({len(records)} player memberships). "
                + ("Archived rosters are read-only." if not editable else
                   "Paste tab-delimited rows into the selected cell, then save.")
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Primary Roster Load Error",
                f"Could not load the selected primary-team roster:\n\n{error}",
            )

    def add_blank_row(self):
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column in range(self.table.columnCount() - 1):
            self.table.setItem(row, column, QTableWidgetItem(""))
        self.table.setItem(row, self.table.columnCount() - 1, QTableWidgetItem(""))
        self.table.setVerticalHeaderItem(row, QTableWidgetItem(str(row + 1)))
        self.table.setCurrentCell(row, 0)

    @staticmethod
    def _split_name(full_name):
        parts = str(full_name or "").strip().split()
        if len(parts) < 2:
            return None, None
        return " ".join(parts[:-1]), parts[-1]

    def save_roster_sheet(self):
        if not self.roster_id or str(self.roster_status).casefold() != "active":
            QMessageBox.warning(
                self, "Roster Not Editable",
                "Select an active primary-team roster before saving.",
            )
            return
        saved = 0
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    for row in range(self.table.rowCount()):
                        values = [
                            self.table.item(row, column).text().strip()
                            if self.table.item(row, column) else ""
                            for column in range(10)
                        ]
                        (
                            jersey, full_name, position, height_text, weight_text,
                            classification, hometown, high_school, previous_school, major,
                        ) = values
                        if not any(values):
                            continue
                        if full_name.casefold() in {"player name", "name", "player"}:
                            continue
                        if not full_name:
                            raise ValueError(f"Row {row + 1} has data but no player name.")
                        height_inches = parse_height_inches(height_text) if height_text else None
                        weight_lbs = parse_weight_lbs(weight_text) if weight_text else None
                        if height_text and height_inches is None:
                            raise ValueError(f"Row {row + 1}: invalid height '{height_text}'.")
                        if weight_text and weight_lbs is None:
                            raise ValueError(f"Row {row + 1}: invalid weight '{weight_text}'.")

                        header = self.table.verticalHeaderItem(row)
                        membership_id = (
                            header.data(Qt.ItemDataRole.UserRole) if header else None
                        )
                        player_id = (
                            header.data(Qt.ItemDataRole.UserRole + 1) if header else None
                        )
                        status_column = self.table.columnCount() - 1
                        status_item = self.table.item(row, status_column)
                        if status_item and status_item.text().strip().casefold() == "archived":
                            continue

                        jersey = jersey.lstrip("#").strip() or None
                        position = position or None
                        classification = classification or None
                        hometown = hometown or None
                        high_school = high_school or None
                        previous_school = previous_school or None
                        major = major or None

                        if membership_id:
                            if not player_id:
                                raise ValueError(f"Row {row + 1}: missing player identity.")
                            first_name, last_name = self._split_name(full_name)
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
                                first_name, last_name = self._split_name(full_name)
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
                                        f"Row {row + 1}: '{full_name}' already has an archived membership."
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
                            self.custom_field_definitions
                        ):
                            custom_column = 10 + offset
                            custom_value = (
                                self.table.item(row, custom_column).text().strip()
                                if self.table.item(row, custom_column) else ""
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

            self.refresh_all()
            self.status_label.setText(f"Saved {saved} primary-team roster row(s).")
            QMessageBox.information(
                self, "Roster Saved",
                f"Saved {saved} roster row(s). Existing player identities and historical statistics were retained.",
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Roster Save Failed",
                f"No roster-sheet changes were committed.\n\n{type(error).__name__}: {error}",
            )

    def open_roster_management(self):
        dialog = RosterManagementDialog(
            self.organization_id, self.get_connection, self
        )
        if self.primary_team_id is not None:
            primary_index = dialog.team_selector.findData(self.primary_team_id)
            if primary_index >= 0:
                dialog.team_selector.setCurrentIndex(primary_index)
        dialog.exec()
        self.refresh_all()


class PlayersWorkspacePage(QWidget):
    """Main Players tab: primary roster first, statistical directory second."""

    def __init__(self, organization_id, get_connection, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.roster_page = PrimaryTeamRosterPage(
            organization_id, get_connection, self
        )
        self.statistics_page = PlayerStatisticsPage(
            organization_id, get_connection, self
        )
        self.tabs.addTab(self.roster_page, "Primary Team Roster")
        self.tabs.addTab(self.statistics_page, "Player Statistics")
        layout.addWidget(self.tabs)

    def refresh_all(self):
        self.roster_page.refresh_all()
        self.statistics_page.refresh_all()
