"""对话区：欢迎页 / 消息列表 / 气泡 / Markdown 渲染。"""

from __future__ import annotations

import json
from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase, QTextDocument
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..models import Message
from .theme import DANGER

_REASONING_MODES = ("expanded", "collapsed", "hidden")


def normalize_reasoning_mode(mode: str | bool) -> str:
    if isinstance(mode, bool):
        return "expanded" if mode else "hidden"
    return mode if mode in _REASONING_MODES else "collapsed"


def markdown_to_html(text: str) -> str:
    document = QTextDocument()
    document.setMarkdown(text, QTextDocument.MarkdownDialectGitHub)
    return document.toHtml()


class MessageBubble(QWidget):
    def __init__(
        self,
        message: Message,
        parent: QWidget | None = None,
        *,
        reasoning_mode: str = "collapsed",
    ) -> None:
        super().__init__(parent)
        self.role = message.role
        self._raw = message.content
        self._raw_reasoning = message.reasoning
        self._reasoning_mode = normalize_reasoning_mode(reasoning_mode)
        self._reasoning_initialized = False
        self._is_error = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 3, 0, 3)
        outer.setSpacing(0)

        self.bubble = QWidget(self)
        self.bubble.setObjectName("UserBubble" if self.role == "user" else "AssistantBubble")
        bubble_layout = QVBoxLayout(self.bubble)
        bubble_layout.setContentsMargins(12, 9, 12, 9)
        bubble_layout.setSpacing(8)

        self.reasoning_toggle = QToolButton(self.bubble)
        self.reasoning_toggle.setObjectName("ReasoningToggle")
        self.reasoning_toggle.setText("▸ 思考过程")
        self.reasoning_toggle.setCheckable(True)
        self.reasoning_toggle.toggled.connect(self._toggle_reasoning)

        self.reasoning_box = QWidget(self.bubble)
        self.reasoning_box.setObjectName("ReasoningBox")
        reasoning_layout = QVBoxLayout(self.reasoning_box)
        reasoning_layout.setContentsMargins(10, 8, 10, 8)
        self.reasoning_label = QLabel(self.reasoning_box)
        self.reasoning_label.setObjectName("ReasoningText")
        self.reasoning_label.setWordWrap(True)
        self.reasoning_label.setTextFormat(Qt.PlainText)
        self.reasoning_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        reasoning_layout.addWidget(self.reasoning_label)
        self.reasoning_box.setVisible(False)

        self.text_label = QLabel(self.bubble)
        self.text_label.setObjectName("MessageText")
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.text_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.text_label.setMinimumWidth(0)

        if self.role == "assistant":
            bubble_layout.addWidget(self.reasoning_toggle)
            bubble_layout.addWidget(self.reasoning_box)
        bubble_layout.addWidget(self.text_label)

        if self.role == "user":
            outer.addStretch(1)
            outer.addWidget(self.bubble)
        else:
            outer.addWidget(self.bubble)
            outer.addStretch(1)

        if message.reasoning:
            self.reasoning_label.setText(message.reasoning)
            self.set_reasoning_mode(self._reasoning_mode)
        else:
            self.reasoning_toggle.setVisible(False)

        if message.content:
            if self.role == "user":
                self.text_label.setTextFormat(Qt.PlainText)
                self.text_label.setText(message.content)
            else:
                self.render_markdown()
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.set_bubble_max_width(640)

    # ------------------------------------------------------------------ 内容
    @property
    def content(self) -> str:
        return self._raw

    @property
    def reasoning(self) -> str:
        return self._raw_reasoning

    def set_bubble_max_width(self, width: int) -> None:
        limit = int(width * (0.82 if self.role == "user" else 0.94))
        self.bubble.setMaximumWidth(max(240, limit))

    def start_streaming(self, reasoning_mode: str | bool = "collapsed") -> None:
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setText("▍")
        self._reasoning_mode = normalize_reasoning_mode(reasoning_mode)
        self._reasoning_initialized = False

    def append_content(self, chunk: str) -> None:
        self._raw += chunk
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setText(self._raw)

    def append_reasoning(self, chunk: str) -> None:
        self._raw_reasoning += chunk
        self.reasoning_label.setText(self._raw_reasoning)
        if self._reasoning_mode == "hidden":
            self.reasoning_toggle.hide()
            self.reasoning_box.hide()
            return
        self.reasoning_toggle.show()
        if self._reasoning_initialized:
            return
        self._reasoning_initialized = True
        expanded = self._reasoning_mode == "expanded"
        self.reasoning_toggle.blockSignals(True)
        self.reasoning_toggle.setChecked(expanded)
        self.reasoning_toggle.blockSignals(False)
        self._toggle_reasoning(expanded)

    def set_reasoning_mode(self, mode: str | bool) -> None:
        self._reasoning_mode = normalize_reasoning_mode(mode)
        has_reasoning = bool(self._raw_reasoning.strip())
        if (
            self.role != "assistant"
            or not has_reasoning
            or self._reasoning_mode == "hidden"
        ):
            self.reasoning_toggle.blockSignals(True)
            self.reasoning_toggle.setChecked(False)
            self.reasoning_toggle.blockSignals(False)
            self.reasoning_toggle.hide()
            self.reasoning_box.hide()
            return
        expanded = self._reasoning_mode == "expanded"
        self.reasoning_toggle.show()
        self.reasoning_toggle.blockSignals(True)
        self.reasoning_toggle.setChecked(expanded)
        self.reasoning_toggle.blockSignals(False)
        self._toggle_reasoning(expanded)
        self._reasoning_initialized = True

    def finish_streaming(self) -> None:
        if not self._raw:
            self.text_label.clear()
            return
        self.render_markdown()

    def render_markdown(self) -> None:
        self.text_label.setStyleSheet("")
        self.text_label.setTextFormat(Qt.RichText)
        self.text_label.setText(markdown_to_html(self._raw))

    def set_error(self, text: str) -> None:
        self._raw = text
        self._is_error = True
        self.text_label.setStyleSheet("color: #b23b3b;")
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setText(text)

    def set_note(self, text: str) -> None:
        self._is_error = False
        self.text_label.setStyleSheet("color: #8b8b94; font-style: italic;")
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setText(text)

    def _toggle_reasoning(self, checked: bool) -> None:
        self.reasoning_box.setVisible(checked)
        self.reasoning_toggle.setText("▾ 思考过程" if checked else "▸ 思考过程")


