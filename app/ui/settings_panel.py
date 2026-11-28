"""右侧设置面板：接口、系统提示词、指令、技能、MCP、布局、生成。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    BASE_DIR,
    INSTRUCTIONS_DIR,
    SKILLS_DIR,
    Settings,
    build_model_choices,
    is_volcano_agent_plan_base_url,
    load_mcp_servers,
    save_mcp_servers,
    save_settings,
)
from ..mcp_client import MCPTool, ServerStatus
from ..mcp_config import validate_mcp_server
from ..worker import ModelCheckWorker, ModelsWorker
from .mcp_dialog import MCPDialog


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def format_prompt_name(name: str) -> str:
    """技能目录显示文件夹名，其他提示词文件显示原文件名。"""
    path = Path(name)
    if path.name.lower() == "skill.md" and path.parent.name:
        return path.parent.name
    return path.name


def soft_wrap(text: str, limit: int = 240) -> str:
    """截断超长文本，并在无空格长串中插入零宽空格，避免 QLabel 撑宽面板。"""
    clipped = text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
    return re.sub(r"(\S{20})(?=\S)", "\\1\u200b", clipped)


class SettingsPanel(QWidget):
    settings_applied = Signal()
    widths_changed = Signal()
    model_changed = Signal(str)
    models_changed = Signal(list)
    mcp_reconnect_requested = Signal()
    prompt_files_refresh_requested = Signal()
    prompt_folder_requested = Signal(str)
    mcp_config_changed = Signal()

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
        self._models_worker: ModelsWorker | None = None
        self._check_worker: ModelCheckWorker | None = None
        self._models_request_url = ""
        self._models_fetch_failed = False
        self.mcp_status_labels: dict[str, QLabel] = {}
        self.mcp_server_enabled_checks: dict[str, QCheckBox] = {}
        self.mcp_servers: list[dict[str, Any]] = []
        self.tool_policy_combos: dict[str, QComboBox] = {}
        self.tool_group_buttons: dict[str, QToolButton] = {}
        self.tool_group_boxes: dict[str, QWidget] = {}
        self._available_tools: list[MCPTool] = []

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
        self._build_workspace(layout)
        self._add_separator(layout)
        self.instruction_files_box = self._build_file_section(
            layout,
            "指令",
            instruction_files,
            self.settings.instruction_files,
            self.instruction_checks,
            self._on_instruction_toggled,
            "instructions/ 目录为空",
            "instructions",
        )
        self._add_separator(layout)
        self.skill_files_box = self._build_file_section(
            layout,
            "技能",
            skill_files,
            self.settings.skill_files,
            self.skill_checks,
            self._on_skill_toggled,
            "skills/ 目录为空",
            "skills",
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
        self.base_url_input.setPlaceholderText("https://ark.cn-beijing.volces.com/api/plan/v3")
        self.base_url_input.textChanged.connect(self._on_base_url_changed)
        box.addWidget(self.base_url_input)

        self.api_key_input = QLineEdit(self.settings.api_key)
        self.api_key_input.setEchoMode(QLineEdit.Password)
        self.api_key_input.setPlaceholderText("API Key（仅保存在本地 settings.json）")
        self.api_key_input.textChanged.connect(self._on_api_key_changed)
        box.addWidget(self.api_key_input)

        box.addWidget(self._muted("OpenAI 兼容接口；可用上方的地址与 Key 拉取模型。"))

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model_combo.setMinimumContentsLength(10)
        self.model_combo.addItems(self._model_choices())
        self.model_combo.setCurrentText(self.settings.model)
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        box.addWidget(self.model_combo)

        button_row = QHBoxLayout()
        button_row.setSpacing(6)
        self.fetch_models_button = QPushButton("拉取模型")
        self.fetch_models_button.setObjectName("GhostButton")
        self.fetch_models_button.clicked.connect(self.fetch_models)
        button_row.addWidget(self.fetch_models_button, 1)

        self.check_model_button = QPushButton("检测模型")
        self.check_model_button.setObjectName("GhostButton")
        self.check_model_button.clicked.connect(self.check_model)
        button_row.addWidget(self.check_model_button, 1)
        box.addLayout(button_row)

        self.models_status = self._muted("选择或输入模型名，可先拉取再检测。")
        policy = self.models_status.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Ignored)
        self.models_status.setSizePolicy(policy)
        box.addWidget(self.models_status)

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

    def _build_workspace(self, layout: QVBoxLayout) -> None:
        box = self._section(layout, "工作文件夹")
        self.workspace_label = QLabel()
        self.workspace_label.setObjectName("HintLabel")
        self.workspace_label.setWordWrap(True)
        self.workspace_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.workspace_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.workspace_choose_button = QPushButton("选择文件夹")
        self.workspace_choose_button.clicked.connect(self._choose_workspace)
        row.addWidget(self.workspace_choose_button)
        self.workspace_open_button = QPushButton("打开")
        self.workspace_open_button.clicked.connect(self._open_workspace)
        row.addWidget(self.workspace_open_button)
        self.workspace_clear_button = QPushButton("清除")
        self.workspace_clear_button.clicked.connect(self._clear_workspace)
        row.addWidget(self.workspace_clear_button)
        box.addLayout(row)

        box.addWidget(
            self._muted(
                "仅告诉模型默认在此目录工作，不会改变 MCP 服务器配置或权限；应用没有内置文件工具。"
            )
        )
        self._refresh_workspace()

    def _refresh_workspace(self) -> None:
        path = self.settings.workspace_dir.strip()
        if path:
            self.workspace_label.setText(soft_wrap(path, 160))
            self.workspace_label.setToolTip(path)
        else:
            self.workspace_label.setText("未选择")
            self.workspace_label.setToolTip("")
        try:
            available = bool(path) and Path(path).is_dir()
        except OSError:
            available = False
        self.workspace_open_button.setEnabled(available)
        self.workspace_clear_button.setEnabled(bool(path))

    def _set_workspace(self, folder: str) -> None:
        self.settings.workspace_dir = str(Path(folder)) if folder.strip() else ""
        self._refresh_workspace()
        self.schedule_save()

    def _choose_workspace(self) -> None:
        current = self.settings.workspace_dir.strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "选择工作文件夹", start)
        if folder:
            self._set_workspace(folder)

    def _open_workspace(self) -> None:
        path = self.settings.workspace_dir.strip()
        if not path or not Path(path).is_dir():
            QMessageBox.warning(self, "无法打开", "工作文件夹不存在。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _clear_workspace(self) -> None:
        self._set_workspace("")

    def _build_file_section(
        self,
        layout: QVBoxLayout,
        title: str,
        files: list[tuple[str, int]],
        enabled: list[str],
        checks: dict[str, QCheckBox],
        handler,
        empty_hint: str,
        folder: str,
    ) -> QVBoxLayout:
        box = self._section(layout, title)
        directory = INSTRUCTIONS_DIR if folder == "instructions" else SKILLS_DIR
        try:
            shown = directory.relative_to(BASE_DIR)
        except ValueError:
            shown = directory
        source_label = self._muted(f"来源：{shown}")
        source_label.setToolTip(str(directory))
        setattr(self, f"{folder}_source_label", source_label)
        box.addWidget(source_label)
        rows = QVBoxLayout()
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(8)
        self._populate_file_rows(rows, files, enabled, checks, handler, empty_hint)
        box.addLayout(rows)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        prefix = "instruction" if folder == "instructions" else "skill"
        refresh = QPushButton("刷新")
        refresh.setObjectName("GhostButton")
        refresh.clicked.connect(self.prompt_files_refresh_requested.emit)
        setattr(self, f"{prefix}_refresh_button", refresh)
        buttons.addWidget(refresh, 1)

        open_folder = QPushButton("打开文件夹")
        open_folder.setObjectName("GhostButton")
        open_folder.clicked.connect(lambda: self.prompt_folder_requested.emit(folder))
        setattr(self, f"{prefix}_open_button", open_folder)
        buttons.addWidget(open_folder, 1)
        box.addLayout(buttons)
        return rows

    def _populate_file_rows(
        self,
        rows: QVBoxLayout,
        files: list[tuple[str, int]],
        enabled: list[str],
        checks: dict[str, QCheckBox],
        handler,
        empty_hint: str,
    ) -> None:
        if not files:
            rows.addWidget(self._muted(empty_hint))
            return
        for name, size in files:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            display = self.fontMetrics().elidedText(
                format_prompt_name(name), Qt.ElideMiddle, 150
            )
            check = QCheckBox(display, row)
            check.setToolTip(name)
            check.setChecked(name in enabled)
            check.toggled.connect(lambda checked, n=name: handler(n, checked))
            checks[name] = check
            row_layout.addWidget(check, 1)
            size_label = QLabel(format_size(size), row)
            size_label.setObjectName("Muted")
            size_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row_layout.addWidget(size_label)
            rows.addWidget(row)

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
                continue
            child = item.layout()
            if child is not None:
                SettingsPanel._clear_layout(child)
                child.deleteLater()

    def set_prompt_files(
        self,
        instruction_files: list[tuple[str, int]],
        skill_files: list[tuple[str, int]],
    ) -> None:
        self._refresh_file_rows(
            self.instruction_files_box,
            instruction_files,
            self.settings.instruction_files,
            self.instruction_checks,
            self._on_instruction_toggled,
            "instructions/ 目录为空",
        )
        self._refresh_file_rows(
            self.skill_files_box,
            skill_files,
            self.settings.skill_files,
            self.skill_checks,
            self._on_skill_toggled,
            "skills/ 目录为空",
        )

    def _refresh_file_rows(
        self,
        rows: QVBoxLayout,
        files: list[tuple[str, int]],
        enabled: list[str],
        checks: dict[str, QCheckBox],
        handler,
        empty_hint: str,
    ) -> None:
        self._clear_layout(rows)
        checks.clear()
        self._populate_file_rows(rows, files, enabled, checks, handler, empty_hint)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self.prompt_files_refresh_requested.emit)

    def _build_mcp(self, layout: QVBoxLayout) -> None:
        box = self._section(layout, "MCP 服务器")
        self.mcp_master_check = QCheckBox("使用全部 MCP 服务器")
        self.mcp_master_check.setChecked(self.settings.mcp_master_enabled)
        self.mcp_master_check.toggled.connect(self._on_mcp_master_toggled)
        box.addWidget(self.mcp_master_check)

        self.mcp_servers = load_mcp_servers()
        self.mcp_list_box = QVBoxLayout()
        self.mcp_list_box.setContentsMargins(0, 0, 0, 0)
        self.mcp_list_box.setSpacing(6)
        self._populate_mcp_rows()
        box.addLayout(self.mcp_list_box)

        self.mcp_add_button = QPushButton("添加服务器")
        self.mcp_add_button.setObjectName("GhostButton")
        self.mcp_add_button.clicked.connect(self.add_mcp_server_clicked)
        box.addWidget(self.mcp_add_button)

        self.mcp_check_button = QPushButton("重新连接")
        self.mcp_check_button.setObjectName("GhostButton")
        self.mcp_check_button.clicked.connect(self.mcp_reconnect_requested.emit)
        box.addWidget(self.mcp_check_button)

        self.mcp_hint = self._muted("连接和工具调用在后台进行。")
        box.addWidget(self.mcp_hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("工具确认"))
        row.addStretch(1)
        self.tool_approval_combo = QComboBox()
        self.tool_approval_combo.addItem("每次询问（推荐）", "ask")
        self.tool_approval_combo.addItem("自动执行（谨慎）", "auto")
        index = self.tool_approval_combo.findData(self.settings.tool_approval)
        self.tool_approval_combo.setCurrentIndex(max(0, index))
        self.tool_approval_combo.currentIndexChanged.connect(
            self._on_tool_approval_changed
        )
        row.addWidget(self.tool_approval_combo)
        box.addLayout(row)

        box.addWidget(self._muted("单个工具权限"))
        self.tool_policy_box = QVBoxLayout()
        self.tool_policy_box.setContentsMargins(0, 0, 0, 0)
        self.tool_policy_box.setSpacing(6)
        self._populate_tool_policies()
        box.addLayout(self.tool_policy_box)

    def _populate_mcp_rows(self) -> None:
        self._clear_layout(self.mcp_list_box)
        self.mcp_status_labels.clear()
        self.mcp_server_enabled_checks.clear()
        if not self.mcp_servers:
            self.mcp_list_box.addWidget(self._muted("尚未添加 MCP 服务器"))
            return
        for server in self.mcp_servers:
            row = QWidget()
            outer = QVBoxLayout(row)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(4)

            name = str(server.get("name") or "未命名")
            display = self.fontMetrics().elidedText(name, Qt.ElideMiddle, 96)
            enabled = QCheckBox(display, row)
            enabled.setToolTip(name)
            enabled.setChecked(server.get("enabled") is not False)
            enabled.toggled.connect(
                lambda checked, n=name: self._on_mcp_server_enabled(n, checked)
            )
            self.mcp_server_enabled_checks[name] = enabled
            top.addWidget(enabled, 1)

            transport = str(server.get("transport") or server.get("type") or "stdio")
            badge = QLabel(transport, row)
            badge.setObjectName("Badge")
            top.addWidget(badge)

            edit = QToolButton(row)
            edit.setText("✎")
            edit.setToolTip(f"编辑 {name}")
            edit.setAutoRaise(True)
            edit.clicked.connect(lambda _=False, s=server: self.edit_mcp_server(s))
            top.addWidget(edit)

            remove = QToolButton(row)
            remove.setText("×")
            remove.setToolTip(f"删除 {name}")
            remove.setAutoRaise(True)
            remove.clicked.connect(lambda _=False, n=name: self.remove_mcp_server(n))
            top.addWidget(remove)
            outer.addLayout(top)

            status = QLabel(
                "未启用" if not self.settings.mcp_master_enabled else "未连接", row
            )
            status.setObjectName("Muted")
            status.setToolTip("")
            self.mcp_status_labels[name] = status
            outer.addWidget(status)
            self.mcp_list_box.addWidget(row)

    def _populate_tool_policies(self) -> None:
        self._clear_layout(self.tool_policy_box)
        self.tool_policy_combos.clear()
        self.tool_group_buttons.clear()
        self.tool_group_boxes.clear()
        if not self._available_tools:
            self.tool_policy_box.addWidget(self._muted("连接 MCP 后显示可用工具。"))
            return
        default = "ask" if self.settings.tool_approval == "ask" else "allow"
        groups: dict[str, list[MCPTool]] = {}
        for tool in self._available_tools:
            server = tool.server.strip() or "未命名"
            groups.setdefault(server, []).append(tool)

        for server in sorted(groups):
            tools = groups[server]
            header = QToolButton()
            header.setObjectName("ToolDisclosure")
            header.setCheckable(True)
            header.setChecked(True)
            header.setToolTip(f"MCP 服务器：{server}")
            header.setText(f"▾ {server}（{len(tools)}）")
            header.toggled.connect(
                lambda checked, name=server: self._toggle_tool_group(name, checked)
            )
            self.tool_group_buttons[server] = header
            self.tool_policy_box.addWidget(header)

            group = QWidget()
            group_layout = QVBoxLayout(group)
            group_layout.setContentsMargins(10, 0, 0, 0)
            group_layout.setSpacing(6)
            self.tool_group_boxes[server] = group
            self.tool_policy_box.addWidget(group)

            for tool in tools:
                row = QWidget(group)
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(6)
                display = self.fontMetrics().elidedText(
                    tool.original_name or tool.name, Qt.ElideMiddle, 150
                )
                label = QLabel(display, row)
                label.setToolTip(f"{tool.server} · {tool.name}")
                row_layout.addWidget(label, 1)
                combo = QComboBox(row)
                combo.addItem("允许", "allow")
                combo.addItem("询问", "ask")
                combo.addItem("禁止", "deny")
                value = self.settings.tool_permissions.get(tool.name, default)
                combo.setCurrentIndex(max(0, combo.findData(value)))
                combo.currentIndexChanged.connect(
                    lambda _=0, n=tool.name, c=combo: self._on_tool_policy_changed(n, c)
                )
                self.tool_policy_combos[tool.name] = combo
                row_layout.addWidget(combo)
                group_layout.addWidget(row)

    def _toggle_tool_group(self, server: str, checked: bool) -> None:
        group = self.tool_group_boxes.get(server)
        button = self.tool_group_buttons.get(server)
        if group is not None:
            group.setVisible(checked)
        if button is not None:
            count = sum(
                1
                for tool in self._available_tools
                if (tool.server.strip() or "未命名") == server
            )
            mark = "▾" if checked else "▸"
            button.setText(f"{mark} {server}（{count}）")

    def set_available_tools(self, tools: list[MCPTool]) -> None:
        self._available_tools = list(tools)
        self._populate_tool_policies()

    def add_mcp_server(self, server: dict[str, Any]) -> str:
        error = validate_mcp_server(server)
        if error:
            return error
        name = str(server.get("name") or "").strip()
        if any(str(item.get("name") or "").strip() == name for item in self.mcp_servers):
            return f"服务器名称已存在：{name}"
        config = dict(server)
        config["name"] = name
        self.mcp_servers.append(config)
        if not self._save_mcp_servers():
            self.mcp_servers.pop()
            return "保存 MCP 配置失败"
        self._populate_mcp_rows()
        self.mcp_config_changed.emit()
        return ""

    def update_mcp_server(self, original_name: str, server: dict[str, Any]) -> str:
        error = validate_mcp_server(server)
        if error:
            return error
        index = next(
            (
                i
                for i, item in enumerate(self.mcp_servers)
                if str(item.get("name") or "").strip() == original_name
            ),
            None,
        )
        if index is None:
            return f"服务器不存在：{original_name}"
        name = str(server.get("name") or "").strip()
        if any(
            str(item.get("name") or "").strip() == name
            for i, item in enumerate(self.mcp_servers)
            if i != index
        ):
            return f"服务器名称已存在：{name}"
        config = dict(server)
        config["name"] = name
        previous = self.mcp_servers[index]
        self.mcp_servers[index] = config
        if not self._save_mcp_servers():
            self.mcp_servers[index] = previous
            return "保存 MCP 配置失败"
        self._populate_mcp_rows()
        self.mcp_config_changed.emit()
        return ""

    def remove_mcp_server(self, name: str) -> bool:
        remaining = [
            item
            for item in self.mcp_servers
            if str(item.get("name") or "").strip() != name
        ]
        if len(remaining) == len(self.mcp_servers):
            return False
        previous = self.mcp_servers
        self.mcp_servers = remaining
        if not self._save_mcp_servers():
            self.mcp_servers = previous
            return False
        self._populate_mcp_rows()
        self.mcp_config_changed.emit()
        return True

    def _save_mcp_servers(self) -> bool:
        try:
            save_mcp_servers(self.mcp_servers)
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", f"无法写入 mcp.json：{exc}")
            return False
        return True

    def add_mcp_server_clicked(self) -> None:
        dialog = MCPDialog(parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        error = self.add_mcp_server(dialog.config())
        if error:
            QMessageBox.warning(self, "添加失败", error)

    def edit_mcp_server(self, server: dict[str, Any]) -> None:
        original_name = str(server.get("name") or "").strip()
        dialog = MCPDialog(server, parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        error = self.update_mcp_server(original_name, dialog.config())
        if error:
            QMessageBox.warning(self, "保存失败", error)

    def _on_mcp_server_enabled(self, name: str, checked: bool) -> None:
        for server in self.mcp_servers:
            if str(server.get("name") or "").strip() != name:
                continue
            previous = dict(server)
            server["enabled"] = checked
            if self._save_mcp_servers():
                self.mcp_config_changed.emit()
                return
            server.clear()
            server.update(previous)
            checkbox = self.mcp_server_enabled_checks.get(name)
            if checkbox is not None:
                checkbox.blockSignals(True)
                checkbox.setChecked(previous.get("enabled") is not False)
                checkbox.blockSignals(False)
            return

    def _on_tool_policy_changed(self, name: str, combo: QComboBox) -> None:
        value = combo.currentData()
        if value in ("allow", "ask", "deny"):
            self.settings.tool_permissions[name] = str(value)
            self.schedule_save()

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

        row_steps = QHBoxLayout()
        row_steps.addWidget(QLabel("工具调用上限"))
        row_steps.addStretch(1)
        self.max_steps_spin = QSpinBox()
        self.max_steps_spin.setRange(0, 200)
        self.max_steps_spin.setSpecialValueText("不限制")
        self.max_steps_spin.setValue(min(self.settings.max_steps, 200))
        self.max_steps_spin.setToolTip(
            "每轮对话最多允许的模型/工具循环步数；0 表示不限制。"
        )
        self.max_steps_spin.valueChanged.connect(self._on_max_steps_changed)
        row_steps.addWidget(self.max_steps_spin)
        box.addLayout(row_steps)

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        row3.addWidget(QLabel("思考过程"))
        row3.addStretch(1)
        self.reasoning_mode_combo = QComboBox()
        self.reasoning_mode_combo.addItem("折叠", "collapsed")
        self.reasoning_mode_combo.addItem("展开", "expanded")
        self.reasoning_mode_combo.addItem("隐藏", "hidden")
        self.reasoning_mode_combo.setToolTip(
            "折叠：只显示“思考过程”按钮，点击展开\n"
            "展开：收到思考内容时自动展开\n"
            "隐藏：完全不显示思考内容"
        )
        index = self.reasoning_mode_combo.findData(self.settings.reasoning_mode)
        self.reasoning_mode_combo.setCurrentIndex(max(0, index))
        self.reasoning_mode_combo.currentIndexChanged.connect(
            self._on_reasoning_mode_changed
        )
        row3.addWidget(self.reasoning_mode_combo)
        box.addLayout(row3)

    # ------------------------------------------------------------------ 回调
    def _on_base_url_changed(self, text: str) -> None:
        changed = text != self.settings.base_url
        self.settings.base_url = text
        if changed:
            # 地址变化后，旧的失败兜底不再适用；预设只在当前地址失败后出现。
            self._models_fetch_failed = False
            self._refresh_model_combo()
            self.models_changed.emit(self._model_choices())
        self.schedule_save()

    def _on_api_key_changed(self, text: str) -> None:
        self.settings.api_key = text
        self.schedule_save()

    def _model_choices(self) -> list[str]:
        # 火山 Agent Plan 不支持 /models：没有拉取结果时用内置列表兜底；
        # 其他地址即使拉取失败也不能混入这些预设。
        include_presets = self._models_fetch_failed or not self.settings.models
        return build_model_choices(
            self.settings.base_url,
            self.settings.models,
            include_presets=include_presets,
        )

    def _refresh_model_combo(self) -> None:
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(self._model_choices())
        self.model_combo.setCurrentText(self.settings.model)
        self.model_combo.blockSignals(False)

    def set_model(self, model: str) -> None:
        if self.model_combo.currentText() == model:
            return
        self.model_combo.blockSignals(True)
        self.model_combo.setCurrentText(model)
        self.model_combo.blockSignals(False)

    def _on_model_changed(self, text: str) -> None:
        model = text.strip()
        if not model:
            return
        self.settings.model = model
        self.model_changed.emit(model)
        self.schedule_save()

    def fetch_models(self) -> None:
        if self._models_worker is not None:
            return
        base_url = self.base_url_input.text().strip()
        if not base_url:
            self._set_status("请先填写 API 地址", error=True)
            return
        worker = ModelsWorker(
            base_url,
            self.api_key_input.text().strip(),
            parent=self,
        )
        worker.loaded.connect(self._on_models_loaded)
        worker.failed.connect(self._on_models_failed)
        worker.finished.connect(self._on_network_worker_finished)
        self._models_worker = worker
        self._models_request_url = base_url
        self.fetch_models_button.setEnabled(False)
        self.fetch_models_button.setText("拉取中…")
        self._set_status("正在拉取模型列表…")
        worker.start()

    def _on_models_loaded(self, models: list[str]) -> None:
        if not self._models_response_is_current():
            self._set_status("接口地址已更改，忽略上次拉取结果", error=True)
            return
        fetched = [str(name).strip() for name in models if str(name).strip()]
        # 成功的拉取结果就是该地址的完整模型列表，不再拼接旧列表。
        self.settings.models = list(dict.fromkeys(fetched))
        self._models_fetch_failed = False
        choices = self._model_choices()
        self._refresh_model_combo()
        self.models_changed.emit(choices)
        self._set_status(f"已获取 {len(fetched)} 个模型，可在输入框中选择。")
        self.schedule_save()

    def _on_models_failed(self, message: str) -> None:
        if not self._models_response_is_current():
            self._set_status("接口地址已更改，忽略上次拉取结果", error=True)
            return
        fallback = is_volcano_agent_plan_base_url(self.settings.base_url)
        self._models_fetch_failed = fallback
        self._refresh_model_combo()
        if fallback:
            self.models_changed.emit(self._model_choices())
            self._set_status(
                f"拉取失败：{message}；已显示火山 Agent Plan 内置模型列表",
                error=True,
            )
        else:
            self._set_status(f"拉取失败：{message}", error=True)

    def _models_response_is_current(self) -> bool:
        request_url = self._models_request_url.strip()
        return not request_url or request_url == self.settings.base_url.strip()

    def check_model(self) -> None:
        if self._check_worker is not None:
            return
        base_url = self.base_url_input.text().strip()
        model = self.model_combo.currentText().strip()
        if not base_url:
            self._set_status("请先填写 API 地址", error=True)
            return
        if not model:
            self._set_status("请先选择或填写模型名", error=True)
            return
        worker = ModelCheckWorker(
            base_url,
            self.api_key_input.text().strip(),
            model,
            parent=self,
        )
        worker.ok.connect(self._on_check_ok)
        worker.failed.connect(self._on_check_failed)
        worker.finished.connect(self._on_network_worker_finished)
        self._check_worker = worker
        self.check_model_button.setEnabled(False)
        self.check_model_button.setText("检测中…")
        self._set_status(f"正在检测 {model} …")
        worker.start()

    def _on_check_ok(self, message: str) -> None:
        self._set_status(message)

    def _on_check_failed(self, message: str) -> None:
        self._set_status(f"检测失败：{message}", error=True)

    def _on_network_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._models_worker:
            self._models_worker = None
            self.fetch_models_button.setEnabled(True)
            self.fetch_models_button.setText("拉取模型")
        if worker is self._check_worker:
            self._check_worker = None
            self.check_model_button.setEnabled(True)
            self.check_model_button.setText("检测模型")
        if worker is not None:
            worker.deleteLater()

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.models_status.setText(soft_wrap(text))
        self.models_status.setToolTip(text)
        self.models_status.setStyleSheet("color: #b42318;" if error else "color: #5b6472;")

    def _on_system_prompt_changed(self) -> None:
        self.settings.system_prompt = self.system_prompt_edit.toPlainText()
        self.schedule_save()

    def _on_use_system_prompt_toggled(self, checked: bool) -> None:
        self.settings.use_system_prompt = checked
        self.schedule_save()

    def _on_instruction_toggled(self, name: str, checked: bool) -> None:
        self._toggle_file(self.settings.instruction_files, name, checked)
        self.schedule_save()

    def _on_skill_toggled(self, name: str, checked: bool) -> None:
        self._toggle_file(self.settings.skill_files, name, checked)
        self.schedule_save()

    @staticmethod
    def _toggle_file(items: list[str], name: str, checked: bool) -> None:
        if checked and name not in items:
            items.append(name)
        elif not checked and name in items:
            items.remove(name)

    def _on_mcp_master_toggled(self, checked: bool) -> None:
        self.settings.mcp_master_enabled = checked
        if checked:
            self.set_mcp_connecting()
        else:
            self.set_mcp_status([], "")
            self.set_available_tools([])
        self.schedule_save()

    def _on_tool_approval_changed(self, _index: int) -> None:
        value = self.tool_approval_combo.currentData()
        if value in ("ask", "auto"):
            self.settings.tool_approval = str(value)
            self._populate_tool_policies()
            self.schedule_save()

    def set_mcp_connecting(self) -> None:
        for label in self.mcp_status_labels.values():
            label.setText("连接中…")
            label.setStyleSheet("color: #8b8b94;")
            label.setToolTip("")
        self.mcp_hint.setText("正在连接 MCP 服务器…")

    def set_mcp_status(self, statuses: list[ServerStatus], error: str = "") -> None:
        by_name = {status.name: status for status in statuses}
        if not self.settings.mcp_master_enabled:
            for label in self.mcp_status_labels.values():
                label.setText("未启用")
                label.setStyleSheet("color: #8b8b94;")
                label.setToolTip("")
            self.mcp_hint.setText("勾选上方开关后连接 MCP 服务器。")
            return

        for name, label in self.mcp_status_labels.items():
            status = by_name.get(name)
            if status is None:
                label.setText("未连接")
                label.setStyleSheet("color: #8b8b94;")
                label.setToolTip("")
            elif status.connected:
                label.setText(f"已连接 · {status.tool_count} 工具")
                label.setStyleSheet("color: #1a7f37;")
                label.setToolTip("")
            elif status.error:
                label.setText("连接失败")
                label.setStyleSheet("color: #b42318;")
                label.setToolTip(status.error)
            else:
                label.setText("未连接")
                label.setStyleSheet("color: #8b8b94;")
                label.setToolTip("")

        if error:
            self.mcp_hint.setText(f"MCP 连接失败：{soft_wrap(error, 160)}")
        elif any(status.connected for status in statuses):
            total = sum(status.tool_count for status in statuses)
            self.mcp_hint.setText(f"MCP 已就绪，共 {total} 个工具可用。")
        elif statuses:
            self.mcp_hint.setText("没有可用的 MCP 服务器连接，聊天仍可使用。")
        else:
            self.mcp_hint.setText("没有启用的 MCP 服务器。")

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

    def _on_max_steps_changed(self, value: int) -> None:
        self.settings.max_steps = value
        self.schedule_save()

    def _on_reasoning_mode_changed(self) -> None:
        value = self.reasoning_mode_combo.currentData()
        if value in ("collapsed", "expanded", "hidden"):
            self.settings.reasoning_mode = str(value)
            self.schedule_save()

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

    def shutdown(self) -> None:
        """关闭窗口前停止网络线程，避免 QThread 在运行中被销毁。"""
        self._save_timer.stop()
        for worker in (self._models_worker, self._check_worker):
            if worker is None or not worker.isRunning():
                continue
            worker.wait(1500)
            if worker.isRunning():
                worker.terminate()
                worker.wait(500)
        self._models_worker = None
        self._check_worker = None
