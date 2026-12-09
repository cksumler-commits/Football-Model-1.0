"""Game-level player participation management.

A game has one canonical record. This dialog records which players belong to
each participating team for that game without requiring a seasonal roster
membership. Roster links and game-day snapshots are retained independently.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from player_identity import resolve_player


def sync_game_roster_participants(cur, organization_id, game_id):
    """Ensure every active seasonal-roster player is available in a game.

    This is idempotent: existing game participation records are preserved,
    including their participation status, starter flag, notes, and snapshots.
    The function only adds missing players from the active rosters belonging
    to the game's assigned home and away teams.
    """
    cur.execute(
        """
        SELECT season, home_team_id, away_team_id
        FROM games
        WHERE id = %s AND organization_id = %s
        """,
        (game_id, organization_id),
    )
    game = cur.fetchone()
    if game is None:
        raise ValueError("Cannot load seasonal rosters: game was not found.")

    season, home_team_id, away_team_id = game
    if season is None:
        return 0

    team_ids = list(dict.fromkeys(
        team_id for team_id in (home_team_id, away_team_id)
        if team_id is not None
    ))
    if not team_ids:
        return 0

    inserted = 0
    for team_id in team_ids:
        cur.execute(
            """
            INSERT INTO game_player_participation (
                organization_id,
                game_id,
                team_id,
                player_id,
                roster_membership_id,
                participation_status,
                is_starter,
                jersey_number_snapshot,
                position_snapshot,
                notes
            )
            SELECT
                rm.organization_id,
                %s,
                tr.team_id,
                rm.player_id,
                rm.id,
                'unknown',
                FALSE,
                rm.jersey_number,
                NULL,
                NULL
            FROM team_rosters tr
            JOIN roster_memberships rm
              ON rm.organization_id = tr.organization_id
             AND rm.roster_id = tr.id
            JOIN players p
              ON p.organization_id = rm.organization_id
             AND p.id = rm.player_id
            WHERE tr.organization_id = %s
              AND tr.team_id = %s
              AND tr.season = %s
              AND tr.status = 'active'
              AND rm.archived_at IS NULL
              AND p.archived_at IS NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM game_player_participation existing
                  WHERE existing.organization_id = rm.organization_id
                    AND existing.game_id = %s
                    AND existing.player_id = rm.player_id
              )
            ORDER BY
                CASE
                    WHEN rm.jersey_number ~ '^[0-9]+(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Unrostered Player")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        description = QLabel(
            "Add a player directly to this game. Existing player identities "
            "will be reused when an exact match exists; otherwise a new "
            "organization-level player record will be created."
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        form = QFormLayout()
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Player full name")
        self.jersey_input = QLineEdit()
        self.jersey_input.setMaxLength(10)
        self.jersey_input.setPlaceholderText("Optional")
        self.position_input = QLineEdit()
        self.position_input.setMaxLength(50)
        self.position_input.setPlaceholderText("Optional")
        form.addRow("Full name:", self.name_input)
        form.addRow("Game-day jersey:", self.jersey_input)
        form.addRow("Position:", self.position_input)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Add Player")
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _validate(self):
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "Name Required", "Enter the player's name.")
            return
        self.accept()

    def values(self):
        full_name = self.name_input.text().strip()
        name_parts = full_name.split()
        return {
            "full_name": full_name,
            "first_name": name_parts[0] if name_parts else None,
            "last_name": " ".join(name_parts[1:]) if len(name_parts) > 1 else None,
            "jersey_number": self.jersey_input.text().strip() or None,
            "position": self.position_input.text().strip() or None,
        }