class ToolCallCard(QWidget):
    def __init__(
        self, name: str, arguments: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 3, 0, 3)
        self.frame = QFrame(self)
        self.frame.setObjectName("ToolCallCard")
        outer.addWidget(self.frame)
        outer.addStretch(1)

        layout = QVBoxLayout(self.frame)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)
        header = QHBoxLayout()
        self.title_label = QLabel(name, self.frame)
        self.title_label.setObjectName("ToolTitle")
        self.title_label.setTextFormat(Qt.PlainText)
        self.title_label.setWordWrap(True)
        self.status_label = QLabel("运行中", self.frame)
        self.status_label.setObjectName("ToolStatus")
        header.addWidget(self.title_label, 1)
        header.addWidget(self.status_label)
        layout.addLayout(header)

        self.arguments_toggle, self.arguments_edit = self._add_disclosure(
            layout, "参数"
        )
        try:
            formatted = json.dumps(json.loads(arguments), ensure_ascii=False, indent=2)
        except (ValueError, RecursionError):
            formatted = arguments
        self.arguments_edit.setPlainText(formatted)
        self.arguments_toggle.setVisible(bool(arguments))

        self.result_toggle, self.result_edit = self._add_disclosure(layout, "结果")
        self.result_toggle.hide()
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.set_bubble_max_width(640)

    def _add_disclosure(
        self, layout: QVBoxLayout, title: str
    ) -> tuple[QToolButton, QPlainTextEdit]:
        toggle = QToolButton(self.frame)
        toggle.setObjectName("ToolDisclosure")
        toggle.setCheckable(True)
        toggle.setText(f"▸ {title}")
        detail = QPlainTextEdit(self.frame)
        detail.setObjectName("ToolDetails")
        detail.setReadOnly(True)
        detail.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        detail.setMaximumHeight(160)
        detail.hide()

        def toggle_details(expanded: bool) -> None:
            toggle.setText(f"▾ {title}" if expanded else f"▸ {title}")
            detail.setVisible(expanded)

        toggle.toggled.connect(toggle_details)
        layout.addWidget(toggle, alignment=Qt.AlignLeft)
        layout.addWidget(detail)
        return toggle, detail

    def set_result(self, content: str, is_error: bool) -> None:
        self.status_label.setText("失败" if is_error else "完成")
        style = f"color: {DANGER};" if is_error else ""
        self.status_label.setStyleSheet(style)
        self.result_edit.setStyleSheet(style)
        self.result_edit.setPlainText(content)
        self.result_toggle.show()

    def set_bubble_max_width(self, width: int) -> None:
        self.frame.setMaximumWidth(max(240, int(width * 0.94)))


