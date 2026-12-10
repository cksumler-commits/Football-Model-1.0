"""Game-level player and team statistics entry.

This screen records game-level statistical totals against the game's already
populated participation pool. Play-level credits remain separate and can be
added later without changing this aggregate-entry workflow.
"""

import re

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
)

from stat_entry_grid import StatEntryGrid
from game_participation import sync_game_roster_participants
from statistics_repository import (
    load_stat_definitions,
    seed_global_stat_catalog,
)


_ORIGIN_CANDIDATES = (
    "manual",
    "manual_entry",
    "coach_entered",
    "coach_adjusted",
    "coach",
    "user_entered",
)

_REFERENCE_ONLY_ORIGINS = {
    "official_box_score",
    "box_score",
    "external_reference",
    "source_reported",
}


def _resolve_manual_data_origin(cur, table_name):
    """Choose a manual-origin token allowed by the table's CHECK constraints."""
    cur.execute(
        """
        SELECT pg_get_constraintdef(c.oid)
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = %s
          AND c.contype = 'c'
          AND pg_get_constraintdef(c.oid) ILIKE '%%data_origin%%'
        """,
        (table_name,),
    )
    definitions = [row[0] for row in cur.fetchall() if row and row[0]]
    if not definitions:
        return "manual"

    allowed_sets = [
        set(re.findall(r"'([^']+)'", definition))
        for definition in definitions
    ]
    if any(not values for values in allowed_sets):
        raise ValueError(
            f"Could not safely interpret the {table_name}.data_origin "
            "constraint. No statistics were saved."
        )

    allowed_values = set.intersection(*allowed_sets)
    for candidate in _ORIGIN_CANDIDATES:
        if candidate in allowed_values:
            return candidate

    raise ValueError(
        f"The {table_name}.data_origin constraints do not share a recognized "
        f"manual-entry value. Compatible values found: "
        f"{', '.join(sorted(allowed_values)) or 'none'}. "
        "No statistics were saved."
    )


