"""Organization custom-field definition management dialog."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from custom_fields_repository import (
    create_custom_field_definition,
    load_custom_field_definitions,
    make_custom_field_key,
    set_custom_field_active,
    update_custom_field_definition,
)


SCOPE_OPTIONS = (
    ("Seasonal Player Roster", "player"),
    ("Seasonal Staff Roster", "staff"),
    ("Player + Staff Rosters", "both"),
    ("Player Identity", "player_identity"),
    ("Staff Identity", "staff_identity"),
    ("Team (including tracked opponents)", "team"),
    ("Game", "game"),
    ("Play", "play"),
)

TYPE_OPTIONS = (
    ("Short Text", "text"),
    ("Long Text", "long_text"),
    ("Whole Number", "integer"),
    ("Decimal", "decimal"),
    ("Number (legacy)", "number"),
    ("Yes / No", "boolean"),
    ("Date", "date"),
    ("Dropdown", "dropdown"),
    ("Multi-select", "multi_select"),
    ("URL", "url"),
)


class CustomFieldsManagementDialog(QDialog):
    """Create and manage reusable organization-owned custom-field definitions."""

    def __init__(self, organization_id, connection_factory, parent=None):
        super().__init__(parent)
        self.organization_id = int(organization_id)
        self.connection_factory = connection_factory
        self.selected_field = None
        self.fields_by_id = {}

        self.setWindowTitle("Manage Custom Fields")
        self.resize(1120, 780)
        self.setMinimumSize(850, 620)

        layout = QVBoxLayout(self)
        title = QLabel("Organization Custom Fields")
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        description = QLabel(
            "Define reusable fields for player identities, seasonal rosters, "
            "staff, teams, games, and plays. These fields store coaching and "
            "program information; measurable football statistics belong in "
            "the separate Statistics Catalog."
        )
        description.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(description)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Field", "Record Type", "Type", "Section", "Required", "Active",
        ])
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self.load_selected_field)
        layout.addWidget(self.table, 1)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.field_key_input = QLineEdit()
        self.field_key_input.setPlaceholderText("Generated from the field name")
        self.field_key_input.setReadOnly(True)

        self.display_name_input = QLineEdit()
        self.display_name_input.setPlaceholderText("e.g. Coverage Shell")

        self.scope_input = QComboBox()
        for label, value in SCOPE_OPTIONS:
            self.scope_input.addItem(label, value)

        self.type_input = QComboBox()
        for label, value in TYPE_OPTIONS:
            self.type_input.addItem(label, value)
        self.type_input.currentIndexChanged.connect(
            self.update_option_editor_visibility
        )
        self.scope_input.setToolTip(
            "Record scope is fixed after creation to protect existing values."
        )
        self.type_input.setToolTip(
            "Data type is fixed after creation. Create a new field to change types."
        )

        self.section_input = QLineEdit("General")
        self.description_input = QLineEdit()
        self.description_input.setPlaceholderText(
            "Optional explanation shown to coaches"
        )
        self.required_input = QCheckBox("Require a value when this field is used")
        self.default_value_input = QLineEdit()
        self.default_value_input.setPlaceholderText("Optional default value")
        self.order_input = QSpinBox()
        self.order_input.setRange(0, 100000)

        self.options_input = QPlainTextEdit()
        self.options_input.setPlaceholderText(
            "One choice per line. Use value | label when they should differ."
        )
        self.options_input.setMaximumHeight(110)
        self.options_note = QLabel(
            "Removed choices are retained as inactive so historical values remain readable."
        )
        self.options_note.setWordWrap(True)
        self.options_note.setStyleSheet("color: gray;")

        form.addRow("Field Key", self.field_key_input)
        form.addRow("Display Name", self.display_name_input)
        form.addRow("Record Type", self.scope_input)
        form.addRow("Data Type", self.type_input)
        form.addRow("Section", self.section_input)
        form.addRow("Description", self.description_input)
        form.addRow("", self.required_input)
        form.addRow("Default Value", self.default_value_input)
        form.addRow("Display Order", self.order_input)
        form.addRow("Dropdown / Multi-select Options", self.options_input)
        form.addRow("", self.options_note)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.save_button = QPushButton("Create Field")
        self.save_button.clicked.connect(self.save_field)
        self.toggle_button = QPushButton("Deactivate Field")
        self.toggle_button.clicked.connect(self.toggle_active)
        self.toggle_button.setEnabled(False)
        self.clear_button = QPushButton("New Field")
        self.clear_button.clicked.connect(self.clear_form)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.accept)

        actions.addWidget(self.save_button)
        actions.addWidget(self.toggle_button)
        actions.addWidget(self.clear_button)
        actions.addStretch()
        actions.addWidget(close_button)
        layout.addLayout(actions)

        self.refresh_fields()
        self.clear_form()

    def refresh_fields(self):
        with self.connection_factory() as connection:
            fields = load_custom_field_definitions(
                connection,
                self.organization_id,
                include_inactive=True,
            )

        self.fields_by_id = {field["id"]: field for field in fields}
        self.table.setRowCount(0)
        scope_labels = dict((value, label) for label, value in SCOPE_OPTIONS)
        type_labels = dict((value, label) for label, value in TYPE_OPTIONS)

        for field in fields:
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = (
                field["display_name"],
                scope_labels.get(field["applies_to"], field["applies_to"]),
                type_labels.get(field["data_type"], field["data_type"]),
                field["section_name"],
                "Yes" if field["is_required"] else "No",
                "Yes" if field["is_active"] else "No",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setData(Qt.ItemDataRole.UserRole, field["id"])
                self.table.setItem(row, column, item)

        self.table.resizeColumnsToContents()

    def load_selected_field(self):
        row = self.table.currentRow()
        if row < 0:
            return
        field_id = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        field = self.fields_by_id.get(field_id)
        if field is None:
            return

        self.selected_field = field
        self.field_key_input.setText(field["field_key"])
        self.display_name_input.setText(field["display_name"])
        self.scope_input.setCurrentIndex(
            max(0, self.scope_input.findData(field["applies_to"]))
        )
        self.type_input.setCurrentIndex(
            max(0, self.type_input.findData(field["data_type"]))
        )
        self.section_input.setText(field["section_name"] or "General")
        self.description_input.setText(field["description"] or "")
        self.required_input.setChecked(bool(field["is_required"]))
        self.default_value_input.setText(field["default_value"] or "")
        self.order_input.setValue(int(field["display_order"] or 0))

        active_options = [
            option for option in field["options"]
            if option.get("is_active", True)
        ]
        self.options_input.setPlainText("\n".join(
            (
                f"{option['value']} | {option['label']}"
                if option["value"] != option["label"]
                else option["value"]
            )
            for option in active_options
        ))

        # Scope and type changes require a deliberate data migration, so they
        # are immutable after creation. A new field is required for a new type.
        self.field_key_input.setReadOnly(True)
        self.scope_input.setEnabled(False)
        self.type_input.setEnabled(False)
        self.save_button.setText("Save Field Changes")
        self.toggle_button.setEnabled(True)
        self.toggle_button.setText(
            "Deactivate Field" if field["is_active"] else "Reactivate Field"
        )
        self.update_option_editor_visibility()

    def clear_form(self):
        self.table.clearSelection()
        self.selected_field = None
        self.field_key_input.clear()
        self.field_key_input.setReadOnly(True)
        self.display_name_input.clear()
        self.scope_input.setCurrentIndex(0)
        self.scope_input.setEnabled(True)
        self.type_input.setCurrentIndex(0)
        self.type_input.setEnabled(True)
        self.section_input.setText("General")
        self.description_input.clear()
        self.required_input.setChecked(False)
        self.default_value_input.clear()
        self.order_input.setValue(0)
        self.options_input.clear()
        self.save_button.setText("Create Field")
        self.toggle_button.setEnabled(False)
        self.toggle_button.setText("Deactivate Field")
        self.update_option_editor_visibility()

    def update_option_editor_visibility(self, *_args):
        is_choice = self.type_input.currentData() in {"dropdown", "multi_select"}
        self.options_input.setVisible(is_choice)
        self.options_note.setVisible(is_choice)

    def parse_options(self):
        options = []
        for line in self.options_input.toPlainText().splitlines():
            line = line.strip()
            if not line:
                continue
            value, separator, label = line.partition("|")
            value = value.strip()
            label = label.strip() if separator else value
            options.append({"value": value, "label": label or value})
        return options

    def save_field(self):
        display_name = self.display_name_input.text().strip()
        if not display_name:
            QMessageBox.warning(self, "Field Name Required", "Enter a display name.")
            self.display_name_input.setFocus()
            return

        data_type = (
            self.selected_field["data_type"]
            if self.selected_field
            else self.type_input.currentData()
        )
        options = self.parse_options() if data_type in {"dropdown", "multi_select"} else []
        if data_type in {"dropdown", "multi_select"} and not options:
            QMessageBox.warning(
                self,
                "Options Required",
                "Add at least one option for a dropdown or multi-select field.",
            )
            self.options_input.setFocus()
            return

        try:
            with self.connection_factory() as connection:
                if self.selected_field:
                    update_custom_field_definition(
                        connection,
                        self.organization_id,
                        self.selected_field["id"],
                        display_name,
                        description=self.description_input.text(),
                        is_required=self.required_input.isChecked(),
                        default_value=self.default_value_input.text() or None,
                        options=options,
                        section_name=self.section_input.text(),
                        display_order=self.order_input.value(),
                    )
                    message = "Custom field updated."
                else:
                    field_key = make_custom_field_key(display_name)
                    create_custom_field_definition(
                        connection,
                        self.organization_id,
                        field_key,
                        display_name,
                        self.scope_input.currentData(),
                        data_type=data_type,
                        description=self.description_input.text(),
                        is_required=self.required_input.isChecked(),
                        default_value=self.default_value_input.text() or None,
                        options=options,
                        section_name=self.section_input.text(),
                        display_order=self.order_input.value(),
                    )
                    message = "Custom field created."

            self.refresh_fields()
            self.clear_form()
            QMessageBox.information(self, "Custom Field Saved", message)
        except Exception as error:
            QMessageBox.critical(self, "Could Not Save Custom Field", str(error))

    def toggle_active(self):
        if not self.selected_field:
            return
        try:
            with self.connection_factory() as connection:
                set_custom_field_active(
                    connection,
                    self.organization_id,
                    self.selected_field["id"],
                    not self.selected_field["is_active"],
                )
            self.refresh_fields()
            self.clear_form()
        except Exception as error:
            QMessageBox.critical(
                self, "Could Not Update Custom Field", str(error)
            )
