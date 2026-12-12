import sys
import csv
import traceback
import psycopg

from PySide6.QtCore import Qt, QDate, QTimer, QEvent, QObject, QThread, Signal
from PySide6.QtGui import QKeySequence, QShortcut

from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QTabWidget,
    QWidget,
    QDialog,
    QMessageBox,
    QFileDialog,
    QTableWidgetItem,

    # Layouts
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,

    # Display elements
    QLabel,
    QFrame,

    # Buttons and inputs
    QPushButton,
    QLineEdit,
    QComboBox,
    QDateEdit,
    QCheckBox,
    QSpinBox,
    QTextEdit,
    QDialogButtonBox,

    # Tables and navigation
    QTableWidget,
    QTableWidgetItem,
    QStackedWidget,
    QScrollArea,
)

from roster_management import RosterManagementDialog
from user_store import authenticate_user, create_user
from database import get_connection
from database_migrations import apply_database_migrations
from backup_manager import create_backup
from play_by_play_import import (
    purge_expired_source_documents,
    stage_reviewed_pbp_preview,
)
from session_store import save_session, load_session, clear_session
from team_management import TeamManagementDialog
from team_statistics_page import TeamStatisticsDialog
from game_statistics_entry import (
    GameStatisticsEntryDialog,
    _resolve_manual_data_origin,
)
from game_participation import (
    GameParticipationDialog,
    sync_game_roster_participants,
)
from player_management import PlayerManagementDialog
from roster_intelligence_review import RosterIntelligenceReviewDialog
from primary_team_roster_page import PlayersWorkspacePage
from play_by_play_import_dialog import PlayByPlayImportDialog
from play_by_play_standalone import PbpWorkbenchWidget
from play_log_calculations import (
    calculate_play_log_updates,
    find_yardline_gain_conflicts,
)
from organization_membership_dialog import OrganizationMembershipDialog
from stat_catalog_management import StatCatalogManagementDialog
from statistics_repository import seed_global_stat_catalog
from player_identity import normalize_team_name, resolve_team, save_team_alias



class _PbpWorkbenchStageWorker(QObject):
    completed = Signal(int)
    failed = Signal(str)

    def __init__(self, organization_id, game_id, preview_payload, user_id):
        super().__init__()
        self.organization_id = organization_id
        self.game_id = game_id
        self.preview_payload = preview_payload
        self.user_id = user_id

    def run(self):
        try:
            batch_id = stage_reviewed_pbp_preview(
                get_connection,
                self.organization_id,
                self.game_id,
                self.preview_payload,
                created_by_user_id=self.user_id,
            )
            self.completed.emit(int(batch_id))
        except Exception as error:
            self.failed.emit(str(error))


class _StartupBackupWorker(QObject):
    completed = Signal(bool, str)

    def run(self):
        try:
            success, message = create_backup()
            if success:
                try:
                    expired_count = purge_expired_source_documents(
                        get_connection, limit=50
                    )
                    if expired_count:
                        message = (
                            f"{message}\nExpired source documents cleaned: "
                            f"{expired_count}."
                        )
                except Exception as retention_error:
                    # Backup success must not be misreported because optional
                    # retention maintenance could not run.
                    print(
                        "Source retention maintenance warning:",
                        retention_error,
                    )
            self.completed.emit(bool(success), str(message or ""))
        except Exception as error:
            self.completed.emit(False, str(error))


class ScreenBoundsFilter(QObject):
    """Keep every top-level application window inside the usable screen area."""

    def eventFilter(self, watched, event):
        if (
            event.type() == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and watched.isWindow()
            and not watched.isMaximized()
        ):
            screen = watched.screen() or QApplication.primaryScreen()
            if screen is not None:
                available = screen.availableGeometry()
                max_width = max(320, available.width() - 32)
                max_height = max(240, available.height() - 48)

                target_width = min(watched.width(), max_width)
                target_height = min(watched.height(), max_height)

                if (
                    target_width != watched.width()
                    or target_height != watched.height()
                ):
                    watched.resize(target_width, target_height)

                frame = watched.frameGeometry()
                if (
                    frame.width() > available.width()
                    or frame.height() > available.height()
                    or not available.contains(frame.topLeft())
                    or not available.contains(frame.bottomRight())
                ):
                    frame = watched.frameGeometry()
                    frame.moveCenter(available.center())
                    watched.move(frame.topLeft())

        return super().eventFilter(watched, event)


class LoginDialog(QDialog):
    def __init__(self):
        super().__init__()

        self.user = None

        self.setWindowTitle("Football Intelligence Platform — Login")
        self.setFixedSize(380, 230)

        layout = QVBoxLayout(self)

        title = QLabel("Football Intelligence Platform")
        title.setStyleSheet(
            "font-size: 18px; font-weight: bold; padding: 8px;"
        )
        layout.addWidget(title)

        layout.addWidget(QLabel("Username"))
        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText("Enter username")
        layout.addWidget(self.username_input)

        layout.addWidget(QLabel("Password"))
        self.password_input = QLineEdit()
        self.password_input.setPlaceholderText("Enter password")
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.returnPressed.connect(self.login)
        layout.addWidget(self.password_input)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(
            QDialogButtonBox.StandardButton.Ok
        ).setText("Log In")

        buttons.accepted.connect(self.login)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.create_account_button = QPushButton("Create Account")
        self.create_account_button.clicked.connect(self.open_create_account)
        layout.addWidget(self.create_account_button)


    def open_create_account(self):
        dialog = CreateAccountDialog(self)
        dialog.exec()

    def login(self):
        username = self.username_input.text().strip()
        password = self.password_input.text()

        if not username or not password:
            QMessageBox.warning(
                self,
                "Missing Information",
                "Enter both your username and password.",
            )
            return

        try:
            user = authenticate_user(username, password)
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Login Error",
                f"Could not connect to the account database.\n\n{error}",
            )
            return

        if user is None:
            QMessageBox.warning(
                self,
                "Login Failed",
                "Incorrect username or password.",
            )
            self.password_input.clear()
            self.password_input.setFocus()
            return

        self.user = user
        self.accept()



class CreateGameDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.setWindowTitle("Create Game")
        self.setMinimumWidth(350)

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("Opponent / Game Name"))

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Example: Florida A&M 2026")
        layout.addWidget(self.name_input)

        buttons = QHBoxLayout()

        create_button = QPushButton("Create Game")
        cancel_button = QPushButton("Cancel")

        create_button.clicked.connect(self.accept)
        cancel_button.clicked.connect(self.reject)

        buttons.addWidget(create_button)
        buttons.addWidget(cancel_button)

        layout.addLayout(buttons)

    def get_game_name(self):
        return self.name_input.text().strip()



class GameSetupDialog(QDialog):
    def __init__(self, parent=None, game_data=None, teams=None):
        super().__init__(parent)

        self.setWindowTitle("Game Setup")
        self.setMinimumWidth(500)
        self.teams = teams or []

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("Game Name"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Example: FAMU 2026")
        layout.addWidget(self.name_input)

        layout.addWidget(QLabel("Opponent (legacy display field)"))
        self.opponent_input = QLineEdit()
        self.opponent_input.setPlaceholderText("Example: Florida A&M")
        layout.addWidget(self.opponent_input)

        layout.addWidget(QLabel("Home Team"))
        self.home_team_input = QComboBox()
        self.home_team_input.setEditable(True)
        self.home_team_input.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.home_team_input.addItem("Unassigned", None)
        for team_id, team_name in self.teams:
            self.home_team_input.addItem(team_name, team_id)
        layout.addWidget(self.home_team_input)

        layout.addWidget(QLabel("Away Team"))
        self.away_team_input = QComboBox()
        self.away_team_input.setEditable(True)
        self.away_team_input.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.away_team_input.addItem("Unassigned", None)
        for team_id, team_name in self.teams:
            self.away_team_input.addItem(team_name, team_id)
        layout.addWidget(self.away_team_input)

        layout.addWidget(QLabel("Venue / Stadium"))
        self.venue_input = QLineEdit()
        self.venue_input.setPlaceholderText("Optional stadium or venue")
        layout.addWidget(self.venue_input)

        layout.addWidget(QLabel("Season"))
        self.season_input = QSpinBox()
        self.season_input.setRange(2000, 2100)
        self.season_input.setValue(2026)
        layout.addWidget(self.season_input)

        layout.addWidget(QLabel("Game Date"))
        self.date_known = QCheckBox("I know the game date")
        layout.addWidget(self.date_known)

        self.date_input = QDateEdit()
        self.date_input.setCalendarPopup(True)
        self.date_input.setDate(QDate.currentDate())
        self.date_input.setEnabled(False)
        self.date_known.toggled.connect(self.date_input.setEnabled)
        layout.addWidget(self.date_input)

        layout.addWidget(QLabel("Location Designation"))
        self.location_input = QComboBox()
        self.location_input.setEditable(True)
        self.location_input.addItems(["", "Home", "Away", "Neutral"])
        self.location_input.setCurrentText("")
        layout.addWidget(self.location_input)

        layout.addWidget(QLabel("Scouting Focus"))
        self.focus_input = QComboBox()
        self.focus_input.addItems(["All", "Offense", "Defense", "Special Teams"])
        layout.addWidget(self.focus_input)

        layout.addWidget(QLabel("General Notes"))
        self.notes_input = QTextEdit()
        self.notes_input.setPlaceholderText("Enter general scouting notes about this game...")
        self.notes_input.setMaximumHeight(110)
        layout.addWidget(self.notes_input)

        layout.addWidget(QLabel("Pre-create empty play records (0–500)"))
        self.initial_play_count_input = QSpinBox()
        self.initial_play_count_input.setRange(0, 500)
        self.initial_play_count_input.setValue(0)
        self.initial_play_count_input.setToolTip(
            "Create this many saved blank Play Log rows when the game is created."
        )
        layout.addWidget(self.initial_play_count_input)

        buttons = QHBoxLayout()
        save_button = QPushButton("Save Game Setup")
        cancel_button = QPushButton("Cancel")
        save_button.clicked.connect(self._validate_and_accept)
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(save_button)
        buttons.addWidget(cancel_button)
        layout.addLayout(buttons)

        if game_data:
            self.initial_play_count_input.setEnabled(False)
            self.initial_play_count_input.setToolTip(
                "Pre-created plays are configured only when a game is first created."
            )
            self.name_input.setText(game_data.get("name") or "")
            self.opponent_input.setText(game_data.get("opponent") or "")
            self.venue_input.setText(game_data.get("venue") or "")
            if game_data.get("season"):
                self.season_input.setValue(game_data["season"])
            if game_data.get("game_date"):
                self.date_known.setChecked(True)
                date = game_data["game_date"]
                self.date_input.setDate(QDate(date.year, date.month, date.day))
            self.location_input.setCurrentText(game_data.get("location") or "")
            self.focus_input.setCurrentText(game_data.get("scouting_focus") or "All")
            self.notes_input.setPlainText(game_data.get("general_notes") or "")
            self._select_team(self.home_team_input, game_data.get("home_team_id"))
            self._select_team(self.away_team_input, game_data.get("away_team_id"))

    @staticmethod
    def _select_team(combo, team_id):
        if team_id is None:
            combo.setCurrentIndex(0)
            return
        index = combo.findData(team_id)
        if index >= 0:
            combo.setCurrentIndex(index)

    @staticmethod
    def _team_value(combo):
        team_name = combo.currentText().strip()
        if not team_name or team_name == "Unassigned":
            return None, None
        index = combo.currentIndex()
        selected_text = combo.itemText(index) if index >= 0 else ""
        team_id = (
            combo.itemData(index)
            if selected_text.casefold() == team_name.casefold()
            else None
        )
        return team_id, team_name

    def _validate_and_accept(self):
        home_id, home_name = self._team_value(self.home_team_input)
        away_id, away_name = self._team_value(self.away_team_input)
        if home_name and away_name and (
            (home_id is not None and home_id == away_id)
            or (home_id is None and away_id is None and home_name.casefold() == away_name.casefold())
        ):
            QMessageBox.warning(
                self,
                "Invalid Game Teams",
                "Home Team and Away Team must be different.",
            )
            return
        self.accept()

    def get_game_data(self):
        home_team_id, home_team_name = self._team_value(self.home_team_input)
        away_team_id, away_team_name = self._team_value(self.away_team_input)
        return {
            "name": self.name_input.text().strip(),
            "opponent": self.opponent_input.text().strip(),
            "home_team_id": home_team_id,
            "home_team_name": home_team_name,
            "away_team_id": away_team_id,
            "away_team_name": away_team_name,
            "venue": self.venue_input.text().strip() or None,
            "season": self.season_input.value(),
            "game_date": (
                self.date_input.date().toString("yyyy-MM-dd")
                if self.date_known.isChecked()
                else None
            ),
            "location": self.location_input.currentText().strip() or None,
            "scouting_focus": self.focus_input.currentText(),
            "general_notes": self.notes_input.toPlainText().strip(),
            "initial_play_count": self.initial_play_count_input.value(),
        }



class CreateAccountDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.setWindowTitle("Create Account")
        self.setFixedSize(400, 320)

        layout = QVBoxLayout(self)

        title = QLabel("Create Your Account")
        title.setStyleSheet(
            "font-size: 18px; font-weight: bold; padding: 8px;"
        )
        layout.addWidget(title)

        layout.addWidget(QLabel("Username"))
        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText("Choose a username")
        layout.addWidget(self.username_input)

        layout.addWidget(QLabel("Password"))
        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText(
            "At least 12 characters"
        )
        layout.addWidget(self.password_input)

        layout.addWidget(QLabel("Confirm Password"))
        self.confirm_password_input = QLineEdit()
        self.confirm_password_input.setEchoMode(
            QLineEdit.EchoMode.Password
        )
        self.confirm_password_input.setPlaceholderText(
            "Enter the password again"
        )
        self.confirm_password_input.returnPressed.connect(
            self.create_account
        )
        layout.addWidget(self.confirm_password_input)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(
            QDialogButtonBox.StandardButton.Ok
        ).setText("Create Account")

        buttons.accepted.connect(self.create_account)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def create_account(self):
        username = self.username_input.text().strip()
        password = self.password_input.text()
        confirmation = self.confirm_password_input.text()

        if not username or not password or not confirmation:
            QMessageBox.warning(
                self,
                "Missing Information",
                "Complete all three fields.",
            )
            return

        if len(username) > 50:
            QMessageBox.warning(
                self,
                "Invalid Username",
                "Username cannot exceed 50 characters.",
            )
            return

        if len(password) < 12:
            QMessageBox.warning(
                self,
                "Password Too Short",
                "Your password must be at least 12 characters.",
            )
            return

        if password != confirmation:
            QMessageBox.warning(
                self,
                "Passwords Do Not Match",
                "Enter the same password in both password fields.",
            )
            self.confirm_password_input.clear()
            self.confirm_password_input.setFocus()
            return

        try:
            create_user(username, password)
        except ValueError as error:
            QMessageBox.warning(
                self,
                "Could Not Create Account",
                str(error),
            )
            return
        except Exception:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Account Creation Error",
                "The account could not be created. "
                "Check the database connection and try again.",
            )
            return

        QMessageBox.information(
            self,
            "Account Created",
            f"Account '{username}' was created successfully.",
        )
        self.accept()






def optional_int(value, field_name):
    value = value.strip()

    if value == "":
        return None

    try:
        return int(value)
    except ValueError:
        raise ValueError(
            f"{field_name} must be a whole number or left blank."
        )

class StatisticsDialog(QDialog):
    def __init__(self, game_name, organization_id, parent=None):
        self.organization_id = organization_id
        super().__init__(parent)

        self.setWindowTitle(f"Game Statistics — {game_name}")
        self.resize(450, 300)

        layout = QVBoxLayout(self)

        title = QLabel(f"STATISTICS: {game_name}")
        title.setStyleSheet(
            "font-size: 18px; font-weight: bold; padding: 8px;"
        )
        layout.addWidget(title)

        self.stats_grid = QGridLayout()
        layout.addLayout(self.stats_grid)

        self.value_labels = {}

        metrics = [
            ("total", "Total Plays Recorded"),
            ("runs", "Runs"),
            ("passes", "Passes"),
            ("no_plays", "No-Plays"),
            ("untagged", "Untagged Plays"),
            ("run_pct", "Run Percentage"),
            ("pass_pct", "Pass Percentage"),
        ]

        for row, (key, label_text) in enumerate(metrics):
            name_label = QLabel(label_text + ":")
            value_label = QLabel("Loading...")

            value_label.setStyleSheet("font-weight: bold;")

            self.stats_grid.addWidget(name_label, row, 0)
            self.stats_grid.addWidget(value_label, row, 1)

            self.value_labels[key] = value_label

        self.load_statistics(game_name)

    def load_statistics(self, game_name):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
SELECT
    COUNT(*),
    COUNT(*) FILTER (
        WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
    ),
    COUNT(*) FILTER (
        WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
    ),
    COUNT(*) FILTER (
        WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'N'
    ),
    COUNT(*) FILTER (
        WHERE TRIM(COALESCE(rpn, '')) = ''
    )
FROM plays
WHERE game_name = %s
  AND organization_id = %s
