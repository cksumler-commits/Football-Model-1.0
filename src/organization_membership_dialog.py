"""Organization membership management with audit-safe removal and ownership transfer."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from user_store import (
    add_organization_member,
    list_active_organization_members,
    remove_organization_member,
    transfer_organization_ownership,
)


class OrganizationMembershipDialog(QDialog):
    def __init__(self, organization_id, current_user_id, get_connection, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.current_user_id = current_user_id
        self.get_connection = get_connection
        self.current_role = None

        self.setWindowTitle("Organization Members")
        self.resize(760, 520)
        self._build_ui()
        self.refresh_members()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Membership removal preserves the account and its historical records. "
            "The organization must always retain an owner."
        ))

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Username", "Role", "Joined"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.add_button = QPushButton("Add Existing Account")
        self.remove_button = QPushButton("End Membership")
        self.transfer_button = QPushButton("Transfer Ownership")
        self.refresh_button = QPushButton("Refresh")
        self.close_button = QPushButton("Close")
        self.add_button.clicked.connect(self.add_member)
        self.remove_button.clicked.connect(self.remove_member)
        self.transfer_button.clicked.connect(self.transfer_ownership)
        self.refresh_button.clicked.connect(self.refresh_members)
        self.close_button.clicked.connect(self.accept)
        for button in (
            self.add_button, self.remove_button,
            self.transfer_button, self.refresh_button,
        ):
            row.addWidget(button)
        row.addStretch()
        row.addWidget(self.close_button)
        layout.addLayout(row)

        self.status_label = QLabel("Ready.")
        layout.addWidget(self.status_label)

    def refresh_members(self):
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT role
                        FROM organization_members
                        WHERE organization_id = %s
                          AND user_id = %s
                          AND membership_status = 'active'
                        """,
                        (self.organization_id, self.current_user_id),
                    )
                    current = cursor.fetchone()
            self.current_role = current[0] if current else None
            members = list_active_organization_members(self.organization_id)
            self.table.setRowCount(len(members))
            for row, (user_id, username, role, joined_at) in enumerate(members):
                values = [username, role, str(joined_at or "")]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, user_id)
                    self.table.setItem(row, column, item)
            self.table.resizeColumnsToContents()
            manager = self.current_role in {"owner", "admin"}
            self.add_button.setEnabled(manager)
            self.remove_button.setEnabled(manager)
            self.transfer_button.setEnabled(
                self.current_role == "owner"
                and any(row[2] != "owner" for row in members)
            )
            self.status_label.setText(
                f"{len(members)} active member(s). Your role: {self.current_role or 'inactive'}."
            )
        except Exception as error:
            QMessageBox.critical(
                self, "Membership Load Error",
                f"Could not load organization members.\n\n{error}",
            )

    def _selected_member(self):
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole), item.text()

    def add_member(self):
        username, accepted = QInputDialog.getText(
            self, "Add Existing Account",
            "Enter the exact username of an account that has already registered:",
        )
        if not accepted or not username.strip():
            return
        try:
            with self.get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT id
                        FROM app_users
                        WHERE LOWER(username) = LOWER(%s)
                        """,
                        (username.strip(),),
                    )
                    row = cursor.fetchone()
            if row is None:
                raise ValueError(
                    "That account does not exist yet. The person must register first."
                )
            role, accepted = QInputDialog.getItem(
                self, "Choose Organization Role",
                "Assign this account as:",
                ["member", "admin"], 0, False,
            )
            if not accepted:
                return
            add_organization_member(
                self.organization_id,
                row[0],
                role=role,
                actor_user_id=self.current_user_id,
            )
            self.refresh_members()
            self.status_label.setText(f"Added {username.strip()} as {role}.")
        except Exception as error:
            QMessageBox.warning(
                self, "Could Not Add Member",
                f"Membership was not changed.\n\n{error}",
            )

    def remove_member(self):
        selected = self._selected_member()
        if selected is None:
            QMessageBox.information(self, "Select a Member", "Select a member first.")
            return
        user_id, username = selected
        if user_id == self.current_user_id:
            QMessageBox.warning(
                self, "Cannot Remove Yourself",
                "Use ownership transfer first if you are the sole owner.",
            )
            return
        answer = QMessageBox.question(
            self, "End Organization Membership",
            f"End {username}'s membership? Their account and historical data will remain.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            remove_organization_member(
                self.organization_id,
                user_id,
                actor_user_id=self.current_user_id,
                notes="Membership ended through Organization Members.",
            )
            self.refresh_members()
            self.status_label.setText(f"Ended {username}'s membership. Account preserved.")
        except Exception as error:
            QMessageBox.warning(
                self, "Could Not End Membership",
                f"Membership was not changed.\n\n{error}",
            )

    def transfer_ownership(self):
        selected = self._selected_member()
        if selected is None:
            QMessageBox.information(
                self, "Select a Member", "Select the active member who will receive ownership."
            )
            return
        user_id, username = selected
        if user_id == self.current_user_id:
            return
        answer = QMessageBox.question(
            self, "Transfer Organization Ownership",
            f"Transfer ownership to {username}? Your role will become admin.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            transfer_organization_ownership(
                self.organization_id,
                self.current_user_id,
                user_id,
                actor_user_id=self.current_user_id,
            )
            self.refresh_members()
            self.status_label.setText(f"Ownership transferred to {username}.")
        except Exception as error:
            QMessageBox.warning(
                self, "Ownership Transfer Failed",
                f"Ownership was not changed.\n\n{error}",
            )
