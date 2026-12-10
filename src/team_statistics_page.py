"""Team game and season statistics directory."""

import traceback

from statistics_repository import seed_global_stat_catalog
from game_statistics_entry import _resolve_manual_data_origin

_REFERENCE_ONLY_ORIGINS = {
    "official_box_score",
    "box_score",
    "external_reference",
    "source_reported",
}


def _choose_game_stat_values(records, manual_origin):
    """Prefer coach entries, then calculated values, then other sources."""
    manual_values = [
        value for value, origin, _updated in records
        if origin == manual_origin
    ]
    if manual_values:
        return manual_values[:1]

    calculated_values = [
        value for value, origin, _updated in records
        if origin == "calculated"
    ]
    if calculated_values:
        return calculated_values[:1]

    non_reference_values = [
        value for value, origin, _updated in records
        if origin not in _REFERENCE_ONLY_ORIGINS
    ]
    if non_reference_values:
        return non_reference_values[:1]

    return [records[0][0]] if records else []


from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


class TeamStatisticsDialog(QDialog):
    def __init__(self, organization_id, get_connection, parent=None, initial_team_id=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.get_connection = get_connection
        self.initial_team_id = initial_team_id
        self._filters_initialized = False
        self.setWindowTitle("Team Statistics")
        self.resize(1050, 700)
        self._build_ui()
        self.refresh_filters()

    def _build_ui(self):
        root = QVBoxLayout(self)
        title = QLabel("Team Statistics")
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        root.addWidget(title)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("Team:"))
        self.team_selector = QComboBox()
        self.team_selector.currentIndexChanged.connect(self.refresh_stats)
        filters.addWidget(self.team_selector)
        filters.addWidget(QLabel("Season:"))
        self.season_selector = QComboBox()
        self.season_selector.currentIndexChanged.connect(self.refresh_stats)
        filters.addWidget(self.season_selector)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_filters)
        filters.addWidget(refresh)
        filters.addStretch()
        root.addLayout(filters)

        root.addWidget(QLabel("Season / Career Totals"))
        self.stat_table = QTableWidget(0, 6)
        self.stat_table.setHorizontalHeaderLabels([
            "Team", "Category", "Statistic", "Total", "Games Recorded", "Average / Game"
        ])
        self.stat_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.stat_table.setAlternatingRowColors(True)
        root.addWidget(self.stat_table, 2)

        root.addWidget(QLabel("Game-by-Game Team History"))
        self.game_table = QTableWidget(0, 4)
        self.game_table.setHorizontalHeaderLabels([
            "Game", "Date", "Team", "Stat Records"
        ])
        self.game_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.game_table.setAlternatingRowColors(True)
        root.addWidget(self.game_table, 1)

        self.status_label = QLabel("")
        root.addWidget(self.status_label)

        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        root.addWidget(close)

    def refresh_filters(self, *_):
        selected_team = self.team_selector.currentData()
        selected_season = self.season_selector.currentData()
        try:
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
                        SELECT DISTINCT season
                        FROM games
                        WHERE organization_id = %s
                          AND season IS NOT NULL
                        ORDER BY season DESC
                        """,
                        (self.organization_id,),
                    )
                    seasons = [row[0] for row in cur.fetchall()]

            if not self._filters_initialized:
                available_team_ids = {team_id for team_id, _name in teams}
                selected_team = self.initial_team_id or main_team_id
                if selected_team not in available_team_ids:
                    selected_team = teams[0][0] if teams else None
            self.team_selector.blockSignals(True)
            self.team_selector.clear()
            self.team_selector.addItem("All Teams", None)
            for team_id, name in teams:
                self.team_selector.addItem(name, team_id)
            index = self.team_selector.findData(selected_team)
            self.team_selector.setCurrentIndex(max(0, index))
            self.team_selector.blockSignals(False)
            self._filters_initialized = True

            self.season_selector.blockSignals(True)
            self.season_selector.clear()
            self.season_selector.addItem("All Seasons", None)
            for season in seasons:
                self.season_selector.addItem(str(season), season)
            index = self.season_selector.findData(selected_season)
            self.season_selector.setCurrentIndex(max(0, index))
            self.season_selector.blockSignals(False)
            self.refresh_stats()
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Team Statistics Error",
                f"Could not load team filters.\n\n{error}"
            )

    def refresh_stats(self, *_):
        team_id = self.team_selector.currentData()
        season = self.season_selector.currentData()
        query = """
            SELECT
                r.team_id,
                t.name,
                sd.stat_code,
                sd.stat_name,
                sd.category,
                sd.aggregation_method,
                r.game_id,
                r.stat_value,
                r.data_origin,
                r.updated_at
            FROM team_game_stat_records r
            JOIN teams t
              ON t.id = r.team_id
             AND t.organization_id = r.organization_id
            JOIN stat_definitions sd
              ON sd.id = r.stat_definition_id
            JOIN games g
              ON g.id = r.game_id
             AND g.organization_id = r.organization_id
            WHERE r.organization_id = %s
              AND r.record_status = 'accepted'
              AND sd.is_derived = FALSE
        """
        params = [self.organization_id]
        if team_id is not None:
            query += " AND r.team_id = %s"
            params.append(team_id)
        if season is not None:
            query += " AND g.season = %s"
            params.append(season)
        query += """
            ORDER BY t.name, sd.category, sd.stat_name, r.game_id,
                     r.updated_at DESC, r.id DESC
        """

        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    manual_origin = _resolve_manual_data_origin(
                        cur, "team_game_stat_records"
                    )
                    cur.execute(query, tuple(params))
                    raw_records = cur.fetchall()

                    cur.execute(
                        """
                        SELECT stat_code, stat_name, category, aggregation_method
                        FROM stat_definitions
                        WHERE (organization_id IS NULL OR organization_id = %s)
                          AND scope = 'team'
                          AND is_derived = TRUE
                          AND is_active = TRUE
                        ORDER BY
                            CASE WHEN organization_id IS NULL THEN 0 ELSE 1 END,
                            display_order, stat_name
                        """,
                        (self.organization_id,),
                    )
                    derived_rows = cur.fetchall()

                    game_query = """
                        SELECT g.name, g.game_date, t.name, COUNT(r.id)
                        FROM games g
                        JOIN teams t
                          ON t.organization_id = g.organization_id
                         AND (
                             t.id IN (g.home_team_id, g.away_team_id)
                             OR EXISTS (
                                 SELECT 1
                                 FROM team_game_stat_records historical
                                 WHERE historical.organization_id = g.organization_id
                                   AND historical.game_id = g.id
                                   AND historical.team_id = t.id
                                   AND historical.record_status = 'accepted'
                             )
                         )
                        LEFT JOIN team_game_stat_records r
                          ON r.organization_id = g.organization_id
                         AND r.game_id = g.id
                         AND r.team_id = t.id
                         AND r.record_status = 'accepted'
                        WHERE g.organization_id = %s
                    """
                    game_params = [self.organization_id]
                    if team_id is not None:
                        game_query += " AND t.id = %s"
                        game_params.append(team_id)
                    if season is not None:
                        game_query += " AND g.season = %s"
                        game_params.append(season)
                    game_query += """
                        GROUP BY g.id, g.name, g.game_date, t.name
                        ORDER BY g.game_date DESC NULLS LAST, g.name, t.name
                    """
                    cur.execute(game_query, tuple(game_params))
                    games = cur.fetchall()

            by_game_stat = {}
            team_names = {}
            for team_id_value, team_name, code, name, category, aggregation, game_id, value, origin, updated_at in raw_records:
                team_names[team_id_value] = team_name
                key = (
                    team_id_value, code, name, category, aggregation, game_id
                )
                by_game_stat.setdefault(key, []).append(
                    (float(value or 0), origin, updated_at)
                )

            by_stat = {}
            for (
                team_id_value, code, name, category, aggregation, game_id
            ), records in by_game_stat.items():
                chosen = _choose_game_stat_values(
                    records, manual_origin
                )
                if aggregation == "max":
                    game_value = max(chosen)
                elif aggregation == "min":
                    game_value = min(chosen)
                elif aggregation == "average":
                    game_value = sum(chosen) / len(chosen)
                else:
                    game_value = sum(chosen)

                key = (
                    team_id_value, code, name, category, aggregation
                )
                by_stat.setdefault(key, []).append(game_value)

            raw_totals = {}
            games_by_team = {}
            display_rows = []
            for (
                team_id_value, code, name, category, aggregation
            ), game_values in by_stat.items():
                raw_totals[(team_id_value, code)] = sum(game_values)
                games_by_team[team_id_value] = max(
                    games_by_team.get(team_id_value, 0),
                    len(game_values),
                )
                if aggregation == "max":
                    total_value = max(game_values)
                elif aggregation == "min":
                    total_value = min(game_values)
                elif aggregation == "average":
                    total_value = sum(game_values) / len(game_values)
                else:
                    total_value = sum(game_values)
                display_rows.append((
                    team_names[team_id_value],
                    category,
                    name,
                    total_value,
                    len(game_values),
                    aggregation,
                ))

            calculated_codes = {
                "team_yards_per_play",
                "turnover_margin",
                "third_down_conversion_percentage",
                "fourth_down_conversion_percentage",
                "red_zone_scoring_percentage",
                "goal_to_go_scoring_percentage",
            }
            derived_by_code = {
                code: (name, category, aggregation)
                for code, name, category, aggregation in derived_rows
                if code in calculated_codes
            }
            for team_id_value, team_name in team_names.items():
                def total(code):
                    return raw_totals.get((team_id_value, code), 0.0)

                def ratio(numerator, denominator):
                    bottom = total(denominator)
                    return total(numerator) / bottom * 100.0 if bottom else None

                calculated = {
                    "team_yards_per_play": (
                        total("team_total_yards") / total("team_plays")
                        if total("team_plays") else None
                    ),
                    "turnover_margin": total("takeaways") - total("turnovers"),
                    "third_down_conversion_percentage": ratio(
                        "third_down_conversions", "third_down_attempts"
                    ),
                    "fourth_down_conversion_percentage": ratio(
                        "fourth_down_conversions", "fourth_down_attempts"
                    ),
                    "red_zone_scoring_percentage": ratio(
                        "red_zone_scores", "red_zone_attempts"
                    ),
                    "goal_to_go_scoring_percentage": ratio(
                        "goal_to_go_scores", "goal_to_go_attempts"
                    ),
                }
                for code, value in calculated.items():
                    if value is None or code not in derived_by_code:
                        continue
                    name, category, aggregation = derived_by_code[code]
                    display_rows.append((
                        team_name,
                        category,
                        name,
                        float(value),
                        games_by_team.get(team_id_value, 0),
                        aggregation,
                    ))

            display_rows.sort(key=lambda row: (row[0], row[1], row[2]))
            self.stat_table.setRowCount(len(display_rows))
            for index, (team_name, category, name, total, games_count, aggregation) in enumerate(display_rows):
                average_text = (
                    f"{total / games_count:.2f}"
                    if games_count and aggregation in {"sum", "average"}
                    else "—"
                )
                values = [
                    str(team_name),
                    str(category),
                    str(name),
                    f"{total:g}",
                    str(games_count),
                    average_text,
                ]
                for column, value in enumerate(values):
                    self.stat_table.setItem(
                        index, column, QTableWidgetItem(value)
                    )

            self.game_table.setRowCount(len(games))
            for index, (name, date, team, count) in enumerate(games):
                values = [
                    str(name or ""),
                    date.isoformat() if date else "—",
                    str(team or ""),
                    str(count or 0),
                ]
                for column, value in enumerate(values):
                    self.game_table.setItem(
                        index, column, QTableWidgetItem(value)
                    )

            self.stat_table.resizeColumnsToContents()
            self.game_table.resizeColumnsToContents()
            self.status_label.setText(
                f"{len(display_rows)} team statistics across {len(games)} game/team records."
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Team Statistics Error",
                f"Could not load team statistics.\n\n{error}"
            )
