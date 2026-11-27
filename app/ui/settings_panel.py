"""右侧设置面板：接口、系统提示词、指令、技能、MCP、布局、生成。"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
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
    QVBoxLayout,
    QWidget,
)

from ..config import MODEL_PRESETS, Settings, load_mcp_servers, save_settings
from ..mcp_client import ServerStatus
from ..worker import ModelCheckWorker, ModelsWorker


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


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
        self.mcp_status_labels: dict[str, QLabel] = {}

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
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            display = self.fontMetrics().elidedText(name, Qt.ElideMiddle, 150)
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
            box.addWidget(row)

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
                row_layout.setSpacing(6)
                name = str(server.get("name") or "未命名")
                display = self.fontMetrics().elidedText(name, Qt.ElideMiddle, 96)
                name_label = QLabel(display, row)
                name_label.setToolTip(name)
                row_layout.addWidget(name_label)
                transport = str(server.get("transport") or server.get("type") or "stdio")
                badge = QLabel(transport, row)
                badge.setObjectName("Badge")
                row_layout.addWidget(badge)
                row_layout.addStretch(1)
                status = QLabel("未启用" if not self.settings.mcp_master_enabled else "未连接", row)
                status.setObjectName("Muted")
                status.setToolTip("")
                self.mcp_status_labels[name] = status
                row_layout.addWidget(status)
                box.addWidget(row)

        self.mcp_check_button = QPushButton("重新连接")
        self.mcp_check_button.setObjectName("GhostButton")
        self.mcp_check_button.clicked.connect(self.mcp_reconnect_requested.emit)
        box.addWidget(self.mcp_check_button)

        self.mcp_hint = self._muted(
            "在 data/mcp.json 配置服务器；连接和工具调用在后台进行。"
        )
        box.addWidget(self.mcp_hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("工具确认"))
        row.addStretch(1)
        self.tool_approval_combo = QComboBox()
        self.tool_approval_combo.addItem("每次询问", "ask")
        self.tool_approval_combo.addItem("自动执行", "auto")
        index = self.tool_approval_combo.findData(self.settings.tool_approval)
        self.tool_approval_combo.setCurrentIndex(max(0, index))
        self.tool_approval_combo.currentIndexChanged.connect(
            self._on_tool_approval_changed
        )
        row.addWidget(self.tool_approval_combo)
        box.addLayout(row)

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

    def _model_choices(self) -> list[str]:
        return list(dict.fromkeys([*MODEL_PRESETS, *self.settings.models]))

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
        self.fetch_models_button.setEnabled(False)
        self.fetch_models_button.setText("拉取中…")
        self._set_status("正在拉取模型列表…")
        worker.start()

    def _on_models_loaded(self, models: list[str]) -> None:
        fetched = [str(name).strip() for name in models if str(name).strip()]
        self.settings.models = list(dict.fromkeys([*self.settings.models, *fetched]))
        choices = self._model_choices()
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(choices)
        self.model_combo.setCurrentText(self.settings.model)
        self.model_combo.blockSignals(False)
        self.models_changed.emit(choices)
        self._set_status(f"已获取 {len(fetched)} 个模型，可在输入框中选择。")
        self.schedule_save()

    def _on_models_failed(self, message: str) -> None:
        self._set_status(f"拉取失败：{message}", error=True)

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
        if checked:
            self.set_mcp_connecting()
        else:
            self.set_mcp_status([], "")
        self.schedule_save()

    def _on_tool_approval_changed(self, _index: int) -> None:
        value = self.tool_approval_combo.currentData()
        if value in ("ask", "auto"):
            self.settings.tool_approval = str(value)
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

    def _on_show_reasoning_toggled(self, checked: bool) -> None:
        self.settings.show_reasoning = checked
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