class ChatView(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[MessageBubble | ToolCallCard] = []
        self._tool_cards: dict[str, deque[ToolCallCard]] = {}
        self._column_width = 720
        self._reasoning_mode = "collapsed"
        self._scroll_pending = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.stack = QStackedWidget(self)
        layout.addWidget(self.stack)

        self.stack.addWidget(self._build_welcome_page())

        self.scroll = QScrollArea(self.stack)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget(self.scroll)
        content.setObjectName("ChatContent")
        content_layout = QHBoxLayout(content)
        content_layout.setContentsMargins(16, 16, 16, 16)
        content_layout.setSpacing(0)
        content_layout.addStretch(1)
        self.column = QWidget(content)
        self.column.setMaximumWidth(self._column_width)
        self.column_layout = QVBoxLayout(self.column)
        self.column_layout.setContentsMargins(0, 0, 0, 0)
        self.column_layout.setSpacing(2)
        self.column_layout.addStretch(1)
        content_layout.addWidget(self.column)
        content_layout.addStretch(1)
        self.scroll.setWidget(content)
        self.stack.addWidget(self.scroll)

        self.stack.setCurrentIndex(0)

    def _build_welcome_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(10)
        layout.addStretch(1)

        logo = QLabel("◈", page)
        logo.setObjectName("WelcomeLogo")
        logo.setAlignment(Qt.AlignCenter)
        layout.addWidget(logo)

        title = QLabel("开始一段对话", page)
        title.setObjectName("WelcomeTitle")
        title.setAlignment(Qt.AlignCenter)
        layout.addWidget(title)

        subtitle = QLabel("在下方输入消息，Enter 发送，Shift+Enter 换行", page)
        subtitle.setObjectName("HintLabel")
        subtitle.setAlignment(Qt.AlignCenter)
        layout.addWidget(subtitle)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 消息
    def add_message(self, message: Message) -> MessageBubble | None:
        if message.role == "tool":
            call_id = message.tool_call_id
            if not call_id or call_id not in self._tool_cards:
                self.add_tool_card(call_id, message.name or call_id or "工具", "")
            self.finish_tool_card(call_id, message.content, message.is_error)
            return None

        calls = message.tool_calls if message.role == "assistant" else []
        bubble = None
        show_reasoning = self._reasoning_mode != "hidden"
        if (
            not calls
            or message.content.strip()
            or (show_reasoning and message.reasoning.strip())
        ):
            bubble = MessageBubble(
                message, self.column, reasoning_mode=self._reasoning_mode
            )
            self._add_row(bubble)
        for call in calls:
            function = call["function"]
            self.add_tool_card(call["id"], function["name"], function["arguments"])
        return bubble

    def add_tool_card(self, call_id: str, name: str, arguments: str) -> ToolCallCard:
        card = ToolCallCard(name, arguments, self.column)
        self._tool_cards.setdefault(call_id, deque()).append(card)
        self._add_row(card)
        return card

    def finish_tool_card(self, call_id: str, content: str, is_error: bool) -> None:
        cards = self._tool_cards.get(call_id)
        if not cards:
            return
        card = cards.popleft()
        if not cards:
            del self._tool_cards[call_id]
        card.set_result(content, is_error)
        self.scroll_to_bottom()

    def _add_row(self, row: MessageBubble | ToolCallCard) -> None:
        row.set_bubble_max_width(self._column_width)
        layout = self._messages_layout()
        layout.insertWidget(layout.count() - 1, row)
        self._rows.append(row)
        if self.stack.currentIndex() != 1:
            self.stack.setCurrentIndex(1)
        self.scroll_to_bottom()

    def set_reasoning_mode(self, mode: str | bool) -> None:
        self._reasoning_mode = normalize_reasoning_mode(mode)
        for row in self._rows:
            if isinstance(row, MessageBubble):
                row.set_reasoning_mode(self._reasoning_mode)

    def clear_messages(self) -> None:
        layout = self._messages_layout()
        while layout.count() > 1:
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._rows.clear()
        self._tool_cards.clear()
        self.stack.setCurrentIndex(0)

    def _messages_layout(self) -> QVBoxLayout:
        return self.column_layout

    def set_column_width(self, width: int) -> None:
        self._column_width = max(360, width)
        self.column.setMaximumWidth(self._column_width)
        for row in self._rows:
            row.set_bubble_max_width(self._column_width)

    def scroll_to_bottom(self) -> None:
        if self._scroll_pending:
            return
        self._scroll_pending = True
        QTimer.singleShot(0, self._scroll_now)

    def _scroll_now(self) -> None:
        self._scroll_pending = False
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
