"""右侧设置面板：接口、系统提示词、指令、技能、MCP、布局、生成。"""

from __future__ import annotations

import shutil

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..config import Settings, load_mcp_servers, save_settings


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


class SettingsPanel(QWidget):
    settings_applied = Signal()
    widths_changed = Signal()

    def __init__(
        self,
        settings: Settings,
        instruction_files: list[tuple[str, int]],
        skill_files: list[tuple[str, int]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsPanel")
        self.setFixedWidth(320)
        self.settings = settings
        self.instruction_checks: dict[str, QCheckBox] = {}
        self.skill_checks: dict[str, QCheckBox] = {}

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._save)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        container = QWidget(scroll)
        container.setObjectName("SettingsContainer")
        scroll.setWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(16)

        title = QLabel("设置", container)
        title.setObjectName("PanelTitle")
        layout.addWidget(title)

        self._build_api(layout)
        self._add_separator(layout)
        self._build_prompt(layout)
        self._add_separator(layout)
        self._build_file_section(
            layout,
            "指令",
            instruction_files,
            self.settings.instruction_files,
            self.instruction_checks,
            self._on_instruction_toggled,
            "instructions/ 目录为空",
        )
        self._add_separator(layout)
        self._build_file_section(
            layout,
            "技能",
            skill_files,
            self.settings.skill_files,
            self.skill_checks,
            self._on_skill_toggled,
            "skills/ 目录为空",
        )
        self._add_separator(layout)
        self._build_mcp(layout)
        self._add_separator(layout)
        self._build_layout_section(layout)
        self._add_separator(layout)
        self._build_generation(layout)
        layout.addStretch(1)

        version = QLabel(f"v{self.settings.version}", container)
        version.setObjectName("VersionLabel")
        version.setAlignment(Qt.AlignRight)
        layout.addWidget(version)

    # ------------------------------------------------------------------ 构建
    def _section(self, layout: QVBoxLayout, title: str) -> QVBoxLayout:
        container = QWidget()
        box = QVBoxLayout(container)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        label = QLabel(title, container)
        label.setObjectName("SectionTitle")
        box.addWidget(label)
        layout.addWidget(container)
        return box

    def _add_separator(self, layout: QVBoxLayout) -> None:
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain)
        line.setStyleSheet("color: #ececf0; background: #ececf0; max-height: 1px; border: none;")
        layout.addWidget(line)

    def _muted(self, text: str, parent: QWidget | None = None) -> QLabel:
        label = QLabel(text, parent)
        label.setObjectName("HintLabel")
        label.setWordWrap(True)
        return label

    def _build_api(self, layout: QVBoxLayout) -> None:
        box = self._section(layout, "接口")
        self.base_url_input = QLineEdit(self.settings.base_url)
        self.base_url_input.setPlaceholderText("https://api.deepseek.com/v1")
        self.base_url_input.textChanged.connect(self._on_base_url_changed)
        box.addWidget(self.base_url_input)

        self.api_key_input = QLineEdit(self.settings.api_key)
        self.api_key_input.setEchoMode(QLineEdit.Password)
        self.api_key_input.setPlaceholderText("API Key（仅保存在本地 settings.json）")
        self.api_key_input.textChanged.connect(self._on_api_key_changed)
        box.addWidget(self.api_key_input)

        box.addWidget(self._muted("OpenAI 兼容接口；模型名在输入框下方切换。"))

    def _build_prompt(self, layout: QVBoxLayout) -> None:
        box = self._section(layout, "系统提示词")
        self.system_prompt_edit = QTextEdit()
        self.system_prompt_edit.setFixedHeight(110)
        self.system_prompt_edit.setPlaceholderText("描述你希望助手如何工作……")
        self.system_prompt_edit.setPlainText(self.settings.system_prompt)
        self.system_prompt_edit.textChanged.connect(self._on_system_prompt_changed)
        box.addWidget(self.system_prompt_edit)

        self.use_system_prompt_check = QCheckBox("使用系统提示词")
        self.use_system_prompt_check.setChecked(self.settings.use_system_prompt)
        self.use_system_prompt_check.toggled.connect(self._on_use_system_prompt_toggled)
        box.addWidget(self.use_system_prompt_check)

    def _build_file_section(
        self,
        layout: QVBoxLayout,
        title: str,
        files: list[tuple[str, int]],
        enabled: list[str],
        checks: dict[str, QCheckBox],
        handler,
        empty_hint: str,
    ) -> None:
        box = self._section(layout, title)
        if not files:
            box.addWidget(self._muted(empty_hint))
            return
        for name, size in files:
            check = QCheckBox(f"{name}    {format_size(size)}")
            check.setChecked(name in enabled)
            check.toggled.connect(lambda checked, n=name: handler(n, checked))
            checks[name] = check
            box.addWidget(check)

    def _build_mcp(self, layout: QVBoxLayout) -> None:
        box = self._section(layout, "MCP 服务器")
        self.mcp_master_check = QCheckBox("使用全部 MCP 服务器")
        self.mcp_master_check.setChecked(self.settings.mcp_master_enabled)
        self.mcp_master_check.toggled.connect(self._on_mcp_master_toggled)
        box.addWidget(self.mcp_master_check)

        servers = load_mcp_servers()
        if not servers:
            box.addWidget(self._muted("data/mcp.json 中尚未配置服务器"))
        else:
            for server in servers:
                row = QWidget()
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(8)
                name = str(server.get("name") or "未命名")
                transport = str(server.get("transport") or server.get("type") or "stdio")
                row_layout.addWidget(QLabel(name, row))
                badge = QLabel(transport, row)
                badge.setObjectName("Badge")
                row_layout.addWidget(badge)
                row_layout.addStretch(1)
                box.addWidget(row)

        self.mcp_check_button = QPushButton("检查连接")
        self.mcp_check_button.setObjectName("GhostButton")
        self.mcp_check_button.clicked.connect(self._check_mcp)
        box.addWidget(self.mcp_check_button)
        box.addWidget(self._muted("第一阶段仅校验本地配置，不建立真实连接。"))

    def _build_layout_section(self, layout: QVBoxLayout) -> None:
        box = self._section(layout, "布局")

        self.chat_width_value = QLabel(f"{self.settings.chat_width_percent}%")
        self.chat_width_value.setObjectName("Muted")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("会话区宽度"))
        row.addStretch(1)
        row.addWidget(self.chat_width_value)
        box.addLayout(row)
        self.chat_width_slider = QSlider(Qt.Horizontal)
        self.chat_width_slider.setRange(50, 100)
        self.chat_width_slider.setValue(self.settings.chat_width_percent)
        self.chat_width_slider.valueChanged.connect(self._on_chat_width_changed)
        box.addWidget(self.chat_width_slider)

        self.composer_width_value = QLabel(f"{self.settings.composer_width_percent}%")
        self.composer_width_value.setObjectName("Muted")
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("输入框宽度"))
        row2.addStretch(1)
        row2.addWidget(self.composer_width_value)
        box.addLayout(row2)
        self.composer_width_slider = QSlider(Qt.Horizontal)
        self.composer_width_slider.setRange(40, 100)
        self.composer_width_slider.setValue(self.settings.composer_width_percent)
        self.composer_width_slider.setEnabled(not self.settings.sync_widths)
        self.composer_width_slider.valueChanged.connect(self._on_composer_width_changed)
        box.addWidget(self.composer_width_slider)

        self.sync_check = QCheckBox("同步调整")
        self.sync_check.setChecked(self.settings.sync_widths)
        self.sync_check.toggled.connect(self._on_sync_toggled)
        box.addWidget(self.sync_check)

    def _build_generation(self, layout: QVBoxLayout) -> None:
        box = self._section(layout, "生成")

        self.temperature_value = QLabel(f"{self.settings.temperature:.2f}")
        self.temperature_value.setObjectName("Muted")
        row = QHBoxLayout()
        row.addWidget(QLabel("温度"))
        row.addStretch(1)
        row.addWidget(self.temperature_value)
        box.addLayout(row)
        self.temperature_slider = QSlider(Qt.Horizontal)
        self.temperature_slider.setRange(0, 20)
        self.temperature_slider.setValue(round(self.settings.temperature * 10))
        self.temperature_slider.valueChanged.connect(self._on_temperature_changed)
        box.addWidget(self.temperature_slider)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("最大 token"))
        row2.addStretch(1)
        self.max_tokens_spin = QSpinBox()
        self.max_tokens_spin.setRange(0, 200000)
        self.max_tokens_spin.setSingleStep(1000)
        self.max_tokens_spin.setSpecialValueText("不限制")
        self.max_tokens_spin.setValue(min(self.settings.max_tokens, 200000))
        self.max_tokens_spin.valueChanged.connect(self._on_max_tokens_changed)
        row2.addWidget(self.max_tokens_spin)
        box.addLayout(row2)

        self.show_reasoning_check = QCheckBox("显示思考过程")
        self.show_reasoning_check.setChecked(self.settings.show_reasoning)
        self.show_reasoning_check.toggled.connect(self._on_show_reasoning_toggled)
        box.addWidget(self.show_reasoning_check)

    # ------------------------------------------------------------------ 回调
    def _on_base_url_changed(self, text: str) -> None:
        self.settings.base_url = text
        self.schedule_save()

    def _on_api_key_changed(self, text: str) -> None:
        self.settings.api_key = text
        self.schedule_save()

    def _on_system_prompt_changed(self) -> None:
        self.settings.system_prompt = self.system_prompt_edit.toPlainText()
        self.schedule_save()

    def _on_use_system_prompt_toggled(self, checked: bool) -> None:
        self.settings.use_system_prompt = checked
        self.schedule_save()

    def _on_instruction_toggled(self, name: str, checked: bool) -> None:
        self._toggle_file(self.settings.instruction_files, name, checked)

    def _on_skill_toggled(self, name: str, checked: bool) -> None:
        self._toggle_file(self.settings.skill_files, name, checked)

    @staticmethod
    def _toggle_file(items: list[str], name: str, checked: bool) -> None:
        if checked and name not in items:
            items.append(name)
        elif not checked and name in items:
            items.remove(name)

    def _on_mcp_master_toggled(self, checked: bool) -> None:
        self.settings.mcp_master_enabled = checked
        self.schedule_save()

    def _on_chat_width_changed(self, value: int) -> None:
        self.settings.chat_width_percent = value
        self.chat_width_value.setText(f"{value}%")
        self.widths_changed.emit()
        self.schedule_save()

    def _on_composer_width_changed(self, value: int) -> None:
        self.settings.composer_width_percent = value
        self.composer_width_value.setText(f"{value}%")
        self.widths_changed.emit()
        self.schedule_save()

    def _on_sync_toggled(self, checked: bool) -> None:
        self.settings.sync_widths = checked
        self.composer_width_slider.setEnabled(not checked)
        self.widths_changed.emit()
        self.schedule_save()

    def _on_temperature_changed(self, value: int) -> None:
        self.settings.temperature = value / 10.0
        self.temperature_value.setText(f"{self.settings.temperature:.2f}")
        self.schedule_save()

    def _on_max_tokens_changed(self, value: int) -> None:
        self.settings.max_tokens = value
        self.schedule_save()

    def _on_show_reasoning_toggled(self, checked: bool) -> None:
        self.settings.show_reasoning = checked
        self.schedule_save()

    def _check_mcp(self) -> None:
        servers = load_mcp_servers()
        if not servers:
            QMessageBox.information(self, "MCP 配置", "data/mcp.json 中尚未配置服务器。")
            return
        lines: list[str] = []
        for server in servers:
            name = str(server.get("name") or "未命名")
            transport = str(server.get("transport") or server.get("type") or "stdio")
            if transport == "stdio":
                command = server.get("command")
                if not command:
                    lines.append(f"{name}：缺少 command")
                elif shutil.which(str(command)) is None:
                    lines.append(f"{name}：找不到命令 {command}")
                else:
                    lines.append(f"{name}：配置有效（{command}）")
            elif transport in ("http", "sse"):
                lines.append(f"{name}：{'配置有效' if server.get('url') else '缺少 url'}")
            else:
                lines.append(f"{name}：未知 transport {transport}")
        QMessageBox.information(
            self,
            "MCP 配置检查",
            "第一阶段仅校验本地配置，不建立连接：\n\n" + "\n".join(lines),
        )

    # ------------------------------------------------------------------ 保存
    def schedule_save(self) -> None:
        self._save_timer.start()

    def _save(self) -> None:
        try:
            save_settings(self.settings)
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", f"无法写入 settings.json：{exc}")
            return
        self.settings_applied.emit()

    def flush(self) -> None:
        self._save_timer.stop()
        self._save()
