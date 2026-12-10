import re
import traceback
import unicodedata

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


def normalize_team_name(value):
    """Normalize a team label using the same ASCII key as team_aliases.alias_key."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[^a-z0-9]", "", text)


def resolve_team(cur, organization_id, value, allowed_team_ids=None, include_archived=False):
    """Resolve one canonical organization team through its name, abbreviation, or alias."""
    key = normalize_team_name(value)
    if not key:
        return {"status": "missing", "team_id": None, "candidates": []}

    restricted = allowed_team_ids is not None
    allowed = list(dict.fromkeys(
        int(item) for item in (allowed_team_ids or []) if item is not None
    ))
    if restricted and not allowed:
        return {"status": "unmatched", "team_id": None, "candidates": []}

    cur.execute(
        """
        SELECT id
        FROM teams
        WHERE organization_id = %s
          AND (%s OR archived_at IS NULL)
          AND (
              REGEXP_REPLACE(LOWER(name), '[^a-z0-9]', '', 'g') = %s
              OR REGEXP_REPLACE(LOWER(COALESCE(abbreviation, '')), '[^a-z0-9]', '', 'g') = %s
          )
          AND (%s = FALSE OR id = ANY(%s))
        UNION
        SELECT a.team_id
        FROM team_aliases a
        JOIN teams t
          ON t.id = a.team_id
         AND t.organization_id = a.organization_id
        WHERE a.organization_id = %s
          AND a.alias_key = %s
          AND (%s OR t.archived_at IS NULL)
          AND (%s = FALSE OR a.team_id = ANY(%s))
        ORDER BY id
        """,
        (
            organization_id, include_archived, key, key,
            restricted, allowed,
            organization_id, key, include_archived,
            restricted, allowed,
        ),
    )
    matches = [row[0] for row in cur.fetchall()]
    if len(matches) == 1:
        return {"status": "matched", "team_id": matches[0], "candidates": matches}
    if len(matches) > 1:
        return {"status": "ambiguous", "team_id": None, "candidates": matches}
    return {"status": "unmatched", "team_id": None, "candidates": []}


def save_team_alias(cur, organization_id, team_id, alias_value, alias_type="nickname"):
    """Save an alias in the existing team_aliases table without stealing another team's label."""
    value = str(alias_value or "").strip()
    key = normalize_team_name(value)
    if not key:
        return None

    cur.execute(
        """
        SELECT name, COALESCE(abbreviation, '')
        FROM teams
        WHERE id = %s AND organization_id = %s
        """,
        (team_id, organization_id),
    )
    team = cur.fetchone()
    if team is None:
        raise ValueError("The selected team does not belong to this organization.")

    if key in {normalize_team_name(team[0]), normalize_team_name(team[1])}:
        return None

    cur.execute(
        """
        SELECT id, name
        FROM teams
        WHERE organization_id = %s
          AND id <> %s
          AND (
              REGEXP_REPLACE(LOWER(name), '[^a-z0-9]', '', 'g') = %s
              OR REGEXP_REPLACE(LOWER(COALESCE(abbreviation, '')), '[^a-z0-9]', '', 'g') = %s
          )
        LIMIT 1
        """,
        (organization_id, team_id, key, key),
    )
    canonical_conflict = cur.fetchone()
    if canonical_conflict:
        raise ValueError(
            f"Team alias '{value}' is already the canonical name or abbreviation "
            f"of another team ({canonical_conflict[1]})."
        )

    cur.execute(
        """
        INSERT INTO team_aliases (organization_id, team_id, alias, alias_key)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (organization_id, alias_key)
        DO UPDATE SET alias = EXCLUDED.alias
        WHERE team_aliases.team_id = EXCLUDED.team_id
        RETURNING id
        """,
        (organization_id, team_id, value, key),
    )
    row = cur.fetchone()
    if row is None:
        raise ValueError(f"Team alias '{value}' is already assigned to another team.")
    return row[0]


