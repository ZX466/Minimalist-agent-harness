"""主窗口：左侧会话列表、中间对话与输入、右侧设置。"""

from __future__ import annotations

from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..agent import AgentResult, mcp_tools_to_openai
from ..config import (
    APP_NAME,
    INSTRUCTIONS_DIR,
    SKILLS_DIR,
    Settings,
    build_model_choices,
    load_settings,
    save_settings,
)
from ..llm import OpenAICompatibleClient, ToolCall
from ..mcp_client import MCPManager, ServerStatus, ToolResult
from ..models import Conversation, Message, derive_title
from ..permissions import resolve_tool_policy
from ..prompt import build_chat_messages
from ..storage import ConversationStore
from ..worker import AgentWorker, MCPStartWorker
from .approval_dialog import ToolApprovalDialog
from .chat_view import ChatView, MessageBubble
from .composer import Composer
from .settings_panel import SettingsPanel
from .sidebar import Sidebar


def list_prompt_files(directory: Path) -> list[tuple[str, int]]:
    if not directory.is_dir():
        return []
    files: list[tuple[str, int]] = []
    for path in sorted(directory.iterdir()):
        if path.is_file() and path.suffix.lower() in (".md", ".txt"):
            try:
                files.append((path.name, path.stat().st_size))
            except OSError:
                continue
    return files


def list_skill_files(directory: Path) -> list[tuple[str, int]]:
    """技能既支持目录内的 SKILL.md，也兼容直接的 .md/.txt 文件。"""
    files = list_prompt_files(directory)
    if not directory.is_dir():
        return files
    for path in sorted(directory.iterdir()):
        if not path.is_dir():
            continue
        skill = path / "SKILL.md"
        if not skill.is_file():
            continue
        try:
            files.append((f"{path.name}/SKILL.md", skill.stat().st_size))
        except OSError:
            continue
    return sorted(files)


class _UnavailableTools:
    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout: float = 120.0,
    ) -> ToolResult:
        return ToolResult("MCP 工具当前不可用", is_error=True)