""",
                        (game_name, self.organization_id),
                    )

                    total, runs, passes, no_plays, untagged = (
                        cur.fetchone()
                    )

            tagged_run_pass = runs + passes

            if tagged_run_pass:
                run_pct = f"{runs / tagged_run_pass * 100:.1f}%"
                pass_pct = f"{passes / tagged_run_pass * 100:.1f}%"
            else:
                run_pct = "N/A"
                pass_pct = "N/A"

            values = {
                "total": total,
                "runs": runs,
                "passes": passes,
                "no_plays": no_plays,
                "untagged": untagged,
                "run_pct": run_pct,
                "pass_pct": pass_pct,
            }

            for key, value in values.items():
                self.value_labels[key].setText(str(value))

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Statistics Error",
                f"Could not load statistics.\n\n{error}",
            )
            self.close()



class ReportsDialog(QDialog):
    def __init__(
        self,
        game_id,
        game_name,
        organization_id,
        report_type="Game Summary",
        parent=None
    ):
        super().__init__(parent)

        self.game_id = game_id
        self.game_name = game_name
        self.organization_id = organization_id
        self.report_type = report_type

        self.setWindowTitle(
            f"{self.report_type} — {self.game_name}"
        )
        self.resize(650, 500)

        layout = QVBoxLayout(self)

        title = QLabel(
            f"{self.report_type.upper()}: {self.game_name}"
                    )
        title.setStyleSheet(
            "font-size: 18px; font-weight: bold; padding: 8px;"
        )
        layout.addWidget(title)

        self.report_text = QTextEdit()
        self.report_text.setReadOnly(True)
        layout.addWidget(self.report_text)

        export_button = QPushButton("Export Plays to CSV")
        export_button.clicked.connect(self.export_csv)
        layout.addWidget(export_button)

        self.load_report()

    def load_report(self):
        if self.report_type == "Situational Report":
            self.load_situational_report()
            self.append_statistical_box_score()
            return
        if self.report_type == "Offensive Report":
            self.load_offensive_report()
            self.append_statistical_box_score()
            return
        if self.report_type == "Defensive Report":
            self.load_defensive_report()
            self.append_statistical_box_score()
            return


        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            COUNT(*),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            ),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'N'
                            ),
                            COUNT(*) FILTER (
                                WHERE TRIM(COALESCE(rpn, '')) = ''
                            ),
                            AVG(yards_gained) FILTER (
                                WHERE yards_gained IS NOT NULL
                                  AND UPPER(TRIM(COALESCE(rpn, '')))
                                      IN ('R', 'P')
                            )
                        FROM plays
WHERE game_id = %s
  AND organization_id = %s
                        """,
                        (self.game_id, self.organization_id),
                    )

                    total, runs, passes, no_plays, untagged, avg_yards = (
                        cur.fetchone()
                    )

            run_pass_total = runs + passes

            if run_pass_total:
                run_pct = runs / run_pass_total * 100
                pass_pct = passes / run_pass_total * 100
            else:
                run_pct = pass_pct = None

            def percentage(value):
                return f"{value:.1f}%" if value is not None else "N/A"

            average_text = (
                f"{avg_yards:.2f} yards"
                if avg_yards is not None
                else "N/A"
            )

            report = [
                f"Game: {self.game_name}",
                "",
                "PLAY SUMMARY",
                f"Total plays recorded: {total}",
                f"Runs: {runs}",
                f"Passes: {passes}",
                f"No-plays: {no_plays}",
                f"Untagged plays: {untagged}",
                "",
                "RUN/PASS TENDENCY",
                f"Run percentage: {percentage(run_pct)}",
                f"Pass percentage: {percentage(pass_pct)}",
                "",
                "YARDAGE",
                f"Average yards gained on recorded runs/passes: "
                f"{average_text}",
                "",
                "NOTES",
                "Run/pass percentages exclude no-plays and untagged plays.",
                "Average yardage excludes plays with missing yardage and "
                "no-plays.",
            ]

            self.report_text.setPlainText("\n".join(report))
            self.append_statistical_box_score()

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Report Error",
                f"Could not generate the report.\n\n{error}",
            )
            self.close()

    def append_statistical_box_score(self):
        """Append accepted player and team stat records to every game report."""
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    player_origin = _resolve_manual_data_origin(
                        cur, "player_stat_credits"
                    )
                    team_origin = _resolve_manual_data_origin(
                        cur, "team_game_stat_records"
                    )
                    cur.execute(
                        """
                        SELECT
                            t.name,
                            sd.stat_name,
                            sd.aggregation_method,
                            r.stat_value,
                            r.data_origin
                        FROM team_game_stat_records r
                        JOIN teams t
                          ON t.id = r.team_id
                         AND t.organization_id = r.organization_id
                        JOIN stat_definitions sd
                          ON sd.id = r.stat_definition_id
                        WHERE r.organization_id = %s
                          AND r.game_id = %s
                          AND r.record_status = 'accepted'
                        ORDER BY t.name, sd.category, sd.stat_name
                        """,
                        (self.organization_id, self.game_id),
                    )
                    team_rows = cur.fetchall()

                    cur.execute(
                        """
                        SELECT
                            t.name,
                            p.full_name,
                            sd.stat_name,
                            sd.aggregation_method,
                            c.stat_value,
                            c.play_id,
                            c.data_origin
                        FROM player_stat_credits c
                        JOIN game_player_participation gp
                          ON gp.id = c.game_player_participation_id
                         AND gp.organization_id = c.organization_id
                        JOIN teams t
                          ON t.id = gp.team_id
                         AND t.organization_id = gp.organization_id
                        JOIN players p
                          ON p.id = gp.player_id
                         AND p.organization_id = gp.organization_id
                        JOIN stat_definitions sd
                          ON sd.id = c.stat_definition_id
                        WHERE c.organization_id = %s
                          AND c.game_id = %s
                          AND c.record_status = 'accepted'
                        ORDER BY t.name, p.full_name, sd.category, sd.stat_name
                        """,
                        (self.organization_id, self.game_id),
                    )
                    player_rows = cur.fetchall()

            team_groups = {}
            for team, stat_name, aggregation, value, origin in team_rows:
                key = (team, stat_name, aggregation)
                team_groups.setdefault(key, []).append(
                    (float(value or 0), origin)
                )

            player_groups = {}
            for team, player, stat_name, aggregation, value, play_id, origin in player_rows:
                key = (team, player, stat_name, aggregation)
                player_groups.setdefault(key, []).append(
                    (float(value or 0), play_id, origin)
                )

            def aggregate(values, aggregation):
                if not values:
                    return 0.0
                if aggregation == "max":
                    return max(values)
                if aggregation == "min":
                    return min(values)
                if aggregation == "average":
                    return sum(values) / len(values)
                return sum(values)

            report = [
                "",
                "TEAM STATISTICS",
            ]
            if not team_groups:
                report.append("No accepted team statistical records.")
            else:
                for (team, stat_name, aggregation), records in sorted(team_groups.items()):
                    manual_values = [
                        value for value, origin in records
                        if origin == team_origin
                    ]
                    selected_values = (
                        manual_values if manual_values
                        else [value for value, _origin in records]
                    )
                    report.append(
                        f"{team} — {stat_name}: "
                        f"{aggregate(selected_values, aggregation):g}"
                    )

            report.extend(["", "PLAYER STATISTICS"])
            if not player_groups:
                report.append("No accepted player statistical records.")
            else:
                for (team, player, stat_name, aggregation), records in sorted(player_groups.items()):
                    manual_game_values = [
                        value for value, play_id, origin in records
                        if play_id is None and origin == player_origin
                    ]
                    play_values = [
                        value for value, play_id, _origin in records
                        if play_id is not None
                    ]
                    other_game_values = [
                        value for value, play_id, origin in records
                        if play_id is None and origin != player_origin
                    ]
                    # A coach-entered game total is authoritative over
                    # play-level credits for the same player/stat/game.
                    selected_values = (
                        manual_game_values[:1]
                        if manual_game_values
                        else play_values if play_values
                        else other_game_values[:1]
                    )
                    if not selected_values:
                        continue
                    report.append(
                        f"{team} — {player} — {stat_name}: "
                        f"{aggregate(selected_values, aggregation):g}"
                    )

            existing = self.report_text.toPlainText().rstrip()
            self.report_text.setPlainText(
                existing + "\n" + "\n".join(report)
            )
        except Exception as error:
            traceback.print_exc()
            # A report should remain usable if no statistics have been
            # recorded yet or an optional statistical source is unavailable.
            existing = self.report_text.toPlainText().rstrip()
            self.report_text.setPlainText(
                existing
                + "\n\nSTATISTICAL RECORDS"
                + f"\nUnable to load player/team statistical records: {error}"
            )

    def load_situational_report(self):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:

                    # DOWN AND DISTANCE BREAKDOWN
                    cur.execute(
                        """
                        SELECT
                            down,
                            CASE
                                WHEN distance BETWEEN 1 AND 3
                                    THEN 'Short (1-3)'
                                WHEN distance BETWEEN 4 AND 6
                                    THEN 'Medium (4-6)'
                                WHEN distance >= 7
                                    THEN 'Long (7+)'
                            END AS distance_group,
                            COUNT(*),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            )
                        FROM plays
                        WHERE game_id = %s
                          AND organization_id = %s
                          AND down IS NOT NULL
                          AND distance >= 1
                        GROUP BY down, distance_group
                        ORDER BY down, MIN(distance)
                        """,
                        (self.game_id, self.organization_id),
                    )

                    down_distance_rows = cur.fetchall()

                    # QUARTER BREAKDOWN
                    cur.execute(
                        """
                        SELECT
                            quarter,
                            COUNT(*),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            )
                        FROM plays
                        WHERE game_id = %s
                          AND organization_id = %s
                          AND quarter IS NOT NULL
                        GROUP BY quarter
                        ORDER BY quarter
                        """,
                        (self.game_id, self.organization_id),
                    )

                    quarter_rows = cur.fetchall()

                    # FIELD POSITION BREAKDOWN
                    cur.execute(
                        """
                        SELECT
                            CASE
                                WHEN yardline BETWEEN -20 AND -1
                                    THEN 'Own 1-20'
                                WHEN yardline BETWEEN -49 AND -21
                                    THEN 'Own 21-49'
                                WHEN yardline = 50
                                    THEN 'Midfield'
                                WHEN yardline BETWEEN 21 AND 49
                                    THEN 'Opp 21-49'
                                WHEN yardline BETWEEN 1 AND 20
                                    THEN 'Opp 1-20'
                            END AS field_zone,

                            CASE
                                WHEN yardline BETWEEN -20 AND -1 THEN 1
                                WHEN yardline BETWEEN -49 AND -21 THEN 2
                                WHEN yardline = 50 THEN 3
                                WHEN yardline BETWEEN 21 AND 49 THEN 4
                                WHEN yardline BETWEEN 1 AND 20 THEN 5
                            END AS zone_order,

                            COUNT(*),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            )
                        FROM plays
                        WHERE game_id = %s
                          AND organization_id = %s
                          AND yardline IS NOT NULL
                          AND yardline <> 0
                        GROUP BY field_zone, zone_order
                        ORDER BY zone_order
                        """,
                        (self.game_id, self.organization_id),
                    )

                    field_rows = cur.fetchall()

            # REPORT FORMATTING
            report = [
                f"GAME: {self.game_name}",
                "",
                "SITUATIONAL SCOUTING REPORT",
                "",
                "DOWN AND DISTANCE TENDENCIES",
            ]

            def add_tendency_section(rows, labels):
                if not rows:
                    report.append("No recorded data available.")
                    report.append("")
                    return

                for row in rows:
                    plays = row[-3]
                    runs = row[-2]
                    passes = row[-1]

                    run_pass_total = runs + passes

                    if run_pass_total:
                        run_pct = runs / run_pass_total * 100
                        pass_pct = passes / run_pass_total * 100
                    else:
                        run_pct = pass_pct = None

                    report.append(
                        f"{labels(row)} | "
                        f"Plays: {plays} | "
                        f"Runs: {runs} | "
                        f"Passes: {passes} | "
                        f"Run: {run_pct:.1f}% | "
                        f"Pass: {pass_pct:.1f}%"
                        if run_pass_total
                        else (
                            f"{labels(row)} | "
                            f"Plays: {plays} | "
                            f"Runs: {runs} | "
                            f"Passes: {passes} | "
                            "No classified run/pass plays"
                        )
                    )

                report.append("")

            # DOWN AND DISTANCE
            add_tendency_section(
                down_distance_rows,
                lambda row: f"{row[0]} Down / {row[1]}"
            )

            # QUARTER
            report.append("QUARTER BREAKDOWN")

            add_tendency_section(
                quarter_rows,
                lambda row: f"Quarter {row[0]}"
            )

            # FIELD POSITION
            report.append("FIELD POSITION BREAKDOWN")

            add_tendency_section(
                field_rows,
                lambda row: row[0]
            )

            report.extend([
                "NOTES",
                "Run/pass percentages exclude no-plays and untagged plays.",
                "Field position uses the signed yardline system, "
                "with 50 representing midfield.",
                "Distance categories: Short (1-3), Medium (4-6), "
                "Long (7+).",
            ])

            self.report_text.setPlainText("\n".join(report))

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Situational Report Error",
                f"Could not generate the situational report.\n\n{error}",
            )
            self.close()


    def load_offensive_report(self):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:

                    # Overall offensive production
                    cur.execute(
                    """
                    SELECT
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'N'
                        ),
                        COUNT(*) FILTER (
                            WHERE TRIM(COALESCE(rpn, '')) = ''
                        ),
                        COALESCE(SUM(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ), 0),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        MAX(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COALESCE(SUM(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ), 0),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        MAX(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, '')))
                                IN ('R', 'P')
                        )
                        FROM plays
                        WHERE game_id = %s
                        AND organization_id = %s
                        """,
                        (self.game_id, self.organization_id),
                    )

                    (
                        runs, passes, no_plays, untagged,
                        run_yards, run_avg, longest_run,
                        pass_yards, pass_avg, longest_pass,
                        overall_avg
                    ) = cur.fetchone()

                # Run/pass production by down
                    cur.execute(
                        """
                        SELECT
                        down,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        )
                    FROM plays
                    WHERE game_id = %s
                      AND organization_id = %s
                      AND down IS NOT NULL
                      AND UPPER(TRIM(COALESCE(rpn, ''))) IN ('R', 'P')
                    GROUP BY down
                    ORDER BY down
                    """,
                        (self.game_id, self.organization_id),
                    )

                    down_rows = cur.fetchall()

                # Run/pass production by quarter
                    cur.execute(
                        """
                        SELECT
                        quarter,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        )
                    FROM plays
                    WHERE game_id = %s
                      AND organization_id = %s
                      AND quarter IS NOT NULL
                      AND UPPER(TRIM(COALESCE(rpn, ''))) IN ('R', 'P')
                    GROUP BY quarter
                    ORDER BY quarter
                    """,
                        (self.game_id, self.organization_id),
                )

                    quarter_rows = cur.fetchall()

        # Formatting helpers
            def average_text(value):
                if value is None:
                    return "N/A"
                return f"{value:.2f} yards"

            def longest_text(value):
                if value is None:
                    return "N/A"
                return f"{value} yards"

            def tendency_text(runs, passes):
                total = runs + passes
                if total == 0:
                    return "No classified plays"

                run_pct = runs / total * 100
                pass_pct = passes / total * 100

                return (
                    f"Runs: {runs} ({run_pct:.1f}%) | "
                    f"Passes: {passes} ({pass_pct:.1f}%)"
                )

            # Build report
            total_plays = runs + passes
            report = [
                f"GAME: {self.game_name}",
                "",
                "OFFENSIVE SCOUTING REPORT",
                "",
                "OFFENSIVE OVERVIEW",
                f"Total classified offensive plays: {total_plays}",
                f"Run plays: {runs}",
                f"Pass plays: {passes}",
                f"Run/pass distribution: {tendency_text(runs, passes)}",
                f"Average yards per play: {average_text(overall_avg)}",
                "",
                "RUSHING PRODUCTION",
                f"Total rushing yards: {run_yards}",
                f"Average yards per run: {average_text(run_avg)}",
                f"Longest recorded run: {longest_text(longest_run)}",
                "",
                "PASSING PRODUCTION",
                f"Total passing yards: {pass_yards}",
                f"Average yards per pass: {average_text(pass_avg)}",
                f"Longest recorded pass: {longest_text(longest_pass)}",
                "",
                "RUN/PASS TENDENCIES BY DOWN",
            ]

            if down_rows:
                for row in down_rows:
                    down, down_runs, down_passes, down_run_avg, down_pass_avg = row

                    report.append(
                        f"{down} Down | "
                        f"{tendency_text(down_runs, down_passes)}"
                    )
                    report.append(
                        f"    Average yards — Run: {average_text(down_run_avg)} | "
                        f"Pass: {average_text(down_pass_avg)}"
                    )
            else:
                report.append("No down data available.")

            report.extend([
                "",
                "RUN/PASS PRODUCTION BY QUARTER",
            ])

            if quarter_rows:
                for row in quarter_rows:
                    quarter, q_runs, q_passes, q_run_avg, q_pass_avg = row

                    report.append(
                        f"Quarter {quarter} | "
                        f"{tendency_text(q_runs, q_passes)}"
                    )
                    report.append(
                        f"    Average yards — Run: {average_text(q_run_avg)} | "
                        f"Pass: {average_text(q_pass_avg)}"
                    )
            else:
                report.append("No quarter data available.")

            report.extend([
                "",
                "DATA QUALITY",
                f"No-plays recorded: {no_plays}",
                f"Untagged plays: {untagged}",
                "",
                "NOTES",
                "Run/pass tendencies exclude no-plays and untagged plays.",
            "Yardage averages exclude plays with missing yardage.",
            "Passing production represents recorded yards, not completion percentage.",
            "This report uses only fields currently recorded in the database.",
        ])

            self.report_text.setPlainText("\n".join(report))

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Offensive Report Error",
                f"Could not generate the offensive report:\n{error}"
            )
            self.close()




    def load_defensive_report(self):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:

                # Overall production allowed
                    cur.execute(
                    """
                    SELECT
                        COUNT(*),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'N'
                        ),
                        COUNT(*) FILTER (
                            WHERE TRIM(COALESCE(rpn, '')) = ''
                        ),
                        COALESCE(SUM(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, '')))
                                IN ('R', 'P')
                        ), 0),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, '')))
                                IN ('R', 'P')
                        ),
                        COALESCE(SUM(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ), 0),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        MAX(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COALESCE(SUM(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ), 0),
                        AVG(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        MAX(yards_gained) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        )
                    FROM plays
                    WHERE game_id = %s
                      AND organization_id = %s
                    """,
                        (self.game_id, self.organization_id),
                    )

                    (
                        total, runs, passes, no_plays, untagged,
                        total_yards, overall_avg,
                        run_yards, run_avg, longest_run,
                        pass_yards, pass_avg, longest_pass
                    ) = cur.fetchone()

                    # Yardage allowed by down
                    cur.execute(
                        """
                        SELECT
                        down,
                        COUNT(*),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        AVG(yards_gained),
                        SUM(yards_gained)
                    FROM plays
                    WHERE game_id = %s
                      AND organization_id = %s
                      AND down IS NOT NULL
                      AND UPPER(TRIM(COALESCE(rpn, ''))) IN ('R', 'P')
                    GROUP BY down
                    ORDER BY down
                    """,
                        (self.game_id, self.organization_id),
                    )

                    down_rows = cur.fetchall()

                # Yardage allowed by quarter
                    cur.execute(
                    """
                    SELECT
                        quarter,
                        COUNT(*),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        ),
                        AVG(yards_gained),
                        SUM(yards_gained)
                    FROM plays
                    WHERE game_id = %s
                      AND organization_id = %s
                      AND quarter IS NOT NULL
                      AND UPPER(TRIM(COALESCE(rpn, ''))) IN ('R', 'P')
                    GROUP BY quarter
                    ORDER BY quarter
                    """,
                        (self.game_id, self.organization_id),
                    )

                    quarter_rows = cur.fetchall()

            def average_text(value):
                if value is None:
                    return "N/A"
                return f"{value:.2f} yards"

            def longest_text(value):
                if value is None:
                    return "N/A"
                return f"{value} yards"

            def percentage(value, total_plays):
                if total_plays == 0:
                    return "N/A"
                return f"{value / total_plays * 100:.1f}%"

            report = [
                f"GAME: {self.game_name}",
                "",
            "DEFENSIVE SCOUTING REPORT",
            "",
            "DEFENSIVE OVERVIEW",
            f"Total plays faced: {total}",
            f"Runs faced: {runs}",
            f"Passes faced: {passes}",
            f"No-plays: {no_plays}",
            f"Untagged plays: {untagged}",
            f"Run percentage faced: {percentage(runs, runs + passes)}",
            f"Pass percentage faced: {percentage(passes, runs + passes)}",
            "",
            "YARDAGE ALLOWED",
            f"Total recorded yards allowed: {total_yards}",
            f"Average yards allowed per play: {average_text(overall_avg)}",
            "",
            "RUSHING DEFENSE",
            f"Runs faced: {runs}",
            f"Rushing yards allowed: {run_yards}",
            f"Average yards allowed per run: {average_text(run_avg)}",
            f"Longest recorded run allowed: {longest_text(longest_run)}",
            "",
            "PASS DEFENSE",
            f"Passes faced: {passes}",
            f"Passing yards allowed: {pass_yards}",
            f"Average yards allowed per pass: {average_text(pass_avg)}",
            f"Longest recorded pass allowed: {longest_text(longest_pass)}",
            "",
            "YARDAGE ALLOWED BY DOWN",
            ]

            if down_rows:
                for row in down_rows:
                    down, plays, down_runs, down_passes, avg_yards, yards = row

                    report.append(
                        f"{down} Down | Plays: {plays} | "
                        f"Runs: {down_runs} | Passes: {down_passes}"
                    )
                    report.append(
                        f"    Total yards allowed: {yards} | "
                        f"Average yards allowed: {average_text(avg_yards)}"
                    )
            else:
                report.append("No down data available.")

            report.extend([
                "",
                "YARDAGE ALLOWED BY QUARTER",
            ])

            if quarter_rows:
                for row in quarter_rows:
                    quarter, plays, q_runs, q_passes, avg_yards, yards = row

                    report.append(
                        f"Quarter {quarter} | Plays: {plays} | "
                        f"Runs: {q_runs} | Passes: {q_passes}"
                    )
                    report.append(
                        f"    Total yards allowed: {yards} | "
                        f"Average yards allowed: {average_text(avg_yards)}"
                    )
            else:
                report.append("No quarter data available.")

            report.extend([
            "",
            "NOTES",
            "This report measures offensive production against the defense.",
            "Run/pass percentages exclude no-plays and untagged plays.",
            "Yardage averages exclude plays with missing yardage.",
            "Defensive formations, coverages, stops, and individual "
            "player performance are not currently tracked.",
            ])

            self.report_text.setPlainText("\n".join(report))

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Defensive Report Error",
                f"Could not generate the defensive report:\n{error}"
            )
            self.close()







    def export_csv(self):
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Plays",
            f"{self.game_name.replace(' ', '_')}_plays.csv",
            "CSV Files (*.csv)",
        )

        if not file_path:
            return

        if not file_path.lower().endswith(".csv"):
            file_path += ".csv"

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            id,
                            game_name,
                            series_number,
                            play_number,
                            quarter,
                            game_time,
                            down,
                            distance,
                            hash,
                            yardline,
                            rpn,
                            yards_gained,
                            result_reason,
                            created_at
                        FROM plays
                        WHERE game_id = %s AND organization_id = %s
                        ORDER BY series_number, play_number, id
                        """,
                        (self.game_id,  self.organization_id),
                    )

                    rows = cur.fetchall()
                    headers = [column.name for column in cur.description]

            with open(
                file_path,
                "w",
                newline="",
                encoding="utf-8-sig",
            ) as csv_file:
                writer = csv.writer(csv_file)
                writer.writerow(headers)
                writer.writerows(rows)

            QMessageBox.information(
                self,
                "Export Complete",
                f"Exported {len(rows)} plays to:\n{file_path}",
            )

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Export Error",
                f"Could not export plays.\n\n{error}",
            )




class SituationalAnalysisDialog(QDialog):
    def __init__(self, game_id, game_name, organization_id, parent=None):
        super().__init__(parent)

        self.game_id = game_id
        self.game_name = game_name
        self.organization_id = organization_id

        self.rows = []

        self.setWindowTitle(f"Situational Analysis — {game_name}")
        self.resize(850, 600)

        layout = QVBoxLayout(self)

        title = QLabel(f"SITUATIONAL TENDENCIES: {game_name}")
        title.setStyleSheet(
            "font-size: 18px; font-weight: bold; padding: 8px;"
        )
        layout.addWidget(title)

        explanation = QLabel(
            "Groups recorded plays by down and distance. "
            "Only plays with recorded down and distance are included."
        )
        layout.addWidget(explanation)

        self.results = QTextEdit()
        self.results.setReadOnly(True)
        layout.addWidget(self.results)

        export_button = QPushButton("Export Tendencies to CSV")
        export_button.clicked.connect(self.export_csv)
        layout.addWidget(export_button)

        self.load_analysis()

    def load_analysis(self):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            down,
                            distance,
                            COUNT(*) AS total_plays,

                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ) AS runs,

                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            ) AS passes,

                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'N'
                            ) AS no_plays,

                            COUNT(*) FILTER (
                                WHERE TRIM(COALESCE(rpn, '')) = ''
                            ) AS untagged,

                            AVG(yards_gained) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, '')))
                                      IN ('R', 'P')
                                  AND yards_gained IS NOT NULL
                            ) AS average_yards

                        FROM plays
                        WHERE game_id = %s
                          AND organization_id = %s
                          AND down IS NOT NULL
                          AND distance IS NOT NULL
                        GROUP BY down, distance
                        ORDER BY down, distance
                        """,
                        (self.game_id, self.organization_id),
                    )

                    self.rows = cur.fetchall()

            if not self.rows:
                self.results.setPlainText(
                    "No plays have both down and distance recorded yet."
                )
                return

            lines = [
                "DOWN & DISTANCE BREAKDOWN",
                "",
                "Down | Distance | Total | Runs | Passes | "
                "Run % | Pass % | Avg Yards",
                "-" * 78,
            ]

            for (
                down,
                distance,
                total,
                runs,
                passes,
                no_plays,
                untagged,
                average_yards,
            ) in self.rows:

                run_pass_total = runs + passes

                if run_pass_total:
                    run_pct = f"{runs / run_pass_total * 100:.1f}%"
                    pass_pct = f"{passes / run_pass_total * 100:.1f}%"
                else:
                    run_pct = "N/A"
                    pass_pct = "N/A"

                avg_text = (
                    f"{average_yards:.2f}"
                    if average_yards is not None
                    else "N/A"
                )

                lines.append(
                    f"{down} | {distance} | {total} | {runs} | "
                    f"{passes} | {run_pct} | {pass_pct} | {avg_text}"
                )

                lines.append(
                    f"    No-plays: {no_plays} | Untagged: {untagged}"
                )

            lines.extend([
                "",
                "HOW TO READ THIS",
                "Run/pass percentages exclude no-plays and untagged plays.",
                "Average yards excludes missing yardage and untagged play "
                "types.",
                "Small sample sizes can make a tendency misleading.",
            ])

            self.results.setPlainText("\n".join(lines))

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Analysis Error",
                f"Could not load situational analysis.\n\n{error}",
            )
            self.close()

    def export_csv(self):
        if not self.rows:
            QMessageBox.information(
                self,
                "No Data",
                "There are no situational results to export.",
            )
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Situational Analysis",
            f"game_{self.game_id}_tendencies.csv",
            "CSV Files (*.csv)",
        )

        if not file_path:
            return

        if not file_path.lower().endswith(".csv"):
            file_path += ".csv"

        try:
            with open(
                file_path,
                "w",
                newline="",
                encoding="utf-8-sig",
            ) as csv_file:
                writer = csv.writer(csv_file)

                writer.writerow([
                    "Down",
                    "Distance",
                    "Total Plays",
                    "Runs",
                    "Passes",
                    "No-Plays",
                    "Untagged",
                    "Run Percentage",
                    "Pass Percentage",
                    "Average Yards",
                ])

                for row in self.rows:
                    (
                        down,
                        distance,
                        total,
                        runs,
                        passes,
                        no_plays,
                        untagged,
                        average_yards,
                    ) = row

                    denominator = runs + passes

                    run_pct = (
                        round(runs / denominator * 100, 1)
                        if denominator else None
                    )
                    pass_pct = (
                        round(passes / denominator * 100, 1)
                        if denominator else None
                    )

                    writer.writerow([
                        down,
                        distance,
                        total,
                        runs,
                        passes,
                        no_plays,
                        untagged,
                        run_pct,
                        pass_pct,
                        (
                            round(average_yards, 2)
                            if average_yards is not None else None
                        ),
                    ])

            QMessageBox.information(
                self,
                "Export Complete",
                f"Exported {len(self.rows)} down-and-distance groups to:\n"
                f"{file_path}",
            )

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Export Error",
                f"Could not export tendencies.\n\n{error}",
            )


class SeasonReportsDialog(QDialog):
    def __init__(
        self,
        selected_season,
        organization_id,
        report_type="Season Summary",
        parent=None
    ):
        super().__init__(parent)

        self.selected_season = selected_season
        self.organization_id = organization_id
        self.report_type = report_type

        if selected_season == "all":
            self.season_name = "All Seasons"
        elif selected_season == "unassigned":
            self.season_name = "Unassigned Season"
        else:
            self.season_name = str(selected_season)

        self.setWindowTitle(
            f"{report_type} — {self.season_name}"
        )
        self.resize(750, 600)

        layout = QVBoxLayout(self)

        title = QLabel(
            f"{report_type.upper()}: {self.season_name}"
        )
        title.setStyleSheet(
            "font-size: 18px; font-weight: bold; padding: 8px;"
        )
        layout.addWidget(title)

        self.report_text = QTextEdit()
        self.report_text.setReadOnly(True)
        layout.addWidget(self.report_text)

        self.load_report()

    def get_season_filter(self):
        if self.selected_season == "unassigned":
            return "AND g.season IS NULL", []

        if self.selected_season == "all":
            return "", []

        return "AND g.season = %s", [self.selected_season]

    def load_report(self):
        if self.report_type == "Season Tendencies":
            self.load_season_tendencies()
        else:
            self.load_season_summary()

    def load_season_summary(self):
        try:
            season_filter, season_params = self.get_season_filter()

            with get_connection() as conn:
                with conn.cursor() as cur:

                    # Overall season production
                    cur.execute(
                        f"""
                        SELECT
                            COUNT(DISTINCT g.id),
                            COUNT(p.id),

                            COUNT(p.id) FILTER (
                                WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'R'
                            ),

                            COUNT(p.id) FILTER (
                                WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'P'
                            ),

                            COUNT(p.id) FILTER (
                                WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'N'
                            ),

                            COUNT(p.id) FILTER (
                                WHERE TRIM(COALESCE(p.rpn, '')) = ''
                            ),

                            AVG(p.yards_gained) FILTER (
                                WHERE UPPER(TRIM(COALESCE(p.rpn, '')))
                                    IN ('R', 'P')
                                  AND p.yards_gained IS NOT NULL
                            )

                        FROM games g

                        LEFT JOIN plays p
                            ON p.game_id = g.id
                           AND p.organization_id = g.organization_id

                        WHERE g.organization_id = %s
                        {season_filter}
                        """,
                        (self.organization_id, *season_params),
                    )

                    (
                        total_games,
                        total_plays,
                        runs,
                        passes,
                        no_plays,
                        untagged,
                        avg_yards
                    ) = cur.fetchone()

                    # Individual game production
                    cur.execute(
                        f"""
                        SELECT
                            g.name,
                            g.opponent,
                            g.game_date,
                            COUNT(p.id),

                            COUNT(p.id) FILTER (
                                WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'R'
                            ),

                            COUNT(p.id) FILTER (
                                WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'P'
                            ),

                            AVG(p.yards_gained) FILTER (
                                WHERE UPPER(TRIM(COALESCE(p.rpn, '')))
                                    IN ('R', 'P')
                                  AND p.yards_gained IS NOT NULL
                            )

                        FROM games g

                        LEFT JOIN plays p
                            ON p.game_id = g.id
                           AND p.organization_id = g.organization_id

                        WHERE g.organization_id = %s
                        {season_filter}

                        GROUP BY
                            g.id,
                            g.name,
                            g.opponent,
                            g.game_date

                        ORDER BY
                            g.game_date NULLS LAST,
                            g.name
                        """,
                        (self.organization_id, *season_params),
                    )

                    game_rows = cur.fetchall()

            total_games = total_games or 0
            total_plays = total_plays or 0
            runs = runs or 0
            passes = passes or 0
            no_plays = no_plays or 0
            untagged = untagged or 0

            classified = runs + passes

            if classified:
                run_pct = runs / classified * 100
                pass_pct = passes / classified * 100
            else:
                run_pct = pass_pct = None

            def percentage(value):
                return (
                    f"{value:.1f}%"
                    if value is not None
                    else "N/A"
                )

            report = [
                f"REPORT: {self.season_name}",
                "",
                "SEASON OVERVIEW",
                f"Games scouted: {total_games}",
                f"Total plays recorded: {total_plays}",
                f"Run plays: {runs}",
                f"Pass plays: {passes}",
                f"No-plays: {no_plays}",
                f"Untagged plays: {untagged}",
                "",
                "RUN/PASS DISTRIBUTION",
                f"Run percentage: {percentage(run_pct)}",
                f"Pass percentage: {percentage(pass_pct)}",
                "",
                "YARDAGE PRODUCTION",
                (
                    f"Average yards per classified play: "
                    f"{avg_yards:.2f}"
                    if avg_yards is not None
                    else "Average yards per classified play: N/A"
                ),
                "",
                "GAME-BY-GAME PRODUCTION",
            ]

            if game_rows:
                for row in game_rows:
                    (
                        game_name,
                        opponent,
                        game_date,
                        plays,
                        game_runs,
                        game_passes,
                        game_avg
                    ) = row

                    opponent_text = opponent or "Unknown opponent"

                    date_text = (
                        game_date.strftime("%Y-%m-%d")
                        if game_date
                        else "Date unavailable"
                    )

                    report.extend([
                        "",
                        f"{game_name} — {opponent_text}",
                        f"Date: {date_text}",
                        f"Total recorded plays: {plays}",
                        f"Runs: {game_runs}",
                        f"Passes: {game_passes}",
                        (
                            f"Average yards: {game_avg:.2f}"
                            if game_avg is not None
                            else "Average yards: N/A"
                        ),
                    ])
            else:
                report.append("No games available.")

            report.extend([
                "",
                "NOTES",
                "Run/pass percentages exclude no-plays and untagged plays.",
                "Average yardage excludes missing yardage and "
                "unclassified plays.",
                "This report uses only data currently recorded "
                "in the database.",
            ])

            self.report_text.setPlainText("\n".join(report))

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Season Report Error",
                f"Could not generate the season summary.\n\n{error}",
            )
            self.close()

    def load_season_tendencies(self):
        try:
            season_filter, season_params = self.get_season_filter()

            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"""
                        WITH selected_plays AS (
                            SELECT
                                p.down,
                                p.quarter,
                                p.yardline,
                                p.rpn,
                                p.yards_gained

                            FROM games g

                            JOIN plays p
                                ON p.game_id = g.id
                               AND p.organization_id = g.organization_id

                            WHERE g.organization_id = %s
                            {season_filter}
                              AND UPPER(TRIM(COALESCE(p.rpn, '')))
                                  IN ('R', 'P')
                        ),

                        positioned_plays AS (
                            SELECT *,
                                CASE
                                    WHEN yardline = 50
                                        THEN 'Midfield'
                                    WHEN yardline BETWEEN -20 AND -1
                                        THEN 'Own 1-20'
                                    WHEN yardline BETWEEN -49 AND -21
                                        THEN 'Own 21-49'
                                    WHEN yardline BETWEEN 1 AND 20
                                        THEN 'Opponent 1-20'
                                    WHEN yardline BETWEEN 21 AND 49
                                        THEN 'Opponent 21-49'
                                END AS field_position
                            FROM selected_plays
                        ),

                        tendency_rows AS (

                            SELECT
                                1 AS sort_group,
                                down AS sort_order,
                                down::TEXT || ' Down' AS situation,
                                COUNT(*) AS plays,

                                COUNT(*) FILTER (
                                    WHERE UPPER(TRIM(rpn)) = 'R'
                                ) AS runs,

                                COUNT(*) FILTER (
                                    WHERE UPPER(TRIM(rpn)) = 'P'
                                ) AS passes,

                                AVG(yards_gained) AS avg_yards

                            FROM selected_plays
                            WHERE down IS NOT NULL
                            GROUP BY down

                            UNION ALL

                            SELECT
                                2 AS sort_group,
                                quarter AS sort_order,
                                'Quarter ' || quarter AS situation,
                                COUNT(*) AS plays,

                                COUNT(*) FILTER (
                                    WHERE UPPER(TRIM(rpn)) = 'R'
                                ) AS runs,

                                COUNT(*) FILTER (
                                    WHERE UPPER(TRIM(rpn)) = 'P'
                                ) AS passes,

                                AVG(yards_gained) AS avg_yards

                            FROM selected_plays
                            WHERE quarter IS NOT NULL
                            GROUP BY quarter

                            UNION ALL

                            SELECT
                                3 AS sort_group,

                                CASE field_position
                                    WHEN 'Own 1-20' THEN 1
                                    WHEN 'Own 21-49' THEN 2
                                    WHEN 'Midfield' THEN 3
                                    WHEN 'Opponent 21-49' THEN 4
                                    WHEN 'Opponent 1-20' THEN 5
                                END AS sort_order,

                                field_position AS situation,
                                COUNT(*) AS plays,

                                COUNT(*) FILTER (
                                    WHERE UPPER(TRIM(rpn)) = 'R'
                                ) AS runs,

                                COUNT(*) FILTER (
                                    WHERE UPPER(TRIM(rpn)) = 'P'
                                ) AS passes,

                                AVG(yards_gained) AS avg_yards

                            FROM positioned_plays
                            WHERE field_position IS NOT NULL
                            GROUP BY field_position
                        )

                        SELECT
                            situation,
                            plays,
                            runs,
                            passes,
                            avg_yards
                        FROM tendency_rows
                        ORDER BY sort_group, sort_order
                        """,
                        (self.organization_id, *season_params),
                    )

                    results = cur.fetchall()

            report = [
                f"REPORT: {self.season_name}",
                "",
                "SEASON TENDENCIES",
                "",
            ]

            current_section = None

            section_names = {
                1: "DOWN TENDENCIES",
                2: "QUARTER TENDENCIES",
                3: "FIELD POSITION TENDENCIES",
            }

            # The query returns the situation label but not its
            # section number, so divide results by their known order.
            # Re-querying is unnecessary; identify sections by label.
            for situation, plays, runs, passes, avg_yards in results:

                if "Down" in situation:
                    section = "DOWN TENDENCIES"
                elif situation.startswith("Quarter"):
                    section = "QUARTER TENDENCIES"
                else:
                    section = "FIELD POSITION TENDENCIES"

                if section != current_section:
                    report.extend(["", section])
                    current_section = section

                run_pct = runs / plays * 100 if plays else 0
                pass_pct = passes / plays * 100 if plays else 0

                avg_text = (
                    f"{avg_yards:.2f}"
                    if avg_yards is not None
                    else "N/A"
                )

                report.append(
                    f"{situation} | "
                    f"Plays: {plays} | "
                    f"Runs: {runs} ({run_pct:.1f}%) | "
                    f"Passes: {passes} ({pass_pct:.1f}%) | "
                    f"Average yards: {avg_text}"
                )

            if not results:
                report.append("No classified run/pass data available.")

            report.extend([
                "",
                "NOTES",
                "Only plays tagged as runs or passes are included.",
                "Percentages are calculated within each situation.",
                "Field position uses the signed yardline system, "
                "with 50 representing midfield.",
            ])

            self.report_text.setPlainText("\n".join(report))

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Season Tendencies Error",
                f"Could not generate season tendencies.\n\n{error}",
            )
            self.close()






