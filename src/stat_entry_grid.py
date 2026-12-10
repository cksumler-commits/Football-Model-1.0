"""Category-driven stat entry grid supporting built-in and database definitions."""

from dataclasses import dataclass
import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from football_stat_catalog import (
    SIGNED_YARDAGE_STAT_CODES,
    categories,
    stats_for_category,
)


@dataclass(frozen=True)
class GridStat:
    code: str
    label: str
    description: str
    unit: str


class StatEntryGrid(QWidget):
    def __init__(
        self, parent=None, scope="player",
        entity_label="Player", secondary_label="Jersey",
    ):
        super().__init__(parent)
        self.scope = scope
        self.entity_label = entity_label
        self.secondary_label = secondary_label
        self.players = []
        self.database_stats = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.category_selector = QComboBox()
        for category in categories(scope):
            self.category_selector.addItem(category, category)
        self.category_selector.currentIndexChanged.connect(
            self._rebuild_columns
        )
        layout.addWidget(self.category_selector)

        self.description_label = QLabel(
            "Enter known values only. Leave unknown statistics blank; "
            "zero is a valid recorded value."
        )
        self.description_label.setWordWrap(True)
        self.description_label.setStyleSheet("color: gray;")
        layout.addWidget(self.description_label)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([self.entity_label, self.secondary_label])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectItems
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.AllEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        self._rebuild_columns()

    def set_players(self, players):
        """Set rows with id, name, optional jersey, and optional stat values."""
        self.players = [dict(player) for player in players]
        self._rebuild_rows()

    def set_stat_definitions(self, definitions):
        """Use rows returned by load_stat_definitions() instead of static data.

        Expected row shape:
        id, organization_id, stat_code, stat_name, category, scope, unit,
        aggregation_method, is_derived, display_order, description.
        """
        selected = self.selected_category()
        parsed = []
        for row in definitions:
            if isinstance(row, dict):
                code = row["stat_code"]
                label = row["stat_name"]
                category = row["category"]
                scope = row["scope"]
                unit = row.get("unit") or "count"
                derived = bool(row.get("is_derived"))
                description = row.get("description") or ""
            else:
                (
                    _id, _organization_id, code, label, category, scope,
                    unit, _aggregation, derived, _order, description,
                ) = row
                unit = unit or "count"
                description = description or ""

            if scope != self.scope or derived:
                continue
            parsed.append((category, GridStat(code, label, description, unit)))

        self.database_stats = parsed
        categories_in_order = list(dict.fromkeys(
            category for category, _stat in parsed
        ))
        self.category_selector.blockSignals(True)
        self.category_selector.clear()
        for category in categories_in_order:
            self.category_selector.addItem(category, category)
        index = self.category_selector.findData(selected)
        self.category_selector.setCurrentIndex(max(0, index))
        self.category_selector.blockSignals(False)
        self._rebuild_columns()

    def selected_category(self):
        return self.category_selector.currentData()

    def _current_stats(self):
        category = self.selected_category()
        if not category:
            return []
        if self.database_stats is not None:
            return [
                stat for stat_category, stat in self.database_stats
                if stat_category == category
            ]
        return stats_for_category(category, self.scope)

    def _rebuild_columns(self, *_):
        stats = self._current_stats()
        self.table.clear()
        self.table.setColumnCount(2 + len(stats))
        self.table.setHorizontalHeaderLabels(
            [self.entity_label, self.secondary_label] + [stat.label for stat in stats]
        )
        self.table.setRowCount(0)
        self._rebuild_rows()

    def _rebuild_rows(self):
        stats = self._current_stats()
        self.table.setRowCount(len(self.players))

        for row, player in enumerate(self.players):
            name_item = QTableWidgetItem(str(player.get("name") or ""))
            jersey_item = QTableWidgetItem(str(player.get("jersey") or ""))
            for item in (name_item, jersey_item):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            name_item.setData(Qt.ItemDataRole.UserRole, player.get("id"))
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, jersey_item)

            existing = player.get("stats") or {}
            for column, stat in enumerate(stats, start=2):
                value = existing.get(stat.code)
                item = QTableWidgetItem("" if value is None else str(value))
                item.setToolTip(stat.description or stat.label)
                self.table.setItem(row, column, item)

        self.table.resizeColumnsToContents()

    @staticmethod
    def _validate_value(stat, raw_value):
        if raw_value is None or str(raw_value).strip() == "":
            return None
        try:
            numeric = float(raw_value)
        except (TypeError, ValueError):
            raise ValueError(f"{stat.label} must be numeric.")
        if not math.isfinite(numeric):
            raise ValueError(f"{stat.label} must be a finite number.")
        if numeric < 0 and stat.code not in SIGNED_YARDAGE_STAT_CODES:
            raise ValueError(f"{stat.label} cannot be negative.")
        if stat.unit in {"count", "seconds"} and not numeric.is_integer():
            raise ValueError(f"{stat.label} must be a whole number.")
        return int(numeric) if numeric.is_integer() else numeric

    def get_entries(self, include_blank=False):
        """Return validated values; optionally include blank cells as None for clearing."""
        stats = self._current_stats()
        entries = []
        for row, player in enumerate(self.players):
            values = {}
            for column, stat in enumerate(stats, start=2):
                item = self.table.item(row, column)
                raw_value = item.text().strip() if item else ""
                value = self._validate_value(stat, raw_value)
                if value is not None or include_blank:
                    values[stat.code] = value
            entries.append({"player_id": player.get("id"), "values": values})
        return entries

    def set_category(self, category):
        index = self.category_selector.findData(category)
        if index >= 0:
            self.category_selector.setCurrentIndex(index)