class MainWindow(QMainWindow):
    def __init__(
        self,
        settings: Settings | None = None,
        store: ConversationStore | None = None,
    ) -> None:
        super().__init__()
        self.settings = settings or load_settings()
        self.settings.clamp()
        self.store = store or ConversationStore()

        self.conversation: Conversation | None = None
        self.worker: AgentWorker | None = None
        self.bubble: MessageBubble | None = None
        self.generating = False
        self._pending_user: Message | None = None
        self._sent_count = 0
        self._tool_results: dict[str, deque[tuple[str, bool]]] = {}
        self._running_tool_ids: set[str] = set()
        self._closing = False

        self._mcp_manager: MCPManager | None = None
        self._mcp_start_worker: MCPStartWorker | None = None
        self._mcp_ready = False
        self._mcp_statuses: list[ServerStatus] = []
        self._mcp_error = ""
        self._mcp_enabled_state = self.settings.mcp_master_enabled
        self._mcp_restart_pending = False
        self._mcp_reload_on_idle = False

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(900, 600)
        self.resize(1200, 800)
        self._restore_geometry()

        self._build_ui()
        self._refresh_sidebar()
        QTimer.singleShot(0, self._apply_layout_widths)
        if self.settings.mcp_master_enabled:
            self._start_mcp()

    def _start_mcp(self) -> None:
        if self._closing or self._mcp_start_worker is not None:
            return
        if not self.settings.mcp_master_enabled:
            self.settings_panel.set_mcp_status([], "")
            return
        self._mcp_error = ""
        self._mcp_ready = False
        manager = MCPManager()
        worker = MCPStartWorker(manager, parent=self)
        worker.completed.connect(self._on_mcp_started)
        worker.failed.connect(self._on_mcp_start_failed)
        worker.finished.connect(self._on_mcp_worker_finished)
        self._mcp_manager = manager
        self._mcp_start_worker = worker
        self.settings_panel.set_mcp_connecting()
        worker.start()

    def _on_mcp_started(self, statuses: list[ServerStatus]) -> None:
        self._mcp_statuses = statuses
        self._mcp_ready = True
        self.settings_panel.set_mcp_status(statuses)
        manager = self._mcp_manager
        self.settings_panel.set_available_tools(
            manager.list_tools() if manager is not None else []
        )

    def _on_mcp_start_failed(self, message: str) -> None:
        self._mcp_error = message
        self._mcp_ready = False
        self._mcp_statuses = []
        self.settings_panel.set_mcp_status([], message)
        self.settings_panel.set_available_tools([])

    def _on_mcp_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._mcp_start_worker:
            self._mcp_start_worker = None
            self._mcp_manager = None
            self._mcp_ready = False
        if worker is not None:
            worker.deleteLater()
        if self._closing:
            self._resume_close()
            return
        if self._mcp_restart_pending and self.settings.mcp_master_enabled:
            self._mcp_restart_pending = False
            self._start_mcp()
            return
        self._mcp_restart_pending = False
        if not self.settings.mcp_master_enabled:
            self.settings_panel.set_mcp_status([], "")
        elif self._mcp_error:
            self.settings_panel.set_mcp_status([], self._mcp_error)

    def _stop_mcp(self) -> None:
        self._mcp_restart_pending = False
        self._mcp_ready = False
        self._mcp_statuses = []
        self._mcp_error = ""
        if self._mcp_start_worker is not None:
            self._mcp_start_worker.cancel()
        elif self._mcp_manager is not None:
            self._mcp_manager.close()
            self._mcp_manager = None
        self.settings_panel.set_mcp_status([], "")

    def _restart_mcp(self) -> None:
        if self._closing:
            return
        if not self.settings.mcp_master_enabled:
            self._stop_mcp()
            return
        self._mcp_error = ""
        if self._mcp_start_worker is not None:
            self._mcp_restart_pending = True
            self.settings_panel.set_mcp_connecting()
            self._mcp_start_worker.cancel()
            return
        self._start_mcp()

    def _on_mcp_config_changed(self) -> None:
        if self._closing:
            return
        self.settings_panel.set_available_tools([])
        if self.generating:
            self._mcp_reload_on_idle = True
            return
        self._restart_mcp()

    def _enabled_tools(self, manager: MCPManager) -> list[Any]:
        default = "ask" if self.settings.tool_approval == "ask" else "allow"
        return [
            tool
            for tool in manager.list_tools()
            if resolve_tool_policy(tool.name, self.settings.tool_permissions, default)
            != "deny"
        ]

    def _on_settings_applied(self) -> None:
        if self._closing:
            return
        self.chat_view.set_reasoning_mode(self.settings.reasoning_mode)
        enabled = self.settings.mcp_master_enabled
        if enabled == self._mcp_enabled_state:
            return
        self._mcp_enabled_state = enabled
        if enabled:
            self._start_mcp()
        else:
            self._stop_mcp()

    def _refresh_prompt_files(self) -> None:
        if self._closing:
            return
        self.settings_panel.set_prompt_files(
            list_prompt_files(INSTRUCTIONS_DIR),
            list_skill_files(SKILLS_DIR),
        )

    def _open_prompt_folder(self, folder: str) -> None:
        directory = INSTRUCTIONS_DIR if folder == "instructions" else SKILLS_DIR
        directory.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    # ------------------------------------------------------------------ 构建
    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("CenterPane")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar = Sidebar(central)
        self.sidebar.new_chat_requested.connect(self.new_conversation)
        self.sidebar.conversation_selected.connect(self.open_conversation)
        self.sidebar.rename_requested.connect(self.rename_conversation)
        self.sidebar.delete_requested.connect(self.delete_conversation)
        root.addWidget(self.sidebar)

        center = QWidget(central)
        center.setObjectName("CenterPane")
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)

        center_layout.addWidget(self._build_topbar(center))

        self.chat_view = ChatView(center)
        self.chat_view.set_reasoning_mode(self.settings.reasoning_mode)
        center_layout.addWidget(self.chat_view, 1)

        composer_area = QWidget(center)
        composer_layout = QHBoxLayout(composer_area)
        composer_layout.setContentsMargins(16, 4, 16, 16)
        composer_layout.setSpacing(0)
        composer_layout.addStretch(1)
        self.composer = Composer(
            self.settings_model_choices(),
            self.settings.model,
            composer_area,
        )
        self.composer.submitted.connect(self.send_message)
        self.composer.stop_requested.connect(self.stop_generation)
        self.composer.model_changed.connect(self._on_model_changed)
        composer_layout.addWidget(self.composer)
        composer_layout.addStretch(1)
        center_layout.addWidget(composer_area)

        root.addWidget(center, 1)

        self.settings_panel = SettingsPanel(
            self.settings,
            list_prompt_files(INSTRUCTIONS_DIR),
            list_skill_files(SKILLS_DIR),
            central,
        )
        self.settings_panel.widths_changed.connect(self._apply_layout_widths)
        self.settings_panel.model_changed.connect(self._on_settings_model_changed)
        self.settings_panel.models_changed.connect(self._on_models_changed)
        self.settings_panel.settings_applied.connect(self._on_settings_applied)
        self.settings_panel.mcp_reconnect_requested.connect(self._restart_mcp)
        self.settings_panel.mcp_config_changed.connect(self._on_mcp_config_changed)
        self.settings_panel.prompt_files_refresh_requested.connect(
            self._refresh_prompt_files
        )
        self.settings_panel.prompt_folder_requested.connect(self._open_prompt_folder)
        root.addWidget(self.settings_panel)

        self.sidebar.setVisible(self.settings.sidebar_visible)
        self.settings_panel.setVisible(self.settings.settings_visible)
        self.sidebar_button.setChecked(self.settings.sidebar_visible)
        self.settings_button.setChecked(self.settings.settings_visible)

    def _build_topbar(self, parent: QWidget) -> QWidget:
        bar = QWidget(parent)
        bar.setObjectName("TopBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)

        self.sidebar_button = QToolButton(bar)
        self.sidebar_button.setObjectName("IconButton")
        self.sidebar_button.setText("☰")
        self.sidebar_button.setToolTip("显示 / 隐藏会话列表")
        self.sidebar_button.setCheckable(True)
        self.sidebar_button.toggled.connect(self._toggle_sidebar)
        layout.addWidget(self.sidebar_button)

        title = QLabel(APP_NAME, bar)
        title.setObjectName("AppTitle")
        layout.addWidget(title)
        layout.addStretch(1)

        self.settings_button = QToolButton(bar)
        self.settings_button.setObjectName("IconButton")
        self.settings_button.setText("⚙")
        self.settings_button.setToolTip("显示 / 隐藏设置")
        self.settings_button.setCheckable(True)
        self.settings_button.toggled.connect(self._toggle_settings)
        layout.addWidget(self.settings_button)
        return bar

    # ------------------------------------------------------------------ 布局
    def settings_model_choices(self) -> list[str]:
        return build_model_choices(
            self.settings.base_url,
            self.settings.models,
            self.settings.model,
            include_presets=not self.settings.models,
        )

    def _apply_layout_widths(self) -> None:
        settings = self.settings
        available = self.chat_view.width() or self.width()
        column = max(360, int(available * settings.chat_width_percent / 100))
        self.chat_view.set_column_width(column)
        if settings.sync_widths:
            composer_width = column
        else:
            composer_width = int(column * settings.composer_width_percent / 100)
        self.composer.setMaximumWidth(max(320, composer_width))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_layout_widths()

    def _toggle_sidebar(self, visible: bool) -> None:
        self.sidebar.setVisible(visible)
        self.settings.sidebar_visible = visible
        QTimer.singleShot(0, self._apply_layout_widths)

    def _toggle_settings(self, visible: bool) -> None:
        self.settings_panel.setVisible(visible)
        self.settings.settings_visible = visible
        QTimer.singleShot(0, self._apply_layout_widths)

    def _restore_geometry(self) -> None:
        geometry = self.settings.window_geometry
        if len(geometry) == 4:
            x, y, width, height = (int(value) for value in geometry)
            if width >= 900 and height >= 600:
                self.setGeometry(x, y, width, height)

    # ------------------------------------------------------------------ 会话
    def _refresh_sidebar(self) -> None:
        current = self.conversation.id if self.conversation else None
        self.sidebar.refresh(self.store.list_summaries(), current)

    def new_conversation(self) -> None:
        if self.generating:
            return
        self.conversation = None
        self.chat_view.clear_messages()
        self._refresh_sidebar()
        self.composer.set_model(self.settings.model)
        self.composer.focus_input()

    def open_conversation(self, conversation_id: str) -> None:
        if self.generating:
            return
        if self.conversation and self.conversation.id == conversation_id:
            return
        conversation = self.store.load(conversation_id)
        if conversation is None:
            QMessageBox.warning(self, "打开失败", "会话文件不存在或已损坏。")
            self._refresh_sidebar()
            return
        self.conversation = conversation
        self.chat_view.clear_messages()
        for message in conversation.messages:
            if (
                message.role == "assistant"
                and not message.content.strip()
                and not message.reasoning.strip()
                and not message.tool_calls
            ):
                continue
            self.chat_view.add_message(message)
        self._refresh_sidebar()
        self.composer.focus_input()

    def _get_conversation(self, conversation_id: str) -> Conversation | None:
        if self.conversation is not None and self.conversation.id == conversation_id:
            return self.conversation
        return self.store.load(conversation_id)

    def rename_conversation(self, conversation_id: str) -> None:
        conversation = self._get_conversation(conversation_id)
        if conversation is None:
            return
        title, ok = QInputDialog.getText(
            self,
            "重命名会话",
            "标题：",
            text=conversation.title,
        )
        title = title.strip()
        if not ok or not title:
            return
        # 等待输入期间，后台回复可能已经保存了更新的会话。
        conversation = self._get_conversation(conversation_id)
        if conversation is None:
            return
        conversation.title = title
        conversation.touch()
        self.store.save(conversation)
        self._refresh_sidebar()

    def delete_conversation(self, conversation_id: str) -> None:
        if self.generating:
            return
        answer = QMessageBox.question(
            self,
            "删除会话",
            "确定删除这个会话吗？该操作不可撤销。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.store.delete(conversation_id)
        if self.conversation and self.conversation.id == conversation_id:
            self.conversation = None
            self.chat_view.clear_messages()
        self._refresh_sidebar()

    # ------------------------------------------------------------------ 发送
    def send_message(self, text: str) -> None:
        text = text.strip()
        if self._closing or self.worker is not None or not text:
            return
        if self.conversation is None:
            self.conversation = Conversation()
        conversation = self.conversation

        user_message = Message(role="user", content=text, model=self.settings.model)
        self._pending_user = user_message
        self.chat_view.add_message(user_message)
        self.composer.clear_input()
        self.composer.set_generating(True)
        self.generating = True

        manager = (
            self._mcp_manager
            if self.settings.mcp_master_enabled and self._mcp_ready
            else None
        )
        tools = (
            mcp_tools_to_openai(self._enabled_tools(manager))
            if manager is not None
            else []
        )
        messages = build_chat_messages(
            self.settings,
            [*conversation.messages, user_message],
            INSTRUCTIONS_DIR,
            SKILLS_DIR,
            tools_available=bool(tools),
        )
        self._sent_count = len(messages)
        executor = manager if manager is not None else _UnavailableTools()
        client = OpenAICompatibleClient(
            base_url=self.settings.base_url,
            api_key=self.settings.api_key,
            model=user_message.model,
        )
        worker = AgentWorker(
            client,
            messages,
            tools,
            executor,
            temperature=self.settings.temperature,
            max_tokens=self.settings.max_tokens,
            max_steps=self.settings.max_steps,
            require_approval=self.settings.tool_approval == "ask",
            tool_permissions=dict(self.settings.tool_permissions),
            parent=self,
        )
        worker.delta.connect(self._on_delta)
        worker.reasoning.connect(self._on_reasoning)
        worker.tool_started.connect(self._on_tool_started)
        worker.tool_finished.connect(self._on_tool_finished)
        worker.approval_required.connect(self._on_approval_required)
        worker.completed.connect(self._on_completed)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_finished)
        self.worker = worker
        worker.start()

    def stop_generation(self) -> None:
        if self.worker is not None:
            self.worker.cancel()

    def _ensure_bubble(self) -> MessageBubble:
        if self.bubble is None:
            model = (
                self._pending_user.model
                if self._pending_user is not None
                else self.settings.model
            )
            bubble = self.chat_view.add_message(Message(role="assistant", model=model))
            assert bubble is not None
            bubble.start_streaming(self.settings.reasoning_mode)
            self.bubble = bubble
        return self.bubble

    def _on_delta(self, chunk: str) -> None:
        self._ensure_bubble().append_content(chunk)
        self.chat_view.scroll_to_bottom()

    def _on_reasoning(self, chunk: str) -> None:
        self._ensure_bubble().append_reasoning(chunk)
        self.chat_view.scroll_to_bottom()

    def _on_tool_started(self, call: ToolCall) -> None:
        if self.bubble is not None:
            self.bubble.finish_streaming()
            self.bubble = None
        self.chat_view.add_tool_card(call.id, call.name or call.id, call.arguments)
        self._running_tool_ids.add(call.id)

    def _on_tool_finished(self, call: ToolCall, result: ToolResult) -> None:
        self.chat_view.finish_tool_card(call.id, result.content, result.is_error)
        self._running_tool_ids.discard(call.id)
        # 缺少 ID 的调用可能在后续步骤复用 call_0，按出现顺序保存元数据。
        self._tool_results.setdefault(call.id, deque()).append(
            (call.name, result.is_error)
        )

    def _on_approval_required(self, call: ToolCall) -> None:
        worker = self.worker
        if worker is None or self._closing:
            if worker is not None:
                worker.resolve_approval(False)
            return
        server = ""
        manager = self._mcp_manager
        if manager is not None:
            for tool in manager.list_tools():
                if tool.name == call.name:
                    server = tool.server
                    break
        dialog = ToolApprovalDialog(call, server, self)
        dialog.exec()
        worker.resolve_approval(dialog.approved)

    def _finish_tool_cards(self, message: str) -> None:
        for call_id in self._running_tool_ids:
            self.chat_view.finish_tool_card(call_id, message, is_error=True)

    def _messages_from_result(self, result: AgentResult, model: str) -> list[Message]:
        messages = []
        names: dict[str, str] = {}
        for payload in result.messages[self._sent_count :]:
            if payload.get("role") not in ("assistant", "tool"):
                continue
            message = Message.from_dict({**payload, "model": model, "reasoning": ""})
            if message.role == "assistant":
                names = {
                    call["id"]: call["function"]["name"] for call in message.tool_calls
                }
            else:
                metadata = self._tool_results.get(message.tool_call_id)
                if metadata:
                    message.name, message.is_error = metadata.popleft()
                if message.tool_call_id not in names:
                    continue
                if not message.name:
                    message.name = names[message.tool_call_id]
            messages.append(message)

        assistant = next(
            (message for message in reversed(messages) if message.role == "assistant"),
            None,
        )
        if assistant is not None:
            assistant.reasoning = result.reasoning
        return [
            message
            for message in messages
            if message.role == "tool"
            or message.content.strip()
            or message.reasoning.strip()
            or message.tool_calls
        ]

    def _on_completed(self, result: AgentResult) -> None:
        if self.bubble is not None:
            self.bubble.finish_streaming()
        self._finish_tool_cards("已停止" if result.stopped else "工具调用未返回结果")
        conversation, user = self.conversation, self._pending_user
        if conversation is not None and user is not None:
            messages = self._messages_from_result(result, user.model)
            if not messages and self.bubble is None and not self._running_tool_ids:
                self._ensure_bubble().set_note(
                    "已停止" if result.stopped else "（没有返回内容）"
                )
            updated = replace(
                conversation,
                title=conversation.title
                if conversation.messages
                else derive_title(user.content),
                messages=[*conversation.messages, user, *messages],
            )
            updated.touch()
            try:
                self.store.save(updated)
            except OSError as exc:
                self.bubble = None
                self._ensure_bubble().set_error(f"保存会话失败。{exc}")
            else:
                self.conversation = updated
        self._finish_generation()

    def _on_failed(self, message: str) -> None:
        self._finish_tool_cards("请求已结束")
        self._ensure_bubble().set_error(f"请求失败：{message}")
        self._finish_generation()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self.worker:
            self.worker = None
        if worker is not None:
            worker.deleteLater()
        self._resume_close()
        if self._mcp_reload_on_idle:
            self._mcp_reload_on_idle = False
            if not self._closing:
                self._restart_mcp()

    def _finish_generation(self) -> None:
        self.generating = False
        self.bubble = None
        self._pending_user = None
        self._sent_count = 0
        self._running_tool_ids.clear()
        self._tool_results.clear()
        self.composer.set_generating(False)
        if not self._closing:
            self.composer.focus_input()
        self._refresh_sidebar()

    def _on_model_changed(self, model: str) -> None:
        self.settings.model = model
        self.settings_panel.set_model(model)
        save_settings(self.settings)

    def _on_settings_model_changed(self, model: str) -> None:
        self.settings.model = model
        self.composer.set_model(model)

    def _on_models_changed(self, models: list[str]) -> None:
        self.composer.set_models(models)

    # ------------------------------------------------------------------ 关闭
    def _resume_close(self) -> None:
        if self._closing and self.worker is None:
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True
        self._mcp_restart_pending = False
        self.composer.setEnabled(False)
        # 等 finished 信号继续关窗，避免在 GUI 线程等同步请求或 MCP 握手。
        if self.worker is not None:
            event.ignore()
            self.worker.cancel()
            return
        if self._mcp_start_worker is not None:
            event.ignore()
            self._mcp_start_worker.cancel()
            return
        self.settings.window_geometry = [
            self.geometry().x(),
            self.geometry().y(),
            self.geometry().width(),
            self.geometry().height(),
        ]
        self.settings.sidebar_visible = self.sidebar.isVisible()
        self.settings.settings_visible = self.settings_panel.isVisible()
        self.settings_panel.shutdown()
        self.settings_panel.flush()
        try:
            save_settings(self.settings)
        except OSError:
            pass
        super().closeEvent(event)