class FootballApp(QMainWindow):
    def __init__(self, current_user):
        super().__init__()

        self.current_user = current_user
        self.organization_id = current_user["organization_id"]

        self.setWindowTitle("Football Model 1.0")
        self.resize(1500, 850)

    # Main application layout
        central = QWidget()
        self.setCentralWidget(central)

        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

    # Main navigation
        navigation = QHBoxLayout()
        navigation.setContentsMargins(15, 12, 15, 12)
        navigation.setSpacing(10)

        app_title = QLabel("FOOTBALL MODEL 1")
        app_title.setStyleSheet(
        "font-size: 18px; font-weight: bold; padding: 5px;"
    )
        navigation.addWidget(app_title)

        navigation.addStretch()

        self.dashboard_button = QPushButton("Dashboard")
        self.games_button = QPushButton("Games")
        self.analysis_button = QPushButton("Analysis")
        self.reports_button = QPushButton("Reports")
        self.settings_button = QPushButton("Settings")
        self.players_button = QPushButton("Players")
        

        # Account controls
        self.account_label = QLabel(
            f"Signed in: {current_user.get('username', 'User')}"
            )

        self.account_label.setStyleSheet("""
            font-size: 12px;
    color: gray;
    padding: 5px;
""")

        self.logout_button = QPushButton("Log Out")
        self.logout_button.setToolTip("Log out of the current account")

        self.nav_buttons = [
            self.dashboard_button,
            self.games_button,
            self.analysis_button,
            self.reports_button,
            self.players_button,
            self.settings_button,
        ]

        for button in self.nav_buttons:
            button.setCheckable(True)
            navigation.addWidget(button)

# Signed-in account and logout
        navigation.addWidget(self.account_label)
        navigation.addWidget(self.logout_button)

        main_layout.addLayout(navigation)

    # Main page container
        self.pages = QStackedWidget()
        main_layout.addWidget(self.pages)

    # Build application pages
        self.dashboard_page = self.build_dashboard_page()
        self.games_page = self.build_games_page()

        self.analysis_page = self.build_analysis_page()

        self.reports_page = self.build_reports_page()

        self.settings_page = self.build_settings_page()
        self.players_page = PlayersWorkspacePage(
            self.organization_id, get_connection, self
        )

        self.pages.addWidget(self.dashboard_page)
        self.pages.addWidget(self.games_page)
        self.pages.addWidget(self.analysis_page)
        self.pages.addWidget(self.reports_page)
        self.pages.addWidget(self.players_page)
        self.pages.addWidget(self.settings_page)

    # Navigation connections
        self.dashboard_button.clicked.connect(
            lambda: self.show_page(0)
        )
        self.games_button.clicked.connect(
            lambda: self.show_page(1)
    )
        self.analysis_button.clicked.connect(
            lambda: self.show_page(2)
        )
        self.reports_button.clicked.connect(
            lambda: self.show_page(3)
    )
        self.players_button.clicked.connect(
            lambda: self.show_page(4)
        )
        self.settings_button.clicked.connect(
            lambda: self.show_page(5)
        )
        self.logout_button.clicked.connect(self.logout)

    # Start on Dashboard
        self.show_page(0)

    # Load game information

        try:
            self.refresh_team_perspectives()
            self.refresh_games()
            self.update_dashboard()
            self.status_label.setText("Connected to PostgreSQL.")
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Database Connection Error",
                f"Could not connect to PostgreSQL.\n\n{error}",
            )
            self.status_label.setText("Database connection failed.")



    def build_dashboard_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(18)

        title = QLabel("Dashboard")
        title.setStyleSheet("font-size: 28px; font-weight: bold;")
        layout.addWidget(title)

        subtitle = QLabel(
        "Your scouting workspace. Review games, track tendencies, "
        "and organize your football analysis."
    )
        subtitle.setStyleSheet("font-size: 14px; color: gray;")
        layout.addWidget(subtitle)

    # Overview cards
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(15)

        self.dashboard_game_count = QLabel("—")
        self.dashboard_play_count = QLabel("—")
        self.dashboard_report_count = QLabel("—")

        cards = [
            ("Games Scouted", self.dashboard_game_count),
            ("Plays Logged", self.dashboard_play_count),
            ("Reports Created", self.dashboard_report_count),
        ]

        for heading, value_label in cards:
            card = QFrame()
            card.setFrameShape(QFrame.Shape.StyledPanel)
            card.setStyleSheet(
                "QFrame {"
                " border: 1px solid #444;"
                " border-radius: 8px;"
                " padding: 12px;"
                "}"
            )

            card_layout = QVBoxLayout(card)

            heading_label = QLabel(heading)
            heading_label.setStyleSheet(
                "font-size: 13px; color: gray; border: none;"
            )

            value_label.setStyleSheet(
                "font-size: 26px; font-weight: bold; border: none;"
            )

            card_layout.addWidget(heading_label)
            card_layout.addWidget(value_label)

            cards_layout.addWidget(card)

        layout.addLayout(cards_layout)

    # Quick actions
        actions_title = QLabel("Quick Actions")
        actions_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 10px;"
        )
        layout.addWidget(actions_title)

        actions_layout = QHBoxLayout()

        open_games_button = QPushButton("Open Games")
        open_games_button.clicked.connect(
            lambda: self.show_page(1)
        )

        create_game_button = QPushButton("Create New Game")
        create_game_button.clicked.connect(self.create_game)

        actions_layout.addWidget(open_games_button)
        actions_layout.addWidget(create_game_button)
        actions_layout.addStretch()

        layout.addLayout(actions_layout)

    # Recent activity area
        activity_title = QLabel("Recent Activity")
        activity_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        layout.addWidget(activity_title)

        self.dashboard_activity = QLabel(
            "Your recent scouting activity will appear here."
        )
        self.dashboard_activity.setStyleSheet(
            "color: gray; padding: 15px;"
        )
        layout.addWidget(self.dashboard_activity)

        layout.addStretch()

        return page


    def build_placeholder_page(self, title_text, description_text):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)

        title = QLabel(title_text)
        title.setStyleSheet("font-size: 28px; font-weight: bold;")

        description = QLabel(description_text)
        description.setStyleSheet("font-size: 14px; color: gray;")

        layout.addWidget(title)
        layout.addWidget(description)
        layout.addStretch()

        return page


    def show_page(self, page_index):
        self.pages.setCurrentIndex(page_index)

        for index, button in enumerate(self.nav_buttons):
            button.setChecked(index == page_index)

        if page_index == 4:
            self.players_page.refresh_all()


    def build_games_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

    # Games heading
        title = QLabel("Games")
        title.setStyleSheet("font-size: 26px; font-weight: bold;")
        layout.addWidget(title)

        layout.addWidget(
            QLabel("Manage games, log plays, and review scouting information.")
        )

    # Team perspective controls the list of games shown, not game identity.
        perspective_layout = QHBoxLayout()
        perspective_layout.addWidget(QLabel("Team Perspective:"))
        self.team_perspective_selector = QComboBox()
        self.team_perspective_selector.addItem("All Teams", None)
        perspective_layout.addWidget(self.team_perspective_selector)
        manage_teams_button = QPushButton("Manage Teams")
        manage_teams_button.clicked.connect(self.open_team_management)
        perspective_layout.addWidget(manage_teams_button)
        team_stats_button = QPushButton("Team Season Stats")
        team_stats_button.clicked.connect(self.open_team_statistics_analysis)
        perspective_layout.addWidget(team_stats_button)
        perspective_layout.addStretch()
        layout.addLayout(perspective_layout)

    # Game selection
        game_layout = QHBoxLayout()
        game_layout.addWidget(QLabel("Game:"))

        self.game_selector = QComboBox()
        self.game_selector.setEditable(False)
        self.game_selector.setMinimumWidth(300)
        game_layout.addWidget(self.game_selector)
        self.team_perspective_selector.currentIndexChanged.connect(
            self.refresh_games
        )
        self.team_perspective_selector.currentIndexChanged.connect(
            self.update_season_analysis
        )

        load_button = QPushButton("Load Game")
        load_button.clicked.connect(self.load_game)
        game_layout.addWidget(load_button)

        manage_game_roster_button = QPushButton("Manage Game Roster")
        manage_game_roster_button.clicked.connect(
            self.manage_game_participation
        )
        game_layout.addWidget(manage_game_roster_button)

        enter_game_stats_button = QPushButton("Enter Game Statistics")
        enter_game_stats_button.clicked.connect(
            self.open_game_statistics_entry
        )
        game_layout.addWidget(enter_game_stats_button)

        import_pbp_button = QPushButton("Import Play-by-Play")
        import_pbp_button.clicked.connect(self.open_play_by_play_import)
        game_layout.addWidget(import_pbp_button)

        create_game_button = QPushButton("Create Game")
        create_game_button.clicked.connect(self.create_game)
        game_layout.addWidget(create_game_button)

        edit_game_button = QPushButton("Edit Game Setup")
        edit_game_button.clicked.connect(self.edit_game_setup)
        game_layout.addWidget(edit_game_button)

        delete_game_button = QPushButton("Delete Game")
        delete_game_button.clicked.connect(self.delete_game)
        game_layout.addWidget(delete_game_button)

        game_layout.addStretch()
        layout.addLayout(game_layout)

    # Internal Games navigation
        self.game_tabs = QTabWidget()
        layout.addWidget(self.game_tabs)

    # ---------------------------------
    # TAB 1: PLAY LOG
    # ---------------------------------

        play_log_page = QWidget()
        play_log_layout = QVBoxLayout(play_log_page)

        self.columns = [
        "Series #",
        "Play #",
        "Quarter",
        "Time",
        "Down",
        "Distance",
        "Hash",
        "Yardline",
        "R/P/N",
        "Yards Gained",
        "Result",
        "Film Verified",
        "Database ID",
        "Possession Team",
        "Action Sequence",
    ]

        self.table = QTableWidget(0, len(self.columns))
        self.table.setHorizontalHeaderLabels(self.columns)
        self.table.setColumnHidden(12, True)
        self.table.setColumnWidth(13, 180)
        self.table.setAlternatingRowColors(True)

        self.table.setSelectionBehavior(
         QTableWidget.SelectionBehavior.SelectRows
        )

        self.table.setEditTriggers(
         QTableWidget.EditTrigger.DoubleClicked
            | QTableWidget.EditTrigger.EditKeyPressed
            | QTableWidget.EditTrigger.AnyKeyPressed
        )

        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(
            self.update_play_detail
        )

        play_log_layout.addWidget(self.table)

    # Autosave state
        self._autosave_suspended = False
        self._pending_autosave_rows = {}
        self._pending_autosave_columns = {}

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(700)
        self._autosave_timer.timeout.connect(
            self.autosave_pending_rows
        )

        self.table.cellChanged.connect(
            self.schedule_row_autosave
        )

    # Play controls
        buttons = QHBoxLayout()

        add_button = QPushButton("Add Play")
        add_button.clicked.connect(self.add_play)
        buttons.addWidget(add_button)

        end_drive_button = QPushButton("End Drive (Ctrl+Shift+E)")
        end_drive_button.setToolTip(
            "End the current drive and prepare the next series of plays."
        )
        end_drive_button.clicked.connect(self.end_current_drive)
        buttons.addWidget(end_drive_button)
        self.end_drive_shortcut = QShortcut(QKeySequence("Ctrl+Shift+E"), self.table)
        self.end_drive_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.end_drive_shortcut.activated.connect(self.end_current_drive)

        save_button = QPushButton("Save Changes")
        save_button.clicked.connect(self.save_changes)
        buttons.addWidget(save_button)

        reload_button = QPushButton("Reload Game")
        reload_button.clicked.connect(self.load_game)
        buttons.addWidget(reload_button)

        delete_button = QPushButton("Delete Selected")
        delete_button.clicked.connect(self.delete_selected)
        buttons.addWidget(delete_button)

        buttons.addStretch()

        play_log_layout.addLayout(buttons)

        self.game_tabs.addTab(play_log_page, "Play Log")



    # ---------------------------------
    # TAB 2: PLAY DETAIL
    # ---------------------------------

        self.play_detail_page = QWidget()
        detail_layout = QVBoxLayout(self.play_detail_page)
        detail_layout.setContentsMargins(15, 15, 15, 15)
        detail_layout.setSpacing(12)

        # Page heading
        detail_title = QLabel("Play Detail")
        detail_title.setStyleSheet(
            "font-size: 24px; font-weight: bold;"
        )

        detail_description = QLabel(
            "Detailed scouting breakdown of the selected play."
        )
        detail_description.setStyleSheet("color: gray;")

        detail_layout.addWidget(detail_title)
        detail_layout.addWidget(detail_description)

        # Selected play information
        self.play_detail_values = {}

        def create_detail_section(title, fields, target_layout):
            section = QFrame()
            section.setFrameShape(QFrame.Shape.StyledPanel)
            section.setStyleSheet("""
                QFrame {
                    border: 1px solid #444;
                    border-radius: 6px;
                    background-color: palette(base);
                }
            """)

            section_layout = QVBoxLayout(section)

            section_title = QLabel(title)
            section_title.setStyleSheet(
                "font-size: 16px; font-weight: bold; "
                "border: none; background: transparent;"
            )

            section_layout.addWidget(section_title)

            grid = QGridLayout()
            grid.setHorizontalSpacing(20)
            grid.setVerticalSpacing(12)

            for index, (field_name, field_key, placeholder) in enumerate(fields):
                row = index // 2
                column = (index % 2) * 2

                field_label = QLabel(field_name)
                field_label.setStyleSheet(
                    "font-weight: bold; border: none;"
                )

                value_label = QLabel(placeholder)
                value_label.setWordWrap(True)
                value_label.setStyleSheet(
                    "border: none; padding: 3px;"
                )

                if field_key:
                    self.play_detail_values[field_key] = value_label

                grid.addWidget(field_label, row, column)
                grid.addWidget(value_label, row, column + 1)

            section_layout.addLayout(grid)
            target_layout.addWidget(section)

        # Situation
        create_detail_section(
            "PLAY SITUATION",
            [
                ("Series", "series", "—"),
                ("Play Number", "play_number", "—"),
                ("Quarter", "quarter", "—"),
                ("Game Time", "game_time", "—"),
                ("Down", "down", "—"),
                ("Distance", "distance", "—"),
                ("Hash", "hash", "—"),
                ("Yardline", "yardline", "—"),
            ],
            detail_layout
        )

        # Offense
        create_detail_section(
            "OFFENSIVE INFORMATION",
            [
                ("Formation", None, "Not configured yet"),
                ("Personnel", None, "Not configured yet"),
                ("Offensive Concept", None, "Not configured yet"),
                ("Motion / Shift", None, "Not configured yet"),
            ],
            detail_layout
        )

        # Defense
        create_detail_section(
            "DEFENSIVE INFORMATION",
            [
                ("Defensive Front", None, "Not configured yet"),
                ("Safety Alignment", None, "Not configured yet"),
                ("Corner Alignment", None, "Not configured yet"),
                ("Coverage", None, "Not configured yet"),
            ],
            detail_layout
        )

        # Play result
        create_detail_section(
            "PLAY RESULT",
            [
                ("Run / Pass / No Play", "rpn", "—"),
                ("Yards Gained", "yards_gained", "—"),
                ("Result", "result", "—"),
                ("Film Verified", "film_verified", "—"),
            ],
            detail_layout
        )

        # Ordered source actions remain attached to one Play Log row.
        action_title = QLabel("ORDERED PLAY ACTIONS")
        action_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 12px;"
        )
        detail_layout.addWidget(action_title)
        action_description = QLabel(
            "Source-ordered actions, player roles, advancement, and any "
            "explicitly supported possession transition for this play."
        )
        action_description.setWordWrap(True)
        action_description.setStyleSheet("color: gray;")
        detail_layout.addWidget(action_description)

        self.play_action_table = QTableWidget(0, 7)
        self.play_action_table.setHorizontalHeaderLabels([
            "Order", "Action", "Player", "Role", "Yards",
            "Field Position", "Possession Change"
        ])
        self.play_action_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.play_action_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.play_action_table.setAlternatingRowColors(True)
        self.play_action_table.horizontalHeader().setStretchLastSection(True)
        self.play_action_table.setMinimumHeight(190)
        detail_layout.addWidget(self.play_action_table)

        # Scouting observations
        observations_frame = QFrame()
        observations_frame.setFrameShape(QFrame.Shape.StyledPanel)
        observations_frame.setStyleSheet("""
            QFrame {
                border: 1px solid #444;
                border-radius: 6px;
                background-color: palette(base);
            }
        """)

        observations_layout = QVBoxLayout(observations_frame)

        observations_title = QLabel("SCOUTING OBSERVATIONS")
        observations_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; border: none;"
        )

        observations_placeholder = QLabel(
            "Scouting notes, defensive reactions, adjustments, "
            "and film references will appear here."
        )
        observations_placeholder.setWordWrap(True)
        observations_placeholder.setMinimumHeight(55)

        observations_layout.addWidget(observations_title)
        observations_layout.addWidget(observations_placeholder)

        detail_layout.addWidget(observations_frame)

        # Custom fields
        custom_frame = QFrame()
        custom_frame.setFrameShape(QFrame.Shape.StyledPanel)
        custom_frame.setStyleSheet("""
            QFrame {
                border: 1px dashed #777;
                border-radius: 6px;
                background-color: palette(base);
            }
        """)

        custom_layout = QVBoxLayout(custom_frame)

        custom_title = QLabel("CUSTOM FIELDS")
        custom_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; border: none;"
        )

        custom_description = QLabel(
            "Organization-created scouting fields will be displayed here."
        )
        custom_description.setWordWrap(True)

        custom_layout.addWidget(custom_title)
        custom_layout.addWidget(custom_description)

        detail_layout.addWidget(custom_frame)
        detail_layout.addStretch()

        detail_scroll = QScrollArea()
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setWidget(self.play_detail_page)

        self.game_tabs.addTab(detail_scroll, "Play Detail")

    # ---------------------------------
    # TAB 3: GAME ANALYTICS
    # ---------------------------------

       # TAB 3: GAME ANALYTICS

        analytics_page = QWidget()

        analytics_scroll = QScrollArea()
        analytics_scroll.setWidgetResizable(True)

        analytics_content = QWidget()
        analytics_layout = QVBoxLayout(analytics_content)

        analytics_scroll.setWidget(analytics_content)

        analytics_page_layout = QVBoxLayout(analytics_page)
        analytics_page_layout.addWidget(analytics_scroll)

# Page heading
        analytics_title = QLabel("Game Analytics")
        analytics_title.setStyleSheet(
            "font-size: 22px; font-weight: bold;"
        )

        analytics_description = QLabel(
        "Review game performance, run/pass tendencies, "
        "and situational information for the selected game."
            )
        analytics_description.setWordWrap(True)

        analytics_layout.addWidget(analytics_title)
        analytics_layout.addWidget(analytics_description)

        self.analytics_perspective_note = QLabel(
            "All Teams shows game-wide totals. Selecting a team shows its "
            "offense from plays explicitly attributed to that team's "
            "possession, plus opponent offensive snaps as defensive work. "
            "Unassigned plays are excluded from both sides and counted separately. "
            "If most plays are unassigned, perspective totals will be incomplete."
        )
        self.analytics_perspective_note.setWordWrap(True)
        self.analytics_perspective_note.setStyleSheet("color: gray;")
        analytics_layout.addWidget(self.analytics_perspective_note)

# GAME OVERVIEW
        overview_title = QLabel("Game Overview")
        overview_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 12px;"
        )
        analytics_layout.addWidget(overview_title)

        overview_grid = QGridLayout()
        overview_grid.setSpacing(12)

        self.analytics_value_labels = {}

        metrics = [
                ("total", "Total Game Plays", "0"),
                ("runs", "Game-wide Run Plays", "0"),
                ("passes", "Game-wide Pass Plays", "0"),
                ("run_pct", "Run Percentage (Classified)", "N/A"),
                ("pass_pct", "Pass Percentage (Classified)", "N/A"),
                ("avg_yards", "Average Yards (Known)", "N/A"),
                ("team_offense_plays", "Team-attributed Offensive Snaps", "Select a team"),
                ("team_offense_runs", "Team-attributed Run Plays", "Select a team"),
                ("team_offense_passes", "Team-attributed Pass Plays", "Select a team"),
                ("defense_plays", "Defensive Snaps", "Select a team"),
                ("defense_runs", "Opponent Run Plays", "Select a team"),
                ("defense_passes", "Opponent Pass Plays", "Select a team"),
                ("avg_yards_allowed", "Average Yards Allowed", "Select a team"),
                ("unassigned_plays", "Unassigned / N-A Possession", "0"),
                ("possession_coverage", "Possession Attribution Coverage", "N/A"),
        ]

        for index, (key, label_text, default_value) in enumerate(metrics):

            card = QFrame()
            card.setFrameShape(QFrame.Shape.StyledPanel)
            card.setStyleSheet("""
                QFrame {
            background-color: #252525;
            border: 1px solid #444444;
            border-radius: 8px;
        }
            """     )

            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(15, 12, 15, 12)

            metric_label = QLabel(label_text)
            metric_label.setStyleSheet(
                "font-size: 12px; color: #bbbbbb; border: none;"
            )

            value_label = QLabel(default_value)
            value_label.setStyleSheet(
                "font-size: 24px; font-weight: bold; "
                "color: white; border: none;"
            )

            card_layout.addWidget(metric_label)
            card_layout.addWidget(value_label)

            row = index // 2
            column = index % 2

            overview_grid.addWidget(card, row, column)

            self.analytics_value_labels[key] = value_label

        analytics_layout.addLayout(overview_grid)

        # ANALYSIS TOOLS
        tools_title = QLabel("Analysis Tools")
        tools_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 15px;"
        )
        analytics_layout.addWidget(tools_title)

        tools_description = QLabel(
            "Open detailed breakdowns of the selected game's statistics "
            "and situational tendencies."
        )
        tools_description.setWordWrap(True)
        analytics_layout.addWidget(tools_description)

        stats_button = QPushButton("View Statistics")
        stats_button.clicked.connect(self.open_statistics)

        situational_button = QPushButton("Situational Analysis")
        situational_button.clicked.connect(
            self.open_situational_analysis
        )

        analytics_layout.addWidget(stats_button)
        analytics_layout.addWidget(situational_button)

