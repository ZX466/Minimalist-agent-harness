"""主窗口：左侧会话列表、中间对话与输入、右侧设置。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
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

from ..config import (
    APP_NAME,
    INSTRUCTIONS_DIR,
    MODEL_PRESETS,
    SKILLS_DIR,
    Settings,
    load_settings,
    save_settings,
)
from ..llm import OpenAICompatibleClient
from ..models import Conversation, Message
from ..prompt import build_chat_messages
from ..storage import ConversationStore
from ..worker import StreamWorker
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
        self.worker: StreamWorker | None = None
        self.bubble: MessageBubble | None = None
        self.assistant_message: Message | None = None
        self.generating = False

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(900, 600)
        self.resize(1200, 800)
        self._restore_geometry()

        self._build_ui()
        self._refresh_sidebar()
        QTimer.singleShot(0, self._apply_layout_widths)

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
            list_prompt_files(SKILLS_DIR),
            central,
        )
        self.settings_panel.widths_changed.connect(self._apply_layout_widths)
        self.settings_panel.model_changed.connect(self._on_settings_model_changed)
        self.settings_panel.models_changed.connect(self._on_models_changed)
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
        models = list(dict.fromkeys([*MODEL_PRESETS, *self.settings.models]))
        if self.settings.model and self.settings.model not in models:
            models.insert(0, self.settings.model)
        return models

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
            ):
                continue
            self.chat_view.add_message(message)
        self._refresh_sidebar()
        self.composer.focus_input()

    def rename_conversation(self, conversation_id: str) -> None:
        conversation = (
            self.conversation
            if self.conversation and self.conversation.id == conversation_id
            else self.store.load(conversation_id)
        )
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
        if self.generating or not text.strip():
            return
        if self.conversation is None:
            self.conversation = Conversation()
        conversation = self.conversation

        user_message = conversation.add_user_message(text.strip(), model=self.settings.model)
        self.chat_view.add_message(user_message)

        assistant = conversation.add_assistant_message(model=self.settings.model)
        self.assistant_message = assistant
        self.bubble = self.chat_view.add_message(assistant)
        self.bubble.start_streaming(self.settings.show_reasoning)

        self.composer.clear_input()
        self.composer.set_generating(True)
        self.generating = True
        self.store.save(conversation)
        self._refresh_sidebar()

        messages = build_chat_messages(
            self.settings,
            conversation.messages,
            INSTRUCTIONS_DIR,
            SKILLS_DIR,
        )
        client = OpenAICompatibleClient(
            base_url=self.settings.base_url,
            api_key=self.settings.api_key,
            model=self.settings.model,
        )
        worker = StreamWorker(
            client,
            messages,
            temperature=self.settings.temperature,
            max_tokens=self.settings.max_tokens,
            parent=self,
        )
        worker.delta.connect(self._on_delta)
        worker.reasoning.connect(self._on_reasoning)
        worker.completed.connect(self._on_completed)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_finished)
        self.worker = worker
        worker.start()

    def stop_generation(self) -> None:
        if self.worker is not None:
            self.worker.cancel()

    def _on_delta(self, chunk: str) -> None:
        if self.bubble is not None:
            self.bubble.append_content(chunk)
            self.chat_view.scroll_to_bottom()

    def _on_reasoning(self, chunk: str) -> None:
        if self.bubble is not None:
            self.bubble.append_reasoning(chunk)
            self.chat_view.scroll_to_bottom()

    def _on_completed(self, text: str) -> None:
        bubble = self.bubble
        assistant = self.assistant_message
        if bubble is not None:
            bubble.finish_streaming()
        if assistant is not None and self.conversation is not None:
            content = bubble.content if bubble is not None else text
            reasoning = bubble.reasoning if bubble is not None else ""
            assistant.content = content
            assistant.reasoning = reasoning
            if not content.strip() and not reasoning.strip():
                self.conversation.messages = [
                    message
                    for message in self.conversation.messages
                    if message is not assistant
                ]
                if bubble is not None:
                    cancelled = self.worker is not None and self.worker.cancelled
                    bubble.set_note("已停止" if cancelled else "（没有返回内容）")
            self.conversation.touch()
            self.store.save(self.conversation)
        self._finish_generation()

    def _on_failed(self, message: str) -> None:
        if self.bubble is not None:
            self.bubble.set_error(f"请求失败：{message}")
        assistant = self.assistant_message
        if assistant is not None and self.conversation is not None:
            self.conversation.messages = [
                item for item in self.conversation.messages if item is not assistant
            ]
            self.conversation.touch()
            self.store.save(self.conversation)
        self._finish_generation()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self.worker:
            self.worker = None
        if worker is not None:
            worker.deleteLater()

    def _finish_generation(self) -> None:
        self.generating = False
        self.bubble = None
        self.assistant_message = None
        self.composer.set_generating(False)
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
    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker is not None:
            self.worker.cancel()
            self.worker.wait(2000)
            self.worker = None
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