class GameStatisticsEntryDialog(QDialog):
    def __init__(self, organization_id, game_id, get_connection, parent=None, user_id=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.game_id = game_id
        self.get_connection = get_connection
        self.user_id = user_id
        self.game = None
        self.teams = []
        self.player_definitions = []
        self.team_definitions = []
        self.player_definition_ids = {}
        self.team_definition_ids = {}
        self.player_data_origin = "manual"
        self.team_data_origin = "manual"
        self.player_grids = {}
        self.team_grids = {}

        self._load_context_and_definitions()
        self._build_ui()
        self._refresh_team_grids()

    def _load_context_and_definitions(self):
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
                    WHERE g.organization_id = %s AND g.id = %s
                    """,
                    (self.organization_id, self.game_id),
                )
                self.game = cur.fetchone()
                if self.game is None:
                    raise ValueError("The selected game could not be found.")

                # Ensure newly imported seasonal roster members are available
                # even when the user opens statistics without first opening
                # the separate game participation manager.
                sync_game_roster_participants(
                    cur, self.organization_id, self.game_id
                )

                _name, _season, home_id, home_name, away_id, away_name = self.game
                self.teams = [
                    (team_id, team_name or f"Team {team_id}")
                    for team_id, team_name in (
                        (home_id, home_name),
                        (away_id, away_name),
                    )
                    if team_id is not None
                ]

                seed_global_stat_catalog(conn)
                self.player_definitions = load_stat_definitions(
                    conn, self.organization_id, "player"
                )
                self.team_definitions = load_stat_definitions(
                    conn, self.organization_id, "team"
                )
                self.player_definition_ids = {
                    row[2]: row[0] for row in self.player_definitions
                }
                self.team_definition_ids = {
                    row[2]: row[0] for row in self.team_definitions
                }
                self.player_data_origin = _resolve_manual_data_origin(
                    cur, "player_stat_credits"
                )
                self.team_data_origin = _resolve_manual_data_origin(
                    cur, "team_game_stat_records"
                )

    def _build_ui(self):
        self.setWindowTitle("Game Statistics Entry")
        self.resize(1450, 900)
        root = QVBoxLayout(self)

        game_name, season, *_ = self.game
        root.addWidget(QLabel(
            f"{game_name} — {season if season is not None else 'Season not set'}"
        ))

        team_row = QHBoxLayout()
        team_row.addWidget(QLabel("Team:"))
        self.team_selector = QComboBox()
        for team_id, name in self.teams:
            self.team_selector.addItem(name, team_id)
        self.team_selector.currentIndexChanged.connect(
            self._refresh_team_grids
        )
        team_row.addWidget(self.team_selector, 1)

        team_row.addWidget(QLabel("Roster player:"))
        self.roster_player_selector = QComboBox()
        self.roster_player_selector.setMinimumWidth(300)
        team_row.addWidget(self.roster_player_selector, 1)
        self.add_roster_player_button = QPushButton("Add Player")
        self.add_roster_player_button.clicked.connect(
            self._add_roster_player_to_game
        )
        team_row.addWidget(self.add_roster_player_button)
        root.addLayout(team_row)

        self._load_roster_player_options()

        self.main_tabs = QTabWidget()
        self.player_category_tabs = QTabWidget()
        self.team_category_tabs = QTabWidget()
        self.main_tabs.addTab(self.player_category_tabs, "Player Statistics")
        self.main_tabs.addTab(self.team_category_tabs, "Team Statistics")
        root.addWidget(self.main_tabs, 1)

        self.status_label = QLabel(
            "Players already assigned to this game are listed below. Use Add Player "
            "to include anyone from the selected team's roster, including players "
            "from another season. Blank values remain unknown; zero is recorded."
        )
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        actions = QHBoxLayout()
        self.save_button = QPushButton("Save Game Statistics")
        self.save_button.clicked.connect(self.save_statistics)
        actions.addWidget(self.save_button)
        actions.addStretch()
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        actions.addWidget(close_button)
        root.addLayout(actions)

    @staticmethod
    def _clear_tabs(tabs):
        while tabs.count():
            widget = tabs.widget(0)
            tabs.removeTab(0)
            if widget is not None:
                widget.deleteLater()

    def _load_player_values(self, cur, team_id):
        cur.execute(
            """
            SELECT
                c.game_player_participation_id,
                sd.stat_code,
                sd.aggregation_method,
                c.stat_value,
                c.play_id,
                c.data_origin,
                c.updated_at
            FROM player_stat_credits c
            JOIN stat_definitions sd
              ON sd.id = c.stat_definition_id
            JOIN game_player_participation gp
              ON gp.id = c.game_player_participation_id
             AND gp.organization_id = c.organization_id
            WHERE c.organization_id = %s
              AND c.game_id = %s
              AND gp.team_id = %s
              AND c.record_status = 'accepted'
            ORDER BY c.updated_at DESC, c.id DESC
            """,
            (self.organization_id, self.game_id, team_id),
        )
        grouped = {}
        for participation_id, code, aggregation, value, play_id, origin, updated_at in cur.fetchall():
            key = (participation_id, code)
            grouped.setdefault(key, []).append(
                (float(value or 0), play_id, origin, aggregation, updated_at)
            )

        values = {}
        for (participation_id, code), records in grouped.items():
            aggregation = records[0][3]
            manual_game = [
                value for value, play_id, origin, _method, _updated in records
                if play_id is None and origin == self.player_data_origin
            ]
            play_values = [
                value for value, play_id, _origin, _method, _updated in records
                if play_id is not None
            ]
            other_game = [
                value for value, play_id, origin, _method, _updated in records
                if (
                    play_id is None
                    and origin != self.player_data_origin
                    and origin not in _REFERENCE_ONLY_ORIGINS
                )
            ]
            selected = (
                manual_game[:1] if manual_game
                else play_values if play_values
                else other_game[:1]
            )
            if not selected:
                continue
            if aggregation == "max":
                result = max(selected)
            elif aggregation == "min":
                result = min(selected)
            elif aggregation == "average":
                result = sum(selected) / len(selected)
            else:
                result = sum(selected)
            values.setdefault(participation_id, {})[code] = result
        return values

    def _load_team_values(self, cur, team_id):
        cur.execute(
            """
            SELECT
                sd.stat_code,
                sd.aggregation_method,
                r.stat_value,
                r.data_origin,
                r.updated_at
            FROM team_game_stat_records r
            JOIN stat_definitions sd
              ON sd.id = r.stat_definition_id
            WHERE r.organization_id = %s
              AND r.game_id = %s
              AND r.team_id = %s
              AND r.record_status = 'accepted'
            ORDER BY r.updated_at DESC, r.id DESC
            """,
            (self.organization_id, self.game_id, team_id),
        )
        grouped = {}
        for code, aggregation, value, origin, updated_at in cur.fetchall():
            grouped.setdefault((code, aggregation), []).append(
                (float(value or 0), origin, updated_at)
            )

        values = {}
        for (code, aggregation), records in grouped.items():
            manual = [
                value for value, origin, _updated in records
                if origin == self.team_data_origin
            ]
            other = [
                value for value, origin, _updated in records
                if (
                    origin != self.team_data_origin
                    and origin not in _REFERENCE_ONLY_ORIGINS
                )
            ]
            selected = manual[:1] if manual else other[:1]
            if aggregation == "max":
                result = max(selected)
            elif aggregation == "min":
                result = min(selected)
            elif aggregation == "average":
                result = sum(selected) / len(selected)
            else:
                result = sum(selected)
            values[code] = result
        return values

    @staticmethod
    def _build_category_grids(tabs, definitions, entities, entity_label, scope):
        GameStatisticsEntryDialog._clear_tabs(tabs)
        grids = {}
        categories = list(dict.fromkeys(
            row[4] for row in definitions if not row[8]
        ))
        for category in categories:
            grid = StatEntryGrid(scope=scope, entity_label=entity_label)
            grid.set_stat_definitions(definitions)
            grid.set_players(entities)
            grid.set_category(category)
            tabs.addTab(grid, category)
            grids[category] = grid
        return grids

    def _load_roster_player_options(self):
        """Offer roster identities not yet attached to this game.

        Prefer the game's season, but allow another season's roster when
        entering or correcting statistics for a historical game.
        """
        team_id = self.team_selector.currentData()
        self.roster_player_selector.clear()
        if team_id is None:
            self.roster_player_selector.addItem("Select a team first", None)
            self.add_roster_player_button.setEnabled(False)
            return

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT DISTINCT ON (rm.player_id)
                        rm.id, rm.player_id, rm.jersey_number,
                        p.full_name, tr.season
                    FROM team_rosters tr
                    JOIN roster_memberships rm
                      ON rm.organization_id = tr.organization_id
                     AND rm.roster_id = tr.id
                    JOIN players p
                      ON p.organization_id = rm.organization_id
                     AND p.id = rm.player_id
                    WHERE tr.organization_id = %s
                      AND tr.team_id = %s
                      AND p.archived_at IS NULL
                      AND NOT EXISTS (
                          SELECT 1
                          FROM game_player_participation gp
                          WHERE gp.organization_id = tr.organization_id
                            AND gp.game_id = %s
                            AND gp.player_id = rm.player_id
                      )
                    ORDER BY
                        rm.player_id,
                        CASE WHEN tr.season = %s THEN 0 ELSE 1 END,
                        tr.season DESC NULLS LAST,
                        tr.id DESC,
                        rm.id DESC
                    """,
                    (
                        self.organization_id,
                        team_id,
                        self.game_id,
                        self.game[1],
                    ),
                )
                options = cur.fetchall()

        for membership_id, player_id, jersey, name, season in options:
            season_label = str(season) if season is not None else "Season unknown"
            jersey_label = f"#{jersey} " if jersey else ""
            self.roster_player_selector.addItem(
                f"{jersey_label}{name} — {season_label}",
                (membership_id, player_id, jersey, name, season),
            )

        if not options:
            self.roster_player_selector.addItem(
                "All roster players are already available", None
            )
        self.add_roster_player_button.setEnabled(bool(options))

    def _add_roster_player_to_game(self):
        selected = self.roster_player_selector.currentData()
        team_id = self.team_selector.currentData()
        if selected is None or team_id is None:
            return

        membership_id, player_id, jersey, name, _season = selected
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO game_player_participation (
                            organization_id, game_id, team_id, player_id,
                            roster_membership_id, participation_status,
                            is_starter, jersey_number_snapshot,
                            position_snapshot, notes
                        )
                        VALUES (%s, %s, %s, %s, %s, 'unknown', FALSE, %s, NULL, %s)
                        ON CONFLICT (organization_id, game_id, player_id)
                        DO NOTHING
                        RETURNING id
                        """,
                        (
                            self.organization_id, self.game_id, team_id,
                            player_id, membership_id, jersey,
                            "Added from roster during game statistics entry.",
                        ),
                    )
                    if cur.fetchone() is None:
                        raise ValueError(
                            "This player is already assigned to the game. "
                            "Refresh the team list and use the existing player row."
                        )

            self._load_roster_player_options()
            self._refresh_team_grids()
            self.status_label.setText(
                f"Added {name} to this game's player statistics entry."
            )
        except Exception as error:
            QMessageBox.warning(self, "Could Not Add Roster Player", str(error))

    def _refresh_team_grids(self, *_):
        team_id = self.team_selector.currentData()
        self._load_roster_player_options()
        if team_id is None:
            self._clear_tabs(self.player_category_tabs)
            self._clear_tabs(self.team_category_tabs)
            return

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        gp.id,
                        gp.jersey_number_snapshot,
                        gp.position_snapshot,
                        p.full_name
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
                        p.full_name
                    """,
                    (self.organization_id, self.game_id, team_id),
                )
                player_rows = cur.fetchall()
                player_values = self._load_player_values(cur, team_id)
                team_values = self._load_team_values(cur, team_id)

        players = [
            {
                "id": participation_id,
                "name": (
                    f"{name} ({position})"
                    if position
                    else str(name or "Unknown")
                ),
                "jersey": jersey or "",
                "stats": player_values.get(participation_id, {}),
            }
            for participation_id, jersey, position, name in player_rows
        ]
        self.player_grids = self._build_category_grids(
            self.player_category_tabs,
            self.player_definitions,
            players,
            "Player",
            "player",
        )

        team_entity = [{
            "id": team_id,
            "name": self.team_selector.currentText(),
            "jersey": "",
            "stats": team_values,
        }]
        self.team_grids = self._build_category_grids(
            self.team_category_tabs,
            self.team_definitions,
            team_entity,
            "Team",
            "team",
        )
        self.status_label.setText(
            f"{len(players)} game-available player(s) loaded for "
            f"{self.team_selector.currentText()}. "
            "Existing accepted game totals are prefilled; coach-entered values take precedence."
        )

    def _save_player_entry(self, cur, participation_id, code, value):
        definition_id = self.player_definition_ids.get(code)
        if definition_id is None:
            raise ValueError(f"Unknown player statistic: {code}")

        cur.execute(
            """
            SELECT id
            FROM player_stat_credits
            WHERE organization_id = %s
              AND game_id = %s
              AND game_player_participation_id = %s
              AND stat_definition_id = %s
              AND play_id IS NULL
              AND data_origin = %s
              AND record_status = 'accepted'
            ORDER BY id
            """,
            (
                self.organization_id,
                self.game_id,
                participation_id,
                definition_id,
                self.player_data_origin,
            ),
        )
        existing = cur.fetchall()
        if value is None:
            if existing:
                cur.execute(
                    """
                    DELETE FROM player_stat_credits
                    WHERE id = ANY(%s)
                      AND organization_id = %s
                    """,
                    ([row[0] for row in existing], self.organization_id),
                )
            return

        if existing:
            cur.execute(
                """
                UPDATE player_stat_credits
                SET stat_value = %s,
                    created_by_user_id = COALESCE(%s, created_by_user_id),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s AND organization_id = %s
                """,
                (value, self.user_id, existing[0][0], self.organization_id),
            )
            if len(existing) > 1:
                cur.execute(
                    """
                    DELETE FROM player_stat_credits
                    WHERE id = ANY(%s)
                      AND organization_id = %s
                    """,
                    ([row[0] for row in existing[1:]], self.organization_id),
                )
        else:
            cur.execute(
                """
                INSERT INTO player_stat_credits (
                    organization_id,
                    game_id,
                    game_player_participation_id,
                    play_id,
                    stat_definition_id,
                    stat_value,
                    data_origin,
                    created_by_user_id
                )
                VALUES (%s, %s, %s, NULL, %s, %s, %s, %s)
                """,
                (
                    self.organization_id,
                    self.game_id,
                    participation_id,
                    definition_id,
                    value,
                    self.player_data_origin,
                    self.user_id,
                ),
            )

    def _save_team_entry(self, cur, team_id, code, value):
        definition_id = self.team_definition_ids.get(code)
        if definition_id is None:
            raise ValueError(f"Unknown team statistic: {code}")

        cur.execute(
            """
            SELECT id
            FROM team_game_stat_records
            WHERE organization_id = %s
              AND game_id = %s
              AND team_id = %s
              AND stat_definition_id = %s
              AND data_origin = %s
              AND record_status = 'accepted'
            ORDER BY id
            """,
            (
                self.organization_id,
                self.game_id,
                team_id,
                definition_id,
                self.team_data_origin,
            ),
        )
        existing = cur.fetchall()
        if value is None:
            if existing:
                cur.execute(
                    """
                    DELETE FROM team_game_stat_records
                    WHERE id = ANY(%s)
                      AND organization_id = %s
                    """,
                    ([row[0] for row in existing], self.organization_id),
                )
            return

        if existing:
            cur.execute(
                """
                UPDATE team_game_stat_records
                SET stat_value = %s,
                    created_by_user_id = COALESCE(%s, created_by_user_id),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s AND organization_id = %s
                """,
                (value, self.user_id, existing[0][0], self.organization_id),
            )
            if len(existing) > 1:
                cur.execute(
                    """
                    DELETE FROM team_game_stat_records
                    WHERE id = ANY(%s)
                      AND organization_id = %s
                    """,
                    ([row[0] for row in existing[1:]], self.organization_id),
                )
        else:
            cur.execute(
                """
                INSERT INTO team_game_stat_records (
                    organization_id,
                    game_id,
                    team_id,
                    stat_definition_id,
                    stat_value,
                    data_origin,
                    created_by_user_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    self.organization_id,
                    self.game_id,
                    team_id,
                    definition_id,
                    value,
                    self.team_data_origin,
                    self.user_id,
                ),
            )

    def save_statistics(self):
        team_id = self.team_selector.currentData()
        if team_id is None:
            QMessageBox.warning(self, "Team Required", "Select a game team.")
            return

        try:
            player_entries = []
            for grid in self.player_grids.values():
                player_entries.extend(grid.get_entries(include_blank=True))

            team_entries = []
            for grid in self.team_grids.values():
                team_entries.extend(grid.get_entries(include_blank=True))

            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    for entry in player_entries:
                        participation_id = entry["player_id"]
                        for code, value in entry["values"].items():
                            self._save_player_entry(
                                cur, participation_id, code, value
                            )
                    for entry in team_entries:
                        for code, value in entry["values"].items():
                            self._save_team_entry(
                                cur, team_id, code, value
                            )

            self._refresh_team_grids()
            self.status_label.setText(
                "Player and team game statistics saved successfully."
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Statistics Save Failed",
                f"{type(error).__name__}: {error}\n\n"
                "No partial statistics were committed.",
            )