# DOWN AND DISTANCE PREVIEW
        tendency_title = QLabel("Down & Distance Tendencies")
        tendency_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 15px;"
            )
        analytics_layout.addWidget(tendency_title)

        tendency_description = QLabel(
            "Run/pass tendencies grouped by down and distance."
            )
        analytics_layout.addWidget(tendency_description)

        self.analytics_situation_table = QTableWidget()
        self.analytics_situation_table.setColumnCount(7)

        self.analytics_situation_table.setHorizontalHeaderLabels([
            "Down",
            "Distance",
    "Plays",
    "Runs",
    "Passes",
    "Run %",
    "Pass %",
        ])

        self.analytics_situation_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )

        self.analytics_situation_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
            )

        self.analytics_situation_table.setMaximumHeight(280)
        self.analytics_situation_table.setAlternatingRowColors(True)

        analytics_layout.addWidget(self.analytics_situation_table)

        player_stats_title = QLabel("Player Statistical Production")
        player_stats_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 18px;"
        )
        analytics_layout.addWidget(player_stats_title)
        player_stats_description = QLabel(
            "Accepted game-level and play-level player credits. Manual game "
            "totals take precedence over play-level totals for the same "
            "player/statistic; official box-score references are excluded."
        )
        player_stats_description.setWordWrap(True)
        player_stats_description.setStyleSheet("color: gray;")
        analytics_layout.addWidget(player_stats_description)

        self.game_player_statistics_table = QTableWidget(0, 7)
        self.game_player_statistics_table.setHorizontalHeaderLabels([
            "Player", "No.", "Team", "Category", "Statistic", "Value", "Basis"
        ])
        self.game_player_statistics_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.game_player_statistics_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.game_player_statistics_table.setAlternatingRowColors(True)
        self.game_player_statistics_table.horizontalHeader().setStretchLastSection(True)
        self.game_player_statistics_table.setMinimumHeight(180)
        analytics_layout.addWidget(self.game_player_statistics_table)

        team_stats_title = QLabel("Team Statistical Production")
        team_stats_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 18px;"
        )
        analytics_layout.addWidget(team_stats_title)
        self.game_team_statistics_table = QTableWidget(0, 5)
        self.game_team_statistics_table.setHorizontalHeaderLabels([
            "Team", "Category", "Statistic", "Value", "Basis"
        ])
        self.game_team_statistics_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.game_team_statistics_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.game_team_statistics_table.setAlternatingRowColors(True)
        self.game_team_statistics_table.horizontalHeader().setStretchLastSection(True)
        self.game_team_statistics_table.setMinimumHeight(150)
        analytics_layout.addWidget(self.game_team_statistics_table)

        analytics_layout.addStretch()

        self.game_tabs.addTab(analytics_page, "Game Analytics")