def detect_team_mentions(text, teams):
    """Return unique game-team IDs explicitly named in source text or yardline labels."""
    source = str(text or "")
    matches = set()
    for team in teams:
        labels = [
            team.get("name"),
            team.get("abbreviation"),
            *(team.get("aliases") or []),
        ]
        for label in labels:
            words = re.findall(r"[a-z0-9]+", normalize_team_name(label))
            if not words:
                continue
            # Allow provider yardline suffixes such as AMU02 and PVU37.
            pattern = (
                r"(?<![a-z0-9])"
                + r"[^a-z0-9]*".join(re.escape(word) for word in words)
                + r"(?:\\s*\\d{1,2})?(?![a-z0-9])"
            )
            if re.search(pattern, source, re.I):
                matches.add(team["id"])
                break
    return sorted(matches)



class TeamManagementDialog(QDialog):
    """Organization-scoped team management with archive and safe purge."""

    def __init__(self, organization_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.get_connection = get_connection
        self.selected_team_id = None
        self.selected_team_archived = False

        self.setWindowTitle("Team Management")
        self.resize(1050, 620)
        self.build_ui()
        self.refresh_teams()

    def build_ui(self):
        main_layout = QVBoxLayout(self)
        heading = QLabel("Team Management")
        heading.setStyleSheet("font-size: 20px; font-weight: bold;")
        main_layout.addWidget(heading)

        explanation = QLabel(
            "Archived teams are hidden from active team selectors but remain "
            "available to preserve historical games and statistics. Permanent "
            "deletion is allowed only when no historical records reference the team."
        )
        explanation.setWordWrap(True)
        main_layout.addWidget(explanation)

        content_layout = QHBoxLayout()
        self.team_table = QTableWidget(0, 6)
        self.team_table.setHorizontalHeaderLabels(
            ["Team Name", "Abbreviation", "Conference", "Division", "Alternate Names", "Status"]
        )
        self.team_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.team_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.team_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.team_table.setAlternatingRowColors(True)
        self.team_table.horizontalHeader().setStretchLastSection(True)
        self.team_table.cellClicked.connect(self.load_selected_team)
        content_layout.addWidget(self.team_table, 3)

        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        editor_layout.addWidget(QLabel("Team Name *"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. Arkansas State")
        editor_layout.addWidget(self.name_input)

        editor_layout.addWidget(QLabel("Abbreviation"))
        self.abbreviation_input = QLineEdit()
        self.abbreviation_input.setPlaceholderText("e.g. ARST")
        editor_layout.addWidget(self.abbreviation_input)

        editor_layout.addWidget(QLabel("Conference"))
        self.conference_input = QLineEdit()
        self.conference_input.setPlaceholderText("Optional")
        editor_layout.addWidget(self.conference_input)

        editor_layout.addWidget(QLabel("Division"))
        self.division_input = QLineEdit()
        self.division_input.setPlaceholderText("Optional")
        editor_layout.addWidget(self.division_input)

        editor_layout.addWidget(QLabel("Aliases (comma-separated)"))
        self.aliases_input = QLineEdit()
        self.aliases_input.setPlaceholderText("e.g. UAPB, Arkansas-Pine Bluff, Golden Lions")
        self.aliases_input.setToolTip(
            "Alternate names used to recognize this same team when setting up games."
        )
        editor_layout.addWidget(self.aliases_input)

        editor_layout.addSpacing(12)
        self.new_button = QPushButton("New Team")
        self.new_button.clicked.connect(self.clear_form)
        editor_layout.addWidget(self.new_button)

        self.save_button = QPushButton("Save Team")
        self.save_button.clicked.connect(self.save_team)
        editor_layout.addWidget(self.save_button)

        self.archive_button = QPushButton("Archive Team")
        self.archive_button.clicked.connect(self.archive_team)
        editor_layout.addWidget(self.archive_button)

        self.restore_button = QPushButton("Restore Team")
        self.restore_button.clicked.connect(self.restore_team)
        editor_layout.addWidget(self.restore_button)

        self.delete_button = QPushButton("Permanently Delete Archived Team")
        self.delete_button.clicked.connect(self.delete_team)
        editor_layout.addWidget(self.delete_button)

        self.refresh_button = QPushButton("Refresh Teams")
        self.refresh_button.clicked.connect(self.refresh_teams)
        editor_layout.addWidget(self.refresh_button)
        editor_layout.addStretch()
        content_layout.addWidget(editor, 2)
        main_layout.addLayout(content_layout)

        self.status_label = QLabel("Ready.")
        main_layout.addWidget(self.status_label)
        close_layout = QHBoxLayout()
        close_layout.addStretch()
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        close_layout.addWidget(close_button)
        main_layout.addLayout(close_layout)

        self._update_lifecycle_buttons()

    def _update_lifecycle_buttons(self):
        has_selection = self.selected_team_id is not None
        self.archive_button.setEnabled(
            has_selection and not self.selected_team_archived
        )
        self.restore_button.setEnabled(
            has_selection and self.selected_team_archived
        )
        self.delete_button.setEnabled(
            has_selection and self.selected_team_archived
        )

    def refresh_teams(self, select_team_id=None):
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            id,
                            name,
                            COALESCE(abbreviation, ''),
                            COALESCE(conference, ''),
                            COALESCE(division, ''),
                            COALESCE((
                                SELECT STRING_AGG(alias, ', ' ORDER BY alias)
                                FROM team_aliases a
                                WHERE a.organization_id = teams.organization_id
                                  AND a.team_id = teams.id
                            ), ''),
                            archived_at
                        FROM teams
                        WHERE organization_id = %s
                        ORDER BY (archived_at IS NOT NULL), name
                        """,
                        (self.organization_id,),
                    )
                    teams = cur.fetchall()

            self.team_table.setRowCount(0)
            for team_id, name, abbreviation, conference, division, aliases, archived_at in teams:
                row = self.team_table.rowCount()
                self.team_table.insertRow(row)
                values = [
                    name, abbreviation, conference, division, aliases,
                    "Archived" if archived_at is not None else "Active",
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value or ""))
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, team_id)
                    self.team_table.setItem(row, column, item)

            self.team_table.resizeColumnsToContents()
            if select_team_id is not None:
                for row in range(self.team_table.rowCount()):
                    item = self.team_table.item(row, 0)
                    if item and item.data(Qt.ItemDataRole.UserRole) == select_team_id:
                        self.team_table.selectRow(row)
                        self.load_selected_team(row, 0)
                        break

            self.status_label.setText(
                f"{len(teams)} team(s) loaded, including archived records."
            )
            if select_team_id is None:
                self.clear_form()
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Team Load Error",
                f"Could not load teams:\n\n{error}",
            )

    def load_selected_team(self, row, column=0):
        item = self.team_table.item(row, 0)
        if item is None:
            return
        team_id = item.data(Qt.ItemDataRole.UserRole)
        if team_id is None:
            return

        self.selected_team_id = team_id
        self.selected_team_archived = (
            self.team_table.item(row, 5).text() == "Archived"
        )
        self.name_input.setText(self.team_table.item(row, 0).text())
        self.abbreviation_input.setText(self.team_table.item(row, 1).text())
        self.conference_input.setText(self.team_table.item(row, 2).text())
        self.division_input.setText(self.team_table.item(row, 3).text())
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT alias FROM team_aliases WHERE organization_id = %s AND team_id = %s ORDER BY alias",
                        (self.organization_id, team_id),
                    )
                    aliases = [row[0] for row in cur.fetchall()]
            self.aliases_input.setText(", ".join(aliases))
        except Exception:
            traceback.print_exc()
            self.aliases_input.clear()
        self.status_label.setText(
            f"Editing {'archived' if self.selected_team_archived else 'active'} "
            f"team ID {team_id}."
        )
        self._update_lifecycle_buttons()

    def clear_form(self):
        self.selected_team_id = None
        self.selected_team_archived = False
        self.team_table.clearSelection()
        self.name_input.clear()
        self.abbreviation_input.clear()
        self.conference_input.clear()
        self.division_input.clear()
        self.aliases_input.clear()
        self.name_input.setFocus()
        self.status_label.setText("New team. Enter its information and save.")
        self._update_lifecycle_buttons()

    def save_team(self):
        name = self.name_input.text().strip()
        abbreviation = self.abbreviation_input.text().strip() or None
        conference = self.conference_input.text().strip() or None
        division = self.division_input.text().strip() or None
        aliases = []
        seen_alias_keys = set()
        for raw_alias in self.aliases_input.text().split(","):
            alias = raw_alias.strip()
            if not alias:
                continue
            alias_key = re.sub(r"[^a-z0-9]", "", alias.casefold())
            if not alias_key:
                continue
            if alias_key == re.sub(r"[^a-z0-9]", "", name.casefold()):
                continue
            if abbreviation and alias_key == re.sub(r"[^a-z0-9]", "", abbreviation.casefold()):
                continue
            if alias_key not in seen_alias_keys:
                aliases.append((alias, alias_key))
                seen_alias_keys.add(alias_key)
        if not name:
            QMessageBox.warning(
                self, "Team Name Required",
                "Enter a team name before saving.",
            )
            self.name_input.setFocus()
            return

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    if self.selected_team_id is None:
                        cur.execute(
                            """
                            INSERT INTO teams (
                                organization_id, name, abbreviation,
                                conference, division
                            )
                            VALUES (%s, %s, %s, %s, %s)
                            RETURNING id
                            """,
                            (
                                self.organization_id, name, abbreviation,
                                conference, division,
                            ),
                        )
                        team_id = cur.fetchone()[0]
                        message = f"Created team: {name}"
                    else:
                        cur.execute(
                            """
                            UPDATE teams
                            SET name = %s,
                                abbreviation = %s,
                                conference = %s,
                                division = %s,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                              AND organization_id = %s
                            RETURNING id
                            """,
                            (
                                name, abbreviation, conference, division,
                                self.selected_team_id, self.organization_id,
                            ),
                        )
                        result = cur.fetchone()
                        if result is None:
                            raise ValueError(
                                "The selected team was not found in your organization."
                            )
                        team_id = result[0]
                        message = f"Updated team: {name}"

                    for alias, alias_key in aliases:
                        cur.execute(
                            """
                            SELECT t.name
                            FROM teams t
                            LEFT JOIN team_aliases a
                              ON a.team_id = t.id
                             AND a.organization_id = t.organization_id
                            WHERE t.organization_id = %s
                              AND t.id <> %s
                              AND (
                                    regexp_replace(LOWER(t.name), '[^a-z0-9]', '', 'g') = %s
                                 OR regexp_replace(LOWER(COALESCE(t.abbreviation, '')), '[^a-z0-9]', '', 'g') = %s
                                 OR a.alias_key = %s
                              )
                            LIMIT 1
                            """,
                            (self.organization_id, team_id, alias_key, alias_key, alias_key),
                        )
                        collision = cur.fetchone()
                        if collision:
                            raise ValueError(
                                f"Alias '{alias}' is already the name, abbreviation, or alias "
                                f"of another team ({collision[0]})."
                            )

                    cur.execute(
                        "DELETE FROM team_aliases WHERE organization_id = %s AND team_id = %s",
                        (self.organization_id, team_id),
                    )
                    for alias, alias_key in aliases:
                        cur.execute(
                            """
                            INSERT INTO team_aliases (organization_id, team_id, alias, alias_key)
                            VALUES (%s, %s, %s, %s)
                            """,
                            (self.organization_id, team_id, alias, alias_key),
                        )

            self.refresh_teams(select_team_id=team_id)
            self.status_label.setText(message)
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Team Save Error",
                (
                    "Could not save the team. Check whether its name is already "
                    f"in use in your organization.\n\nDetails: {error}"
                ),
            )

    def archive_team(self):
        if self.selected_team_id is None or self.selected_team_archived:
            return
        team_name = self.name_input.text().strip()
        answer = QMessageBox.question(
            self, "Archive Team",
            (
                f"Archive {team_name}?\n\n"
                "It will disappear from active team selectors. Existing games, "
                "rosters, and statistics will remain intact."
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
                        UPDATE teams
                        SET archived_at = CURRENT_TIMESTAMP,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                          AND organization_id = %s
                          AND archived_at IS NULL
                        RETURNING id
                        """,
                        (self.selected_team_id, self.organization_id),
                    )
                    if cur.fetchone() is None:
                        raise ValueError("The team is no longer active.")
                    cur.execute(
                        """
                        UPDATE organizations
                        SET main_team_id = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s AND main_team_id = %s
                        """,
                        (self.organization_id, self.selected_team_id),
                    )
            self.refresh_teams(select_team_id=self.selected_team_id)
            self.status_label.setText(f"Archived team: {team_name}")
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Team Archive Error",
                f"Could not archive the team:\n\n{error}",
            )

    def restore_team(self):
        if self.selected_team_id is None or not self.selected_team_archived:
            return
        team_name = self.name_input.text().strip()
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE teams
                        SET archived_at = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                          AND organization_id = %s
                          AND archived_at IS NOT NULL
                        RETURNING id
                        """,
                        (self.selected_team_id, self.organization_id),
                    )
                    if cur.fetchone() is None:
                        raise ValueError("The team is no longer archived.")
            self.refresh_teams(select_team_id=self.selected_team_id)
            self.status_label.setText(f"Restored team: {team_name}")
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Team Restore Error",
                f"Could not restore the team:\n\n{error}",
            )

    def delete_team(self):
        if self.selected_team_id is None:
            QMessageBox.information(
                self, "Select a Team",
                "Select an archived team before deleting it.",
            )
            return
        if not self.selected_team_archived:
            QMessageBox.warning(
                self, "Team Must Be Archived",
                "Only archived teams can be permanently deleted.",
            )
            return

        team_id = self.selected_team_id
        team_name = self.name_input.text().strip()
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT archived_at
                        FROM teams
                        WHERE id = %s AND organization_id = %s
                        FOR UPDATE
                        """,
                        (team_id, self.organization_id),
                    )
                    row = cur.fetchone()
                    if row is None or row[0] is None:
                        raise ValueError(
                            "The team must still be archived before deletion."
                        )

                    # Historical references are deliberately not cascaded or nulled.
                    cur.execute(
                        """
                        SELECT
                            (SELECT COUNT(*) FROM team_rosters
                             WHERE team_id = %s AND organization_id = %s),
                            (SELECT COUNT(*) FROM games
                             WHERE organization_id = %s
                               AND (home_team_id = %s OR away_team_id = %s)),
                            (SELECT COUNT(*) FROM plays
                             WHERE organization_id = %s AND possession_team_id = %s),
                            (SELECT COUNT(*) FROM game_player_participation
                             WHERE organization_id = %s AND team_id = %s),
                            (SELECT COUNT(*) FROM play_import_participant_candidates
                             WHERE organization_id = %s AND team_id = %s),
                            (SELECT COUNT(*) FROM team_game_stat_records
                             WHERE organization_id = %s AND team_id = %s),
                            (SELECT COUNT(*) FROM organizations
                             WHERE id = %s AND main_team_id = %s)
                        """,
                        (
                            team_id, self.organization_id,
                            self.organization_id, team_id, team_id,
                            self.organization_id, team_id,
                            self.organization_id, team_id,
                            self.organization_id, team_id,
                            self.organization_id, team_id,
                            self.organization_id, team_id,
                        ),
                    )
                    counts = cur.fetchone()
                    labels = [
                        "seasonal rosters", "home/away game records",
                        "play possession records", "game participation records",
                        "import participant evidence",
                        "team game statistics", "organization main-team settings",
                    ]
                    references = [
                        f"{label}: {count}"
                        for label, count in zip(labels, counts)
                        if count
                    ]
                    if references:
                        raise ValueError(
                            "This archived team still has historical references. "
                            "They must be retained to protect game and player history:\n"
                            + "\n".join(references)
                        )

                    answer = QMessageBox.question(
                        self, "Permanently Delete Archived Team",
                        (
                            f"Permanently delete {team_name}?\n\n"
                            "This action cannot be undone. No historical records "
                            "reference this team."
                        ),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    if answer != QMessageBox.StandardButton.Yes:
                        return

                    cur.execute(
                        """
                        DELETE FROM teams
                        WHERE id = %s
                          AND organization_id = %s
                          AND archived_at IS NOT NULL
                        """,
                        (team_id, self.organization_id),
                    )
                    if cur.rowcount != 1:
                        raise ValueError("The archived team was not deleted.")

            self.clear_form()
            self.refresh_teams()
            self.status_label.setText(f"Permanently deleted archived team: {team_name}")
        except Exception as error:
            traceback.print_exc()
            QMessageBox.warning(
                self, "Team Could Not Be Deleted",
                str(error),
            )
