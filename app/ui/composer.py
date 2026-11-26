"""底部输入框：多行输入、模型选择、发送 / 停止。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class InputTextEdit(QTextEdit):
    submitted = Signal()

    def keyPressEvent(self, event) -> None:
        enter = event.key() in (Qt.Key_Return, Qt.Key_Enter)
        shift = bool(event.modifiers() & Qt.ShiftModifier)
        if enter and not shift:
            self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class Composer(QWidget):
    submitted = Signal(str)
    stop_requested = Signal()
    model_changed = Signal(str)

    def __init__(
        self,
        models: list[str],
        current_model: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._generating = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.frame = QFrame(self)
        self.frame.setObjectName("ComposerFrame")
        outer.addWidget(self.frame)

        layout = QVBoxLayout(self.frame)
        layout.setContentsMargins(14, 10, 10, 10)
        layout.setSpacing(6)

        self.input = InputTextEdit(self.frame)
        self.input.setObjectName("ComposerInput")
        self.input.setPlaceholderText("输入消息，Enter 发送，Shift+Enter 换行")
        self.input.setMinimumHeight(40)
        self.input.setMaximumHeight(160)
        self.input.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.input.submitted.connect(self._emit_submitted)
        self.input.textChanged.connect(self._auto_grow)
        layout.addWidget(self.input)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)

        self.model_combo = QComboBox(self.frame)
        self.model_combo.setObjectName("ModelCombo")
        self.model_combo.setEditable(True)
        self.model_combo.addItems(models)
        self.model_combo.setCurrentText(current_model)
        self.model_combo.setMinimumWidth(170)
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        bottom.addWidget(self.model_combo)

        self.thinking_combo = QComboBox(self.frame)
        self.thinking_combo.setObjectName("ThinkingCombo")
        self.thinking_combo.addItems(["思考：默认"])
        self.thinking_combo.setEnabled(False)
        self.thinking_combo.setToolTip("思考档位将在第二阶段开放")
        bottom.addWidget(self.thinking_combo)
        bottom.addStretch(1)

        self.send_button = QPushButton("↑", self.frame)
        self.send_button.setObjectName("SendButton")
        self.send_button.setFixedSize(32, 32)
        self.send_button.setToolTip("发送（Enter）")
        self.send_button.clicked.connect(self._on_send_clicked)
        bottom.addWidget(self.send_button)

        layout.addLayout(bottom)
        self._auto_grow()

    def _emit_submitted(self) -> None:
        text = self.input.toPlainText().strip()
        if text and not self._generating:
            self.submitted.emit(text)

    def _on_send_clicked(self) -> None:
        if self._generating:
            self.stop_requested.emit()
            return
        self._emit_submitted()

    def _on_model_changed(self, text: str) -> None:
        if text.strip():
            self.model_changed.emit(text.strip())

    def _auto_grow(self) -> None:
        height = int(self.input.document().size().height()) + 16
        self.input.setFixedHeight(max(40, min(160, height)))

    def _set_generating(self, generating: bool) -> None:
        self._generating = generating
        self.send_button.setText("■" if generating else "↑")
        self.send_button.setToolTip("停止生成" if generating else "发送（Enter）")

    def set_generating(self, generating: bool) -> None:
        self._set_generating(generating)

    def clear_input(self) -> None:
        self.input.clear()
        self._auto_grow()

    def focus_input(self) -> None:
        self.input.setFocus()

    def set_model(self, model: str) -> None:
        self.model_combo.blockSignals(True)
        self.model_combo.setCurrentText(model)
        self.model_combo.blockSignals(False)

    def set_models(self, models: list[str]) -> None:
        current = self.model_combo.currentText()
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(models)
        self.model_combo.setCurrentText(current)
        self.model_combo.blockSignals(False)