# Refresh the overview when the selected game changes.
        self.game_selector.currentTextChanged.connect(
        self.update_game_analytics
        )
        self.game_selector.currentTextChanged.connect(
        self.update_down_distance_preview
            )
        self.game_selector.currentIndexChanged.connect(
            lambda _index: self.load_game()
        )

        self.update_game_analytics()
        self.update_down_distance_preview()


    # ---------------------------------
    # TAB 4: GAME REPORTS
    # ---------------------------------

        reports_page = QWidget()
        reports_layout = QVBoxLayout(reports_page)

        # PAGE HEADING
        reports_title = QLabel("Game Reports")
        reports_title.setStyleSheet(
            "font-size: 22px; font-weight: bold;"
        )

        reports_description = QLabel(
            "Generate and review scouting reports using "
            "the recorded data from the selected game."
        )
        reports_description.setWordWrap(True)

        reports_layout.addWidget(reports_title)
        reports_layout.addWidget(reports_description)

        # REPORT SCOPE
        scope_title = QLabel("Report Scope")
        scope_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 15px;"
        )

        scope_description = QLabel(
            "Reports will only use plays recorded for the "
            "currently selected game."
        )
        scope_description.setWordWrap(True)

        reports_layout.addWidget(scope_title)
        reports_layout.addWidget(scope_description)

        # REPORT TYPE
        report_type_title = QLabel("Select Report Type")
        report_type_title.setStyleSheet(
            "font-size: 16px; font-weight: bold; margin-top: 15px;"
        )

        self.report_type_selector = QComboBox()

        self.report_type_selector.addItems([
            "Game Summary",
            "Offensive Report",
            "Defensive Report",
            "Situational Report",
            "Player Report",
            "Custom Report",
        ])

        reports_layout.addWidget(report_type_title)
        reports_layout.addWidget(self.report_type_selector)

        # GENERATE REPORT
        generate_report_button = QPushButton("Generate Report")
        generate_report_button.clicked.connect(self.open_report)

        reports_layout.addWidget(generate_report_button)

        reports_layout.addStretch()

        self.game_tabs.addTab(reports_page, "Game Reports")

    # Status information
        self.status_label = QLabel("Connecting to database...")
        layout.addWidget(self.status_label)

        return page


    def build_analysis_page(self):
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(20, 20, 20, 20)
        page_layout.setSpacing(12)

        # Scrollable content
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(15)

        scroll.setWidget(content)
        page_layout.addWidget(scroll)

        # PAGE HEADING
        title = QLabel("Season Analysis")
        title.setStyleSheet("font-size: 26px; font-weight: bold;")
        layout.addWidget(title)

        description = QLabel(
            "Analyze team performance, tendencies, and production "
            "across multiple games and seasons."
        )
        description.setWordWrap(True)
        description.setStyleSheet("color: gray;")
        layout.addWidget(description)

        team_stats_button = QPushButton("Open Team Statistics")
        team_stats_button.clicked.connect(
            self.open_team_statistics_analysis
        )
        layout.addWidget(team_stats_button)

        # SEASON SELECTION
        season_layout = QHBoxLayout()

        season_label = QLabel("Select Season:")
        self.season_selector = QComboBox()
        self.season_selector.setMinimumWidth(200)

        self.season_selector.addItem("All Seasons", None)

        season_layout.addWidget(season_label)
        season_layout.addWidget(self.season_selector)
        season_layout.addStretch()

        layout.addLayout(season_layout)

        # SEASON OVERVIEW
        overview_title = QLabel("Season Overview")
        overview_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 10px;"
        )
        layout.addWidget(overview_title)

        overview_grid = QGridLayout()
        overview_grid.setSpacing(12)

        self.season_analysis_value_labels = {}

        metrics = [
            ("games", "Games Scouted", "0"),
            ("plays", "Recorded Plays", "0"),
            ("runs", "Run Plays", "0"),
            ("passes", "Pass Plays", "0"),
            ("run_pct", "Run Percentage", "N/A"),
            ("avg_yards", "Average Yards", "N/A"),
        ]

        for index, (key, label_text, default_value) in enumerate(metrics):

            card = QFrame()
            card.setFrameShape(QFrame.Shape.StyledPanel)
            card.setStyleSheet("""
                QFrame {
                background-color: #252525;
                border: 1px solid #444444;
                border-radius: 8px;
                }
            """)

            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(15, 12, 15, 12)

            metric_label = QLabel(label_text)
            metric_label.setStyleSheet(
                "font-size: 12px; color: #bbbbbb; border: none;"
            )

            value_label = QLabel(default_value)
            value_label.setStyleSheet(
                "font-size: 24px; font-weight: bold; "
                "color: white; border: none;"
            )

            card_layout.addWidget(metric_label)
            card_layout.addWidget(value_label)

            row = index // 2
            column = index % 2

            overview_grid.addWidget(card, row, column)

            self.season_analysis_value_labels[key] = value_label

        layout.addLayout(overview_grid)

        # GAME TENDENCIES
        tendencies_title = QLabel("Game Tendencies")
        tendencies_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        layout.addWidget(tendencies_title)

        tendencies_description = QLabel(
            "Review run/pass and yardage tendencies across all recorded plays "
            "in games involving the selected team. When possession is unknown, "
            "these figures remain game-wide rather than being assigned to an offense."
        )
        tendencies_description.setStyleSheet("color: gray;")
        layout.addWidget(tendencies_description)

        self.season_tendencies_table = QTableWidget()
        self.season_tendencies_table.setColumnCount(7)

        self.season_tendencies_table.setHorizontalHeaderLabels([
            "Situation",
            "Plays",
            "Runs",
            "Passes",
            "Run %",
            "Pass %",
            "Average Yards",
        ])

        self.season_tendencies_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )

        self.season_tendencies_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )

        self.season_tendencies_table.setAlternatingRowColors(True)
        self.season_tendencies_table.horizontalHeader().setStretchLastSection(
            True
        )
        self.season_tendencies_table.setMinimumHeight(220)

        layout.addWidget(self.season_tendencies_table)

        # GAME COMPARISON
        comparison_title = QLabel("Game Comparison")
        comparison_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        layout.addWidget(comparison_title)

        comparison_description = QLabel(
            "Compare recorded play production from game to game. Team-side "
            "attribution is shown separately where possession is known."
        )
        comparison_description.setStyleSheet("color: gray;")
        layout.addWidget(comparison_description)

        self.season_game_comparison_table = QTableWidget()
        self.season_game_comparison_table.setColumnCount(7)

        self.season_game_comparison_table.setHorizontalHeaderLabels([
            "Game",
            "Opponent",
            "Date",
            "Plays",
            "Runs",
            "Passes",
            "Average Yards",
        ])

        self.season_game_comparison_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )

        self.season_game_comparison_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )

        self.season_game_comparison_table.setAlternatingRowColors(True)
        self.season_game_comparison_table.horizontalHeader().setStretchLastSection(
            True
        )
        self.season_game_comparison_table.setMinimumHeight(220)

        layout.addWidget(self.season_game_comparison_table)

        # PLAYER ANALYSIS
        player_title = QLabel("Player Analysis")
        player_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        layout.addWidget(player_title)

        player_description = QLabel(
            "Season player production from accepted game and play credits. "
            "Manual game totals take precedence over play-level credits for "
            "the same player/statistic. Official box-score references are excluded."
        )
        player_description.setWordWrap(True)
        player_description.setStyleSheet("color: gray;")
        layout.addWidget(player_description)

        self.season_player_stats_table = QTableWidget(0, 6)
        self.season_player_stats_table.setHorizontalHeaderLabels([
            "Player", "Team", "Category", "Statistic", "Season Value", "Games"
        ])
        self.season_player_stats_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.season_player_stats_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.season_player_stats_table.setAlternatingRowColors(True)
        self.season_player_stats_table.horizontalHeader().setStretchLastSection(True)
        self.season_player_stats_table.setMinimumHeight(220)
        layout.addWidget(self.season_player_stats_table)

        team_analysis_title = QLabel("Team Statistical Production")
        team_analysis_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        layout.addWidget(team_analysis_title)
        team_analysis_description = QLabel(
            "Season team totals from accepted team-game statistical records."
        )
        team_analysis_description.setWordWrap(True)
        team_analysis_description.setStyleSheet("color: gray;")
        layout.addWidget(team_analysis_description)

        self.season_team_stats_table = QTableWidget(0, 5)
        self.season_team_stats_table.setHorizontalHeaderLabels([
            "Team", "Category", "Statistic", "Season Value", "Games"
        ])
        self.season_team_stats_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.season_team_stats_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.season_team_stats_table.setAlternatingRowColors(True)
        self.season_team_stats_table.horizontalHeader().setStretchLastSection(True)
        self.season_team_stats_table.setMinimumHeight(180)
        layout.addWidget(self.season_team_stats_table)

        layout.addStretch()

        self.season_selector.currentIndexChanged.connect(
        self.update_season_analysis
            )

        self.refresh_season_selector()

        return page


    def build_reports_page(self):
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(20, 20, 20, 20)
        page_layout.setSpacing(15)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(15)

        scroll.setWidget(content)
        page_layout.addWidget(scroll)

    # PAGE HEADER
        title = QLabel("Reports")
        title.setStyleSheet(
            "font-size: 26px; font-weight: bold;"
        )
        layout.addWidget(title)

        description = QLabel(
            "Generate and review scouting reports across individual "
            "games and seasons."
        )
        description.setWordWrap(True)
        description.setStyleSheet("color: gray;")
        layout.addWidget(description)

    # GAME REPORT SECTION
        game_title = QLabel("Game Reports")
        game_title.setStyleSheet(
            "font-size: 20px; font-weight: bold; margin-top: 10px;"
        )
        layout.addWidget(game_title)

        game_description = QLabel(
            "Generate reports using the plays recorded for an individual game."
        )
        game_description.setWordWrap(True)
        game_description.setStyleSheet("color: gray;")
        layout.addWidget(game_description)

        game_frame = QFrame()
        game_frame.setFrameShape(QFrame.Shape.StyledPanel)
        game_frame.setStyleSheet("""
            QFrame {
                border: 1px solid #555555;
                border-radius: 8px;
                background-color: palette(base);
            }
        """)

        game_layout = QVBoxLayout(game_frame)
        game_layout.setContentsMargins(15, 15, 15, 15)
        game_layout.setSpacing(10)

        game_label = QLabel("Select Game:")
        game_layout.addWidget(game_label)

        self.central_report_game_selector = QComboBox()
        self.central_report_game_selector.setMinimumHeight(32)
        game_layout.addWidget(self.central_report_game_selector)

        report_label = QLabel("Report Type:")
        game_layout.addWidget(report_label)

        self.central_report_type_selector = QComboBox()
        self.central_report_type_selector.setMinimumHeight(32)

        self.central_report_type_selector.addItems([
         "Game Summary",
            "Offensive Report",
            "Defensive Report",
            "Situational Report",
        ])

        game_layout.addWidget(self.central_report_type_selector)

        generate_game_button = QPushButton("Generate Game Report")
        generate_game_button.setMinimumHeight(38)
        generate_game_button.clicked.connect(
            self.open_central_game_report
        )
        game_layout.addWidget(generate_game_button)

        layout.addWidget(game_frame)

    # SEASON REPORT SECTION
        season_title = QLabel("Season Reports")
        season_title.setStyleSheet(
        "font-size: 20px; font-weight: bold; margin-top: 15px;"
        )
        layout.addWidget(season_title)

        season_frame = QFrame()
        season_frame.setFrameShape(QFrame.Shape.StyledPanel)
        season_frame.setStyleSheet("""
        QFrame {
            border: 1px dashed #777777;
            border-radius: 8px;
            background-color: palette(base);
        }
        """)


        season_layout = QVBoxLayout(season_frame)
        season_layout.setContentsMargins(15, 15, 15, 15)
        season_layout.setSpacing(10)

        season_description = QLabel(
                "Generate reports across all games in a selected season."
                )
        season_description.setWordWrap(True)
        season_description.setStyleSheet("color: gray;")
        season_layout.addWidget(season_description)

        season_label = QLabel("Select Season:")
        season_layout.addWidget(season_label)

        self.central_report_season_selector = QComboBox()
        self.central_report_season_selector.setMinimumHeight(32)
        season_layout.addWidget(self.central_report_season_selector)

        season_report_label = QLabel("Report Type:")
        season_layout.addWidget(season_report_label)

        self.central_season_report_type_selector = QComboBox()
        self.central_season_report_type_selector.setMinimumHeight(32)

        self.central_season_report_type_selector.addItems([
            "Season Summary",
            "Season Tendencies",
            ])

        season_layout.addWidget(self.central_season_report_type_selector)

        generate_season_button = QPushButton("Generate Season Report")
        generate_season_button.setMinimumHeight(38)
        generate_season_button.clicked.connect(
            self.open_central_season_report
            )
        season_layout.addWidget(generate_season_button)

        layout.addWidget(season_frame)



        layout.addStretch()

        self.refresh_central_report_games()
        self.refresh_central_report_seasons()

        return page





    def build_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(18)

        title = QLabel("Settings")
        title.setStyleSheet("font-size: 28px; font-weight: bold;")

        description = QLabel(
            "Manage your organization, scouting data, "
            "and application preferences."
        )
        description.setStyleSheet("font-size: 14px; color: gray;")

        layout.addWidget(title)
        layout.addWidget(description)

        main_team_title = QLabel("Primary Team")
        main_team_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        main_team_description = QLabel(
            "Choose the organization's default team. This sets the initial "
            "team perspective when opening the Games workspace."
        )
        main_team_description.setWordWrap(True)
        self.main_team_setting_selector = QComboBox()
        self.main_team_setting_selector.setMinimumWidth(280)
        main_team_actions = QHBoxLayout()
        save_main_team_button = QPushButton("Save Primary Team")
        save_main_team_button.clicked.connect(self.set_main_team)
        clear_main_team_button = QPushButton("Clear Primary Team")
        clear_main_team_button.clicked.connect(self.clear_main_team)
        main_team_actions.addWidget(save_main_team_button)
        main_team_actions.addWidget(clear_main_team_button)
        main_team_actions.addStretch()
        layout.addWidget(main_team_title)
        layout.addWidget(main_team_description)
        layout.addWidget(self.main_team_setting_selector)
        layout.addLayout(main_team_actions)
        self.refresh_main_team_setting()

        statistics_title = QLabel("Statistics Catalog")
        statistics_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        statistics_description = QLabel(
            "Create organization-specific player and team statistics, "
            "override built-in labels or aggregation, and deactivate stats "
            "that should no longer appear in entry grids."
        )
        statistics_description.setWordWrap(True)
        manage_statistics_button = QPushButton("Manage Custom Statistics")
        manage_statistics_button.clicked.connect(
            self.open_stat_catalog_management
        )
        layout.addWidget(statistics_title)
        layout.addWidget(statistics_description)
        layout.addWidget(manage_statistics_button)

    # Team Management
        team_management_title = QLabel("Team Management")
        team_management_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )

        team_management_description = QLabel(
            "Create, edit, and manage the teams belonging "
            "to your organization."
        )
        team_management_description.setStyleSheet(
            "font-size: 14px; color: gray;"
        )

        team_management_button = QPushButton("Manage Teams")
        team_management_button.setFixedWidth(180)
        team_management_button.clicked.connect(
            self.open_team_management
        )

        layout.addWidget(team_management_title)
        layout.addWidget(team_management_description)
        layout.addWidget(team_management_button)

        membership_title = QLabel("Organization Membership")
        membership_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )
        membership_description = QLabel(
            "Manage active members, preserve account history, and transfer ownership safely."
        )
        membership_description.setStyleSheet("font-size: 14px; color: gray;")
        membership_button = QPushButton("Manage Organization Members")
        membership_button.setFixedWidth(240)
        membership_button.clicked.connect(self.open_organization_membership)
        layout.addWidget(membership_title)
        layout.addWidget(membership_description)
        layout.addWidget(membership_button)

            # Roster Management
        roster_management_title = QLabel("Roster Management")
        roster_management_title.setStyleSheet(
            "font-size: 19px; font-weight: bold; margin-top: 15px;"
        )

        roster_management_description = QLabel(
            "Create and manage team rosters by season."
        )
        roster_management_description.setStyleSheet(
            "font-size: 14px; color: gray;"
        )

        roster_management_button = QPushButton("Manage Rosters")
        roster_management_button.setFixedWidth(180)
        roster_management_button.clicked.connect(
            self.open_roster_management
        )

        layout.addWidget(roster_management_title)
        layout.addWidget(roster_management_description)
        layout.addWidget(roster_management_button)

        intelligence_review_button = QPushButton(
            "Review Shared Roster Intelligence"
        )
        intelligence_review_button.setFixedWidth(260)
        intelligence_review_button.setToolTip(
            "Review terminology and concepts learned from roster sources."
        )
        intelligence_review_button.clicked.connect(
            self.open_roster_intelligence_review
        )
        layout.addWidget(intelligence_review_button)

        self.player_management_button = QPushButton("Manage Players")

        self.player_management_button.clicked.connect(
        self.open_player_management
            )

        layout.addWidget(self.player_management_button)
        layout.addStretch()

        return page




    def open_stat_catalog_management(self):
        dialog = StatCatalogManagementDialog(
            self.organization_id,
            get_connection,
            self,
        )
        dialog.exec()

    def open_organization_membership(self):
        dialog = OrganizationMembershipDialog(
            self.organization_id,
            self.current_user.get("id"),
            get_connection,
            self,
        )
        dialog.exec()

    def open_roster_management(self):
        dialog = RosterManagementDialog(
            self.organization_id,
            get_connection,
            self
        )

        dialog.exec()


    def open_roster_intelligence_review(self):
        dialog = RosterIntelligenceReviewDialog(parent=self)
        dialog.exec()

    def open_player_management(self):
        dialog = PlayerManagementDialog(
            self.organization_id,
            get_connection,
            self
        )
        dialog.exec()


    def _ensure_uapb_team_option(self, cur):
        """Expose UAPB as one canonical program with its known aliases."""
        alias_labels = (
            "Golden Lions",
            "Arkansas-Pine Bluff",
            "University of Arkansas-Pine Bluff",
        )
        lookup_labels = (
            "University of Arkansas at Pine Bluff",
            *alias_labels,
        )
        uapb_keys = {
            "uapb",
            "goldenlions",
            "arkansaspinebluff",
            "universityofarkansasatpinebluff",
            "universityofarkansaspinebluff",
        }

        resolution = resolve_team(cur, self.organization_id, "UAPB")
        if resolution["status"] == "ambiguous":
            return None
        if resolution["status"] == "matched":
            team_id = resolution["team_id"]
        else:
            matched_ids = set()
            for alias in lookup_labels:
                alias_resolution = resolve_team(
                    cur, self.organization_id, alias
                )
                if alias_resolution["status"] == "ambiguous":
                    return None
                if alias_resolution["status"] == "matched":
                    matched_ids.add(alias_resolution["team_id"])
            if len(matched_ids) > 1:
                return None
            if matched_ids:
                team_id = next(iter(matched_ids))
            else:
                for alias in ("UAPB", *lookup_labels):
                    archived = resolve_team(
                        cur,
                        self.organization_id,
                        alias,
                        include_archived=True,
                    )
                    if archived["status"] in {"matched", "ambiguous"}:
                        return None
                cur.execute(
                    """
                    INSERT INTO teams (organization_id, name, abbreviation)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (
                        self.organization_id,
                        "University of Arkansas at Pine Bluff",
                        "UAPB",
                    ),
                )
                team_id = cur.fetchone()[0]

        cur.execute(
            """
            SELECT name, COALESCE(abbreviation, '')
            FROM teams
            WHERE id = %s AND organization_id = %s
            """,
            (team_id, self.organization_id),
        )
        canonical_row = cur.fetchone()
        if canonical_row is None:
            return None
        existing_name, existing_abbreviation = canonical_row
        existing_key = normalize_team_name(existing_name)
        abbreviation_key = normalize_team_name(existing_abbreviation)
        if existing_key not in uapb_keys and abbreviation_key != "uapb":
            # A stray alias should never cause an unrelated team to be renamed.
            return None

        cur.execute(
            """
            UPDATE teams
            SET name = %s, abbreviation = 'UAPB'
            WHERE id = %s AND organization_id = %s
            """,
            (
                "University of Arkansas at Pine Bluff",
                team_id,
                self.organization_id,
            ),
        )
        aliases_to_save = list(alias_labels)
        if existing_abbreviation and abbreviation_key != "uapb":
            aliases_to_save.append(existing_abbreviation)
        for alias in aliases_to_save:
            try:
                save_team_alias(
                    cur,
                    self.organization_id,
                    team_id,
                    alias,
                    alias_type="nickname",
                )
            except ValueError:
                # Preserve conflicting historical identities for manual cleanup.
                pass
        return team_id


    def refresh_team_perspectives(self):
        """Load organization teams and preserve the selected perspective."""
        was_initialized = getattr(
            self, "_team_perspective_initialized", False
        )
        current_team_id = (
            self.team_perspective_selector.currentData()
            if was_initialized
            else None
        )

        with get_connection() as conn:
            with conn.cursor() as cur:
                uapb_team_id = self._ensure_uapb_team_option(cur)
                cur.execute(
                    """
                    SELECT
                        t.id, t.name,
                        COALESCE((
                            SELECT STRING_AGG(a.alias, ' / ' ORDER BY a.alias)
                            FROM team_aliases a
                            WHERE a.organization_id = t.organization_id
                              AND a.team_id = t.id
                        ), '')
                    FROM teams t
                    WHERE t.organization_id = %s
                      AND t.archived_at IS NULL
                    ORDER BY t.name
                    """,
                    (self.organization_id,),
                )
                teams = [
                    (team_id, f"{name} ({aliases})" if aliases else name)
                    for team_id, name, aliases in cur.fetchall()
                ]

                cur.execute(
                    """
                    SELECT
                        t.id, t.name,
                        COALESCE((
                            SELECT STRING_AGG(a.alias, ' / ' ORDER BY a.alias)
                            FROM team_aliases a
                            WHERE a.organization_id = t.organization_id
                              AND a.team_id = t.id
                        ), '')
                    FROM teams t
                    WHERE t.organization_id = %s
                    ORDER BY t.name
                    """,
                    (self.organization_id,),
                )
                all_teams = [
                    (team_id, f"{name} ({aliases})" if aliases else name)
                    for team_id, name, aliases in cur.fetchall()
                ]

                cur.execute(
                    """
                    SELECT main_team_id
                    FROM organizations
                    WHERE id = %s
                    """,
                    (self.organization_id,),
                )
                row = cur.fetchone()
                main_team_id = row[0] if row else None

        self._team_options = teams
        self._all_team_options = all_teams
        self.team_perspective_selector.blockSignals(True)
        self.team_perspective_selector.clear()
        self.team_perspective_selector.addItem("All Teams", None)
        for team_id, team_name in teams:
            self.team_perspective_selector.addItem(team_name, team_id)

        target_id = current_team_id if was_initialized else main_team_id
        available_team_ids = {team_id for team_id, _name in teams}
        if target_id not in available_team_ids:
            target_id = next(
                (team_id for team_id, _name in teams if team_id != uapb_team_id),
                teams[0][0] if teams else None,
            )
        index = self.team_perspective_selector.findData(target_id)
        self.team_perspective_selector.setCurrentIndex(index if index >= 0 else 0)
        self._team_perspective_initialized = True
        self.team_perspective_selector.blockSignals(False)
        if hasattr(self, "season_selector"):
            self.update_season_analysis()

    def refresh_main_team_setting(self):
        selector = getattr(self, "main_team_setting_selector", None)
        if selector is None:
            return
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        t.id,
                        t.name || CASE
                            WHEN aliases.alias_text IS NULL OR aliases.alias_text = ''
                                THEN ''
                            ELSE ' (' || aliases.alias_text || ')'
                        END
                    FROM teams t
                    LEFT JOIN LATERAL (
                        SELECT STRING_AGG(a.alias, ' / ' ORDER BY a.alias) AS alias_text
                        FROM team_aliases a
                        WHERE a.organization_id = t.organization_id
                          AND a.team_id = t.id
                    ) aliases ON TRUE
                    WHERE t.organization_id = %s
                    ORDER BY t.name
                    """,
                    (self.organization_id,),
                )
                rows = cur.fetchall()
                cur.execute(
                    "SELECT main_team_id FROM organizations WHERE id = %s",
                    (self.organization_id,),
                )
                organization = cur.fetchone()
        main_team_id = organization[0] if organization else None
        selector.blockSignals(True)
        selector.clear()
        selector.addItem("No primary team selected", None)
        for team_id, team_name in rows:
            selector.addItem(team_name, team_id)
        index = selector.findData(main_team_id)
        selector.setCurrentIndex(index if index >= 0 else 0)
        selector.blockSignals(False)

    def set_main_team(self):
        selector = getattr(self, "main_team_setting_selector", None)
        team_id = selector.currentData() if selector is not None else None
        if team_id is None:
            QMessageBox.information(
                self,
                "Select a Team",
                "Choose a primary team in Settings before saving.",
            )
            return
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE organizations
                        SET main_team_id = %s,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (team_id, self.organization_id),
                    )
            self.refresh_team_perspectives()
            perspective_index = self.team_perspective_selector.findData(team_id)
            if perspective_index >= 0:
                self.team_perspective_selector.setCurrentIndex(perspective_index)
            self.refresh_main_team_setting()
            self.refresh_games()
            self.update_dashboard()
            QMessageBox.information(
                self,
                "Primary Team Updated",
                "The selected team is now the organization's default team.",
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Could Not Set Primary Team",
                str(error),
            )

    def clear_main_team(self):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE organizations
                        SET main_team_id = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (self.organization_id,),
                    )
            self.refresh_team_perspectives()
            self.refresh_main_team_setting()
            self.refresh_games()
            self.update_dashboard()
            QMessageBox.information(
                self,
                "Primary Team Cleared",
                "The organization no longer has a default team.",
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Could Not Clear Main Team",
                str(error),
            )

    def open_team_management(self):
        dialog = TeamManagementDialog(
            self.organization_id,
            get_connection,
            self,
        )
        dialog.exec()
        previous = self.team_perspective_selector.currentData()
        self.refresh_team_perspectives()
        self.refresh_main_team_setting()
        index = self.team_perspective_selector.findData(previous)
        if index >= 0:
            self.team_perspective_selector.setCurrentIndex(index)
        self.refresh_games()

    def _resolve_game_team(
        self, cur, team_id, team_name, allow_archived_team_id=None
    ):
        """Resolve canonical names and aliases without creating duplicate team identities."""
        if team_id is not None:
            cur.execute(
                """
                SELECT id, archived_at
                FROM teams
                WHERE id = %s AND organization_id = %s
                """,
                (team_id, self.organization_id),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError("The selected team is no longer available.")
            if row[1] is not None and team_id != allow_archived_team_id:
                raise ValueError(
                    "Archived teams cannot be assigned to a different game. "
                    "Restore the team first if it should be used again."
                )
            return row[0]

        name = str(team_name or "").strip()
        if not name:
            return None

        self._ensure_uapb_team_option(cur)
        resolution = resolve_team(cur, self.organization_id, name)
        if resolution["status"] == "matched":
            return resolution["team_id"]
        if resolution["status"] == "ambiguous":
            raise ValueError(
                f"'{name}' matches multiple team identities. Resolve the conflicting "
                "team names, abbreviations, or aliases in Team Management."
            )

        archived = resolve_team(
            cur, self.organization_id, name, include_archived=True
        )
        if archived["status"] == "matched":
            raise ValueError(
                f"'{name}' belongs to an archived team. Restore that team in "
                "Team Management before assigning it to a new game."
            )
        if archived["status"] == "ambiguous":
            raise ValueError(
                f"'{name}' matches multiple archived team identities. Resolve them first."
            )

        is_uapb = normalize_team_name(name) in {
            "uapb",
            "goldenlions",
            "arkansaspinebluff",
            "universityofarkansasatpinebluff",
            "universityofarkansaspinebluff",
        }
        canonical_name = (
            "University of Arkansas at Pine Bluff" if is_uapb else name
        )
        abbreviation = "UAPB" if is_uapb else None
        cur.execute(
            """
            INSERT INTO teams (organization_id, name, abbreviation)
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (self.organization_id, canonical_name, abbreviation),
        )
        created_team_id = cur.fetchone()[0]
        if is_uapb:
            for alias in (
                "Golden Lions",
                "Arkansas-Pine Bluff",
                "University of Arkansas-Pine Bluff",
            ):
                try:
                    save_team_alias(
                        cur,
                        self.organization_id,
                        created_team_id,
                        alias,
                        alias_type="nickname",
                    )
                except ValueError:
                    pass
        return created_team_id

    @staticmethod
    def _format_stat_analysis_value(value):
        if value is None:
            return "N/A"
        numeric = float(value)
        if abs(numeric - round(numeric)) < 0.0005:
            return str(int(round(numeric)))
        return f"{numeric:,.1f}"

    @staticmethod
    def _aggregate_stat_analysis_values(values, aggregation):
        numeric_values = [float(value) for value in values if value is not None]
        if not numeric_values:
            return None
        if aggregation == "max":
            return max(numeric_values)
        if aggregation == "min":
            return min(numeric_values)
        if aggregation == "average":
            return sum(numeric_values) / len(numeric_values)
        return sum(numeric_values)

    def _fetch_player_stat_analysis_rows(
        self, cur, game_id=None, season=None, team_id=None
    ):
        filters = [
            "c.organization_id = %s",
            "g.organization_id = c.organization_id",
            "c.record_status = 'accepted'",
        ]
        params = [self.organization_id, self.organization_id]
        if game_id is not None:
            filters.append("c.game_id = %s")
            params.append(game_id)
        if season == "unassigned":
            filters.append("g.season IS NULL")
        elif season not in (None, "all"):
            filters.append("g.season = %s")
            params.append(season)
        if team_id is not None:
            filters.append("gp.team_id = %s")
            params.append(team_id)

        cur.execute(
            f"""
            WITH definitions AS (
                SELECT
                    id, stat_code, stat_name, category, aggregation_method
                FROM stat_definitions
                WHERE (organization_id IS NULL OR organization_id = %s)
                  AND scope = 'player'
                  AND is_active = TRUE
                  AND is_derived = FALSE
            )
            SELECT
                c.game_id, gp.id, gp.player_id, gp.team_id,
                CONCAT_WS(' ', p.first_name, p.last_name),
                gp.jersey_number_snapshot, t.name,
                sd.stat_code, sd.stat_name, sd.category,
                sd.aggregation_method, c.stat_value, c.play_id, c.data_origin
            FROM player_stat_credits c
            JOIN games g
              ON g.id = c.game_id
             AND g.organization_id = c.organization_id
            JOIN game_player_participation gp
              ON gp.id = c.game_player_participation_id
             AND gp.organization_id = c.organization_id
             AND gp.game_id = c.game_id
            JOIN players p
              ON p.id = gp.player_id
             AND p.organization_id = gp.organization_id
            JOIN teams t
              ON t.id = gp.team_id
             AND t.organization_id = gp.organization_id
            JOIN definitions sd
              ON sd.id = c.stat_definition_id
            WHERE {' AND '.join(filters)}
            ORDER BY c.updated_at DESC, c.id DESC
            """,
            tuple(params),
        )
        return cur.fetchall()

    def _fetch_team_stat_analysis_rows(
        self, cur, game_id=None, season=None, team_id=None
    ):
        filters = [
            "r.organization_id = %s",
            "g.organization_id = r.organization_id",
            "r.record_status = 'accepted'",
        ]
        params = [self.organization_id, self.organization_id]
        if game_id is not None:
            filters.append("r.game_id = %s")
            params.append(game_id)
        if season == "unassigned":
            filters.append("g.season IS NULL")
        elif season not in (None, "all"):
            filters.append("g.season = %s")
            params.append(season)
        if team_id is not None:
            filters.append("r.team_id = %s")
            params.append(team_id)

        cur.execute(
            f"""
            WITH definitions AS (
                SELECT
                    id, stat_code, stat_name, category, aggregation_method
                FROM stat_definitions
                WHERE (organization_id IS NULL OR organization_id = %s)
                  AND scope = 'team'
                  AND is_active = TRUE
                  AND is_derived = FALSE
            )
            SELECT
                r.game_id, r.team_id, t.name,
                sd.stat_code, sd.stat_name, sd.category,
                sd.aggregation_method, r.stat_value, r.data_origin
            FROM team_game_stat_records r
            JOIN games g
              ON g.id = r.game_id
             AND g.organization_id = r.organization_id
            JOIN teams t
              ON t.id = r.team_id
             AND t.organization_id = r.organization_id
            JOIN definitions sd
              ON sd.id = r.stat_definition_id
            WHERE {' AND '.join(filters)}
            ORDER BY r.updated_at DESC, r.id DESC
            """,
            tuple(params),
        )
        return cur.fetchall()

    def _select_player_stat_analysis_values(self, rows, manual_origin):
        reference_only = {
            "official_box_score", "box_score", "external_reference",
            "source_reported",
        }
        rows = [row for row in rows if row[13] not in reference_only]
        grouped = {}
        for row in rows:
            grouped.setdefault((row[0], row[1], row[7]), []).append(row)

        selected = []
        for records in grouped.values():
            first = records[0]
            manual = [
                row for row in records
                if row[12] is None and row[13] == manual_origin
            ]
            play_credits = [row for row in records if row[12] is not None]
            other_game = [
                row for row in records
                if row[12] is None
                and row[13] != manual_origin
                and row[13] not in reference_only
            ]
            chosen = manual[:1] if manual else (
                play_credits if play_credits else other_game[:1]
            )
            if chosen:
                value = self._aggregate_stat_analysis_values(
                    [row[11] for row in chosen], first[10]
                )
                basis = (
                    "Game entry" if manual else
                    "Play credits" if play_credits else
                    other_game[0][13]
                )
                selected.append((first, value, basis))
        return selected

    def _select_team_stat_analysis_values(self, rows, manual_origin):
        reference_only = {
            "official_box_score", "box_score", "external_reference",
            "source_reported",
        }
        rows = [row for row in rows if row[8] not in reference_only]
        grouped = {}
        for row in rows:
            grouped.setdefault((row[0], row[1], row[3]), []).append(row)

        selected = []
        for records in grouped.values():
            first = records[0]
            manual = [row for row in records if row[8] == manual_origin]
            other = [
                row for row in records
                if row[8] != manual_origin and row[8] not in reference_only
            ]
            chosen = manual[:1] if manual else other[:1]
            if chosen:
                selected.append((
                    first, float(chosen[0][7]),
                    "Game entry" if manual else chosen[0][8]
                ))
        return selected

    @staticmethod
    def _set_analysis_table_message(table, message):
        table.setRowCount(1)
        table.setSpan(0, 0, 1, table.columnCount())
        table.setItem(0, 0, QTableWidgetItem(message))

    def refresh_game_stat_analysis(self):
        player_table = getattr(self, "game_player_statistics_table", None)
        team_table = getattr(self, "game_team_statistics_table", None)
        if player_table is None or team_table is None:
            return
        player_table.clearSpans()
        team_table.clearSpans()
        player_table.setRowCount(0)
        team_table.setRowCount(0)
        game_id = self.get_selected_game_id()
        if game_id is None:
            self._set_analysis_table_message(
                player_table, "Select a game to view player statistics."
            )
            self._set_analysis_table_message(
                team_table, "Select a game to view team statistics."
            )
            return

        team_id = self.team_perspective_selector.currentData()
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    player_origin = _resolve_manual_data_origin(cur, "player_stat_credits")
                    team_origin = _resolve_manual_data_origin(cur, "team_game_stat_records")
                    player_rows = self._fetch_player_stat_analysis_rows(
                        cur, game_id=game_id, team_id=team_id
                    )
                    team_rows = self._fetch_team_stat_analysis_rows(
                        cur, game_id=game_id, team_id=team_id
                    )

            player_values = self._select_player_stat_analysis_values(
                player_rows, player_origin
            )
            player_values.sort(
                key=lambda item: (
                    item[0][9] or "", item[0][8] or "",
                    item[0][4] or "", item[0][5] or ""
                )
            )
            if player_values:
                player_table.setRowCount(len(player_values))
                for row_index, (record, value, basis) in enumerate(player_values):
                    values = [
                        record[4] or "Unknown player", record[5] or "—",
                        record[6] or "—", record[9] or "Other",
                        record[8] or record[7],
                        self._format_stat_analysis_value(value), basis,
                    ]
                    for column, text in enumerate(values):
                        player_table.setItem(row_index, column, QTableWidgetItem(str(text)))
            else:
                self._set_analysis_table_message(
                    player_table,
                    "No accepted player statistics recorded for this game yet. "
                    "Use Enter Game Statistics to enter game totals.",
                )

            team_values = self._select_team_stat_analysis_values(team_rows, team_origin)
            team_values.sort(
                key=lambda item: (item[0][5] or "", item[0][4] or "", item[0][2] or "")
            )
            if team_values:
                team_table.setRowCount(len(team_values))
                for row_index, (record, value, basis) in enumerate(team_values):
                    values = [
                        record[2] or "Unknown team", record[5] or "Other",
                        record[4] or record[3],
                        self._format_stat_analysis_value(value), basis,
                    ]
                    for column, text in enumerate(values):
                        team_table.setItem(row_index, column, QTableWidgetItem(str(text)))
            else:
                self._set_analysis_table_message(
                    team_table,
                    "No accepted team statistics recorded for this game yet. "
                    "Use Enter Game Statistics to enter team totals.",
                )
        except Exception as error:
            traceback.print_exc()
            self._set_analysis_table_message(
                player_table, f"Could not load player statistics: {error}"
            )
            self._set_analysis_table_message(
                team_table, f"Could not load team statistics: {error}"
            )

    def refresh_season_stat_analysis(self):
        player_table = getattr(self, "season_player_stats_table", None)
        team_table = getattr(self, "season_team_stats_table", None)
        if player_table is None or team_table is None:
            return
        player_table.clearSpans()
        team_table.clearSpans()
        player_table.setRowCount(0)
        team_table.setRowCount(0)
        season = self.season_selector.currentData()
        team_id = self.team_perspective_selector.currentData()
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    player_origin = _resolve_manual_data_origin(cur, "player_stat_credits")
                    team_origin = _resolve_manual_data_origin(cur, "team_game_stat_records")
                    player_rows = self._fetch_player_stat_analysis_rows(
                        cur, season=season, team_id=team_id
                    )
                    team_rows = self._fetch_team_stat_analysis_rows(
                        cur, season=season, team_id=team_id
                    )

            player_game_values = self._select_player_stat_analysis_values(
                player_rows, player_origin
            )
            player_groups = {}
            for record, value, _basis in player_game_values:
                player_groups.setdefault(
                    (record[2], record[3], record[7]), []
                ).append((record, value))
            player_results = []
            for records in player_groups.values():
                first = records[0][0]
                season_value = self._aggregate_stat_analysis_values(
                    [value for _record, value in records], first[10]
                )
                player_results.append((
                    first[4], first[6], first[9], first[8],
                    season_value, len(records)
                ))
            player_results.sort(
                key=lambda row: (row[2] or "", row[3] or "", row[0] or "")
            )
            if player_results:
                player_table.setRowCount(len(player_results))
                for row_index, record in enumerate(player_results):
                    values = [
                        record[0] or "Unknown player", record[1] or "—",
                        record[2] or "Other", record[3],
                        self._format_stat_analysis_value(record[4]), str(record[5]),
                    ]
                    for column, text in enumerate(values):
                        player_table.setItem(row_index, column, QTableWidgetItem(str(text)))
            else:
                self._set_analysis_table_message(
                    player_table,
                    "No accepted player statistics recorded for this season yet.",
                )

            team_game_values = self._select_team_stat_analysis_values(team_rows, team_origin)
            team_groups = {}
            for record, value, _basis in team_game_values:
                team_groups.setdefault((record[1], record[3]), []).append((record, value))
            team_results = []
            for records in team_groups.values():
                first = records[0][0]
                season_value = self._aggregate_stat_analysis_values(
                    [value for _record, value in records], first[6]
                )
                team_results.append((
                    first[2], first[5], first[4], season_value, len(records)
                ))
            team_results.sort(
                key=lambda row: (row[1] or "", row[2] or "", row[0] or "")
            )
            if team_results:
                team_table.setRowCount(len(team_results))
                for row_index, record in enumerate(team_results):
                    values = [
                        record[0] or "Unknown team", record[1] or "Other",
                        record[2], self._format_stat_analysis_value(record[3]),
                        str(record[4]),
                    ]
                    for column, text in enumerate(values):
                        team_table.setItem(row_index, column, QTableWidgetItem(str(text)))
            else:
                self._set_analysis_table_message(
                    team_table,
                    "No accepted team statistics recorded for this season yet.",
                )
        except Exception as error:
            traceback.print_exc()
            self._set_analysis_table_message(
                player_table, f"Could not load season player statistics: {error}"
            )
            self._set_analysis_table_message(
                team_table, f"Could not load season team statistics: {error}"
            )

    def refresh_games(self, *_):
        current_game_id = self.game_selector.currentData()
        perspective_team_id = self.team_perspective_selector.currentData()

        with get_connection() as conn:
            with conn.cursor() as cur:
                if perspective_team_id is None:
                    cur.execute(
                        """
                        SELECT id, name, home_team_id, away_team_id
                        FROM games
                        WHERE organization_id = %s
                        ORDER BY game_date DESC NULLS LAST, name
                        """,
                        (self.organization_id,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, name, home_team_id, away_team_id
                        FROM games
                        WHERE organization_id = %s
                          AND (
                              home_team_id = %s
                              OR away_team_id = %s
                          )
                        ORDER BY game_date DESC NULLS LAST, name
                        """,
                        (
                            self.organization_id,
                            perspective_team_id,
                            perspective_team_id,
                        ),
                    )
                games = cur.fetchall()

        self.game_selector.blockSignals(True)
        self.game_selector.clear()
        for game_id, game_name, home_id, away_id in games:
            label = game_name
            if home_id is not None or away_id is not None:
                team_labels = getattr(self, "_all_team_options", self._team_options)
                home_name = next(
                    (name for team_id, name in team_labels if team_id == home_id),
                    "Archived / unavailable team" if home_id is not None else "Unassigned",
                )
                away_name = next(
                    (name for team_id, name in team_labels if team_id == away_id),
                    "Archived / unavailable team" if away_id is not None else "Unassigned",
                )
                label = f"{game_name} — {away_name} at {home_name}"
            self.game_selector.addItem(label, game_id)

        index = self.game_selector.findData(current_game_id)
        if index >= 0:
            self.game_selector.setCurrentIndex(index)
        elif self.game_selector.count():
            self.game_selector.setCurrentIndex(0)
        self.game_selector.blockSignals(False)

        if self.game_selector.count():
            self.load_game()
        else:
            self.table.setRowCount(0)
            self.status_label.setText("No games are available for this team perspective.")
            self.update_game_analytics()
            self.update_down_distance_preview()
            self.refresh_game_stat_analysis()

        if hasattr(self, "analytics_value_labels"):
            self.update_game_analytics()


    def logout(self):
        answer = QMessageBox.question(
            self,
        "Log Out",
        "Are you sure you want to log out?",
        QMessageBox.StandardButton.Yes
        | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )

        if answer != QMessageBox.StandardButton.Yes:
            return

    # Remove the saved login session
        clear_session()

    # Close the current application window
        self.close()

    # Return to the login screen
        self.login_window = LoginDialog()

        if self.login_window.exec() == QDialog.DialogCode.Accepted:
            save_session(self.login_window.user)

            self.new_window = FootballApp(self.login_window.user)
            self.new_window.showMaximized()



    def update_game_analytics(self, *_):
        game_id = self.get_selected_game_id()
        selected_team_id = self.team_perspective_selector.currentData()

        defaults = {
            "total": "0",
            "runs": "0",
            "passes": "0",
            "run_pct": "N/A",
            "pass_pct": "N/A",
            "avg_yards": "N/A",
            "team_offense_plays": "Select a team",
            "team_offense_runs": "Select a team",
            "team_offense_passes": "Select a team",
            "defense_plays": "Select a team",
            "defense_runs": "Select a team",
            "defense_passes": "Select a team",
            "avg_yards_allowed": "Select a team",
            "unassigned_plays": "0",
            "possession_coverage": "N/A",
        }

        if not game_id:
            for key, value in defaults.items():
                self.analytics_value_labels[key].setText(value)
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            COUNT(*),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ),
                            COUNT(*) FILTER (
                                WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            ),
                            AVG(yards_gained) FILTER (
                                WHERE yards_gained IS NOT NULL
                                  AND UPPER(TRIM(COALESCE(rpn, ''))) IN ('R', 'P')
                            ),
                            COUNT(*) FILTER (
                                WHERE possession_team_id = %s
                            ),
                            COUNT(*) FILTER (
                                WHERE possession_team_id = %s
                                  AND UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ),
                            COUNT(*) FILTER (
                                WHERE possession_team_id = %s
                                  AND UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            ),
                            AVG(yards_gained) FILTER (
                                WHERE possession_team_id = %s
                                  AND yards_gained IS NOT NULL
                                  AND UPPER(TRIM(COALESCE(rpn, ''))) IN ('R', 'P')
                            ),
                            COUNT(*) FILTER (
                                WHERE possession_team_id IS NOT NULL
                                  AND possession_team_id <> %s
                            ),
                            COUNT(*) FILTER (
                                WHERE possession_team_id IS NOT NULL
                                  AND possession_team_id <> %s
                                  AND UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                            ),
                            COUNT(*) FILTER (
                                WHERE possession_team_id IS NOT NULL
                                  AND possession_team_id <> %s
                                  AND UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                            ),
                            AVG(yards_gained) FILTER (
                                WHERE possession_team_id IS NOT NULL
                                  AND possession_team_id <> %s
                                  AND yards_gained IS NOT NULL
                                  AND UPPER(TRIM(COALESCE(rpn, ''))) IN ('R', 'P')
                            ),
                            COUNT(*) FILTER (
                                WHERE possession_team_id IS NULL
                            )
                        FROM plays
                        WHERE game_id = %s
                          AND organization_id = %s
                        """,
                        (
                            selected_team_id,
                            selected_team_id,
                            selected_team_id,
                            selected_team_id,
                            selected_team_id,
                            selected_team_id,
                            selected_team_id,
                            selected_team_id,
                            game_id,
                            self.organization_id,
                        ),
                    )
                    (
                        total,
                        all_runs,
                        all_passes,
                        all_avg_yards,
                        offense_plays,
                        offense_runs,
                        offense_passes,
                        offense_avg_yards,
                        defense_plays,
                        defense_runs,
                        defense_passes,
                        defense_avg_yards,
                        unassigned_plays,
                    ) = cur.fetchone()

            run_pass_total = all_runs + all_passes
            runs = all_runs
            passes = all_passes
            displayed_total = total
            avg_yards = all_avg_yards
            if selected_team_id is None:
                team_offense_values = {
                    "team_offense_plays": "Select a team",
                    "team_offense_runs": "Select a team",
                    "team_offense_passes": "Select a team",
                }
                defense_values = {
                    "defense_plays": "Select a team",
                    "defense_runs": "Select a team",
                    "defense_passes": "Select a team",
                    "avg_yards_allowed": "Select a team",
                }
            else:
                team_offense_values = {
                    "team_offense_plays": str(offense_plays),
                    "team_offense_runs": str(offense_runs),
                    "team_offense_passes": str(offense_passes),
                }
                defense_values = {
                    "defense_plays": str(defense_plays),
                    "defense_runs": str(defense_runs),
                    "defense_passes": str(defense_passes),
                    "avg_yards_allowed": (
                        f"{float(defense_avg_yards):.1f}"
                        if defense_avg_yards is not None
                        else "N/A"
                    ),
                }

            if run_pass_total > 0:
                run_pct = f"{runs / run_pass_total * 100:.1f}%"
                pass_pct = f"{passes / run_pass_total * 100:.1f}%"
            else:
                run_pct = "N/A"
                pass_pct = "N/A"

            values = {
                "total": str(displayed_total),
                "runs": str(runs),
                "passes": str(passes),
                "run_pct": run_pct,
                "pass_pct": pass_pct,
                "avg_yards": (
                    f"{float(avg_yards):.1f}"
                    if avg_yards is not None
                    else "N/A"
                ),
                "unassigned_plays": str(unassigned_plays),
                "possession_coverage": (
                    f"{(total - unassigned_plays) / total * 100:.1f}%"
                    if total
                    else "N/A"
                ),
                **team_offense_values,
                **defense_values,
            }

            for key, value in values.items():
                self.analytics_value_labels[key].setText(value)

        except Exception as error:
            traceback.print_exc()
            print(f"Game Analytics Error: {error}")
            for label in self.analytics_value_labels.values():
                label.setText("Error")


    def refresh_central_report_games(self):
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                """
                SELECT id, name, opponent, game_date
                FROM games
                WHERE organization_id = %s
                ORDER BY game_date DESC NULLS LAST, name
                """,
                    (self.organization_id,),
                )

                games = cur.fetchall()

        selector = self.central_report_game_selector
        current_data = selector.currentData()

        selector.blockSignals(True)
        selector.clear()

        for game_id, game_name, opponent, game_date in games:
            label = game_name

            if opponent:
                label += f" — vs. {opponent}"

            if game_date:
                label += f" ({game_date.strftime('%Y-%m-%d')})"

            selector.addItem(
                label,
                (game_id, game_name)
            )

        if current_data is not None:
            index = selector.findData(current_data)
            if index >= 0:
                selector.setCurrentIndex(index)

        selector.blockSignals(False)




    def open_central_game_report(self):
        selected_game = self.central_report_game_selector.currentData()

        if selected_game is None:
            QMessageBox.warning(
                self,
                "Select a Game",
                "There are no games available. Create a game first."
            )
            return

        game_id, game_name = selected_game

        report_type = self.central_report_type_selector.currentText()

        dialog = ReportsDialog(
            game_id,
            game_name,
            self.organization_id,
            report_type,
            self
        )

        dialog.exec()





    def update_season_tendencies(self):
        selected_season = self.season_selector.currentData()
        team_id = self.team_perspective_selector.currentData()

        season_filter = ""
        team_filter = ""
        params = [self.organization_id]

        if selected_season == "unassigned":
            season_filter = "AND g.season IS NULL"
        elif selected_season != "all":
            season_filter = "AND g.season = %s"
            params.append(selected_season)
        if team_id is not None:
            team_filter = "AND (g.home_team_id = %s OR g.away_team_id = %s)"
            params.extend([team_id, team_id])

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                f"""
                WITH selected_plays AS (
                    SELECT
                        p.down,
                        p.quarter,
                        p.yardline,
                        p.rpn,
                        p.yards_gained
                    FROM games g
                    JOIN plays p
                      ON p.game_id = g.id
                     AND p.organization_id = g.organization_id
                    WHERE g.organization_id = %s
                      {season_filter}
                      {team_filter}
                      AND UPPER(TRIM(COALESCE(p.rpn, '')))
                          IN ('R', 'P')
                ),

                positioned_plays AS (
                    SELECT *,
                        CASE
                            WHEN yardline = 50
                                THEN 'Midfield'
                            WHEN yardline < 0 AND ABS(yardline) <= 20
                                THEN 'Own 1-20'
                            WHEN yardline < 0
                                THEN 'Own 21-49'
                            WHEN yardline > 0 AND yardline <= 20
                                THEN 'Opponent 1-20'
                            WHEN yardline > 20
                                THEN 'Opponent 21-49'
                        END AS field_position
                    FROM selected_plays
                ),

                tendency_rows AS (

                    SELECT
                        1 AS sort_group,
                        down AS sort_order,
                        CASE down
                            WHEN 1 THEN '1st Down'
                            WHEN 2 THEN '2nd Down'
                            WHEN 3 THEN '3rd Down'
                            WHEN 4 THEN '4th Down'
                            ELSE down::TEXT || 'th Down'
                        END AS situation,
                        COUNT(*) AS plays,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(rpn)) = 'R'
                        ) AS runs,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(rpn)) = 'P'
                        ) AS passes,
                        AVG(yards_gained) AS avg_yards
                    FROM selected_plays
                    WHERE down IS NOT NULL
                    GROUP BY down

                    UNION ALL

                    SELECT
                        2 AS sort_group,
                        quarter AS sort_order,
                        'Quarter ' || quarter AS situation,
                        COUNT(*) AS plays,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(rpn)) = 'R'
                        ) AS runs,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(rpn)) = 'P'
                        ) AS passes,
                        AVG(yards_gained) AS avg_yards
                    FROM selected_plays
                    WHERE quarter IS NOT NULL
                    GROUP BY quarter

                    UNION ALL

                    SELECT
                        3 AS sort_group,
                        CASE field_position
                            WHEN 'Own 1-20' THEN 1
                            WHEN 'Own 21-49' THEN 2
                            WHEN 'Midfield' THEN 3
                            WHEN 'Opponent 21-49' THEN 4
                            WHEN 'Opponent 1-20' THEN 5
                        END AS sort_order,
                        field_position AS situation,
                        COUNT(*) AS plays,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(rpn)) = 'R'
                        ) AS runs,
                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(rpn)) = 'P'
                        ) AS passes,
                        AVG(yards_gained) AS avg_yards
                    FROM positioned_plays
                    WHERE field_position IS NOT NULL
                    GROUP BY field_position
                )

                SELECT
                    situation,
                    plays,
                    runs,
                    passes,
                    avg_yards
                FROM tendency_rows
                ORDER BY sort_group, sort_order
                """,
                    tuple(params),
                )

                results = cur.fetchall()

        table = self.season_tendencies_table
        table.setRowCount(len(results))

        for row, record in enumerate(results):
            situation, plays, runs, passes, avg_yards = record

            run_pct = runs / plays * 100 if plays else 0
            pass_pct = passes / plays * 100 if plays else 0

            values = [
                situation,
                str(plays),
                str(runs),
                str(passes),
                f"{run_pct:.1f}%",
                f"{pass_pct:.1f}%",
                f"{avg_yards:.1f}" if avg_yards is not None else "N/A",
            ]

            for column, value in enumerate(values):
                table.setItem(
                    row,
                    column,
                    QTableWidgetItem(value)
                )


    def update_season_game_comparison(self):
        selected_season = self.season_selector.currentData()
        team_id = self.team_perspective_selector.currentData()

        season_filter = ""
        team_filter = ""
        params = [self.organization_id]
        if team_id is not None:
            team_filter = "AND (g.home_team_id = %s OR g.away_team_id = %s)"
            params.extend([team_id, team_id])

        if selected_season == "unassigned":
            season_filter = "AND g.season IS NULL"
        elif selected_season != "all":
            season_filter = "AND g.season = %s"
            params.append(selected_season)

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                SELECT
                    g.name,
                    g.opponent,
                    g.game_date,

                    COUNT(p.id) AS total_plays,

                    COUNT(p.id) FILTER (
                        WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'R'
                    ) AS runs,

                    COUNT(p.id) FILTER (
                        WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'P'
                    ) AS passes,

                    AVG(p.yards_gained) FILTER (
                        WHERE UPPER(TRIM(COALESCE(p.rpn, '')))
                            IN ('R', 'P')
                          AND p.yards_gained IS NOT NULL
                    ) AS avg_yards

                FROM games g

                LEFT JOIN plays p
                    ON p.game_id = g.id
                   AND p.organization_id = g.organization_id

                WHERE g.organization_id = %s
                    {team_filter}
                    {season_filter}

                GROUP BY
                    g.id,
                    g.name,
                    g.opponent,
                    g.game_date

                ORDER BY
                    g.game_date NULLS LAST,
                    g.name
                """,
                    tuple(params),
                )

                results = cur.fetchall()

        table = self.season_game_comparison_table
        table.setRowCount(len(results))

        for row, record in enumerate(results):
            game, opponent, game_date, plays, runs, passes, avg_yards = record

            date_text = (
                game_date.strftime("%Y-%m-%d")
                if game_date is not None
                else "N/A"
            )

            values = [
                game or "N/A",
                opponent or "N/A",
                date_text,
                str(plays),
                str(runs),
                str(passes),
                f"{avg_yards:.1f}" if avg_yards is not None else "N/A",
            ]

            for column, value in enumerate(values):
                table.setItem(
                    row,
                    column,
                    QTableWidgetItem(value)
             )




    def refresh_season_selector(self):
        selected_season = self.season_selector.currentData()
        with get_connection() as conn:
            with conn.cursor() as cur:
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
                seasons = cur.fetchall()

                cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM games
                    WHERE organization_id = %s
                      AND season IS NULL
                )
                """,
                (self.organization_id,),
                )
                has_unassigned = cur.fetchone()[0]

        self.season_selector.blockSignals(True)
        self.season_selector.clear()

        self.season_selector.addItem("All Seasons", "all")

        for (season,) in seasons:
            self.season_selector.addItem(str(season), season)

        if has_unassigned:
            self.season_selector.addItem(
                "Unassigned Season",
                "unassigned"
            )

        selected_index = self.season_selector.findData(selected_season)
        self.season_selector.setCurrentIndex(
            selected_index if selected_index >= 0 else 0
        )
        self.season_selector.blockSignals(False)

        self.update_season_analysis()



    def refresh_central_report_seasons(self):
        with get_connection() as conn:
            with conn.cursor() as cur:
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
                seasons = cur.fetchall()

                cur.execute(
                """
                    SELECT EXISTS (
                    SELECT 1
                    FROM games
                    WHERE organization_id = %s
                      AND season IS NULL
                    )
                    """,
                    (self.organization_id,),
                )
                has_unassigned = cur.fetchone()[0]

        selector = self.central_report_season_selector

        selector.blockSignals(True)
        selector.clear()

        selector.addItem("All Seasons", "all")

        for (season,) in seasons:
            selector.addItem(str(season), season)

        if has_unassigned:
            selector.addItem("Unassigned Season", "unassigned")

        selector.blockSignals(False)




    def open_central_season_report(self):
        selected_season = (
            self.central_report_season_selector.currentData()
        )

        if selected_season is None:
            QMessageBox.warning(
                self,
                "Select a Season",
                "No season selection is available."
            )
            return

        report_type = (
            self.central_season_report_type_selector.currentText()
        )

        dialog = SeasonReportsDialog(
            selected_season,
            self.organization_id,
            report_type,
            self
        )

        dialog.exec()




    def update_season_analysis(self):
        selected_season = self.season_selector.currentData()
        team_id = self.team_perspective_selector.currentData()

        season_filter = ""
        team_filter = ""
        play_team_filter = ""
        params = []
        params.append(self.organization_id)
        if team_id is not None:
            team_filter = "AND (g.home_team_id = %s OR g.away_team_id = %s)"
            params.extend([team_id, team_id])

        if selected_season == "unassigned":
            season_filter = "AND g.season IS NULL"
        elif selected_season != "all":
            season_filter = "AND g.season = %s"
            params.append(selected_season)

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                    COUNT(DISTINCT g.id),
                    COUNT(p.id),

                    COUNT(p.id) FILTER (
                        WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'R'
                    ),

                    COUNT(p.id) FILTER (
                        WHERE UPPER(TRIM(COALESCE(p.rpn, ''))) = 'P'
                    ),

                    AVG(p.yards_gained) FILTER (
                        WHERE UPPER(TRIM(COALESCE(p.rpn, '')))
                        IN ('R', 'P')
                          AND p.yards_gained IS NOT NULL
                    )

                FROM games g

                LEFT JOIN plays p
                    ON p.game_id = g.id
                   AND p.organization_id = g.organization_id

                WHERE g.organization_id = %s
                {team_filter}
                {season_filter}
                """,
                tuple(params),
            )

                result = cur.fetchone()

        total_games, total_plays, runs, passes, avg_yards = result

        total_games = total_games or 0
        total_plays = total_plays or 0
        runs = runs or 0
        passes = passes or 0

        classified_plays = runs + passes

        if classified_plays > 0:
            run_percentage = runs / classified_plays * 100
            run_percentage_text = f"{run_percentage:.1f}%"
        else:
            run_percentage_text = "N/A"

        if avg_yards is not None:
            avg_yards_text = f"{avg_yards:.1f}"
        else:
            avg_yards_text = "N/A"

        self.season_analysis_value_labels["games"].setText(
            str(total_games)
        )

        self.season_analysis_value_labels["plays"].setText(
            str(total_plays)
        )

        self.season_analysis_value_labels["runs"].setText(
            str(runs)
        )

        self.season_analysis_value_labels["passes"].setText(
            str(passes)
        )

        self.season_analysis_value_labels["run_pct"].setText(
            run_percentage_text
        )

        self.season_analysis_value_labels["avg_yards"].setText(
            avg_yards_text
        )

        self.update_season_tendencies()
        self.update_season_game_comparison()
        self.refresh_season_stat_analysis()






    def load_game(self):
        game = self.game_selector.currentText().strip()

        if not game:
            QMessageBox.warning(
                self, "Select a Game", "Select a game first."
            )
            return

        game_id = self.get_selected_game_id()

        if game_id is None:
            QMessageBox.warning(
                self,
                "Game Not Found",
                "The selected game could not be found.",
            )
            return

        self._autosave_timer.stop()
        self._pending_autosave_rows.clear()
        self._autosave_suspended = True

        try:
            if not hasattr(self, "_possession_team_options_cache"):
                self._possession_team_options_cache = {}
            self._possession_team_options_cache.pop(game_id, None)
            self.load_possession_team_options(game_id)
            self.refresh_auto_calculations(game_id, update_table=False)

            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                    """
                    SELECT
                        series_number,
                        play_number,
                        quarter,
                        game_time,
                        down,
                        distance,
                        hash,
                        yardline,
                        rpn,
                        yards_gained,
                        result_reason,
                        id,
                        possession_team_id
                        FROM plays
                    WHERE game_id = %s
                      AND organization_id = %s
                    ORDER BY play_number, id
                    """,
                        (game_id, self.organization_id),
                    )

                    records = cur.fetchall()
                    cur.execute(
                        """
                        SELECT
                            play_id,
                            COUNT(*) AS action_count,
                            STRING_AGG(
                                action_sequence::TEXT || '. ' ||
                                REPLACE(action_type, '_', ' '),
                                ' → ' ORDER BY action_sequence
                            ) AS action_summary
                        FROM play_actions
                        WHERE organization_id = %s AND game_id = %s
                        GROUP BY play_id
                        """,
                        (self.organization_id, game_id),
                    )
                    action_summaries = {
                        play_id: (action_count, action_summary or "")
                        for play_id, action_count, action_summary in cur.fetchall()
                    }

            self.table.setRowCount(0)

            for record in records:
                row = self.table.rowCount()
                self.table.insertRow(row)

                for column, value in enumerate(record[:11]):
                    self.set_cell_value(row, column, value)

                self.set_cell_value(row, 11, "No")
                self.set_cell_value(row, 12, str(record[11]))
                self.set_possession_team_cell(row, record[12])
                action_count, action_summary = action_summaries.get(
                    record[11], (0, "")
                )
                action_label = (
                    f"{action_count} action(s)" if action_count else "—"
                )
                self.set_cell_value(row, 14, action_label)
                action_item = self.table.item(row, 14)
                if action_item is not None:
                    action_item.setFlags(
                        action_item.flags() & ~Qt.ItemFlag.ItemIsEditable
                    )
                    if action_summary:
                        action_item.setToolTip(action_summary)

            self.update_status()

            self.status_label.setText(
                f"Loaded {len(records)} plays for {game}."
            )
            self.update_game_analytics()
            self.update_down_distance_preview()
            self.refresh_game_stat_analysis()

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Load Error", str(error)
            )

        finally:
            self._autosave_suspended = False


    def delete_game(self):
        game_id = self.get_selected_game_id()
        if game_id is None:
            QMessageBox.warning(
                self, "No Game Selected", "Select a game before deleting it."
            )
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            g.name,
                            (SELECT COUNT(*) FROM plays p
                             WHERE p.organization_id = g.organization_id
                               AND p.game_id = g.id),
                            (SELECT COUNT(*) FROM game_player_participation gp
                             WHERE gp.organization_id = g.organization_id
                               AND gp.game_id = g.id),
                            (SELECT COUNT(*) FROM player_stat_credits c
                             WHERE c.organization_id = g.organization_id
                               AND c.game_id = g.id),
                            (SELECT COUNT(*) FROM team_game_stat_records r
                             WHERE r.organization_id = g.organization_id
                               AND r.game_id = g.id)
                        FROM games g
                        WHERE g.id = %s
                          AND g.organization_id = %s
                        """,
                        (game_id, self.organization_id),
                    )
                    game_record = cur.fetchone()

            if game_record is None:
                QMessageBox.warning(
                    self, "Game Not Found",
                    "The selected game could not be found."
                )
                self.refresh_games()
                return

            game_name, play_count, roster_count, player_credit_count, team_credit_count = game_record
            answer = QMessageBox.warning(
                self,
                "Confirm Game Deletion",
                (
                    f'Delete "{game_name}" permanently?\n\n'
                    f"Plays: {play_count}\n"
                    f"Game-roster associations: {roster_count}\n"
                    f"Player stat credits: {player_credit_count}\n"
                    f"Team stat records: {team_credit_count}\n\n"
                    "All game-specific imports, reconciliations, participation "
                    "records, plays, and statistics will be deleted. Player "
                    "identities, seasonal roster memberships, and records from "
                    "other games will remain. This cannot be undone."
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

            # Migration 008 changes every FK that directly references games to
            # ON DELETE CASCADE. PostgreSQL performs the full dependent-row
            # deletion inside this single transaction. Player identities and
            # seasonal roster memberships are not delete targets.
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        DELETE FROM games
                        WHERE id = %s
                          AND organization_id = %s
                        RETURNING id
                        """,
                        (game_id, self.organization_id),
                    )
                    if cur.fetchone() is None:
                        raise RuntimeError(
                            "The game was no longer available for deletion."
                        )

            if hasattr(self, "_possession_team_options_cache"):
                self._possession_team_options_cache.pop(game_id, None)
            self.refresh_games()
            self.refresh_season_selector()
            self.refresh_central_report_games()
            self.refresh_central_report_seasons()
            self.update_dashboard()
            if hasattr(self.players_page, "refresh_all"):
                self.players_page.refresh_all()

            QMessageBox.information(
                self,
                "Game Deleted",
                (
                    f'"{game_name}" and its game-specific records were deleted. '
                    "Player identities, seasonal rosters, and other games were preserved."
                ),
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Could Not Delete Game",
                f"The game and its dependent records were not deleted:\n{error}",
            )



    def update_down_distance_preview(self, *_):
        game_id = self.get_selected_game_id()

        self.analytics_situation_table.setRowCount(0)

        if not game_id:
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                    """
                    WITH grouped_plays AS (
                        SELECT
                            down,

                            CASE
                                WHEN distance BETWEEN 1 AND 3
                                    THEN 'Short (1-3)'
                                WHEN distance BETWEEN 4 AND 6
                                    THEN 'Medium (4-6)'
                                WHEN distance >= 7
                                    THEN 'Long (7+)'
                            END AS distance_group,

                            CASE
                                WHEN distance BETWEEN 1 AND 3 THEN 1
                                WHEN distance BETWEEN 4 AND 6 THEN 2
                                WHEN distance >= 7 THEN 3
                            END AS distance_order,

                            rpn

                        FROM plays

                        WHERE game_id = %s
                          AND organization_id = %s
                          AND down IS NOT NULL
                          AND distance IS NOT NULL
                          AND distance >= 1
                    )

                    SELECT
                        down,
                        distance_group,
                        COUNT(*),

                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'R'
                        ),

                        COUNT(*) FILTER (
                            WHERE UPPER(TRIM(COALESCE(rpn, ''))) = 'P'
                        )

                    FROM grouped_plays

                    GROUP BY down, distance_group, distance_order

                    ORDER BY down, distance_order
                    """,
                    (game_id, self.organization_id),
                )

                    rows = cur.fetchall()

            self.analytics_situation_table.setRowCount(len(rows))

            for row_index, row_data in enumerate(rows):
                down, distance_group, total, runs, passes = row_data

                run_pass_total = runs + passes

                if run_pass_total:
                    run_pct = f"{runs / run_pass_total * 100:.1f}%"
                    pass_pct = f"{passes / run_pass_total * 100:.1f}%"
                else:
                    run_pct = "N/A"
                    pass_pct = "N/A"

                values = [
                    f"{down} Down",
                    distance_group,
                    str(total),
                    str(runs),
                    str(passes),
                    run_pct,
                    pass_pct,
                ]

                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)

                    self.analytics_situation_table.setItem(
                        row_index,
                        column,
                        item
                    )

            self.analytics_situation_table.resizeColumnsToContents()

        except Exception as error:
            traceback.print_exc()
            print(f"Down & Distance Analytics Error: {error}")









    def create_game(self):
        dialog = GameSetupDialog(self, teams=self._team_options)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        game_data = dialog.get_game_data()
        if not game_data["name"]:
            QMessageBox.warning(
                self,
                "Missing Game Name",
                "Enter a game name before saving.",
            )
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    home_team_id = self._resolve_game_team(
                        cur,
                        game_data["home_team_id"],
                        game_data["home_team_name"],
                    )
                    away_team_id = self._resolve_game_team(
                        cur,
                        game_data["away_team_id"],
                        game_data["away_team_name"],
                    )
                    if home_team_id is not None and home_team_id == away_team_id:
                        raise ValueError("Home Team and Away Team must be different.")

                    cur.execute(
                        """
                        INSERT INTO games (
                            organization_id, name, opponent, season, game_date,
                            location, scouting_focus, general_notes,
                            home_team_id, away_team_id, venue
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (organization_id, name) DO NOTHING
                        RETURNING id
                        """,
                        (
                            self.organization_id,
                            game_data["name"],
                            game_data["opponent"],
                            game_data["season"],
                            game_data["game_date"],
                            game_data["location"],
                            game_data["scouting_focus"],
                            game_data["general_notes"],
                            home_team_id,
                            away_team_id,
                            game_data["venue"],
                        ),
                    )
                    created_game = cur.fetchone()
                    if created_game is None:
                        raise ValueError("A game with that name already exists.")

                    initial_play_count = game_data["initial_play_count"]
                    if initial_play_count:
                        cur.execute(
                            """
                            INSERT INTO plays (
                                game_name, series_number, play_number, quarter,
                                organization_id, game_id
                            )
                            SELECT %s, 1, generated.play_number, 1, %s, %s
                            FROM generate_series(1, %s) AS generated(play_number)
                            """,
                            (
                                game_data["name"], self.organization_id,
                                created_game[0], initial_play_count,
                            ),
                        )

                    # Immediately make the active seasonal rosters for both
                    # assigned teams available in this game.
                    sync_game_roster_participants(
                        cur, self.organization_id, created_game[0]
                    )

            self.refresh_team_perspectives()
            self.refresh_games()
            index = self.game_selector.findData(created_game[0])
            if index < 0:
                # A previously selected team perspective can hide a newly
                # created matchup. Switch to All Teams so its prepared plays
                # are immediately available in the Play Log.
                self.team_perspective_selector.setCurrentIndex(0)
                self.refresh_games()
                index = self.game_selector.findData(created_game[0])
            if index >= 0:
                self.game_selector.setCurrentIndex(index)
                self.load_game()
            self.refresh_central_report_games()
            self.refresh_season_selector()
            self.refresh_central_report_seasons()
            self.update_dashboard()

            QMessageBox.information(
                self,
                "Game Created",
                f'{game_data["name"]} has been created successfully.',
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Could Not Create Game",
                f"An error occurred:\n{error}",
            )



    def get_selected_game_id(self):
        game_id = self.game_selector.currentData()

        if game_id is None:
            return None

        return int(game_id)


    def load_possession_team_options(self, game_id):
        """Return only the explicitly assigned home/away teams for a game."""
        if not hasattr(self, "_possession_team_options_cache"):
            self._possession_team_options_cache = {}

        if game_id in self._possession_team_options_cache:
            return list(self._possession_team_options_cache[game_id])

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        g.home_team_id, home.name,
                        g.away_team_id, away.name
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
                    (game_id, self.organization_id),
                )
                record = cur.fetchone()

        if record is None:
            raise ValueError("The selected game could not be found.")

        options = []
        home_id, home_name, away_id, away_name = record
        if home_id is not None:
            options.append((home_id, home_name or f"Home Team ({home_id})"))
        if away_id is not None:
            options.append((away_id, away_name or f"Away Team ({away_id})"))
        self._possession_team_options_cache[game_id] = list(options)
        return options


    def set_possession_team_cell(self, row, selected_team_id=None):
        """Create an explicit, nullable possession selector for one play."""
        game_id = self.get_selected_game_id()
        options = self.load_possession_team_options(game_id) if game_id else []
        selector = QComboBox()
        selector.setToolTip(
            "For scrimmage plays, select the team possessing the ball "
            "at the start of the play. Leave Unassigned when unknown or "
            "not applicable, including special-teams situations that "
            "need event-specific classification."
        )
        selector.addItem("Unassigned", None)
        for team_id, team_name in options:
            selector.addItem(team_name, team_id)

        selected_index = selector.findData(selected_team_id)
        selector.setCurrentIndex(selected_index if selected_index >= 0 else 0)
        selector.currentIndexChanged.connect(
            lambda _index, target_row=row: self.schedule_row_autosave(
                target_row, 13
            )
        )
        self.table.setCellWidget(row, 13, selector)


    def get_possession_team_for_row(self, row):
        selector = self.table.cellWidget(row, 13)
        if not isinstance(selector, QComboBox):
            return None
        team_id = selector.currentData()
        if team_id is None:
            return None
        return int(team_id)


    def open_team_statistics_analysis(self):
        selected_team_id = (
            self.team_perspective_selector.currentData()
            if hasattr(self, "team_perspective_selector")
            else None
        )
        dialog = TeamStatisticsDialog(
            self.organization_id,
            get_connection,
            self,
            initial_team_id=selected_team_id,
        )
        dialog.exec()

    def open_game_statistics_entry(self):
        game_id = self.get_selected_game_id()
        if game_id is None:
            QMessageBox.warning(
                self,
                "No Game Selected",
                "Select a game before entering statistics.",
            )
            return

        try:
            dialog = GameStatisticsEntryDialog(
                self.organization_id,
                game_id,
                get_connection,
                self,
                user_id=(
                    self.current_user.get("user_id")
                    or self.current_user.get("id")
                ),
            )
            dialog.exec()
            self.players_page.refresh_all()
            self.refresh_game_stat_analysis()
            self.update_season_analysis()
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Game Statistics Error",
                f"Could not open game statistics entry.\n\n{error}",
            )

    def open_play_by_play_import(self):
        game_id = self.get_selected_game_id()
        if game_id is None:
            QMessageBox.warning(
                self,
                "No Game Selected",
                "Select a game before opening the PBP workbench.",
            )
            return

        user_id = self.current_user.get("user_id") or self.current_user.get("id")
        workbench_dialog = QDialog(self)
        workbench_dialog.setWindowTitle("Football Model — Play-by-Play Workbench")
        workbench_dialog.resize(1500, 940)
        workbench_layout = QVBoxLayout(workbench_dialog)
        workbench = PbpWorkbenchWidget()
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT name, opponent, season, game_date
                        FROM games
                        WHERE id = %s AND organization_id = %s
                        """,
                        (game_id, self.organization_id),
                    )
                    game_context = cursor.fetchone()
            if game_context:
                game_name, opponent, season, game_date = game_context
                workbench.set_game_context(
                    f"Game: {game_name} · Opponent: {opponent or 'Not set'} · "
                    f"Season: {season or 'Unknown'} · Date: {game_date or 'Unknown'}"
                )
            else:
                workbench.set_game_context(f"Selected game ID: {game_id}")
        except Exception:
            workbench.set_game_context(f"Selected game ID: {game_id}")
        workbench.set_import_enabled(
            True,
            "Stage the reviewed source records for the selected game. "
            "This creates a review batch; it does not apply plays or statistics.",
        )
        workbench.import_button.setText("Stage Reviewed Data for Reconciliation")
        workbench_layout.addWidget(workbench)

        stage_state = {"batch_id": None, "thread": None, "worker": None}

        def start_staging(payload):
            if stage_state["thread"] is not None:
                return
            workbench.import_button.setEnabled(False)
            workbench.extract_button.setEnabled(False)
            workbench.status.setText(
                "Staging reviewed source records for reconciliation…"
            )
            thread = QThread(workbench_dialog)
            worker = _PbpWorkbenchStageWorker(
                self.organization_id, game_id, payload, user_id
            )
            worker.moveToThread(thread)
            thread.started.connect(worker.run)

            def staged(batch_id):
                stage_state["batch_id"] = batch_id
                workbench.status.setText(
                    f"Source staged as import batch #{batch_id}; opening reconciliation."
                )
                workbench_dialog.accept()

            def failed(message):
                workbench.status.setText("Staging failed; no reconciliation was opened.")
                workbench.import_button.setEnabled(True)
                workbench.extract_button.setEnabled(True)
                QMessageBox.critical(
                    workbench_dialog, "PBP Staging Error",
                    f"The reviewed source could not be staged.\n\n{message}",
                )

            worker.completed.connect(staged)
            worker.failed.connect(failed)
            worker.completed.connect(thread.quit)
            worker.failed.connect(thread.quit)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            stage_state["thread"] = thread
            stage_state["worker"] = worker
            thread.finished.connect(lambda: stage_state.update(thread=None, worker=None))
            thread.start()

        workbench.import_requested.connect(start_staging)
        workbench_dialog.exec()

        # Closing the separate workbench must not destroy a running QThread.
        extraction_thread = getattr(workbench, "_extract_thread", None)
        if extraction_thread is not None and extraction_thread.isRunning():
            extraction_thread.requestInterruption()
            extraction_thread.wait()

        # If staging began, let the worker finish before the parent UI continues.
        thread = stage_state.get("thread")
        if thread is not None and thread.isRunning():
            thread.wait()
        batch_id = stage_state.get("batch_id")
        if batch_id is not None:
            review_dialog = PlayByPlayImportDialog(
                self.organization_id,
                game_id,
                get_connection,
                self,
                user_id=user_id,
                initial_batch_id=batch_id,
            )
            review_dialog.exec()
            self.load_game()
            self.update_game_analytics()
            if hasattr(self, "players_page") and hasattr(self.players_page, "refresh_all"):
                self.players_page.refresh_all()
            if hasattr(self, "team_statistics_page") and hasattr(self.team_statistics_page, "refresh_all"):
                self.team_statistics_page.refresh_all()


    def manage_game_participation(self):
        game_id = self.get_selected_game_id()
        if game_id is None:
            QMessageBox.warning(
                self,
                "No Game Selected",
                "Select a game before managing its participants.",
            )
            return

        try:
            dialog = GameParticipationDialog(
                self.organization_id,
                game_id,
                get_connection,
                self,
            )
            dialog.exec()
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Game Participation Error",
                f"Could not open the game roster.\n\n{error}",
            )





    def update_dashboard(self):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:

                # Count games belonging to this organization
                    cur.execute("""
                    SELECT COUNT(*)
                    FROM games
                    WHERE organization_id = %s;
                """, (self.organization_id,))

                    game_count = cur.fetchone()[0]

                # Count plays belonging to this organization's games
                    cur.execute("""
                    SELECT COUNT(*)
                    FROM plays p
                    JOIN games g ON p.game_id = g.id
                    WHERE g.organization_id = %s;
                """, (self.organization_id,))

                    play_count = cur.fetchone()[0]

                # Retrieve the five most recently created games
                    cur.execute("""
                    SELECT name, opponent, game_date
                    FROM games
                    WHERE organization_id = %s
                    ORDER BY created_at DESC
                    LIMIT 5;
                    """, (self.organization_id,))

                    recent_games = cur.fetchall()

        # Update dashboard cards
            self.dashboard_game_count.setText(str(game_count))
            self.dashboard_play_count.setText(str(play_count))

        # Reports are not currently stored in a database table
            self.dashboard_report_count.setText("Not tracked")

        # Update recent activity
            if recent_games:
                activity_text = ""

                for name, opponent, game_date in recent_games:
                    opponent_text = opponent or "Opponent not specified"
                    date_text = (
                        game_date.strftime("%b %d, %Y")
                        if game_date
                        else "Date not specified"
                    )

                    activity_text += (
                        f"{name} vs {opponent_text} — {date_text}\n"
                    )

                self.dashboard_activity.setText(activity_text)

            else:
                self.dashboard_activity.setText(
                    "No games have been created yet."
                )

        except Exception as error:
            traceback.print_exc()
            self.dashboard_game_count.setText("—")
            self.dashboard_play_count.setText("—")
            self.dashboard_report_count.setText("—")
            self.dashboard_activity.setText(
                f"Could not load dashboard information: {error}"
            )

            print(f"Dashboard update failed: {error}")




    def update_play_detail(self):
        selected_rows = self.table.selectionModel().selectedRows()

        if not selected_rows:
            for value_label in self.play_detail_values.values():
                value_label.setText("—")
            if hasattr(self, "play_action_table"):
                self.play_action_table.setRowCount(0)
            return

        row = selected_rows[0].row()

        column_mapping = {
            "series": 0,
            "play_number": 1,
            "quarter": 2,
            "game_time": 3,
            "down": 4,
            "distance": 5,
            "hash": 6,
            "yardline": 7,
            "rpn": 8,
            "yards_gained": 9,
            "result": 10,
            "film_verified": 11,
        }

        for field_key, column in column_mapping.items():
            cell_widget = self.table.cellWidget(row, column)
            if isinstance(cell_widget, QComboBox):
                value = cell_widget.currentText().strip()
            else:
                item = self.table.item(row, column)
                value = item.text().strip() if item is not None else ""
            self.play_detail_values[field_key].setText(
                value or "Not recorded"
            )

        play_id_item = self.table.item(row, 12)
        play_id = (
            int(play_id_item.text())
            if play_id_item is not None and play_id_item.text().isdigit()
            else None
        )
        self.play_action_table.setRowCount(0)
        if play_id is None:
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            a.action_sequence,
                            a.action_type,
                            COALESCE(
                                STRING_AGG(
                                    DISTINCT COALESCE(
                                        NULLIF(p.full_name, ''),
                                        NULLIF(ap.source_player_name, '')
                                    ),
                                    ', '
                                ),
                                'Unassigned'
                            ) AS participant_name,
                            COALESCE(
                                STRING_AGG(
                                    DISTINCT NULLIF(
                                        REPLACE(ap.participant_role, '_', ' '),
                                        ''
                                    ),
                                    ', '
                                ),
                                ''
                            ) AS participant_role,
                            a.yards,
                            COALESCE(a.field_position_after,
                                     a.field_position_before, ''),
                            CASE
                                WHEN a.possession_transition_reason IS NULL
                                    THEN ''
                                ELSE COALESCE(before_team.name, 'Unknown')
                                     || ' → '
                                     || COALESCE(after_team.name, 'Unknown')
                                     || ' (' || a.possession_transition_reason || ')'
                            END AS possession_change,
                            a.action_detail
                        FROM play_actions a
                        LEFT JOIN play_action_participants ap
                          ON ap.action_id = a.id
                         AND ap.organization_id = a.organization_id
                        LEFT JOIN players p
                          ON p.id = ap.player_id
                         AND p.organization_id = ap.organization_id
                        LEFT JOIN teams before_team
                          ON before_team.id = a.possession_team_before_id
                         AND before_team.organization_id = a.organization_id
                        LEFT JOIN teams after_team
                          ON after_team.id = a.possession_team_after_id
                         AND after_team.organization_id = a.organization_id
                        WHERE a.organization_id = %s
                          AND a.game_id = %s
                          AND a.play_id = %s
                        GROUP BY
                            a.id, a.action_sequence, a.action_type, a.yards,
                            a.field_position_after, a.field_position_before,
                            a.possession_transition_reason, before_team.name,
                            after_team.name, a.action_detail
                        ORDER BY a.action_sequence, a.id
                        """,
                        (self.organization_id, self.get_selected_game_id(), play_id),
                    )
                    action_rows = cur.fetchall()

            for action in action_rows:
                display_values = [
                    action[0],
                    action[1].replace("_", " ").title(),
                    action[2],
                    action[3].replace("_", " ").title(),
                    "" if action[4] is None else str(action[4]),
                    action[5] or "",
                    action[6] or "",
                ]
                table_row = self.play_action_table.rowCount()
                self.play_action_table.insertRow(table_row)
                for column, value in enumerate(display_values):
                    self.play_action_table.setItem(
                        table_row, column, QTableWidgetItem(str(value))
                    )
                if action[7]:
                    self.play_action_table.item(table_row, 1).setToolTip(
                        str(action[7])
                    )
            self.play_action_table.resizeColumnsToContents()
            if not action_rows:
                self.play_action_table.setRowCount(1)
                self.play_action_table.setItem(
                    0, 0, QTableWidgetItem("No structured action data")
                )
                self.play_action_table.setSpan(0, 0, 1, 7)
        except Exception as error:
            self.play_action_table.setRowCount(1)
            self.play_action_table.setItem(
                0, 0, QTableWidgetItem(f"Action details unavailable: {error}")
            )
            self.play_action_table.setSpan(0, 0, 1, 7)



    def edit_game_setup(self):
        game_id = self.get_selected_game_id()
        if not game_id:
            QMessageBox.warning(
                self,
                "No Game Selected",
                "Select a game before editing its setup.",
            )
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            name, opponent, season, game_date, location,
                            scouting_focus, general_notes,
                            home_team_id, away_team_id, venue
                        FROM games
                        WHERE id = %s AND organization_id = %s
                        """,
                        (game_id, self.organization_id),
                    )
                    record = cur.fetchone()

            if record is None:
                QMessageBox.warning(
                    self,
                    "Game Not Found",
                    "The selected game could not be found.",
                )
                self.refresh_games()
                return

            game_data = {
                "name": record[0],
                "opponent": record[1],
                "season": record[2],
                "game_date": record[3],
                "location": record[4],
                "scouting_focus": record[5],
                "general_notes": record[6],
                "home_team_id": record[7],
                "away_team_id": record[8],
                "venue": record[9],
            }

            dialog = GameSetupDialog(
                self,
                game_data=game_data,
                # Include archived entries so an existing historical matchup
                # remains selected while editing unrelated game details.
                teams=self._all_team_options,
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return

            updated_data = dialog.get_game_data()
            if not updated_data["name"]:
                QMessageBox.warning(
                    self,
                    "Missing Game Name",
                    "The game name cannot be blank.",
                )
                return

            with get_connection() as conn:
                with conn.cursor() as cur:
                    home_team_id = self._resolve_game_team(
                        cur,
                        updated_data["home_team_id"],
                        updated_data["home_team_name"],
                        allow_archived_team_id=game_data["home_team_id"],
                    )
                    away_team_id = self._resolve_game_team(
                        cur,
                        updated_data["away_team_id"],
                        updated_data["away_team_name"],
                        allow_archived_team_id=game_data["away_team_id"],
                    )
                    if home_team_id is not None and home_team_id == away_team_id:
                        raise ValueError("Home Team and Away Team must be different.")

                    roster_context_changed = (
                        home_team_id != game_data["home_team_id"]
                        or away_team_id != game_data["away_team_id"]
                        or updated_data["season"] != game_data["season"]
                    )
                    if roster_context_changed:
                        cur.execute(
                            """
                            SELECT COUNT(*)
                            FROM game_player_participation gp
                            LEFT JOIN roster_memberships rm
                              ON rm.id = gp.roster_membership_id
                             AND rm.organization_id = gp.organization_id
                            WHERE gp.organization_id = %s
                              AND gp.game_id = %s
                              AND (
                                  gp.roster_membership_id IS NULL
                                  OR rm.id IS NULL
                                  OR gp.participation_status <> 'unknown'
                                  OR gp.is_starter
                                  OR gp.notes IS NOT NULL
                                  OR gp.position_snapshot IS NOT NULL
                                  OR gp.jersey_number_snapshot IS DISTINCT FROM rm.jersey_number
                                  OR EXISTS (
                                      SELECT 1
                                      FROM play_participants pp
                                      WHERE pp.game_player_participation_id = gp.id
                                  )
                                  OR EXISTS (
                                      SELECT 1
                                      FROM player_stat_credits credits
                                      WHERE credits.game_player_participation_id = gp.id
                                  )
                              )
                            """,
                            (self.organization_id, game_id),
                        )
                        protected_participants = cur.fetchone()[0]
                        if protected_participants:
                            raise ValueError(
                                "This game already has reviewed or manually edited "
                                "participant/stat records. Its teams or season cannot "
                                "be changed without risking historical data. Create a "
                                "new game for a different matchup or resolve those "
                                "records first."
                            )
                        cur.execute(
                            """
                            DELETE FROM game_player_participation
                            WHERE organization_id = %s AND game_id = %s
                            """,
                            (self.organization_id, game_id),
                        )

                    # Preserve the identity of each side's game data when the
                    # matchup is corrected. Possession and team-stat records
                    # belong to the home/away side for this game, not to the
                    # stale team ID that was previously assigned to that side.
                    old_home_id = game_data["home_team_id"]
                    old_away_id = game_data["away_team_id"]
                    if old_home_id != home_team_id or old_away_id != away_team_id:
                        cur.execute(
                            """
                            UPDATE plays
                            SET possession_team_id = CASE
                                WHEN possession_team_id = %s THEN %s
                                WHEN possession_team_id = %s THEN %s
                                ELSE possession_team_id
                            END
                            WHERE organization_id = %s
                              AND game_id = %s
                              AND possession_team_id IN (%s, %s)
                            """,
                            (
                                old_home_id, home_team_id,
                                old_away_id, away_team_id,
                                self.organization_id, game_id,
                                old_home_id, old_away_id,
                            ),
                        )

                        stat_team_mappings = [
                            (old_id, new_id)
                            for old_id, new_id in (
                                (old_home_id, home_team_id),
                                (old_away_id, away_team_id),
                            )
                            if old_id is not None and new_id is not None and old_id != new_id
                        ]
                        if stat_team_mappings:
                            case_sql = " ".join(
                                "WHEN team_id = %s THEN %s"
                                for _old_id, _new_id in stat_team_mappings
                            )
                            old_team_ids = [old_id for old_id, _new_id in stat_team_mappings]
                            team_id_placeholders = ", ".join(
                                "%s" for _ in old_team_ids
                            )
                            stat_params = []
                            for old_id, new_id in stat_team_mappings:
                                stat_params.extend((old_id, new_id))
                            stat_params.extend((
                                self.organization_id, game_id, *old_team_ids
                            ))
                            cur.execute(
                                f"""
                                UPDATE team_game_stat_records
                                SET team_id = CASE {case_sql} ELSE team_id END
                                WHERE organization_id = %s
                                  AND game_id = %s
                                  AND team_id IN ({team_id_placeholders})
                                """,
                                tuple(stat_params),
                            )

                    cur.execute(
                        """
                        UPDATE games
                        SET
                            name = %s,
                            opponent = %s,
                            season = %s,
                            game_date = %s,
                            location = %s,
                            scouting_focus = %s,
                            general_notes = %s,
                            home_team_id = %s,
                            away_team_id = %s,
                            venue = %s
                        WHERE id = %s
                          AND organization_id = %s
                        """,
                        (
                            updated_data["name"],
                            updated_data["opponent"],
                            updated_data["season"],
                            updated_data["game_date"],
                            updated_data["location"],
                            updated_data["scouting_focus"],
                            updated_data["general_notes"],
                            home_team_id,
                            away_team_id,
                            updated_data["venue"],
                            game_id,
                            self.organization_id,
                        ),
                    )
                    cur.execute(
                        """
                        UPDATE plays
                        SET game_name = %s
                        WHERE game_id = %s
                          AND organization_id = %s
                        """,
                        (updated_data["name"], game_id, self.organization_id),
                    )
                    sync_game_roster_participants(
                        cur, self.organization_id, game_id
                    )

            previous_perspective_id = self.team_perspective_selector.currentData()
            self.refresh_team_perspectives()
            perspective_replacement = previous_perspective_id
            if previous_perspective_id == game_data["home_team_id"] and previous_perspective_id != home_team_id:
                perspective_replacement = home_team_id
            elif previous_perspective_id == game_data["away_team_id"] and previous_perspective_id != away_team_id:
                perspective_replacement = away_team_id
            if perspective_replacement != previous_perspective_id:
                replacement_index = self.team_perspective_selector.findData(
                    perspective_replacement
                )
                if replacement_index >= 0:
                    self.team_perspective_selector.setCurrentIndex(replacement_index)
            self.refresh_games()
            index = self.game_selector.findData(game_id)
            if index >= 0:
                self.game_selector.setCurrentIndex(index)
            self.load_game()
            self.update_game_analytics()
            self.refresh_central_report_games()
            self.refresh_season_selector()
            self.refresh_central_report_seasons()
            self.update_season_analysis()
            self.update_dashboard()

            QMessageBox.information(
                self,
                "Game Updated",
                f'{updated_data["name"]} has been updated successfully.',
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Could Not Update Game",
                f"An error occurred while updating the game:\n{error}",
            )



    def _record_final_backup_result(self, success, message):
        self._final_backup_result = (bool(success), str(message or ""))

    def _retry_close_after_startup_backup(self):
        self._close_waiting_for_startup_backup = False
        self.close()

    def _finish_final_backup_close(self):
        result = self._final_backup_result
        self._final_backup_thread = None
        self._final_backup_worker = None
        self._final_backup_complete = True
        self.statusBar().clearMessage()
        if result is not None and not result[0]:
            QMessageBox.warning(
                self,
                "Backup Warning",
                result[1] or "The final database backup could not be completed.",
            )
        self.close()

    def closeEvent(self, event):
        # Flush pending autosaves before taking the final recovery backup.
        if hasattr(self, "_autosave_timer"):
            self._autosave_timer.stop()

        if hasattr(self, "autosave_pending_rows"):
            if not self.autosave_pending_rows():
                QMessageBox.warning(
                    self,
                    "Unsaved Play Log Changes",
                    "Some pending Play Log edits could not be saved. "
                    "The application will remain open so you can resolve them.",
                )
                if hasattr(self, "_autosave_timer"):
                    self._autosave_timer.start()
                event.ignore()
                return

        if getattr(self, "_final_backup_complete", False):
            event.accept()
            return

        # Do not run two large pg_dump operations at the same time. If the
        # startup recovery backup is still running, wait for it to finish,
        # then take a fresh final backup reflecting the latest edits.
        startup_thread = getattr(self, "_startup_backup_thread", None)
        if startup_thread is not None and startup_thread.isRunning():
            if not getattr(self, "_close_waiting_for_startup_backup", False):
                self._close_waiting_for_startup_backup = True
                startup_thread.finished.connect(
                    self._retry_close_after_startup_backup
                )
            event.ignore()
            return

        final_thread = getattr(self, "_final_backup_thread", None)
        if final_thread is not None:
            # The thread reference remains set until its finished callback
            # records the result and performs the final close.
            event.ignore()
            return

        event.ignore()
        self.statusBar().showMessage(
            "Creating and verifying a final database backup before closing..."
        )
        self._final_backup_result = None
        self._final_backup_thread = QThread(self)
        self._final_backup_worker = _StartupBackupWorker()
        self._final_backup_worker.moveToThread(self._final_backup_thread)
        self._final_backup_thread.started.connect(self._final_backup_worker.run)
        self._final_backup_worker.completed.connect(
            self._record_final_backup_result
        )
        self._final_backup_worker.completed.connect(
            self._final_backup_thread.quit
        )
        self._final_backup_worker.completed.connect(
            self._final_backup_worker.deleteLater
        )
        self._final_backup_thread.finished.connect(
            self._finish_final_backup_close
        )
        self._final_backup_thread.finished.connect(
            self._final_backup_thread.deleteLater
        )
        self._final_backup_thread.start()








    def open_report(self):
        game_id = self.get_selected_game_id()
        game_name = self.game_selector.currentText().strip()

        if game_id is None:
            QMessageBox.warning(
                self,
                "Select a Game",
                "Select a game before generating a report.",
            )
            return

        report_type = self.report_type_selector.currentText()

        dialog = ReportsDialog(
            game_id,
            game_name,
            self.organization_id,
            report_type,
            self
        )
        dialog.exec()


    def open_situational_analysis(self):
        game_id = self.get_selected_game_id()
        game_name = self.game_selector.currentText().strip()

        if not game_id:
            QMessageBox.warning(
                self,
                "Select a Game",
                "Select a saved game before opening situational analysis.",
            )
            return

        dialog = SituationalAnalysisDialog(
            game_id,
            game_name,
            self.organization_id,
            self
        )
        dialog.exec()



    def refresh_auto_calculations(
        self, game_id, update_table=True, edited_fields_by_play=None
    ):
        """Reconcile values owned by automatic calculation, never manual/source data."""
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        id, series_number, down, distance, yardline, yardline_origin,
                        yards_gained, possession_team_id, event_type, rpn,
                        result_reason, drive_ended, down_origin, distance_origin,
                        yards_gained_origin
                    FROM plays
                    WHERE game_id = %s AND organization_id = %s
                    ORDER BY series_number, play_number, id
                    """,
                    (game_id, self.organization_id),
                )
                names = [column.name for column in cur.description]
                records = [dict(zip(names, row)) for row in cur.fetchall()]
                changes_by_id = calculate_play_log_updates(
                    records, edited_fields_by_play=edited_fields_by_play
                )
                reconciled_records = []
                for record in records:
                    reconciled = dict(record)
                    reconciled.update(changes_by_id.get(int(record["id"]), {}))
                    reconciled_records.append(reconciled)
                yardline_conflicts = find_yardline_gain_conflicts(
                    reconciled_records
                )

                for play_id, changes in changes_by_id.items():
                    allowed = {
                        "yards_gained", "yards_gained_origin",
                        "down", "down_origin", "distance", "distance_origin",
                        "yardline", "yardline_origin",
                    }
                    if not set(changes).issubset(allowed):
                        raise ValueError("Calculation engine returned an unsupported field.")
                    assignments = [field + " = %s" for field in changes]
                    values = tuple(changes.values()) + (
                        play_id, game_id, self.organization_id
                    )
                    cur.execute(
                        """
                        UPDATE plays
                        SET """ + ", ".join(assignments) + """
                        WHERE id = %s AND game_id = %s AND organization_id = %s
                        """,
                        values,
                    )

        if update_table and changes_by_id:
            self._autosave_suspended = True
            try:
                row_by_id = {}
                for row in range(self.table.rowCount()):
                    try:
                        row_by_id[int(self.cell_text(row, 12))] = row
                    except (TypeError, ValueError):
                        continue
                columns = {"down": 4, "distance": 5, "yards_gained": 9, "yardline": 7}
                for play_id, changes in changes_by_id.items():
                    row = row_by_id.get(play_id)
                    if row is None:
                        continue
                    for field, column in columns.items():
                        if field in changes:
                            self.set_cell_value(row, column, changes[field])
            finally:
                self._autosave_suspended = False

        self._yardline_gain_conflicts = yardline_conflicts
        if yardline_conflicts:
            conflict_text = "; ".join(
                (
                    f"Play {item['play_id']} gain is {item['entered_gain']} yd, "
                    f"but the next fixed yardline implies {item['yardline_gain']} yd"
                )
                for item in yardline_conflicts
            )
            self.status_label.setText(
                f"Warning: {len(yardline_conflicts)} gain/yardline conflict(s) need review."
            )
            self.status_label.setToolTip(conflict_text)
        else:
            self.status_label.setToolTip("")
        return changes_by_id


    def end_current_drive(self):
        """Mark the current series complete and prepare the next drive."""
        game_id = self.get_selected_game_id()
        game_name = self.game_selector.currentText().strip()
        if game_id is None or not game_name:
            QMessageBox.warning(
                self, "No Game Selected",
                "Select a saved game before ending a drive."
            )
            return

        self._autosave_timer.stop()
        if not self.autosave_pending_rows():
            QMessageBox.warning(
                self, "Drive Not Ended",
                "Some play edits could not be saved. Correct them before ending the drive."
            )
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, series_number, play_number, quarter, drive_ended
                        FROM plays
                        WHERE game_id = %s AND organization_id = %s
                          AND (
                              down IS NOT NULL OR distance IS NOT NULL
                              OR game_time IS NOT NULL OR hash IS NOT NULL
                              OR yardline IS NOT NULL OR rpn IS NOT NULL
                              OR yards_gained IS NOT NULL OR result_reason IS NOT NULL
                              OR possession_team_id IS NOT NULL
                          )
                        ORDER BY play_number DESC, id DESC
                        LIMIT 1
                        """,
                        (game_id, self.organization_id),
                    )
                    last_play = cur.fetchone()
                    if last_play is None:
                        raise ValueError("Record at least one play before ending a drive.")
                    last_id, current_series, last_number, quarter, already_ended = last_play
                    if already_ended:
                        raise ValueError("The most recently entered drive has already ended.")

                    cur.execute(
                        """
                        SELECT COALESCE(MAX(series_number), 0),
                               COALESCE(MAX(play_number), 0)
                        FROM plays
                        WHERE game_id = %s AND organization_id = %s
                        """,
                        (game_id, self.organization_id),
                    )
                    max_series, max_play_number = cur.fetchone()
                    next_series = max(max_series or 0, current_series or 0) + 1

                    cur.execute(
                        """
                        UPDATE plays
                        SET drive_ended = TRUE, drive_end_reason = 'manual'
                        WHERE id = %s AND game_id = %s AND organization_id = %s
                        """,
                        (last_id, game_id, self.organization_id),
                    )

                    cur.execute(
                        """
                        UPDATE plays
                        SET series_number = %s,
                            quarter = COALESCE(%s, quarter),
                            drive_ended = FALSE,
                            drive_end_reason = NULL
                        WHERE game_id = %s AND organization_id = %s
                          AND play_number > %s
                          AND down IS NULL AND distance IS NULL
                          AND game_time IS NULL AND hash IS NULL
                          AND yardline IS NULL AND rpn IS NULL
                          AND yards_gained IS NULL AND result_reason IS NULL
                          AND possession_team_id IS NULL
                        RETURNING play_number
                        """,
                        (next_series, quarter, game_id, self.organization_id, last_number),
                    )
                    blank_rows = cur.fetchall()
                    if blank_rows:
                        next_number = min(row[0] for row in blank_rows)
                    else:
                        next_number = (max_play_number or 0) + 1
                        cur.execute(
                            """
                            INSERT INTO plays (
                                game_name, series_number, play_number, quarter,
                                organization_id, game_id
                            )
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                game_name, next_series, next_number, quarter,
                                self.organization_id, game_id,
                            ),
                        )

            self._pending_autosave_rows.clear()
            self._pending_autosave_columns.clear()
            self.load_game()
            for row in range(self.table.rowCount()):
                if self.cell_text(row, 1) == str(next_number):
                    self.table.selectRow(row)
                    self.table.setCurrentCell(row, 4)
                    break
            self.status_label.setText(
                "Drive ended. Series " + str(next_series)
                + " is ready at Play " + str(next_number) + "."
            )
        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(self, "Could Not End Drive", str(error))


    def add_play(self):
        row = self.table.rowCount()
        previous_series = 1
        next_play_number = row + 1
        if row:
            try:
                previous_series = int(self.cell_text(row - 1, 0) or 1)
            except ValueError:
                previous_series = 1
            try:
                next_play_number = int(self.cell_text(row - 1, 1) or row) + 1
            except ValueError:
                next_play_number = row + 1
        self.table.insertRow(row)

        defaults = {
            0: str(previous_series),
            1: str(next_play_number),
            2: "1",       # Quarter
            3: "",   # Game time
            4: "",        # Down
            5: "",        # Distance
            6: "",        # Hash
            7: "",     # Yardline unknown until confirmed
            8: "",        # Run / Pass / No play
            9: "",        # Yards gained
            10: "",       # Result
            11: "",     # Film verified
            12: "",       # Database ID: blank means new record
        }

        for column, value in defaults.items():
            self.set_cell_value(row, column, value)

        self.set_possession_team_cell(row)
        self.table.setCurrentCell(row, 4)
        self.table.editItem(self.table.item(row, 4))
        self.update_status()

    def open_statistics(self):
        game = self.game_selector.currentText().strip()

        if not game:
            QMessageBox.warning(
                self,
                "Select a Game",
                "Select or enter a game name first.",
         )
            return

        dialog = StatisticsDialog(game, self.organization_id, self)
        dialog.exec()

    def save_changes(self):
        print("DEBUG: Save Changes button triggered.", flush=True)

        game = self.game_selector.currentText().strip()
        print(f"DEBUG: Selected game = {game!r}", flush=True)

        if not game:
            QMessageBox.warning(
                self, "Game Required", "Select a game first."
            )
            return

        game_id = self.get_selected_game_id()

        if game_id is None:
            QMessageBox.warning(
                self,
                "Game Required",
                "The selected game could not be found. Refresh the game list.",
            )
            return

        saved_count = 0
        self._autosave_timer.stop()

        def optional_int(value, field_name, row_number):
            value = value.strip()

            if value == "":
                return None

            try:
                return int(value)
            except ValueError:
                raise ValueError(
                    f"Row {row_number}: {field_name} must be "
                    "a whole number or left blank."
                )

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:

                    for row in range(self.table.rowCount()):
                        row_number = row + 1

                        values = [
                            self.cell_text(row, col).strip()
                            for col in range(11)
                        ]

                    # Sequence defaults.
                        series = optional_int(
                            values[0], "Series number", row_number
                        )
                        play_number = optional_int(
                            values[1], "Play number", row_number
                        )

                        if series is None:
                            series = 1

                        if play_number is None:
                            play_number = row_number

                        if series < 1 or play_number < 1:
                            raise ValueError(
                                f"Row {row_number}: series and play "
                                "numbers must be positive."
                            )

                    # Optional numeric fields.
                        quarter = optional_int(
                            values[2], "Quarter", row_number
                        )
                        down = optional_int(
                            values[4], "Down", row_number
                        )
                        distance = optional_int(
                            values[5], "Distance", row_number
                        )
                        yards_gained = optional_int(
                            values[9], "Yards gained", row_number
                        )

                        if quarter is not None and quarter not in (1, 2, 3, 4, 5):
                            raise ValueError(
                                f"Row {row_number}: quarter must be 1–5."
                            )

                        if down is not None and down not in (1, 2, 3, 4):
                            raise ValueError(
                                f"Row {row_number}: down must be 1–4."
                            )

                        if distance is not None and distance < 0:
                            raise ValueError(
                                f"Row {row_number}: distance cannot be negative."
                            )

                    # Yardline.
                        yardline_text = values[7].strip().upper()

                        if yardline_text in ("", "N/A", "NA"):
                            yardline = None
                        else:
                            yardline = optional_int(
                                yardline_text, "Yardline", row_number
                            )

                            if yardline is not None and (
                                not -49 <= yardline <= 50
                                or yardline == 0
                            ):
                                raise ValueError(
                                    f"Row {row_number}: yardline must be "
                                    f"-49 to 50, excluding 0, or N/A."
                                )

                    # Hash.
                        hash_value = values[6].strip().upper()

                        if hash_value in ("", "N/A", "NA"):
                            hash_value = None
                        elif hash_value not in (
                            "L", "M", "R", "LH", "RH",
                            "LM", "RM", "LEFT", "RIGHT", "MIDDLE"
                        ):
                            raise ValueError(
                                f"Row {row_number}: invalid hash."
                            )

                    # Run / Pass / No Play.
                        rpn = values[8].strip().upper()

                        if rpn in ("", "N/A", "NA"):
                            rpn = None
                        elif rpn in ("R", "RUN"):
                            rpn = "R"
                        elif rpn in ("P", "PASS"):
                            rpn = "P"
                        elif rpn in ("N", "NO PLAY", "NO-PLAY", "NOPLAY"):
                            rpn = "N"
                        else:
                            raise ValueError(
                                f"Row {row_number}: R/P/N must be R, P, "
                                f"N, or left blank."
                            )

                        game_time = values[3] or None
                        result = values[10] or None

                    # Reflect assigned sequence numbers in the UI.
                        self.set_cell_value(row, 0, str(series))
                        self.set_cell_value(row, 1, str(play_number))

                    # Database ID is stored in hidden column 12.
                        db_id_text = self.cell_text(row, 12).strip()

                        fields = (
                            game,
                            series,
                            play_number,
                            quarter,
                            game_time,
                            down,
                            distance,
                            hash_value,
                            rpn,
                            yards_gained,
                            result,
                            yardline,
                            self.get_possession_team_for_row(row),
                        )

                        if db_id_text:
                            try:
                                db_id = int(db_id_text)
                            except ValueError:
                                raise ValueError(
                                    f"Row {row_number}: invalid database ID. "
                                    "Reload the game and try again."
                                )

                            cur.execute(
                                """
                                UPDATE plays
                                SET game_name = %s,
                                    series_number = %s,
                                play_number = %s,
                                quarter = %s,
                                game_time = %s,
                                down = %s,
                                distance = %s,
                                hash = %s,
                                rpn = %s,
                                yards_gained = %s,
                                result_reason = %s,
                                yardline = %s,
                                possession_team_id = %s,
                                game_id = %s,
                                yards_gained_origin = CASE WHEN %s THEN 'manual' ELSE yards_gained_origin END,
                                down_origin = CASE WHEN %s THEN 'manual' ELSE down_origin END,
                                distance_origin = CASE WHEN %s THEN 'manual' ELSE distance_origin END,
                                yardline_origin = CASE WHEN %s THEN 'manual' ELSE yardline_origin END
                            WHERE id = %s
                              AND organization_id = %s
                            """,
                                fields + (
                                    game_id,
                                    9 in self._pending_autosave_columns.get(row, set()),
                                    4 in self._pending_autosave_columns.get(row, set()),
                                    5 in self._pending_autosave_columns.get(row, set()),
                                    7 in self._pending_autosave_columns.get(row, set()),
                                    db_id,
                                    self.organization_id,
                             ),
                            )

                            if cur.rowcount != 1:
                                raise ValueError(
                                f"Row {row_number}: database record "
                                "was not found. Reload the game."
                            )

                        else:
                            cur.execute(
                            """
                            INSERT INTO plays (
                                game_name,
                                series_number,
                                play_number,
                                quarter,
                                game_time,
                                down,
                                distance,
                                hash,
                                rpn,
                                yards_gained,
                                result_reason,
                                yardline,
                                possession_team_id,
                                organization_id,
                                game_id,
                                down_origin,
                                distance_origin,
                                yards_gained_origin,
                                yardline_origin
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s, %s, %s,
                                CASE WHEN %s THEN 'manual' ELSE 'unset' END,
                                CASE WHEN %s THEN 'manual' ELSE 'unset' END,
                                CASE WHEN %s THEN 'manual' ELSE 'unset' END,
                                CASE WHEN %s THEN 'manual' ELSE 'unset' END
                            )
                            RETURNING id
                            """,
                                fields + (
                                    self.organization_id,
                                    game_id,
                                    4 in self._pending_autosave_columns.get(row, set()),
                                    5 in self._pending_autosave_columns.get(row, set()),
                                    9 in self._pending_autosave_columns.get(row, set()),
                                    7 in self._pending_autosave_columns.get(row, set()),
                                ),
                            )

                            new_id = cur.fetchone()[0]
                            self.set_cell_value(row, 12, str(new_id))

                        saved_count += 1

            authoritative_edits = {}
            column_fields = {
                4: "down", 5: "distance",
                7: "yardline", 9: "yards_gained",
            }
            for edited_row, edited_columns in self._pending_autosave_columns.items():
                try:
                    play_id = int(self.cell_text(edited_row, 12))
                except (TypeError, ValueError):
                    continue
                fields = {
                    column_fields[column]
                    for column in edited_columns
                    if column in column_fields
                }
                if fields:
                    authoritative_edits[play_id] = fields

            self._pending_autosave_rows.clear()
            self._pending_autosave_columns.clear()
            self.refresh_auto_calculations(
                game_id,
                update_table=True,
                edited_fields_by_play=authoritative_edits,
            )
            self.refresh_games()
            self.update_season_analysis()

            self.status_label.setText(
                f"Saved successfully. Processed {saved_count} plays."
         )

            QMessageBox.information(
                self,
                "Save Complete",
                f"Saved {saved_count} play records.",
            )

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Save Error",
                f"No changes from this save were committed.\n\n{error}",
            )

    def schedule_row_autosave(self, row, column=None):
        if self._autosave_suspended:
            return

    # Film Verified and Database ID are not autosaved.
        if column in (11, 12):
            return

        game_name = self.game_selector.currentText().strip()

        if not game_name:
            self.status_label.setText("Select a game before editing plays.")
            return

        game_id = self.get_selected_game_id()

        if game_id is None:
            self.status_label.setText("Autosave unavailable: game not found.")
            return

    # Remember which game this row belongs to.
        self._pending_autosave_rows[row] = (game_id, game_name)
        if column in (4, 5, 7, 9):
            self._pending_autosave_columns.setdefault(row, set()).add(column)

    # Restart the timer after each edit.
        self._autosave_timer.start()


    def autosave_pending_rows(self):
        pending = dict(self._pending_autosave_rows)
        failed_rows = set()
        successful_games = set()
        authoritative_edits_by_game = {}

        for row, game_info in pending.items():
            game_id, game_name = game_info

            if row < 0 or row >= self.table.rowCount():
                failed_rows.add(row)
                continue

            edited_columns = self._pending_autosave_columns.get(row, set())
            if not self.autosave_row(row, game_id, game_name, edited_columns):
                failed_rows.add(row)
            else:
                try:
                    play_id = int(self.cell_text(row, 12))
                except (TypeError, ValueError):
                    play_id = None
                if play_id is not None:
                    column_fields = {
                        4: "down", 5: "distance",
                        7: "yardline", 9: "yards_gained",
                    }
                    edited_fields = {
                        column_fields[column]
                        for column in edited_columns
                        if column in column_fields
                    }
                    if edited_fields:
                        authoritative_edits_by_game.setdefault(game_id, {})[
                            play_id
                        ] = edited_fields
                self._pending_autosave_rows.pop(row, None)
                self._pending_autosave_columns.pop(row, None)
                successful_games.add(game_id)

        if not failed_rows:
            for saved_game_id in successful_games:
                self.refresh_auto_calculations(
                    saved_game_id,
                    update_table=True,
                    edited_fields_by_play=authoritative_edits_by_game.get(saved_game_id, {}),
                )
                # Keep every visible analysis surface synchronized with the
                # persisted play data. Only refresh game-specific views when
                # the saved game is still the selected game.
                if self.get_selected_game_id() == saved_game_id:
                    self.update_game_analytics()
                    self.update_down_distance_preview()
                    self.refresh_game_stat_analysis()
                self.update_season_analysis()
        return len(failed_rows) == 0


    def autosave_row(self, row, game_id, game_name, edited_columns=None):
        edited_columns = set(edited_columns or ())
        self._autosave_suspended = True

        try:
            values = [
                self.cell_text(row, col).strip()
                for col in range(11)
            ]

            def optional_int(value, field_name):
                if value == "":
                    return None

                try:
                    return int(value)
                except ValueError:
                    raise ValueError(
                        f"{field_name} must be a whole number or blank."
                    )

            series = optional_int(values[0], "Series number")
            play_number = optional_int(values[1], "Play number")

            if series is None:
                series = 1

            if play_number is None:
                play_number = row + 1

            if series < 1 or play_number < 1:
                raise ValueError("Series and play numbers must be positive.")

            quarter = optional_int(values[2], "Quarter")
            down = optional_int(values[4], "Down")
            distance = optional_int(values[5], "Distance")
            yards_gained = optional_int(values[9], "Yards gained")

            if quarter is not None and quarter not in (1, 2, 3, 4, 5):
                raise ValueError("Quarter must be between 1 and 5.")

            if down is not None and down not in (1, 2, 3, 4):
                raise ValueError("Down must be between 1 and 4.")

            if distance is not None and distance < 0:
                raise ValueError("Distance cannot be negative.")

            yardline_text = values[7].upper()

            if yardline_text in ("", "N/A", "NA"):
                yardline = None
            else:
                yardline = optional_int(yardline_text, "Yardline")

                if yardline is not None and (
                    not -49 <= yardline <= 50 or yardline == 0
                ):
                    raise ValueError(
                        "Yardline must be -49 to 50, excluding 0, or N/A."
                    )

            hash_value = values[6].upper()

            if hash_value in ("", "N/A", "NA"):
                hash_value = None
            elif hash_value not in (
                "L", "M", "R", "LH", "RH",
                "LM", "RM", "LEFT", "RIGHT", "MIDDLE"
            ):
                raise ValueError("Invalid hash value.")

            rpn = values[8].upper()

            if rpn in ("", "N/A", "NA"):
                rpn = None
            elif rpn in ("R", "RUN"):
                rpn = "R"
            elif rpn in ("P", "PASS"):
                rpn = "P"
            elif rpn in ("N", "NO PLAY", "NO-PLAY", "NOPLAY"):
                rpn = "N"
            else:
                raise ValueError("R/P/N must be R, P, N, or blank.")

            game_time = values[3] or None
            result = values[10] or None

            fields = (
                game_name,
                series,
                play_number,
                quarter,
                game_time,
                down,
                distance,
                hash_value,
                rpn,
                yards_gained,
                result,
                yardline,
                self.get_possession_team_for_row(row),
            )

        # Update the visible sequence numbers without triggering autosave.
            self.set_cell_value(row, 0, str(series))
            self.set_cell_value(row, 1, str(play_number))

            db_id_text = self.cell_text(row, 12).strip()

            with get_connection() as conn:
                with conn.cursor() as cur:

                    if db_id_text:
                        db_id = int(db_id_text)

                        cur.execute(
                        """
                            UPDATE plays
                            SET
                            game_name = %s,
                            series_number = %s,
                            play_number = %s,
                            quarter = %s,
                            game_time = %s,
                            down = %s,
                            distance = %s,
                            hash = %s,
                            rpn = %s,
                            yards_gained = %s,
                            result_reason = %s,
                            yardline = %s,
                            possession_team_id = %s,
                            game_id = %s,
                            yards_gained_origin = CASE WHEN %s THEN 'manual' ELSE yards_gained_origin END,
                            down_origin = CASE WHEN %s THEN 'manual' ELSE down_origin END,
                            distance_origin = CASE WHEN %s THEN 'manual' ELSE distance_origin END,
                            yardline_origin = CASE WHEN %s THEN 'manual' ELSE yardline_origin END
                        WHERE id = %s
                          AND organization_id = %s
                          AND game_id = %s
                        """,
                            fields + (
                                game_id,
                                9 in edited_columns,
                                4 in edited_columns,
                                5 in edited_columns,
                                7 in edited_columns,
                                db_id,
                                self.organization_id,
                                game_id,
                            ),
                        )

                        if cur.rowcount != 1:
                            raise ValueError(
                            "Play record was not found. Reload the game."
                            )

                    else:
                        cur.execute(
                        """
                        INSERT INTO plays (
                            game_name,
                            series_number,
                            play_number,
                            quarter,
                            game_time,
                            down,
                            distance,
                            hash,
                            rpn,
                            yards_gained,
                            result_reason,
                            yardline,
                            possession_team_id,
                            organization_id,
                            game_id,
                            down_origin,
                            distance_origin,
                            yards_gained_origin,
                            yardline_origin
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s,
                            CASE WHEN %s THEN 'manual' ELSE 'unset' END,
                            CASE WHEN %s THEN 'manual' ELSE 'unset' END,
                            CASE WHEN %s THEN 'manual' ELSE 'unset' END,
                            CASE WHEN %s THEN 'manual' ELSE 'unset' END
                        )
                        RETURNING id
                        """,
                            fields + (
                                self.organization_id,
                                game_id,
                                4 in edited_columns,
                                5 in edited_columns,
                                9 in edited_columns,
                                7 in edited_columns,
                            ),
                        )

                        new_id = cur.fetchone()[0]
                        self.set_cell_value(row, 12, str(new_id))

            self.status_label.setText(
                f"Autosaved Play {play_number} — {game_name}"
            )
            return True

        except Exception as error:
            traceback.print_exc()
            self.status_label.setText(
                f"Autosave failed for row {row + 1}: {error}"
            )
            print(
                f"DEBUG: Autosave failed for row {row + 1}: {error}",
                flush=True,
            )
            return False

        finally:
            self._autosave_suspended = False



    def set_cell_value(self, row, column, value):
        # Dropdowns for common football charting fields.
        options = {
            2: ["", "1", "2", "3", "4", "5"],  # Quarter
            4: ["", "1", "2", "3", "4"],       # Down
            6: ["", "L", "M", "R", "N/A"],     # Hash
            8: ["", "R", "P", "N"],            # Run / Pass / No play
            11: ["", "No", "Yes"],             # Film verified
        }

        if column in options:
            combo = QComboBox()
            combo.addItems(options[column])

            # Hash can use a custom value if needed.
            if column == 6:
                combo.setEditable(True)

            if column == 8:
                combo.setToolTip(
                    "R = Run, P = Pass, N = No play"
                )

            text = (
                "N/A"
                if column == 7 and value is None
                else "" if value is None
                else str(value)
            )

            # Preserve existing values that aren't in the suggestions.
            if text and combo.findText(text) == -1:
                combo.addItem(text)

            combo.setCurrentText(text)
            self.table.setCellWidget(row, column, combo)

