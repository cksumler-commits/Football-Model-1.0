import unittest

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from roster_membership_management import RosterSheetTable


APP = QApplication.instance() or QApplication([])


class RosterSheetPasteTests(unittest.TestCase):
    def test_pastes_multiple_tab_delimited_rows(self):
        # The final column is reserved for hidden roster identity metadata.
        table = RosterSheetTable(2, 6)
        table.setCurrentCell(0, 0)
        QApplication.clipboard().setText(
            "12\tJordan Example\tQB\t6'2\"\t215\n"
            "13\tCasey Example\tWR\t5'11\"\t190"
        )
        event = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_V,
            Qt.KeyboardModifier.ControlModifier,
        )
        table.keyPressEvent(event)

        self.assertEqual(table.item(0, 0).text(), "12")
        self.assertEqual(table.item(0, 1).text(), "Jordan Example")
        self.assertEqual(table.item(0, 2).text(), "QB")
        self.assertEqual(table.item(1, 0).text(), "13")
        self.assertEqual(table.item(1, 1).text(), "Casey Example")
        self.assertEqual(table.item(1, 4).text(), "190")

    def test_paste_does_not_replace_hidden_roster_identity(self):
        table = RosterSheetTable(1, 4)
        header = table.verticalHeaderItem(0)
        if header is None:
            from PySide6.QtWidgets import QTableWidgetItem
            header = QTableWidgetItem("1")
            table.setVerticalHeaderItem(0, header)
        header.setData(Qt.ItemDataRole.UserRole, 1234)
        header.setData(Qt.ItemDataRole.UserRole + 1, 5678)
        table.setCurrentCell(0, 0)
        QApplication.clipboard().setText("7\tJordan Example")
        event = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_V,
            Qt.KeyboardModifier.ControlModifier,
        )
        table.keyPressEvent(event)
        self.assertEqual(
            table.verticalHeaderItem(0).data(Qt.ItemDataRole.UserRole),
            1234,
        )
        self.assertEqual(
            table.verticalHeaderItem(0).data(Qt.ItemDataRole.UserRole + 1),
            5678,
        )


if __name__ == "__main__":
    unittest.main()
