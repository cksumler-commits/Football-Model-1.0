"""Reusable category-driven player stat entry grid.

The columns are generated from football_stat_catalog rather than hard-coded
SQL columns. Persistence is intentionally delegated to the statistics
repository so the same grid can be reused for game entry and player review.
"""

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
    categories,
    stats_for_category,
    validate_stat_value,
)


class StatEntryGrid(QWidget):
    def __init__(self, parent=None, scope="player"):
        super().__init__(parent)
        self.scope = scope
        self.players = []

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
            "Enter known values only. Leave unknown statistics blank; zero is a valid recorded value."
        )
        self.description_label.setWordWrap(True)
        self.description_label.setStyleSheet("color: gray;")
        layout.addWidget(self.description_label)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Player", "Jersey"])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectItems
        )
        self.table.setEditTriggers(
            QTableWidget.EditTrigger.AllEditTriggers
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        self._rebuild_columns()

    def set_players(self, players):
        """Set rows from dictionaries containing id, name, and optional jersey."""
        self.players = [dict(player) for player in players]
        self._rebuild_rows()

    def selected_category(self):
        return self.category_selector.currentData()

    def _current_stats(self):
        category = self.selected_category()
        if not category:
            return []
        return stats_for_category(category, self.scope)

    def _rebuild_columns(self, *_):
        stats = self._current_stats()
        self.table.clear()
        self.table.setColumnCount(2 + len(stats))
        self.table.setHorizontalHeaderLabels(
            ["Player", "Jersey"] + [stat.label for stat in stats]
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

    def get_entries(self):
        """Return validated entered values without guessing blank values."""
        stats = self._current_stats()
        entries = []

        for row, player in enumerate(self.players):
            values = {}
            for column, stat in enumerate(stats, start=2):
                item = self.table.item(row, column)
                raw_value = item.text().strip() if item else ""
                value = validate_stat_value(stat.code, raw_value)
                if value is not None:
                    values[stat.code] = value

            entries.append({
                "player_id": player.get("id"),
                "values": values,
            })

        return entries

    def set_category(self, category):
        index = self.category_selector.findData(category)
        if index >= 0:
            self.category_selector.setCurrentIndex(index)
