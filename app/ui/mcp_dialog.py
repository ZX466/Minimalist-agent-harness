"""新增 / 编辑 MCP 服务器配置的对话框。"""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..mcp_config import parse_args, parse_key_values, validate_mcp_server


class MCPDialog(QDialog):
    def __init__(
        self,
        server: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._base = dict(server or {})
        self._syncing = False
        self.setWindowTitle("编辑 MCP 服务器" if server else "添加 MCP 服务器")
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(12)

        self.mode_tabs = QTabWidget(self)
        self.mode_tabs.addTab(self._build_form_tab(), "表单")
        self.mode_tabs.addTab(self._build_json_tab(), "JSON")
        layout.addWidget(self.mode_tabs)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color: #b42318;")
        layout.addWidget(self.error_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=self
        )
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._load_config(self._base)
        self.json_edit.setPlainText(self._pretty_json(self._form_config()))
        self.mode_tabs.currentChanged.connect(self._on_mode_changed)

    # ------------------------------------------------------------------ 表单
    def _build_form_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.name_input = QLineEdit(self)
        self.name_input.setPlaceholderText("例如 fs")
        layout.addWidget(QLabel("名称"))
        layout.addWidget(self.name_input)

        self.transport_combo = QComboBox(self)
        self.transport_combo.addItems(["stdio", "http", "sse"])
        layout.addWidget(QLabel("传输方式"))
        layout.addWidget(self.transport_combo)

        self._stdio_form = QWidget(tab)
        stdio_layout = QFormLayout(self._stdio_form)
        stdio_layout.setContentsMargins(0, 0, 0, 0)
        stdio_layout.setSpacing(8)
        self.command_input = QLineEdit()
        self.command_input.setPlaceholderText("例如 npx")
        stdio_layout.addRow("命令", self.command_input)
        self.args_input = QLineEdit()
        self.args_input.setPlaceholderText(
            "例如 -y @modelcontextprotocol/server-filesystem"
        )
        stdio_layout.addRow("参数", self.args_input)
        self.env_edit = QPlainTextEdit()
        self.env_edit.setPlaceholderText("每行一个 KEY=VALUE，可留空")
        self.env_edit.setFixedHeight(72)
        stdio_layout.addRow("环境变量", self.env_edit)
        layout.addWidget(self._stdio_form)

        self._remote_form = QWidget(tab)
        remote_layout = QFormLayout(self._remote_form)
        remote_layout.setContentsMargins(0, 0, 0, 0)
        remote_layout.setSpacing(8)
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("https://example.com/mcp")
        remote_layout.addRow("URL", self.url_input)
        self.headers_edit = QPlainTextEdit()
        self.headers_edit.setPlaceholderText("每行一个 Header=Value，可留空")
        self.headers_edit.setFixedHeight(72)
        remote_layout.addRow("请求头", self.headers_edit)
        layout.addWidget(self._remote_form)
        return tab

    # ------------------------------------------------------------------ JSON
    def _build_json_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        hint = QLabel(
            "粘贴服务器 JSON。支持单个对象，或包含一个服务器的 "
            '{"servers": [...]}；未填写的字段会保留。'
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.json_edit = QPlainTextEdit(tab)
        self.json_edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.json_edit.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.json_edit.setPlaceholderText(
            '{\n  "name": "fs",\n  "transport": "stdio",\n'
            '  "command": "npx",\n  "args": ["-y", "server"]\n}'
        )
        layout.addWidget(self.json_edit, 1)
        return tab

    @staticmethod
    def _pretty_json(config: dict[str, Any]) -> str:
        return json.dumps(config, ensure_ascii=False, indent=2)

    def _json_config(self) -> tuple[dict[str, Any] | None, str]:
        text = self.json_edit.toPlainText().strip()
        if not text:
            return None, "JSON 不能为空"
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            return None, f"JSON 格式错误：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}"
        if isinstance(data, dict) and "servers" in data:
            servers = data["servers"]
            if not isinstance(servers, list):
                return None, "servers 必须是数组"
            data = servers
        if isinstance(data, list):
            if len(data) != 1:
                return None, "JSON 中需要且只能包含一个服务器"
            data = data[0]
        if not isinstance(data, dict):
            return None, "服务器配置必须是 JSON 对象"
        config = dict(data)
        config.setdefault("enabled", self._base.get("enabled", True))
        return config, ""

    def _on_mode_changed(self, index: int) -> None:
        if self._syncing:
            return
        if index == 1:
            self.error_label.clear()
            self.json_edit.setPlainText(self._pretty_json(self._form_config()))
            return
        config, error = self._json_config()
        if error:
            self.error_label.setText(error)
            self._syncing = True
            self.mode_tabs.setCurrentIndex(1)
            self._syncing = False
            return
        self.error_label.clear()
        assert config is not None
        self._load_config(config)

    def _load_config(self, config: dict[str, Any]) -> None:
        self._base = dict(config)
        self.name_input.setText(str(config.get("name") or ""))
        transport = (
            str(config.get("transport") or config.get("type") or "stdio")
            .strip()
            .lower()
        )
        index = self.transport_combo.findText(transport)
        self.transport_combo.setCurrentIndex(index if index >= 0 else 0)
        self.command_input.setText(str(config.get("command") or ""))
        args = config.get("args") or []
        if isinstance(args, list):
            self.args_input.setText(" ".join(str(item) for item in args))
        else:
            self.args_input.setText(str(args))
        env = config.get("env") or {}
        self.env_edit.setPlainText(
            "\n".join(f"{key}={value}" for key, value in env.items())
            if isinstance(env, dict)
            else ""
        )
        self.url_input.setText(str(config.get("url") or ""))
        headers = config.get("headers") or {}
        self.headers_edit.setPlainText(
            "\n".join(f"{key}={value}" for key, value in headers.items())
            if isinstance(headers, dict)
            else ""
        )
        self._update_transport(transport)

    def _update_transport(self, transport: str) -> None:
        self._stdio_form.setVisible(transport == "stdio")
        self._remote_form.setVisible(transport != "stdio")
        self.adjustSize()

    # ------------------------------------------------------------------ 结果
    def _form_config(self) -> dict[str, Any]:
        base = {
            key: value
            for key, value in self._base.items()
            if key
            not in (
                "name",
                "transport",
                "type",
                "command",
                "args",
                "env",
                "url",
                "headers",
            )
        }
        transport = self.transport_combo.currentText()
        config: dict[str, Any] = {
            **base,
            "name": self.name_input.text().strip(),
            "transport": transport,
            "enabled": self._base.get("enabled", True),
        }
        if transport == "stdio":
            config["command"] = self.command_input.text().strip()
            args = parse_args(self.args_input.text())
            if args:
                config["args"] = args
            env = parse_key_values(self.env_edit.toPlainText())
            if env:
                config["env"] = env
        else:
            config["url"] = self.url_input.text().strip()
            headers = parse_key_values(self.headers_edit.toPlainText())
            if headers:
                config["headers"] = headers
        return config

    def config(self) -> dict[str, Any]:
        if self.mode_tabs.currentIndex() == 1:
            config, _ = self._json_config()
            return config or {}
        return self._form_config()

    def accept(self) -> None:
        if self.mode_tabs.currentIndex() == 1:
            config, error = self._json_config()
            if error:
                self.error_label.setText(error)
                return
            assert config is not None
        else:
            config = self._form_config()
        error = validate_mcp_server(config)
        if error:
            self.error_label.setText(error)
            return
        self.error_label.clear()
        super().accept()
