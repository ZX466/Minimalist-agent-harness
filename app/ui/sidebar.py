"""左侧会话列表。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..storage import ConversationSummary


class ConversationRow(QWidget):
    def __init__(self, summary: ConversationSummary, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = summary.title
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(2)

        self.title_label = QLabel(self)
        self.title_label.setTextFormat(Qt.PlainText)
        self.date_label = QLabel(summary.date_label, self)
        self.date_label.setObjectName("DateLabel")
        layout.addWidget(self.title_label)
        layout.addWidget(self.date_label)
        self.setMinimumHeight(46)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        width = max(20, self.width() - 16)
        metrics = QFontMetrics(self.title_label.font())
        self.title_label.setText(metrics.elidedText(self._title, Qt.ElideRight, width))


class Sidebar(QWidget):
    new_chat_requested = Signal()
    conversation_selected = Signal(str)
    rename_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(220)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 14, 12, 12)
        layout.setSpacing(10)

        header = QLabel("对话", self)
        header.setObjectName("SectionTitle")
        layout.addWidget(header)

        self.new_button = QPushButton("＋ 新对话", self)
        self.new_button.setObjectName("PrimaryButton")
        self.new_button.clicked.connect(self.new_chat_requested)
        layout.addWidget(self.new_button)

        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("ConversationList")
        self.list_widget.setSpacing(2)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        self.list_widget.customContextMenuRequested.connect(self._show_menu)
        layout.addWidget(self.list_widget, 1)

        self.empty_label = QLabel("还没有会话", self)
        self.empty_label.setObjectName("EmptyLabel")
        self.empty_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty_label)
        self.empty_label.setVisible(False)

    def refresh(
        self,
        summaries: list[ConversationSummary],
        current_id: str | None = None,
    ) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        selected_item: QListWidgetItem | None = None
        for summary in summaries:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, summary.id)
            row = ConversationRow(summary)
            item.setSizeHint(row.sizeHint())
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, row)
            if summary.id == current_id:
                selected_item = item
        if selected_item is not None:
            self.list_widget.setCurrentItem(selected_item)
        self.list_widget.blockSignals(False)
        self.empty_label.setVisible(not summaries)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        conversation_id = item.data(Qt.UserRole)
        if conversation_id:
            self.conversation_selected.emit(str(conversation_id))

    def _show_menu(self, position) -> None:
        item = self.list_widget.itemAt(position)
        if item is None:
            return
        conversation_id = str(item.data(Qt.UserRole))
        menu = QMenu(self)
        rename_action = menu.addAction("重命名")
        delete_action = menu.addAction("删除")
        chosen = menu.exec(self.list_widget.mapToGlobal(position))
        if chosen is rename_action:
            self.rename_requested.emit(conversation_id)
        elif chosen is delete_action:
            self.delete_requested.emit(conversation_id)