class GameParticipationDialog(QDialog):
    STATUS_LABELS = [
        ("Unknown", "unknown"),
        ("Active", "active"),
        ("Inactive", "inactive"),
        ("Did Not Play", "did_not_play"),
    ]

    def __init__(self, organization_id, game_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.game_id = game_id
        self.get_connection = get_connection
        self.game = None
        self.teams = []
        self._loading = False

        self.setWindowTitle("Game Roster / Player Participation")
        self.resize(1050, 700)

        self._load_game_context()
        # Populate both teams' game-day player pools from their active
        # seasonal rosters. Reopening this dialog safely catches roster
        # imports made after the game was originally created.
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                sync_game_roster_participants(
                    cur, self.organization_id, self.game_id
                )
        self._build_ui()
        self._load_team_roster_options()
        self.refresh_participants()

    def _load_game_context(self):
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        g.name,
                        g.season,
                        g.home_team_id,
                        home.name,
                        g.away_team_id,
                        away.name
                    FROM games g
                    LEFT JOIN teams home
                      ON home.id = g.home_team_id
                     AND home.organization_id = g.organization_id
                    LEFT JOIN teams away
                      ON away.id = g.away_team_id
                     AND away.organization_id = g.organization_id
                    WHERE g.id = %s
                      AND g.organization_id = %s
                    """,
                    (self.game_id, self.organization_id),
                )
                self.game = cur.fetchone()

        if self.game is None:
            raise ValueError("The selected game could not be found.")

        name, season, home_id, home_name, away_id, away_name = self.game
        self.season = season
        if home_id is not None:
            self.teams.append((home_id, home_name or f"Home Team ({home_id})"))
        if away_id is not None:
            self.teams.append((away_id, away_name or f"Away Team ({away_id})"))

    def _build_ui(self):
        layout = QVBoxLayout(self)

        game_name, season, home_id, home_name, away_id, away_name = self.game
        season_text = str(season) if season is not None else "Season not set"
        title = QLabel(f"{game_name} — Game Participation")
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        layout.addWidget(title)

        description = QLabel(
            f"Season: {season_text}. Manage each team's game-day participants. "
            "A player can be added without a seasonal roster membership."
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        team_row = QHBoxLayout()
        team_row.addWidget(QLabel("Team:"))
        self.team_selector = QComboBox()
        for team_id, team_name in self.teams:
            self.team_selector.addItem(team_name, team_id)
        self.team_selector.currentIndexChanged.connect(
            self._on_team_changed
        )
        team_row.addWidget(self.team_selector, 1)
        self.team_row_status = QLabel()
        team_row.addWidget(self.team_row_status)
        layout.addLayout(team_row)

        self.participant_table = QTableWidget(0, 7)
        self.participant_table.setHorizontalHeaderLabels([
            "Jersey", "Player", "Position", "Participation", "Starter", "Roster Link", "Review / Notes"
        ])
        self.participant_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.participant_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.participant_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.participant_table.setAlternatingRowColors(True)
        self.participant_table.horizontalHeader().setStretchLastSection(True)
        self.participant_table.itemSelectionChanged.connect(
            self._load_selected_participant
        )
        layout.addWidget(self.participant_table, 1)

        roster_row = QHBoxLayout()
        roster_row.addWidget(QLabel("Season roster player:"))
        self.roster_player_selector = QComboBox()
        self.roster_player_selector.setMinimumWidth(360)
        roster_row.addWidget(self.roster_player_selector, 1)
        self.add_roster_button = QPushButton("Add from Roster")
        self.add_roster_button.clicked.connect(self.add_roster_player)
        roster_row.addWidget(self.add_roster_button)
        self.add_unrostered_button = QPushButton("Add Unrostered Player")
        self.add_unrostered_button.clicked.connect(self.add_unrostered_player)
        roster_row.addWidget(self.add_unrostered_button)
        layout.addLayout(roster_row)

        edit_label = QLabel("Selected Participant — Game-Day Details")
        edit_label.setStyleSheet("font-weight: bold; margin-top: 6px;")
        layout.addWidget(edit_label)

        edit_form = QFormLayout()
        self.jersey_input = QLineEdit()
        self.jersey_input.setMaxLength(10)
        self.position_input = QLineEdit()
        self.position_input.setMaxLength(50)
        self.status_selector = QComboBox()
        for label, value in self.STATUS_LABELS:
            self.status_selector.addItem(label, value)
        self.starter_checkbox = QCheckBox("Starter")
        self.notes_input = QLineEdit()
        self.notes_input.setPlaceholderText("Identity review or game-day notes")
        edit_form.addRow("Jersey number:", self.jersey_input)
        edit_form.addRow("Position:", self.position_input)
        edit_form.addRow("Participation status:", self.status_selector)
        edit_form.addRow("", self.starter_checkbox)
        edit_form.addRow("Review / notes:", self.notes_input)
        layout.addLayout(edit_form)

        action_row = QHBoxLayout()
        self.save_details_button = QPushButton("Save Game-Day Details")
        self.save_details_button.clicked.connect(self.save_selected_participant)
        self.save_details_button.setEnabled(False)
        action_row.addWidget(self.save_details_button)
        self.status_label = QLabel("Ready.")
        action_row.addWidget(self.status_label, 1)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        action_row.addWidget(close_button)
        layout.addLayout(action_row)

        if not self.teams:
            self.team_selector.setEnabled(False)
            self.roster_player_selector.setEnabled(False)
            self.add_roster_button.setEnabled(False)
            self.add_unrostered_button.setEnabled(False)
            self.status_label.setText(
                "Assign home and away teams in Game Setup before adding participants."
            )
        elif len(self.teams) == 1:
            self.team_row_status.setText("Only one game team is assigned.")

    def _selected_team_id(self):
        value = self.team_selector.currentData()
        return int(value) if value is not None else None

    def _on_team_changed(self, *_):
        self._load_team_roster_options()
        self.refresh_participants()

    def _load_team_roster_options(self):
        team_id = self._selected_team_id()
        self.roster_player_selector.clear()
        if team_id is None:
            self.roster_player_selector.addItem("No team selected", None)
            return
        if self.season is None:
            self.roster_player_selector.addItem(
                "Set the game season to load a seasonal roster", None
            )
            self.add_roster_button.setEnabled(False)
            return

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        rm.id,
                        rm.player_id,
                        rm.jersey_number,
                        p.full_name,
                        tr.status,
                        rm.archived_at
                    FROM team_rosters tr
                    JOIN roster_memberships rm
                      ON rm.roster_id = tr.id
                     AND rm.organization_id = tr.organization_id
                    JOIN players p
                      ON p.id = rm.player_id
                     AND p.organization_id = rm.organization_id
                    WHERE tr.organization_id = %s
                      AND tr.team_id = %s
                      AND tr.season = %s
                      AND p.archived_at IS NULL
                    ORDER BY
                        CASE WHEN tr.status = 'active' THEN 0 ELSE 1 END,
                        CASE WHEN rm.archived_at IS NULL THEN 0 ELSE 1 END,
                        CASE
                            WHEN rm.jersey_number ~ '^[0-9]+$'
                            THEN CAST(rm.jersey_number AS INTEGER)
                            ELSE NULL
                        END NULLS LAST,
                        p.full_name
                    """,
                    (self.organization_id, team_id, self.season),
                )
                players = cur.fetchall()

        if not players:
            self.roster_player_selector.addItem(
                "No roster players available for this team/season", None
            )
            self.add_roster_button.setEnabled(False)
            return

        for membership_id, player_id, jersey_number, full_name, roster_status, membership_archived_at in players:
            archive_labels = []
            if roster_status != "active":
                archive_labels.append("archived roster")
            if membership_archived_at is not None:
                archive_labels.append("archived membership")
            suffix = f" ({', '.join(archive_labels)})" if archive_labels else ""
            label = f"{jersey_number or '—'}  {full_name}{suffix}"
            self.roster_player_selector.addItem(
                label,
                (membership_id, player_id, jersey_number, full_name),
            )
        self.add_roster_button.setEnabled(True)

    def refresh_participants(self):
        team_id = self._selected_team_id()
        self.participant_table.setRowCount(0)
        self.save_details_button.setEnabled(False)
        if team_id is None:
            return

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        gp.id,
                        gp.jersey_number_snapshot,
                        p.full_name,
                        gp.position_snapshot,
                        gp.participation_status,
                        gp.is_starter,
                        gp.roster_membership_id,
                        gp.notes
                    FROM game_player_participation gp
                    JOIN players p
                      ON p.id = gp.player_id
                     AND p.organization_id = gp.organization_id
                    WHERE gp.organization_id = %s
                      AND gp.game_id = %s
                      AND gp.team_id = %s
                    ORDER BY
                        CASE
                            WHEN gp.jersey_number_snapshot ~ '^[0-9]+$'
                            THEN CAST(gp.jersey_number_snapshot AS INTEGER)
                            ELSE NULL
                        END NULLS LAST,
                        p.full_name,
                        gp.id
                    """,
                    (self.organization_id, self.game_id, team_id),
                )
                records = cur.fetchall()

        for record in records:
            participation_id, jersey, name, position, status, starter, membership_id, notes = record
            row = self.participant_table.rowCount()
            self.participant_table.insertRow(row)
            values = [
                jersey or "",
                name or "",
                position or "",
                status.replace("_", " ").title(),
                "Yes" if starter else "No",
                "Linked" if membership_id is not None else "Unrostered",
                notes or "",
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, participation_id)
                self.participant_table.setItem(row, column, item)

        self.participant_table.resizeColumnsToContents()
        self.status_label.setText(
            f"{len(records)} participant(s) for {self.team_selector.currentText()}."
        )

    def _load_selected_participant(self):
        row = self.participant_table.currentRow()
        if row < 0:
            self.save_details_button.setEnabled(False)
            return
        item = self.participant_table.item(row, 0)
        if item is None:
            return
        participation_id = item.data(Qt.ItemDataRole.UserRole)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        jersey_number_snapshot,
                        position_snapshot,
                        participation_status,
                        is_starter,
                        notes
                    FROM game_player_participation
                    WHERE id = %s
                      AND organization_id = %s
                      AND game_id = %s
                    """,
                    (participation_id, self.organization_id, self.game_id),
                )
                record = cur.fetchone()
        if record is None:
            self.save_details_button.setEnabled(False)
            return

        jersey, position, status, starter, notes = record
        self.jersey_input.setText(jersey or "")
        self.position_input.setText(position or "")
        self.notes_input.setText(notes or "")
        status_index = self.status_selector.findData(status)
        self.status_selector.setCurrentIndex(max(status_index, 0))
        self.starter_checkbox.setChecked(bool(starter))
        self.save_details_button.setEnabled(True)

    def _participant_exists(self, cur, player_id):
        cur.execute(
            """
            SELECT id, team_id
            FROM game_player_participation
            WHERE organization_id = %s
              AND game_id = %s
              AND player_id = %s
            ORDER BY id
            LIMIT 1
            """,
            (self.organization_id, self.game_id, player_id),
        )
        return cur.fetchone()

    def _insert_participant(
        self,
        cur,
        team_id,
        player_id,
        roster_membership_id=None,
        jersey_number=None,
        position=None,
        notes=None,
    ):
        existing = self._participant_exists(cur, player_id)
        if existing:
            raise ValueError(
                f"This player is already assigned to this game "
                f"(participation record #{existing[0]})."
            )

        cur.execute(
            """
            INSERT INTO game_player_participation (
                organization_id,
                game_id,
                player_id,
                team_id,
                roster_membership_id,
                participation_status,
                is_starter,
                jersey_number_snapshot,
                position_snapshot,
                notes
            )
            VALUES (%s, %s, %s, %s, %s, 'unknown', FALSE, %s, %s, %s)
            RETURNING id
            """,
            (
                self.organization_id,
                self.game_id,
                player_id,
                team_id,
                roster_membership_id,
                jersey_number,
                position,
                notes,
            ),
        )
        return cur.fetchone()[0]

    def add_roster_player(self):
        selected = self.roster_player_selector.currentData()
        team_id = self._selected_team_id()
        if selected is None or team_id is None:
            QMessageBox.information(
                self,
                "No Roster Player",
                "Select a player from this team's seasonal roster first.",
            )
            return
        membership_id, player_id, jersey, full_name = selected
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    self._insert_participant(
                        cur,
                        team_id,
                        player_id,
                        roster_membership_id=membership_id,
                        jersey_number=jersey,
                    )
            self.refresh_participants()
            self.status_label.setText(f"Added {full_name} to this game's participants.")
        except Exception as error:
            QMessageBox.warning(self, "Could Not Add Player", str(error))

    def add_unrostered_player(self):
        team_id = self._selected_team_id()
        if team_id is None:
            return
        dialog = NewGameParticipantDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    identity = resolve_player(
                        cur,
                        self.organization_id,
                        values["full_name"],
                        first_name=values["first_name"],
                        last_name=values["last_name"],
                        create_if_missing=True,
                    )
                    if identity["status"] in {"ambiguous", "archived_review", "external_id_conflict"}:
                        candidates = identity.get("candidates") or []
                        candidate_text = "\n".join(
                            f"Player #{row[0]} — {row[1]}" for row in candidates
                        )
                        raise ValueError(
                            identity.get("reason", "Player identity needs review.")
                            + (f"\n\nCandidates:\n{candidate_text}" if candidate_text else "")
                        )
                    if identity["status"] == "missing_name":
                        raise ValueError(identity.get("reason", "A usable name is required."))

                    participation_id = self._insert_participant(
                        cur,
                        team_id,
                        identity["player_id"],
                        jersey_number=values["jersey_number"],
                        position=values["position"],
                        notes=(
                            "Verify newly created player identity."
                            if identity["status"] == "created"
                            else None
                        ),
                    )
            self.refresh_participants()
            self.status_label.setText(
                f"Added {values['full_name']} to this game's participants "
                f"(identity: {identity['status']})."
            )
        except Exception as error:
            QMessageBox.warning(self, "Could Not Add Player", str(error))

    def save_selected_participant(self):
        row = self.participant_table.currentRow()
        if row < 0:
            return
        item = self.participant_table.item(row, 0)
        if item is None:
            return
        participation_id = item.data(Qt.ItemDataRole.UserRole)
        status = self.status_selector.currentData()
        starter = self.starter_checkbox.isChecked()
        if status == "did_not_play":
            starter = False

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE game_player_participation
                        SET
                            jersey_number_snapshot = %s,
                            position_snapshot = %s,
                            participation_status = %s,
                            is_starter = %s,
                            notes = %s,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                          AND organization_id = %s
                          AND game_id = %s
                          AND team_id = %s
                        """,
                        (
                            self.jersey_input.text().strip() or None,
                            self.position_input.text().strip() or None,
                            status,
                            starter,
                            self.notes_input.text().strip() or None,
                            participation_id,
                            self.organization_id,
                            self.game_id,
                            self._selected_team_id(),
                        ),
                    )
                    if cur.rowcount != 1:
                        raise ValueError("The selected participation record was not found.")
            self.refresh_participants()
            self.status_label.setText("Game-day details saved.")
        except Exception as error:
            QMessageBox.critical(self, "Could Not Save Details", str(error))

                    THEN CAST(rm.jersey_number AS INTEGER)
                    ELSE NULL
                END NULLS LAST,
                p.full_name
            """,
            (game_id, organization_id, team_id, season, game_id),
        )
        inserted += max(cur.rowcount, 0)

    return inserted


class NewGameParticipantDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Unrostered Player")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        description = QLabel(
            "Add a player directly to this game. Existing player identities "
            "will be reused when an exact match exists; otherwise a new "
            "organization-level player record will be created."
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        form = QFormLayout()
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Player full name")
        self.jersey_input = QLineEdit()
        self.jersey_input.setMaxLength(10)
        self.jersey_input.setPlaceholderText("Optional")
        self.position_input = QLineEdit()
        self.position_input.setMaxLength(50)
        self.position_input.setPlaceholderText("Optional")
        form.addRow("Full name:", self.name_input)
        form.addRow("Game-day jersey:", self.jersey_input)
        form.addRow("Position:", self.position_input)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Add Player")
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _validate(self):
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "Name Required", "Enter the player's name.")
            return
        self.accept()

    def values(self):
        full_name = self.name_input.text().strip()
        name_parts = full_name.split()
        return {
            "full_name": full_name,
            "first_name": name_parts[0] if name_parts else None,
            "last_name": " ".join(name_parts[1:]) if len(name_parts) > 1 else None,
            "jersey_number": self.jersey_input.text().strip() or None,
            "position": self.position_input.text().strip() or None,
        }


class GameParticipationDialog(QDialog):
    STATUS_LABELS = [
        ("Unknown", "unknown"),
        ("Active", "active"),
        ("Inactive", "inactive"),
        ("Did Not Play", "did_not_play"),
    ]

    def __init__(self, organization_id, game_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.game_id = game_id
        self.get_connection = get_connection
        self.game = None
        self.teams = []
        self._loading = False

        self.setWindowTitle("Game Roster / Player Participation")
        self.resize(1050, 700)

        self._load_game_context()
        self._build_ui()
        self._load_team_roster_options()
        self.refresh_participants()

    def _load_game_context(self):
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        g.name,
                        g.season,
                        g.home_team_id,
                        home.name,
                        g.away_team_id,
                        away.name
                    FROM games g
                    LEFT JOIN teams home
                      ON home.id = g.home_team_id
                     AND home.organization_id = g.organization_id
                    LEFT JOIN teams away
                      ON away.id = g.away_team_id
                     AND away.organization_id = g.organization_id
                    WHERE g.id = %s
                      AND g.organization_id = %s
                    """,
                    (self.game_id, self.organization_id),
                )
                self.game = cur.fetchone()

        if self.game is None:
            raise ValueError("The selected game could not be found.")

        name, season, home_id, home_name, away_id, away_name = self.game
        self.season = season
        if home_id is not None:
            self.teams.append((home_id, home_name or f"Home Team ({home_id})"))
        if away_id is not None:
            self.teams.append((away_id, away_name or f"Away Team ({away_id})"))

    def _build_ui(self):
        layout = QVBoxLayout(self)

        game_name, season, home_id, home_name, away_id, away_name = self.game
        season_text = str(season) if season is not None else "Season not set"
        title = QLabel(f"{game_name} — Game Participation")
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        layout.addWidget(title)

        description = QLabel(
            f"Season: {season_text}. Manage each team's game-day participants. "
            "A player can be added without a seasonal roster membership."
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        team_row = QHBoxLayout()
        team_row.addWidget(QLabel("Team:"))
        self.team_selector = QComboBox()
        for team_id, team_name in self.teams:
            self.team_selector.addItem(team_name, team_id)
        self.team_selector.currentIndexChanged.connect(
            self._on_team_changed
        )
        team_row.addWidget(self.team_selector, 1)
        self.team_row_status = QLabel()
        team_row.addWidget(self.team_row_status)
        layout.addLayout(team_row)

        self.participant_table = QTableWidget(0, 7)
        self.participant_table.setHorizontalHeaderLabels([
            "Jersey", "Player", "Position", "Participation", "Starter", "Roster Link", "Review / Notes"
        ])
        self.participant_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.participant_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.participant_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.participant_table.setAlternatingRowColors(True)
        self.participant_table.horizontalHeader().setStretchLastSection(True)
        self.participant_table.itemSelectionChanged.connect(
            self._load_selected_participant
        )
        layout.addWidget(self.participant_table, 1)

        roster_row = QHBoxLayout()
        roster_row.addWidget(QLabel("Season roster player:"))
        self.roster_player_selector = QComboBox()
        self.roster_player_selector.setMinimumWidth(360)
        roster_row.addWidget(self.roster_player_selector, 1)
        self.add_roster_button = QPushButton("Add from Roster")
        self.add_roster_button.clicked.connect(self.add_roster_player)
        roster_row.addWidget(self.add_roster_button)
        self.add_unrostered_button = QPushButton("Add Unrostered Player")
        self.add_unrostered_button.clicked.connect(self.add_unrostered_player)
        roster_row.addWidget(self.add_unrostered_button)
        layout.addLayout(roster_row)

        edit_label = QLabel("Selected Participant — Game-Day Details")
        edit_label.setStyleSheet("font-weight: bold; margin-top: 6px;")
        layout.addWidget(edit_label)

        edit_form = QFormLayout()
        self.jersey_input = QLineEdit()
        self.jersey_input.setMaxLength(10)
        self.position_input = QLineEdit()
        self.position_input.setMaxLength(50)
        self.status_selector = QComboBox()
        for label, value in self.STATUS_LABELS:
            self.status_selector.addItem(label, value)
        self.starter_checkbox = QCheckBox("Starter")
        self.notes_input = QLineEdit()
        self.notes_input.setPlaceholderText("Identity review or game-day notes")
        edit_form.addRow("Jersey number:", self.jersey_input)
        edit_form.addRow("Position:", self.position_input)
        edit_form.addRow("Participation status:", self.status_selector)
        edit_form.addRow("", self.starter_checkbox)
        edit_form.addRow("Review / notes:", self.notes_input)
        layout.addLayout(edit_form)

        action_row = QHBoxLayout()
        self.save_details_button = QPushButton("Save Game-Day Details")
        self.save_details_button.clicked.connect(self.save_selected_participant)
        self.save_details_button.setEnabled(False)
        action_row.addWidget(self.save_details_button)
        self.status_label = QLabel("Ready.")
        action_row.addWidget(self.status_label, 1)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        action_row.addWidget(close_button)
        layout.addLayout(action_row)

        if not self.teams:
            self.team_selector.setEnabled(False)
            self.roster_player_selector.setEnabled(False)
            self.add_roster_button.setEnabled(False)
            self.add_unrostered_button.setEnabled(False)
            self.status_label.setText(
                "Assign home and away teams in Game Setup before adding participants."
            )
        elif len(self.teams) == 1:
            self.team_row_status.setText("Only one game team is assigned.")

    def _selected_team_id(self):
        value = self.team_selector.currentData()
        return int(value) if value is not None else None

    def _on_team_changed(self, *_):
        self._load_team_roster_options()
        self.refresh_participants()

    def _load_team_roster_options(self):
        team_id = self._selected_team_id()
        self.roster_player_selector.clear()
        if team_id is None:
            self.roster_player_selector.addItem("No team selected", None)
            return
        if self.season is None:
            self.roster_player_selector.addItem(
                "Set the game season to load a seasonal roster", None
            )
            self.add_roster_button.setEnabled(False)
            return

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        rm.id,
                        rm.player_id,
                        rm.jersey_number,
                        p.full_name,
                        tr.status,
                        rm.archived_at
                    FROM team_rosters tr
                    JOIN roster_memberships rm
                      ON rm.roster_id = tr.id
                     AND rm.organization_id = tr.organization_id
                    JOIN players p
                      ON p.id = rm.player_id
                     AND p.organization_id = rm.organization_id
                    WHERE tr.organization_id = %s
                      AND tr.team_id = %s
                      AND tr.season = %s
                      AND p.archived_at IS NULL
                    ORDER BY
                        CASE WHEN tr.status = 'active' THEN 0 ELSE 1 END,
                        CASE WHEN rm.archived_at IS NULL THEN 0 ELSE 1 END,
                        CASE
                            WHEN rm.jersey_number ~ '^[0-9]+$'
                            THEN CAST(rm.jersey_number AS INTEGER)
                            ELSE NULL
                        END NULLS LAST,
                        p.full_name
                    """,
                    (self.organization_id, team_id, self.season),
                )
                players = cur.fetchall()

        if not players:
            self.roster_player_selector.addItem(
                "No roster players available for this team/season", None
            )
            self.add_roster_button.setEnabled(False)
            return

        for membership_id, player_id, jersey_number, full_name, roster_status, membership_archived_at in players:
            archive_labels = []
            if roster_status != "active":
                archive_labels.append("archived roster")
            if membership_archived_at is not None:
                archive_labels.append("archived membership")
            suffix = f" ({', '.join(archive_labels)})" if archive_labels else ""
            label = f"{jersey_number or '—'}  {full_name}{suffix}"
            self.roster_player_selector.addItem(
                label,
                (membership_id, player_id, jersey_number, full_name),
            )
        self.add_roster_button.setEnabled(True)

    def refresh_participants(self):
        team_id = self._selected_team_id()
        self.participant_table.setRowCount(0)
        self.save_details_button.setEnabled(False)
        if team_id is None:
            return

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        gp.id,
                        gp.jersey_number_snapshot,
                        p.full_name,
                        gp.position_snapshot,
                        gp.participation_status,
                        gp.is_starter,
                        gp.roster_membership_id,
                        gp.notes
                    FROM game_player_participation gp
                    JOIN players p
                      ON p.id = gp.player_id
                     AND p.organization_id = gp.organization_id
                    WHERE gp.organization_id = %s
                      AND gp.game_id = %s
                      AND gp.team_id = %s
                    ORDER BY
                        CASE
                            WHEN gp.jersey_number_snapshot ~ '^[0-9]+$'
                            THEN CAST(gp.jersey_number_snapshot AS INTEGER)
                            ELSE NULL
                        END NULLS LAST,
                        p.full_name,
                        gp.id
                    """,
                    (self.organization_id, self.game_id, team_id),
                )
                records = cur.fetchall()

        for record in records:
            participation_id, jersey, name, position, status, starter, membership_id, notes = record
            row = self.participant_table.rowCount()
            self.participant_table.insertRow(row)
            values = [
                jersey or "",
                name or "",
                position or "",
                status.replace("_", " ").title(),
                "Yes" if starter else "No",
                "Linked" if membership_id is not None else "Unrostered",
                notes or "",
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, participation_id)
                self.participant_table.setItem(row, column, item)

        self.participant_table.resizeColumnsToContents()
        self.status_label.setText(
            f"{len(records)} participant(s) for {self.team_selector.currentText()}."
        )

    def _load_selected_participant(self):
        row = self.participant_table.currentRow()
        if row < 0:
            self.save_details_button.setEnabled(False)
            return
        item = self.participant_table.item(row, 0)
        if item is None:
            return
        participation_id = item.data(Qt.ItemDataRole.UserRole)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        jersey_number_snapshot,
                        position_snapshot,
                        participation_status,
                        is_starter,
                        notes
                    FROM game_player_participation
                    WHERE id = %s
                      AND organization_id = %s
                      AND game_id = %s
                    """,
                    (participation_id, self.organization_id, self.game_id),
                )
                record = cur.fetchone()
        if record is None:
            self.save_details_button.setEnabled(False)
            return

        jersey, position, status, starter, notes = record
        self.jersey_input.setText(jersey or "")
        self.position_input.setText(position or "")
        self.notes_input.setText(notes or "")
        status_index = self.status_selector.findData(status)
        self.status_selector.setCurrentIndex(max(status_index, 0))
        self.starter_checkbox.setChecked(bool(starter))
        self.save_details_button.setEnabled(True)

    def _participant_exists(self, cur, player_id):
        cur.execute(
            """
            SELECT id, team_id
            FROM game_player_participation
            WHERE organization_id = %s
              AND game_id = %s
              AND player_id = %s
            ORDER BY id
            LIMIT 1
            """,
            (self.organization_id, self.game_id, player_id),
        )
        return cur.fetchone()

    def _insert_participant(
        self,
        cur,
        team_id,
        player_id,
        roster_membership_id=None,
        jersey_number=None,
        position=None,
        notes=None,
    ):
        existing = self._participant_exists(cur, player_id)
        if existing:
            raise ValueError(
                f"This player is already assigned to this game "
                f"(participation record #{existing[0]})."
            )

        cur.execute(
            """
            INSERT INTO game_player_participation (
                organization_id,
                game_id,
                player_id,
                team_id,
                roster_membership_id,
                participation_status,
                is_starter,
                jersey_number_snapshot,
                position_snapshot,
                notes
            )
            VALUES (%s, %s, %s, %s, %s, 'unknown', FALSE, %s, %s, %s)
            RETURNING id
            """,
            (
                self.organization_id,
                self.game_id,
                player_id,
                team_id,
                roster_membership_id,
                jersey_number,
                position,
                notes,
            ),
        )
        return cur.fetchone()[0]

    def add_roster_player(self):
        selected = self.roster_player_selector.currentData()
        team_id = self._selected_team_id()
        if selected is None or team_id is None:
            QMessageBox.information(
                self,
                "No Roster Player",
                "Select a player from this team's seasonal roster first.",
            )
            return
        membership_id, player_id, jersey, full_name = selected
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    self._insert_participant(
                        cur,
                        team_id,
                        player_id,
                        roster_membership_id=membership_id,
                        jersey_number=jersey,
                    )
            self.refresh_participants()
            self.status_label.setText(f"Added {full_name} to this game's participants.")
        except Exception as error:
            QMessageBox.warning(self, "Could Not Add Player", str(error))

    def add_unrostered_player(self):
        team_id = self._selected_team_id()
        if team_id is None:
            return
        dialog = NewGameParticipantDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    identity = resolve_player(
                        cur,
                        self.organization_id,
                        values["full_name"],
                        first_name=values["first_name"],
                        last_name=values["last_name"],
                        create_if_missing=True,
                    )
                    if identity["status"] in {"ambiguous", "archived_review", "external_id_conflict"}:
                        candidates = identity.get("candidates") or []
                        candidate_text = "\n".join(
                            f"Player #{row[0]} — {row[1]}" for row in candidates
                        )
                        raise ValueError(
                            identity.get("reason", "Player identity needs review.")
                            + (f"\n\nCandidates:\n{candidate_text}" if candidate_text else "")
                        )
                    if identity["status"] == "missing_name":
                        raise ValueError(identity.get("reason", "A usable name is required."))

                    participation_id = self._insert_participant(
                        cur,
                        team_id,
                        identity["player_id"],
                        jersey_number=values["jersey_number"],
                        position=values["position"],
                        notes=(
                            "Verify newly created player identity."
                            if identity["status"] == "created"
                            else None
                        ),
                    )
            self.refresh_participants()
            self.status_label.setText(
                f"Added {values['full_name']} to this game's participants "
                f"(identity: {identity['status']})."
            )
        except Exception as error:
            QMessageBox.warning(self, "Could Not Add Player", str(error))

    def save_selected_participant(self):
        row = self.participant_table.currentRow()
        if row < 0:
            return
        item = self.participant_table.item(row, 0)
        if item is None:
            return
        participation_id = item.data(Qt.ItemDataRole.UserRole)
        status = self.status_selector.currentData()
        starter = self.starter_checkbox.isChecked()
        if status == "did_not_play":
            starter = False

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE game_player_participation
                        SET
                            jersey_number_snapshot = %s,
                            position_snapshot = %s,
                            participation_status = %s,
                            is_starter = %s,
                            notes = %s,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                          AND organization_id = %s
                          AND game_id = %s
                          AND team_id = %s
                        """,
                        (
                            self.jersey_input.text().strip() or None,
                            self.position_input.text().strip() or None,
                            status,
                            starter,
                            self.notes_input.text().strip() or None,
                            participation_id,
                            self.organization_id,
                            self.game_id,
                            self._selected_team_id(),
                        ),
                    )
                    if cur.rowcount != 1:
                        raise ValueError("The selected participation record was not found.")
            self.refresh_participants()
            self.status_label.setText("Game-day details saved.")
        except Exception as error:
            QMessageBox.critical(self, "Could Not Save Details", str(error))