# Detect changes made through dropdowns
            if column != 11:
                combo.currentTextChanged.connect(
                    lambda value, r=row, c=column:
                        self.schedule_row_autosave(r, c)
                    )

        else:
            text = (
                "N/A"
                if column == 7 and value is None
                else "" if value is None
                else str(value)
            )
            previous_state = self.table.blockSignals(True)

            try:
                self.table.setItem(
                    row, column, QTableWidgetItem(text)
                    )
            finally:
                self.table.blockSignals(previous_state)

    def cell_text(self, row, column):
        widget = self.table.cellWidget(row, column)

        if isinstance(widget, QComboBox):
            return widget.currentText().strip()

        item = self.table.item(row, column)
        return item.text().strip() if item else ""

    def delete_selected(self):
        rows = sorted(
            {
                index.row()
                for index in self.table.selectionModel().selectedRows()
            },
            reverse=True,
        )

        if not rows:
            QMessageBox.information(
                self, "Select a Play", "Select a row to delete."
            )
            return

        answer = QMessageBox.question(
            self,
            "Confirm Deletion",
            "Delete the selected play records permanently?",
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

    # Stop the timer and save pending edits before changing row positions.
        self._autosave_timer.stop()

        if not self.autosave_pending_rows():
            QMessageBox.warning(
                self,
                "Deletion Cancelled",
                (
                    "One or more pending play edits could not be saved.\n\n"
                    "Correct the affected entries and try deleting again."
                ),
            )
            return

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    for row in rows:
                        db_id = self.cell_text(row, 12)

                        if db_id:
                            cur.execute(
                            """
                            DELETE FROM plays
                            WHERE id = %s
                              AND organization_id = %s
                            """,
                                (int(db_id), self.organization_id),
                            )

            for row in rows:
                self.table.removeRow(row)

            self.update_status()
            self.status_label.setText(
                f"Deleted {len(rows)} selected rows."
            )

        except Exception as error:
            traceback.print_exc()
            QMessageBox.critical(
                self, "Delete Error", str(error)
            )



    def update_status(self):
        self.status_label.setText(
            f"Ready | {self.table.rowCount()} plays"
        )


def _log_uncaught_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    print("\n========== UNHANDLED APPLICATION EXCEPTION =========", file=sys.stderr)
    traceback.print_exception(exc_type, exc_value, exc_traceback, file=sys.stderr)
    print("=====================================================\n", file=sys.stderr)
    sys.stderr.flush()


if __name__ == "__main__":
    sys.excepthook = _log_uncaught_exception
    app = QApplication(sys.argv)
    screen_bounds_filter = ScreenBoundsFilter(app)
    app.installEventFilter(screen_bounds_filter)

    try:
        apply_database_migrations()
        # Seed the shared football statistic catalog after its schema exists.
        # This is idempotent and keeps new/updated built-in stats available
        # without requiring a separate administrator action.
        with get_connection() as connection:
            seed_global_stat_catalog(connection)
    except Exception as error:
        traceback.print_exc()
        QMessageBox.critical(
            None,
            "Database Setup Error",
            f"Could not prepare the Football Model database.\\n\\n{error}",
        )
        sys.exit(1)


    saved_user = load_session()

    if saved_user is not None:
        current_user = saved_user

    else:
        login_dialog = LoginDialog()

        if login_dialog.exec() != QDialog.DialogCode.Accepted:
            sys.exit(0)

        current_user = login_dialog.user
        save_session(current_user)

    window = FootballApp(current_user)
    window.showMaximized()

    def start_startup_backup():
        # The user may close the window before this zero-delay callback runs.
        # In that case, the final-close backup already owns recovery.
        final_thread = getattr(window, "_final_backup_thread", None)
        if getattr(window, "_final_backup_complete", False):
            return
        if final_thread is not None and final_thread.isRunning():
            return
        # A multi-gigabyte database backup must never block the main window.
        window.statusBar().showMessage(
            "Creating a database recovery backup in the background..."
        )
        backup_thread = QThread(app)
        backup_worker = _StartupBackupWorker()
        backup_worker.moveToThread(backup_thread)
        backup_thread.started.connect(backup_worker.run)

        def finish_startup_backup(success, message):
            window.statusBar().clearMessage()
            if not success:
                QMessageBox.warning(
                    window,
                    "Backup Warning",
                    message or "The startup recovery backup could not be completed.",
                )

        backup_worker.completed.connect(finish_startup_backup)
        backup_worker.completed.connect(backup_thread.quit)
        backup_worker.completed.connect(backup_worker.deleteLater)
        backup_thread.finished.connect(backup_thread.deleteLater)
        def release_backup_references():
            window._startup_backup_thread = None
            window._startup_backup_worker = None

        backup_thread.finished.connect(release_backup_references)
        window._startup_backup_thread = backup_thread
        window._startup_backup_worker = backup_worker
        backup_thread.start()

    QTimer.singleShot(0, start_startup_backup)

    sys.exit(app.exec())