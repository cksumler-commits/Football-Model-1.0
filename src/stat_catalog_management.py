"""Organization-scoped custom statistic catalog management dialog."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from statistics_repository import (
    create_custom_stat_definition,
    set_custom_stat_active,
)


class StatCatalogManagementDialog(QDialog):
    def __init__(self, organization_id, connection_factory, parent=None):
        super().__init__(parent)
        self.organization_id = organization_id
        self.connection_factory = connection_factory
        self.selected_stat_code = None

        self.setWindowTitle("Manage Organization Statistics")
        self.resize(1120, 720)

        layout = QVBoxLayout(self)
        title = QLabel("Organization-Specific Statistics")
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        description = QLabel(
            "Create player or team statistics that are available only inside "
            "this organization. Use an existing global stat code to create an "
            "organization-specific override. Custom derived formulas are not "
            "supported here; these definitions store coach-entered values."
        )
        description.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(description)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "Code", "Name", "Category", "Scope", "Unit",
            "Aggregation", "Active", "Description",
        ])
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self.load_selected_stat)
        layout.addWidget(self.table, 1)

        form = QFormLayout()
        self.code_input = QLineEdit()
        self.code_input.setPlaceholderText("e.g. explosive_plays")
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. Explosive Plays")
        self.category_input = QLineEdit()
        self.category_input.setPlaceholderText("e.g. Offense")
        self.scope_input = QComboBox()
        self.scope_input.addItem("Player", "player")
        self.scope_input.addItem("Team", "team")
        self.unit_input = QLineEdit("count")
        self.unit_input.setPlaceholderText("count, yards, seconds, etc.")
        self.aggregation_input = QComboBox()
        for label, value in (
            ("Sum", "sum"),
            ("Maximum", "max"),
            ("Minimum", "min"),
            ("Average", "average"),
        ):
            self.aggregation_input.addItem(label, value)
        self.order_input = QSpinBox()
        self.order_input.setRange(0, 100000)
        self.description_input = QLineEdit()
        self.description_input.setPlaceholderText(
            "Optional explanation shown with the statistic"
        )

        form.addRow("Stat Code", self.code_input)
        form.addRow("Display Name", self.name_input)
        form.addRow("Category", self.category_input)
        form.addRow("Scope", self.scope_input)
        form.addRow("Unit", self.unit_input)
        form.addRow("Aggregation", self.aggregation_input)
        form.addRow("Display Order", self.order_input)
        form.addRow("Description", self.description_input)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.save_button = QPushButton("Save / Update Statistic")
        self.save_button.clicked.connect(self.save_statistic)
        self.toggle_button = QPushButton("Deactivate")
        self.toggle_button.clicked.connect(self.toggle_active)
        self.clear_button = QPushButton("Clear Form")
        self.clear_button.clicked.connect(self.clear_form)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)
        actions.addWidget(self.save_button)
        actions.addWidget(self.toggle_button)
        actions.addWidget(self.clear_button)
        actions.addStretch()
        actions.addWidget(close_button)
        layout.addLayout(actions)

        self.refresh_statistics()
        self.clear_form()

    def refresh_statistics(self):
        with self.connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        stat_code, stat_name, category, scope, unit,
                        aggregation_method, is_active, description,
                        display_order
                    FROM stat_definitions
                    WHERE organization_id = %s
                    ORDER BY display_order, category, stat_name
                    """,
                    (self.organization_id,),
                )
                rows = cursor.fetchall()

        self.table.setRowCount(0)
        for record in rows:
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = record[:8]
            for column, value in enumerate(values):
                item = QTableWidgetItem(
                    "" if value is None else str(value)
                )
                if column == 6:
                    item.setText("Yes" if value else "No")
                item.setData(Qt.ItemDataRole.UserRole, record[0])
                self.table.setItem(row, column, item)

    def load_selected_stat(self):
        row = self.table.currentRow()
        if row < 0:
            self.selected_stat_code = None
            self.toggle_button.setEnabled(False)
            return

        self.selected_stat_code = self.table.item(row, 0).text()
        values = [
            self.table.item(row, column).text()
            for column in range(8)
        ]
        self.code_input.setText(values[0])
        self.code_input.setEnabled(False)
        self.name_input.setText(values[1])
        self.category_input.setText(values[2])
        self.scope_input.setCurrentIndex(
            max(0, self.scope_input.findData(values[3].lower()))
        )
        self.unit_input.setText(values[4])
        self.aggregation_input.setCurrentIndex(
            max(0, self.aggregation_input.findData(values[5].lower()))
        )
        try:
            self.order_input.setValue(int(
                self._selected_display_order(row)
            ))
        except (TypeError, ValueError):
            self.order_input.setValue(0)
        self.description_input.setText(values[7])
        self.toggle_button.setEnabled(True)
        self.toggle_button.setText(
            "Deactivate" if values[6] == "Yes" else "Reactivate"
        )

    def _selected_display_order(self, row):
        code = self.table.item(row, 0).text()
        with self.connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT display_order
                    FROM stat_definitions
                    WHERE organization_id = %s AND stat_code = %s
                    """,
                    (self.organization_id, code),
                )
                record = cursor.fetchone()
        return record[0] if record else 0

    def clear_form(self):
        self.table.clearSelection()
        self.selected_stat_code = None
        self.code_input.clear()
        self.code_input.setEnabled(True)
        self.name_input.clear()
        self.category_input.clear()
        self.scope_input.setCurrentIndex(0)
        self.unit_input.setText("count")
        self.aggregation_input.setCurrentIndex(0)
        self.order_input.setValue(0)
        self.description_input.clear()
        self.toggle_button.setEnabled(False)
        self.toggle_button.setText("Deactivate")

    def save_statistic(self):
        try:
            with self.connection_factory() as connection:
                stat_id = create_custom_stat_definition(
                    connection,
                    self.organization_id,
                    self.code_input.text(),
                    self.name_input.text(),
                    self.category_input.text(),
                    self.scope_input.currentData(),
                    unit=self.unit_input.text().strip() or "count",
                    aggregation_method=self.aggregation_input.currentData(),
                    is_derived=False,
                    description=self.description_input.text().strip() or None,
                    display_order=self.order_input.value(),
                )
            self.refresh_statistics()
            self.clear_form()
            QMessageBox.information(
                self,
                "Statistic Saved",
                f"Organization statistic saved (ID {stat_id}).",
            )
        except Exception as error:
            QMessageBox.critical(self, "Could Not Save Statistic", str(error))

    def toggle_active(self):
        if not self.selected_stat_code:
            return
        row = self.table.currentRow()
        if row < 0:
            return
        is_active = self.table.item(row, 6).text() == "Yes"
        try:
            with self.connection_factory() as connection:
                set_custom_stat_active(
                    connection,
                    self.organization_id,
                    self.selected_stat_code,
                    not is_active,
                )
            self.refresh_statistics()
            self.clear_form()
        except Exception as error:
            QMessageBox.critical(
                self, "Could Not Update Statistic", str(error)
            )
