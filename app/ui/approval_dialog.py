"""工具调用确认对话框。

强制用户看到完整参数（不做截断），默认操作为拒绝，
避免误触回车执行危险工具。README 中有对应安全说明。
"""

from __future__ import annotations

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..llm import ToolCall


class ToolApprovalDialog(QDialog):
    approved = False

    def __init__(
        self,
        call: ToolCall,
        server: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.call = call
        self.approved = False
        self.setWindowTitle("确认工具调用")
        self.setModal(True)
        self.setMinimumSize(460, 340)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.resize(
                min(680, max(460, area.width() - 120)),
                min(520, max(340, area.height() - 120)),
            )
        else:
            self.resize(680, 520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel(f"允许执行 {call.name}？", self)
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        detail = QLabel(
            f"服务器：{server}" if server else f"工具：{call.name}",
            self,
        )
        detail.setObjectName("Muted")
        detail.setWordWrap(True)
        layout.addWidget(detail)

        self.arguments_edit = QPlainTextEdit(self)
        self.arguments_edit.setReadOnly(True)
        self.arguments_edit.setPlainText(call.arguments)
        self.arguments_edit.setMinimumHeight(160)
        layout.addWidget(self.arguments_edit, 1)

        warning = QLabel("请核对参数后再执行。回车默认拒绝，Esc 也可关闭。", self)
        warning.setObjectName("Muted")
        warning.setWordWrap(True)
        layout.addWidget(warning)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.reject_button = QPushButton("拒绝", self)
        self.reject_button.setObjectName("GhostButton")
        self.reject_button.setAutoDefault(True)
        self.reject_button.setDefault(True)
        self.reject_button.clicked.connect(self.reject)
        buttons.addWidget(self.reject_button)
        self.allow_button = QPushButton("允许执行", self)
        self.allow_button.setObjectName("PrimaryButton")
        self.allow_button.setAutoDefault(False)
        self.allow_button.clicked.connect(self.approve)
        buttons.addWidget(self.allow_button)
        layout.addLayout(buttons)

        self.reject_button.setFocus()

    def approve(self) -> None:
        self.approved = True
        self.accept()
