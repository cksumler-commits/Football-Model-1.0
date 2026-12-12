"""Launch a read-only PBP extraction preview without the full desktop app.

Run from the repository root with:
    python src/play_by_play_standalone.py

The launcher reuses the production source parsers and canonical event
normalizer, but does not stage imports or write to either database.
"""

import sys
import traceback

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QInputDialog,
)

from database import get_connection
from play_by_play_import_dialog import PlayByPlayImportDialog
from session_store import clear_session, load_session, save_session
from user_store import authenticate_user


class StandaloneLoginDialog(QDialog):
    """Small login prompt used only by the standalone PBP launcher."""

    def __init__(self):
        super().__init__()
        self.user = None
        self.setWindowTitle("Football Model — Play-by-Play Test")
        self.setMinimumWidth(360)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Log in to choose an organization and game."))

        layout.addWidget(QLabel("Username"))
        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText("Username")
        layout.addWidget(self.username_input)

        layout.addWidget(QLabel("Password"))
        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText("Password")
        self.password_input.returnPressed.connect(self._login)
        layout.addWidget(self.password_input)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Log In")
        buttons.accepted.connect(self._login)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _login(self):
        username = self.username_input.text().strip()
        password = self.password_input.text()
        if not username or not password:
            QMessageBox.warning(
                self, "Missing Information",
                "Enter both your username and password.",
            )
            return
        try:
            user = authenticate_user(username, password)
        except Exception as error:
            QMessageBox.critical(
                self, "Login Error",
                f"Could not connect to the account database.\n\n{error}",
            )
            return
        if user is None:
            QMessageBox.warning(
                self, "Login Failed",
                "The username or password was not accepted, or the account "
                "has no active organization membership.",
            )
            self.password_input.clear()
            self.password_input.setFocus()
            return
        self.user = user
        self.accept()


def _session_is_active(user):
    """Reject stale sessions whose organization membership has ended."""
    if not user or not user.get("id") or not user.get("organization_id"):
        return False
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1
                FROM organization_members
                WHERE organization_id = %s
                  AND user_id = %s
                  AND membership_status = 'active'
                """,
                (user["organization_id"], user["id"]),
            )
            return cursor.fetchone() is not None


def _get_current_user():
    user = load_session()
    try:
        if _session_is_active(user):
            return user
    except Exception:
        # A broken/stale saved session should not prevent a fresh login.
        traceback.print_exc()

    clear_session()
    login = StandaloneLoginDialog()
    if login.exec() != QDialog.DialogCode.Accepted:
        return None
    save_session(login.user)
    return login.user


def _choose_game(organization_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, name, opponent, season, game_date
                FROM games
                WHERE organization_id = %s
                ORDER BY game_date DESC NULLS LAST, name
                """,
                (organization_id,),
            )
            games = cursor.fetchall()

    if not games:
        QMessageBox.information(
            None,
            "No Games Available",
            "This organization does not have any games yet. Create a game "
            "in the main Football Model application, then launch this tool again.",
        )
        return None

    labels = []
    game_ids_by_label = {}
    for game_id, name, opponent, season, game_date in games:
        label = (
            f"{name} — {opponent or 'Opponent not set'} | "
            f"{season or 'Season n/a'} | "
            f"{game_date or 'Date n/a'} | Game #{game_id}"
        )
        labels.append(label)
        game_ids_by_label[label] = game_id

    selected, accepted = QInputDialog.getItem(
        None,
        "Choose Game",
        "Select the game whose play-by-play you want to test:",
        labels,
        0,
        False,
    )
    if not accepted or selected not in game_ids_by_label:
        return None
    return game_ids_by_label[selected]


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Football Model PBP Test")

    try:
        user = _get_current_user()
        if user is None:
            return 0

        game_id = _choose_game(user["organization_id"])
        if game_id is None:
            return 0

        dialog = PlayByPlayImportDialog(
            organization_id=user["organization_id"],
            game_id=game_id,
            get_connection=get_connection,
            user_id=user["id"],
            enable_archive_maintenance=False,
            preview_only=True,
        )
        dialog.exec()
        return 0

    except Exception as error:
        traceback.print_exc()
        QMessageBox.critical(
            None,
            "Play-by-Play Test Launcher Error",
            f"Could not open the standalone PBP dialog.\n\n{error}",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
