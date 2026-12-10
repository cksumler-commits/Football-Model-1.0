"""Player statistics directory and profile page.

Reads accepted player stat credits from the canonical statistics tables.
Unknown values remain blank; this page never derives player stats from team
totals or roster membership alone.
"""

from PySide6.QtCore import Qt
from team_statistics_page import TeamStatisticsDialog
from game_statistics_entry import _resolve_manual_data_origin
from statistics_repository import seed_global_stat_catalog

from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QLineEdit,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class PlayerStatisticsPage(QWidget):
    def __init__(self, organization_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.get_connection = get_connection
        self.selected_player_id = None
        self._filters_initialized = False
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(12)

        title = QLabel("Players & Statistics")
        title.setStyleSheet("font-size: 26px; font-weight: bold;")
        root.addWidget(title)

        subtitle = QLabel(
            "Player identities, game participation, and verified statistical production."
        )
        subtitle.setStyleSheet("color: gray;")
        root.addWidget(subtitle)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("Search:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search player name...")
        self.search_input.textChanged.connect(self.refresh_players)
        self.search_input.setMinimumWidth(190)
        filters.addWidget(self.search_input)

        filters.addWidget(QLabel("Team:"))
        self.team_filter = QComboBox()
        self.team_filter.addItem("All Teams", None)
        self.team_filter.currentIndexChanged.connect(self.refresh_team_scope)
        filters.addWidget(self.team_filter)

        filters.addWidget(QLabel("Season:"))
        self.season_filter = QComboBox()
        self.season_filter.addItem("All Seasons", None)
        self.season_filter.currentIndexChanged.connect(self.refresh_team_scope)
        filters.addWidget(self.season_filter)

        refresh_button = QPushButton("Refresh")
        refresh_button.clicked.connect(self.refresh_all)
        filters.addWidget(refresh_button)

        team_stats_button = QPushButton("Team Statistics")
        team_stats_button.clicked.connect(self.open_team_statistics)
        filters.addWidget(team_stats_button)
        filters.addStretch()
        root.addLayout(filters)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(QLabel("Player Directory"))
        self.player_table = QTableWidget(0, 4)
        self.player_table.setHorizontalHeaderLabels(
            ["Player", "Games", "Team(s)", "Last Game"]
        )
        self.player_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.player_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.player_table.setAlternatingRowColors(True)
        self.player_table.itemSelectionChanged.connect(self.load_player_profile)
        left_layout.addWidget(self.player_table)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)

        self.profile_title = QLabel("Select a player")
        self.profile_title.setStyleSheet("font-size: 20px; font-weight: bold;")
        right_layout.addWidget(self.profile_title)

        self.profile_summary = QLabel(
            "Select a player to view identity, roster history, participation, and statistical production."
        )
        self.profile_summary.setWordWrap(True)
        self.profile_summary.setStyleSheet("color: gray;")
        right_layout.addWidget(self.profile_summary)

        identity_label = QLabel("Player Identity & Roster History")
        identity_label.setStyleSheet("font-weight: bold;")
        right_layout.addWidget(identity_label)

        self.identity_details = QLabel("No player selected.")
        self.identity_details.setWordWrap(True)
        right_layout.addWidget(self.identity_details)

        self.roster_history_table = QTableWidget(0, 7)
        self.roster_history_table.setHorizontalHeaderLabels([
            "Team", "Season", "Jersey", "Height", "Weight", "Class", "School"
        ])
        self.roster_history_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.roster_history_table.setAlternatingRowColors(True)
        right_layout.addWidget(self.roster_history_table)

        imported_fields_label = QLabel("Additional Imported Player Information")
        imported_fields_label.setStyleSheet("font-weight: bold;")
        right_layout.addWidget(imported_fields_label)

        self.imported_fields_table = QTableWidget(0, 6)
        self.imported_fields_table.setHorizontalHeaderLabels([
            "Team", "Season", "Field", "Imported Value", "Source", "Source Reference"
        ])
        self.imported_fields_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.imported_fields_table.setAlternatingRowColors(True)
        right_layout.addWidget(self.imported_fields_table)

        category_row = QHBoxLayout()
        category_row.addWidget(QLabel("Stat Category:"))
        self.category_filter = QComboBox()
        self.category_filter.currentIndexChanged.connect(
            self.refresh_player_stats
        )
        category_row.addWidget(self.category_filter)
        category_row.addStretch()
        right_layout.addLayout(category_row)

        self.stat_table = QTableWidget(0, 4)
        self.stat_table.setHorizontalHeaderLabels(
            ["Statistic", "Season Total", "Games Recorded", "Average / Game"]
        )
        self.stat_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.stat_table.setAlternatingRowColors(True)
        right_layout.addWidget(self.stat_table)

        self.game_table = QTableWidget(0, 4)
        self.game_table.setHorizontalHeaderLabels(
            ["Game", "Date", "Team", "Statistics Recorded"]
        )
        self.game_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.game_table.setAlternatingRowColors(True)
        right_layout.addWidget(QLabel("Game-by-Game History"))
        right_layout.addWidget(self.game_table)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: gray;")
        root.addWidget(self.status_label)

    def open_team_statistics(self):
        dialog = TeamStatisticsDialog(
            self.organization_id,
            self.get_connection,
            self,
            initial_team_id=self.team_filter.currentData(),
        )
        dialog.exec()

    def refresh_all(self):
        self.refresh_filters()
        self.refresh_players()
        if self.selected_player_id is not None:
            self.refresh_player_stats()

    def refresh_team_scope(self, *_):
        """Refresh both directory counts and the selected player's scoped stats."""
        self.refresh_players()
        if self.selected_player_id is not None:
            self.refresh_player_stats()

    def refresh_filters(self):
        selected_team = self.team_filter.currentData()
        selected_season = self.season_filter.currentData()

        with self.get_connection() as conn:
            seed_global_stat_catalog(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, name
                    FROM teams
                    WHERE organization_id = %s
                    ORDER BY name
                    """,
                    (self.organization_id,),
                )
                teams = cur.fetchall()
                cur.execute(
                    "SELECT main_team_id FROM organizations WHERE id = %s",
                    (self.organization_id,),
                )
                main_team_row = cur.fetchone()
                main_team_id = main_team_row[0] if main_team_row else None

                cur.execute(
                    """
                    SELECT season
                    FROM team_rosters
                    WHERE organization_id = %s AND season IS NOT NULL
                    UNION
                    SELECT season
                    FROM games
                    WHERE organization_id = %s AND season IS NOT NULL
                    ORDER BY season DESC
                    """,
                    (self.organization_id, self.organization_id),
                )
                seasons = [row[0] for row in cur.fetchall()]

        if not self._filters_initialized:
            # Default to one concrete team. "All Teams" is an explicit
            # cross-team view, not the implicit scope for the player directory.
            available_team_ids = {team_id for team_id, _name in teams}
            selected_team = main_team_id
            if selected_team not in available_team_ids:
                selected_team = teams[0][0] if teams else None
        self.team_filter.blockSignals(True)
        self.team_filter.clear()
        self.team_filter.addItem("All Teams", None)
        for team_id, name in teams:
            self.team_filter.addItem(name, team_id)
        team_index = self.team_filter.findData(selected_team)
        self.team_filter.setCurrentIndex(max(0, team_index))
        self.team_filter.blockSignals(False)
        self._filters_initialized = True

        self.season_filter.blockSignals(True)
        self.season_filter.clear()
        self.season_filter.addItem("All Seasons", None)
        for season in seasons:
            self.season_filter.addItem(str(season), season)
        season_index = self.season_filter.findData(selected_season)
        self.season_filter.setCurrentIndex(max(0, season_index))
        self.season_filter.blockSignals(False)

    def refresh_players(self, *_):
        team_id = self.team_filter.currentData()
        season = self.season_filter.currentData()
        search_text = self.search_input.text().strip()

        query = """
            SELECT
                p.id,
                p.full_name,
                COALESCE(game_summary.games_played, 0) AS games_played,
                team_history.teams,
                game_summary.last_game
            FROM players p
            LEFT JOIN LATERAL (
                SELECT
                    COUNT(DISTINCT gp.game_id) AS games_played,
                    MAX(g.game_date) AS last_game
                FROM game_player_participation gp
                JOIN games g
                  ON g.id = gp.game_id
                 AND g.organization_id = gp.organization_id
                 AND gp.team_id IN (g.home_team_id, g.away_team_id)
                WHERE gp.organization_id = p.organization_id
                  AND gp.player_id = p.id
                  AND (%s::integer IS NULL OR gp.team_id = %s)
                  AND (%s::text IS NULL OR g.season::text = %s::text)
            ) game_summary ON TRUE
            LEFT JOIN LATERAL (
                SELECT STRING_AGG(DISTINCT team_name, ', ' ORDER BY team_name) AS teams
                FROM (
                    SELECT t.name AS team_name
                    FROM roster_memberships rm
                    JOIN team_rosters tr
                      ON tr.id = rm.roster_id
                     AND tr.organization_id = rm.organization_id
                    JOIN teams t
                      ON t.id = tr.team_id
                     AND t.organization_id = tr.organization_id
                    WHERE rm.organization_id = p.organization_id
                      AND rm.player_id = p.id
                    UNION
                    SELECT t.name AS team_name
                    FROM game_player_participation gp
                    JOIN teams t
                      ON t.id = gp.team_id
                     AND t.organization_id = gp.organization_id
                    WHERE gp.organization_id = p.organization_id
                      AND gp.player_id = p.id
                ) player_teams
            ) team_history ON TRUE
            WHERE p.organization_id = %s
              AND p.archived_at IS NULL
        """
        # The lateral games-played summary is scoped to the same team and
        # season as the directory filter; its placeholders occur before the
        # outer organization filter in the SQL statement.
        params = [
            team_id, team_id, season, season, self.organization_id
        ]

        if team_id is not None:
            query += """
                AND (
                    EXISTS (
                        SELECT 1
                        FROM roster_memberships rm
                        JOIN team_rosters tr
                          ON tr.id = rm.roster_id
                         AND tr.organization_id = rm.organization_id
                        WHERE rm.organization_id = p.organization_id
                          AND rm.player_id = p.id
                          AND tr.team_id = %s
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM game_player_participation gp
                        WHERE gp.organization_id = p.organization_id
                          AND gp.player_id = p.id
                          AND gp.team_id = %s
                    )
                )
            """
            params.extend([team_id, team_id])

        if season is not None:
            query += """
                AND (
                    EXISTS (
                        SELECT 1
                        FROM roster_memberships rm
                        JOIN team_rosters tr
                          ON tr.id = rm.roster_id
                         AND tr.organization_id = rm.organization_id
                        WHERE rm.organization_id = p.organization_id
                          AND rm.player_id = p.id
                          AND tr.season = %s
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM game_player_participation gp
                        JOIN games g
                          ON g.id = gp.game_id
                         AND g.organization_id = gp.organization_id
                         AND gp.team_id IN (g.home_team_id, g.away_team_id)
                        WHERE gp.organization_id = p.organization_id
                          AND gp.player_id = p.id
                          AND g.season = %s
                    )
                )
            """
            params.extend([season, season])

        if search_text:
            query += " AND p.full_name ILIKE %s"
            params.append(f"%{search_text}%")

        query += " ORDER BY p.full_name"

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, tuple(params))
                    rows = cur.fetchall()

            self.player_table.setRowCount(len(rows))
            selected_row = None
            for row_index, row in enumerate(rows):
                player_id, name, games, teams, last_game = row
                values = [
                    str(name or ""),
                    str(games or 0),
                    str(teams or "—"),
                    last_game.isoformat() if last_game else "—",
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, player_id)
                    self.player_table.setItem(row_index, column, item)
                if player_id == self.selected_player_id:
                    selected_row = row_index

            self.player_table.resizeColumnsToContents()
            if selected_row is not None:
                self.player_table.selectRow(selected_row)
            elif rows:
                self.player_table.selectRow(0)
            else:
                self.selected_player_id = None
                self._clear_profile()
            self.status_label.setText(f"{len(rows)} player records")
        except Exception as error:
            QMessageBox.critical(
                self, "Player Directory Error",
                f"Could not load players.\n\n{error}"
            )

    def load_player_profile(self):
        row = self.player_table.currentRow()
        if row < 0:
            return
        item = self.player_table.item(row, 0)
        if item is None:
            return
        player_id = item.data(Qt.ItemDataRole.UserRole)
        if player_id is None:
            return
        self.selected_player_id = int(player_id)

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            full_name,
                            first_name,
                            middle_name,
                            last_name,
                            suffix,
                            preferred_name
                        FROM players
                        WHERE id = %s AND organization_id = %s
                        """,
                        (self.selected_player_id, self.organization_id),
                    )
                    player = cur.fetchone()
                    if player is None:
                        self._clear_profile()
                        return

                    cur.execute(
                        """
                        SELECT
                            COUNT(DISTINCT gp.game_id),
                            COUNT(DISTINCT gp.id) FILTER (
                                WHERE gp.participation_status = 'active'
                            ),
                            STRING_AGG(DISTINCT t.name, ', ' ORDER BY t.name)
                        FROM game_player_participation gp
                        LEFT JOIN teams t
                          ON t.id = gp.team_id
                         AND t.organization_id = gp.organization_id
                        WHERE gp.organization_id = %s
                          AND gp.player_id = %s
                        """,
                        (self.organization_id, self.selected_player_id),
                    )
                    summary = cur.fetchone()

                    cur.execute(
                        """
                        SELECT
                            t.name,
                            tr.season,
                            rm.jersey_number,
                            rm.height_inches,
                            rm.weight_lbs,
                            rm.classification,
                            rm.high_school
                        FROM roster_memberships rm
                        JOIN team_rosters tr
                          ON tr.id = rm.roster_id
                         AND tr.organization_id = rm.organization_id
                        JOIN teams t
                          ON t.id = tr.team_id
                         AND t.organization_id = tr.organization_id
                        WHERE rm.organization_id = %s
                          AND rm.player_id = %s
                        ORDER BY tr.season DESC, t.name
                        """,
                        (self.organization_id, self.selected_player_id),
                    )
                    roster_history = cur.fetchall()

                    cur.execute(
                        "SELECT to_regclass('roster_membership_import_evidence')"
                    )
                    evidence_table_exists = cur.fetchone()[0] is not None
                    cur.execute(
                        "SELECT to_regclass('roster_membership_import_fields')"
                    )
                    import_fields_table_exists = cur.fetchone()[0] is not None
                    imported_fields = []

                    if evidence_table_exists:
                        cur.execute(
                            """
                            SELECT
                                t.name,
                                tr.season,
                                evidence.field_name,
                                evidence.field_value,
                                evidence.source_type,
                                evidence.source_reference
                            FROM roster_membership_import_evidence evidence
                            JOIN roster_memberships rm
                              ON rm.id = evidence.membership_id
                             AND rm.organization_id = evidence.organization_id
                            JOIN team_rosters tr
                              ON tr.id = rm.roster_id
                             AND tr.organization_id = rm.organization_id
                            JOIN teams t
                              ON t.id = tr.team_id
                             AND t.organization_id = tr.organization_id
                            WHERE evidence.organization_id = %s
                              AND rm.player_id = %s
                            ORDER BY evidence.created_at DESC, t.name, evidence.field_name
                            """,
                            (self.organization_id, self.selected_player_id),
                        )
                        imported_fields = cur.fetchall()
                    elif import_fields_table_exists:
                        cur.execute(
                            """
                            SELECT COUNT(*)
                            FROM information_schema.columns
                            WHERE table_schema = current_schema()
                              AND table_name = 'roster_membership_import_fields'
                              AND column_name IN ('source_type', 'source_reference')
                            """
                        )
                        has_source_metadata = cur.fetchone()[0] == 2
                        source_columns = (
                            "f.source_type, f.source_reference"
                            if has_source_metadata
                            else "'Legacy'::text, f.source_pdf"
                        )
                        cur.execute(
                            f"""
                            SELECT
                                t.name,
                                tr.season,
                                f.field_name,
                                f.field_value,
                                {source_columns}
                            FROM roster_membership_import_fields f
                            JOIN roster_memberships rm
                              ON rm.id = f.membership_id
                             AND rm.organization_id = f.organization_id
                            JOIN team_rosters tr
                              ON tr.id = rm.roster_id
                             AND tr.organization_id = rm.organization_id
                            JOIN teams t
                              ON t.id = tr.team_id
                             AND t.organization_id = tr.organization_id
                            WHERE f.organization_id = %s
                              AND rm.player_id = %s
                            ORDER BY tr.season DESC, t.name, f.field_name
                            """,
                            (self.organization_id, self.selected_player_id),
                        )
                        imported_fields = cur.fetchall()

            full_name, first_name, middle_name, last_name, suffix, preferred_name = player
            self.profile_title.setText(preferred_name or full_name or "Player")
            identity_parts = [
                value for value in (first_name, middle_name, last_name, suffix)
                if value
            ]
            identity_text = " ".join(identity_parts) or full_name or "Not recorded"
            if preferred_name and preferred_name != full_name:
                identity_text += f"  |  Preferred: {preferred_name}"
            self.identity_details.setText(identity_text)

            self.profile_summary.setText(
                f"Games listed: {summary[0] or 0}  |  "
                f"Active participation records: {summary[1] or 0}  |  "
                f"Team history: {summary[2] or 'Not recorded'}"
            )

            self.roster_history_table.setRowCount(len(roster_history))
            for row_index, record in enumerate(roster_history):
                team, season, jersey, height, weight, classification, high_school = record
                height_text = (
                    f"{int(height) // 12}'{int(height) % 12}\"" if height is not None else "—"
                )
                values = [
                    str(team or "—"),
                    str(season or "—"),
                    str(jersey or "—"),
                    height_text,
                    f"{weight} lbs" if weight is not None else "—",
                    str(classification or "—"),
                    str(high_school or "—"),
                ]
                for column, value in enumerate(values):
                    self.roster_history_table.setItem(
                        row_index, column, QTableWidgetItem(value)
                    )
            self.roster_history_table.resizeColumnsToContents()

            self.imported_fields_table.setRowCount(len(imported_fields))
            for row_index, record in enumerate(imported_fields):
                team, season, field_name, field_value, source_type, source_reference = record
                values = [
                    str(team or "—"),
                    str(season or "—"),
                    str(field_name or "—"),
                    str(field_value or "—"),
                    str(source_type or "—"),
                    str(source_reference or "—"),
                ]
                for column, value in enumerate(values):
                    self.imported_fields_table.setItem(
                        row_index, column, QTableWidgetItem(value)
                    )
            self.imported_fields_table.resizeColumnsToContents()
            self._refresh_categories()
            self.refresh_player_stats()
        except Exception as error:
            QMessageBox.critical(
                self, "Player Profile Error",
                f"Could not load player profile.\n\n{error}"
            )

    def _refresh_categories(self):
        current = self.category_filter.currentData()
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT DISTINCT sd.category
                    FROM player_stat_credits c
                    JOIN stat_definitions sd
                      ON sd.id = c.stat_definition_id
                    WHERE c.organization_id = %s
                      AND c.game_player_participation_id IN (
                          SELECT id
                          FROM game_player_participation
                          WHERE organization_id = %s AND player_id = %s
                      )
                      AND c.record_status = 'accepted'
                    ORDER BY sd.category
                    """,
                    (
                        self.organization_id,
                        self.organization_id,
                        self.selected_player_id,
                    ),
                )
                categories = [row[0] for row in cur.fetchall()]

        self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItem("All Categories", None)
        for category in categories:
            self.category_filter.addItem(category, category)
        index = self.category_filter.findData(current)
        self.category_filter.setCurrentIndex(max(0, index))
        self.category_filter.blockSignals(False)

    def refresh_player_stats(self, *_):
        if self.selected_player_id is None:
            return

        category = self.category_filter.currentData()
        team_id = self.team_filter.currentData()
        season = self.season_filter.currentData()

        query = """
            SELECT
                sd.stat_code,
                sd.stat_name,
                sd.category,
                sd.aggregation_method,
                COUNT(DISTINCT c.game_id) AS games_recorded,
                SUM(c.stat_value) AS sum_value,
                AVG(c.stat_value) AS average_value,
                MAX(c.stat_value) AS maximum_value,
                MIN(c.stat_value) AS minimum_value
            FROM player_stat_credits c
            JOIN stat_definitions sd
              ON sd.id = c.stat_definition_id
            JOIN game_player_participation gp
              ON gp.id = c.game_player_participation_id
             AND gp.organization_id = c.organization_id
            JOIN games g
              ON g.id = c.game_id
             AND g.organization_id = c.organization_id
             AND gp.team_id IN (g.home_team_id, g.away_team_id)
            WHERE c.organization_id = %s
              AND gp.player_id = %s
              AND c.record_status = 'accepted'
              AND sd.is_derived = FALSE
              AND (
                    (
                        c.play_id IS NULL
                        AND c.data_origin = %s
                        AND c.id = (
                            SELECT latest_manual.id
                            FROM player_stat_credits latest_manual
                            WHERE latest_manual.organization_id = c.organization_id
                              AND latest_manual.game_id = c.game_id
                              AND latest_manual.game_player_participation_id = c.game_player_participation_id
                              AND latest_manual.stat_definition_id = c.stat_definition_id
                              AND latest_manual.play_id IS NULL
                              AND latest_manual.data_origin = c.data_origin
                              AND latest_manual.record_status = 'accepted'
                            ORDER BY latest_manual.updated_at DESC, latest_manual.id DESC
                            LIMIT 1
                        )
                    )
                 OR (
                        c.play_id IS NOT NULL
                        AND NOT EXISTS (
                            SELECT 1
                            FROM player_stat_credits game_total
                            WHERE game_total.organization_id = c.organization_id
                              AND game_total.game_id = c.game_id
                              AND game_total.game_player_participation_id = c.game_player_participation_id
                              AND game_total.stat_definition_id = c.stat_definition_id
                              AND game_total.play_id IS NULL
                              AND game_total.data_origin = %s
                              AND game_total.record_status = 'accepted'
                        )
                    )
                 OR (
                        c.play_id IS NULL
                        AND c.data_origin <> %s
                        AND NOT EXISTS (
                            SELECT 1
                            FROM player_stat_credits game_total
                            WHERE game_total.organization_id = c.organization_id
                              AND game_total.game_id = c.game_id
                              AND game_total.game_player_participation_id = c.game_player_participation_id
                              AND game_total.stat_definition_id = c.stat_definition_id
                              AND game_total.play_id IS NULL
                              AND game_total.data_origin = %s
                              AND game_total.record_status = 'accepted'
                        )
                        AND NOT EXISTS (
                            SELECT 1
                            FROM player_stat_credits play_total
                            WHERE play_total.organization_id = c.organization_id
                              AND play_total.game_id = c.game_id
                              AND play_total.game_player_participation_id = c.game_player_participation_id
                              AND play_total.stat_definition_id = c.stat_definition_id
                              AND play_total.play_id IS NOT NULL
                              AND play_total.record_status = 'accepted'
                        )
                        AND c.id = (
                            SELECT latest_reference.id
                            FROM player_stat_credits latest_reference
                            WHERE latest_reference.organization_id = c.organization_id
                              AND latest_reference.game_id = c.game_id
                              AND latest_reference.game_player_participation_id = c.game_player_participation_id
                              AND latest_reference.stat_definition_id = c.stat_definition_id
                              AND latest_reference.play_id IS NULL
                              AND latest_reference.record_status = 'accepted'
                            ORDER BY latest_reference.updated_at DESC, latest_reference.id DESC
                            LIMIT 1
                        )
                    )
              )
        """
        params = [self.organization_id, self.selected_player_id]
        with self.get_connection() as origin_conn:
            with origin_conn.cursor() as origin_cur:
                manual_origin = _resolve_manual_data_origin(
                    origin_cur, "player_stat_credits"
                )
        params.extend([manual_origin] * 4)
        if team_id is not None:
            query += " AND gp.team_id = %s"
            params.append(team_id)
        if season is not None:
            query += " AND g.season = %s"
            params.append(season)
        query += """
            GROUP BY sd.stat_code, sd.stat_name, sd.category,
                     sd.aggregation_method
            ORDER BY sd.category, sd.stat_name
        """

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, tuple(params))
                    raw_rows = cur.fetchall()

                    cur.execute(
                        """
                        SELECT
                            stat_code,
                            stat_name,
                            category,
                            aggregation_method,
                            display_order
                        FROM stat_definitions
                        WHERE (organization_id IS NULL OR organization_id = %s)
                          AND scope = 'player'
                          AND is_derived = TRUE
                          AND is_active = TRUE
                        ORDER BY
                            CASE WHEN organization_id IS NULL THEN 0 ELSE 1 END,
                            display_order,
                            stat_name
                        """,
                        (self.organization_id,),
                    )
                    derived_rows = cur.fetchall()

                    participation_query = """
                        SELECT
                            COUNT(DISTINCT gp.game_id) FILTER (
                                WHERE gp.participation_status = 'active'
                            ),
                            COUNT(DISTINCT gp.game_id) FILTER (
                                WHERE gp.is_starter = TRUE
                            )
                        FROM game_player_participation gp
                        JOIN games g
                          ON g.id = gp.game_id
                         AND g.organization_id = gp.organization_id
                        WHERE gp.organization_id = %s
                          AND gp.player_id = %s
                    """
                    participation_params = [
                        self.organization_id, self.selected_player_id
                    ]
                    if team_id is not None:
                        participation_query += " AND gp.team_id = %s"
                        participation_params.append(team_id)
                    if season is not None:
                        participation_query += " AND g.season = %s"
                        participation_params.append(season)
                    cur.execute(participation_query, tuple(participation_params))
                    participation_totals = cur.fetchone() or (0, 0)

                    game_query = """
                        SELECT
                            g.name,
                            g.game_date,
                            t.name,
                            COUNT(sd.id)
                        FROM game_player_participation gp
                        JOIN games g
                          ON g.id = gp.game_id
                         AND g.organization_id = gp.organization_id
                        LEFT JOIN teams t
                          ON t.id = gp.team_id
                         AND t.organization_id = gp.organization_id
                        LEFT JOIN player_stat_credits c
                          ON c.organization_id = gp.organization_id
                         AND c.game_id = gp.game_id
                         AND c.game_player_participation_id = gp.id
                         AND c.record_status = 'accepted'
                        LEFT JOIN stat_definitions sd
                          ON sd.id = c.stat_definition_id
                    """
                    game_params = []
                    if category is not None:
                        game_query += " AND sd.category = %s"
                        game_params.append(category)
                    game_query += """
                        WHERE gp.organization_id = %s
                          AND gp.player_id = %s
                    """
                    game_params.extend([
                        self.organization_id, self.selected_player_id
                    ])
                    if team_id is not None:
                        game_query += " AND gp.team_id = %s"
                        game_params.append(team_id)
                    if season is not None:
                        game_query += " AND g.season = %s"
                        game_params.append(season)
                    game_query += """
                        GROUP BY g.id, g.name, g.game_date, t.name
                        ORDER BY g.game_date DESC NULLS LAST, g.name
                    """
                    cur.execute(game_query, tuple(game_params))
                    games = cur.fetchall()

            raw_totals = {}
            display_rows = []
            games_by_code = {}
            for row in raw_rows:
                (
                    code, name, stat_category, aggregation, games_count,
                    sum_value, average_value, maximum_value, minimum_value,
                ) = row
                total = float(sum_value or 0)
                raw_totals[code] = total
                games_by_code[code] = int(games_count or 0)

                if aggregation == "max":
                    shown_value = maximum_value
                elif aggregation == "min":
                    shown_value = minimum_value
                elif aggregation == "average":
                    shown_value = average_value
                else:
                    shown_value = sum_value

                if shown_value is None:
                    continue
                if category is None or stat_category == category:
                    display_rows.append((
                        stat_category, name, float(shown_value),
                        int(games_count or 0), aggregation,
                    ))

            def ratio(numerator, denominator, multiplier=1.0):
                top = raw_totals.get(numerator, 0.0)
                bottom = raw_totals.get(denominator, 0.0)
                return (top / bottom) * multiplier if bottom else None

            derived_values = {
                "completion_percentage": ratio(
                    "pass_completions", "pass_attempts", 100.0
                ),
                "yards_per_attempt": ratio("pass_yards", "pass_attempts"),
                "yards_per_completion": ratio(
                    "pass_yards", "pass_completions"
                ),
                "yards_per_rush": ratio("rush_yards", "rush_attempts"),
                "catch_percentage": ratio("receptions", "targets", 100.0),
                "yards_per_reception": ratio(
                    "receiving_yards", "receptions"
                ),
                "tackles_total": (
                    raw_totals.get("tackles_solo", 0.0)
                    + raw_totals.get("tackles_assisted", 0.0)
                ),
                "coverage_completion_percentage": ratio(
                    "completions_allowed", "targets_allowed", 100.0
                ),
                "field_goal_percentage": ratio(
                    "field_goals_made", "field_goal_attempts", 100.0
                ),
                "extra_point_percentage": ratio(
                    "extra_points_made", "extra_point_attempts", 100.0
                ),
                "punt_average": ratio("punt_yards", "punt_attempts"),
                "net_punt_average": ratio("punt_net_yards", "punt_attempts"),
                "return_average": ratio(
                    "kick_return_yards", "kick_returns"
                ),
                "total_snaps": (
                    raw_totals.get("offensive_snaps", 0.0)
                    + raw_totals.get("defensive_snaps", 0.0)
                    + raw_totals.get("special_teams_snaps", 0.0)
                ),
                "games_played": float(participation_totals[0] or 0),
                "games_started": float(participation_totals[1] or 0),
            }
            # Return average combines kick and punt return production.
            return_count = (
                raw_totals.get("kick_returns", 0.0)
                + raw_totals.get("punt_returns", 0.0)
            )
            return_yards = (
                raw_totals.get("kick_return_yards", 0.0)
                + raw_totals.get("punt_return_yards", 0.0)
            )
            derived_values["return_average"] = (
                return_yards / return_count if return_count else None
            )

            # Organization-specific definitions are ordered after global
            # definitions, so an organization override wins by stat code.
            derived_by_code = {}
            for code, name, stat_category, aggregation, _order in derived_rows:
                derived_by_code[code] = (
                    name, stat_category, aggregation
                )

            for code, value in derived_values.items():
                if value is None or code not in derived_by_code:
                    continue
                name, stat_category, aggregation = derived_by_code[code]
                if category is None or stat_category == category:
                    display_rows.append((
                        stat_category, name, float(value),
                        max(games_by_code.values(), default=0),
                        aggregation,
                    ))

            display_rows.sort(key=lambda item: (item[0], item[1]))
            self.stat_table.setRowCount(len(display_rows))
            for row_index, row in enumerate(display_rows):
                _category, name, total_value, games_count, aggregation = row
                average_text = (
                    f"{total_value / games_count:.2f}"
                    if games_count and aggregation in {"sum", "average"}
                    else "—"
                )
                values = [
                    str(name),
                    f"{total_value:g}",
                    str(games_count or 0),
                    average_text,
                ]
                for column, value in enumerate(values):
                    self.stat_table.setItem(
                        row_index, column, QTableWidgetItem(value)
                    )

            self.game_table.setRowCount(len(games))
            for row_index, row in enumerate(games):
                name, date, team, count = row
                values = [
                    str(name or ""),
                    date.isoformat() if date else "—",
                    str(team or "—"),
                    str(count or 0),
                ]
                for column, value in enumerate(values):
                    self.game_table.setItem(
                        row_index, column, QTableWidgetItem(value)
                    )

            self.stat_table.resizeColumnsToContents()
            self.game_table.resizeColumnsToContents()
        except Exception as error:
            QMessageBox.critical(
                self, "Player Statistics Error",
                f"Could not load player statistics.\n\n{error}"
            )

    def _clear_profile(self):
        self.selected_player_id = None
        self.profile_title.setText("Select a player")
        self.profile_summary.setText(
            "Select a player to view identity, roster history, participation, and statistical production."
        )
        self.identity_details.setText("No player selected.")
        self.roster_history_table.setRowCount(0)
        self.imported_fields_table.setRowCount(0)
        self.stat_table.setRowCount(0)
        self.game_table.setRowCount(0)
        self.category_filter.clear()
