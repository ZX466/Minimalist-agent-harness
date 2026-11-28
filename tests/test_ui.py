import json
import threading

import pytest
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

import app.ui.chat_view as chat_view_module
import app.ui.main_window as main_window_module
import app.ui.settings_panel as settings_panel_module
from app.agent import AgentResult
from app.config import DEFAULT_BASE_URL, Settings
from app.llm import ToolCall
from app.mcp_client import MCPTool, ServerStatus, ToolResult
from app.models import Conversation, Message
from app.storage import ConversationStore
from app.ui.approval_dialog import ToolApprovalDialog
from app.ui.chat_view import ChatView, MessageBubble, ToolCallCard
from app.ui.composer import Composer
from app.ui.main_window import MainWindow, list_skill_files
from app.ui.mcp_dialog import MCPDialog
from app.ui.settings_panel import SettingsPanel, soft_wrap
from app.ui.theme import QSS


class FakeAgentWorker(QObject):
    delta = Signal(str)
    reasoning = Signal(str)
    tool_started = Signal(object)
    tool_finished = Signal(object, object)
    approval_required = Signal(object)
    completed = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(
        self,
        client,
        messages,
        tools,
        executor,
        *,
        temperature,
        max_tokens,
        max_steps=50,
        require_approval=False,
        tool_permissions=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.messages = messages
        self.tools = tools
        self.executor = executor
        self.max_steps = max_steps
        self.require_approval = require_approval
        self.tool_permissions = tool_permissions or {}
        self.approvals: list[bool] = []
        self._cancelled = False

    def start(self) -> None:
        pass

    def complete(self, *messages, content="", reasoning="", stopped=False) -> None:
        self.completed.emit(
            AgentResult(
                content, reasoning, [*self.messages, *messages], stopped=stopped
            )
        )
        self.finished.emit()

    def cancel(self) -> None:
        self._cancelled = True

    def resolve_approval(self, approved: bool) -> None:
        self.approvals.append(approved)

    @property
    def cancelled(self) -> bool:
        return self._cancelled


class FakeMCPManager:
    def __init__(self) -> None:
        self.started = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def list_tools(self):
        assert self.started and not self.closed
        return [
            MCPTool("notes__find", "notes", "find", "Find a note", {"type": "object"})
        ]

    def server_status(self):
        return [ServerStatus("notes", "stdio", True, 1)]

    def close(self) -> None:
        self.closed = True


class FakeMCPStartWorker(QObject):
    completed = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.start_requested = False
        self.cancelled = False

    def start(self) -> None:
        self.start_requested = True

    def succeed(self) -> None:
        self.manager.start()
        self.completed.emit(self.manager.server_status())

    def cancel(self) -> None:
        self.cancelled = True

    def finish(self) -> None:
        self.manager.close()
        self.finished.emit()


@pytest.fixture
def fake_workers(monkeypatch):
    monkeypatch.setattr(main_window_module, "AgentWorker", FakeAgentWorker)
    monkeypatch.setattr(main_window_module, "MCPManager", FakeMCPManager)
    monkeypatch.setattr(main_window_module, "MCPStartWorker", FakeMCPStartWorker)
    monkeypatch.setattr(
        main_window_module, "save_settings", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        settings_panel_module, "save_settings", lambda *args, **kwargs: None
    )


def chat_rows(view):
    return [
        view.column_layout.itemAt(i).widget()
        for i in range(view.column_layout.count() - 1)
    ]


def tool_call_dict(call):
    return {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": call.arguments},
    }


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    yield application


def test_chat_view_add_message(app):
    view = ChatView()
    bubble = view.add_message(Message(role="assistant", content="**hi**"))
    assert bubble.content == "**hi**"
    assert view.stack.currentIndex() == 1
    view.clear_messages()
    assert view.stack.currentIndex() == 0


def test_chat_view_coalesces_scroll_requests(app, monkeypatch):
    view = ChatView()
    scheduled = []
    monkeypatch.setattr(
        chat_view_module.QTimer,
        "singleShot",
        staticmethod(lambda ms, callback: scheduled.append(callback)),
    )
    try:
        view.scroll_to_bottom()
        view.scroll_to_bottom()
        assert len(scheduled) == 1

        scheduled[0]()
        view.scroll_to_bottom()
        assert len(scheduled) == 2
    finally:
        view.deleteLater()


def test_list_skill_files_includes_skill_directories(tmp_path):
    (tmp_path / "plain.md").write_text("flat", encoding="utf-8")
    skill = tmp_path / "figma"
    skill.mkdir()
    (skill / "SKILL.md").write_text("nested", encoding="utf-8")
    (skill / "SKILL.md.tmp").write_text("ignore", encoding="utf-8")
    (tmp_path / "empty").mkdir()

    files = list_skill_files(tmp_path)

    assert [name for name, _ in files] == ["figma/SKILL.md", "plain.md"]


def test_chat_view_tool_card_expands_and_clears(app):
    view = ChatView()
    view.setStyleSheet(QSS)
    card = view.add_tool_card("a", "notes__find", '{"q":"note"}')

    assert card.title_label.text() == "notes__find"
    assert card.status_label.text() == "运行中"
    assert card.arguments_edit.toPlainText() == '{\n  "q": "note"\n}'
    assert card.arguments_edit.isHidden()
    card.arguments_toggle.click()
    assert not card.arguments_edit.isHidden()

    view.finish_tool_card("a", "<b>not markup</b>", is_error=True)
    assert card.status_label.text() == "失败"
    assert card.result_edit.toPlainText() == "<b>not markup</b>"
    assert card.result_edit.isHidden()
    card.result_toggle.click()
    assert not card.result_edit.isHidden()

    view.set_column_width(400)
    assert card.frame.maximumWidth() <= 400
    view.resize(460, 400)
    view.show()
    try:
        app.processEvents()
        assert (
            card.title_label.width()
            >= card.title_label.fontMetrics().horizontalAdvance("notes__find")
        )
    finally:
        view.close()
    view.clear_messages()
    assert chat_rows(view) == []
    assert view.stack.currentIndex() == 0

    assert (
        view.add_message(
            Message(role="tool", tool_call_id="a", content="restored", name="other")
        )
        is None
    )
    (new_card,) = chat_rows(view)
    assert new_card is not card
    assert new_card.title_label.text() == "other"
    assert new_card.status_label.text() == "完成"


def test_chat_view_replays_an_empty_assistant_and_reused_call_ids(app):
    view = ChatView()
    first = ToolCall("call_0", "notes__find", "not-json")
    second = ToolCall("call_0", "notes__read", "{}")

    assert (
        view.add_message(Message(role="assistant", tool_calls=[tool_call_dict(first)]))
        is None
    )
    view.add_message(
        Message(
            role="tool", tool_call_id=first.id, content="first result", is_error=True
        )
    )
    bubble = view.add_message(
        Message(
            role="assistant", content="Retrying", tool_calls=[tool_call_dict(second)]
        )
    )
    view.add_message(
        Message(role="tool", tool_call_id=second.id, content="second result")
    )

    first_card, message_bubble, second_card = chat_rows(view)
    assert message_bubble is bubble
    assert first_card.arguments_edit.toPlainText() == "not-json"
    assert first_card.result_edit.toPlainText() == "first result"
    assert first_card.status_label.text() == "失败"
    assert second_card.result_edit.toPlainText() == "second result"
    assert second_card.status_label.text() == "完成"
    view.set_column_width(400)
    assert first_card.frame.maximumWidth() == second_card.frame.maximumWidth() <= 400


def test_chat_view_pairs_duplicate_ids_with_each_card_in_one_batch(app):
    view = ChatView()
    first = ToolCall("same", "notes__find", "{}")
    second = ToolCall("same", "notes__read", "{}")
    view.add_message(
        Message(
            role="assistant", tool_calls=[tool_call_dict(first), tool_call_dict(second)]
        )
    )
    view.add_message(Message(role="tool", tool_call_id="same", content="found"))
    view.add_message(
        Message(role="tool", tool_call_id="same", content="cannot read", is_error=True)
    )

    first_card, second_card = chat_rows(view)
    assert first_card.result_edit.toPlainText() == "found"
    assert first_card.status_label.text() == "完成"
    assert second_card.result_edit.toPlainText() == "cannot read"
    assert second_card.status_label.text() == "失败"


def test_composer_submit(app):
    composer = Composer(["model-a"], "model-a")
    received: list[str] = []
    composer.submitted.connect(received.append)
    composer.input.setPlainText("hello")
    composer._emit_submitted()
    assert received == ["hello"]

    composer.set_generating(True)
    composer.input.setPlainText("ignored")
    composer._emit_submitted()
    assert received == ["hello"]


class FakeModelsWorker(QObject):
    loaded = Signal(list)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, base_url, api_key, *, timeout=20.0, parent=None) -> None:
        super().__init__(parent)

    def start(self) -> None:
        QTimer.singleShot(10, self._emit)

    def _emit(self) -> None:
        self.loaded.emit(["模型A", "模型B"])
        self.finished.emit()


class FailingModelsWorker(FakeModelsWorker):
    def _emit(self) -> None:
        self.failed.emit("服务不可用")
        self.finished.emit()


class FlakyModelsWorker(FakeModelsWorker):
    fail = True

    def _emit(self) -> None:
        if self.fail:
            self.failed.emit("服务不可用")
        else:
            self.loaded.emit(["模型A", "模型B"])
        self.finished.emit()


def test_composer_set_models(app):
    composer = Composer(["a", "b"], "a")
    try:
        composer.set_models(["c", "d"])
        assert composer.model_combo.currentText() == "a"
        assert composer.model_combo.findText("c") >= 0
    finally:
        composer.deleteLater()


def test_soft_wrap_breaks_long_tokens():
    zwsp = chr(0x200B)
    text = "请求失败：" + "a" * 80
    wrapped = soft_wrap(text)
    assert zwsp in wrapped
    assert wrapped.replace(zwsp, "") == text
    assert soft_wrap("短消息") == "短消息"
    assert len(soft_wrap("x" * 500).replace(zwsp, "")) <= 240


def test_status_label_does_not_widen_panel(app):
    panel = SettingsPanel(Settings(), [], [])
    try:
        panel.resize(320, 600)
        panel.show()
        panel._set_status(
            '拉取失败：HTTP 401: {"error":{"code":"AuthenticationError",'
            + "a" * 64
            + "}",
            error=True,
        )
        QApplication.processEvents()
        assert chr(0x200B) in panel.models_status.text()
        assert panel.models_status.width() <= panel.width()
        container = panel.findChild(QWidget, "SettingsContainer")
        assert container is None or container.width() <= panel.width()
    finally:
        panel.deleteLater()


def test_mcp_row_does_not_widen_panel(app, monkeypatch):
    long_name = "a-very-long-server-name-that-must-elide"
    monkeypatch.setattr(
        settings_panel_module,
        "load_mcp_servers",
        lambda: [{"name": long_name, "transport": "http"}],
    )
    panel = SettingsPanel(Settings(mcp_master_enabled=True), [], [])
    try:
        panel.resize(320, 600)
        panel.show()
        panel.set_mcp_status(
            [ServerStatus(long_name, "http", True, 1234)]
        )
        QApplication.processEvents()
        container = panel.findChild(QWidget, "SettingsContainer")
        assert container is not None
        assert container.width() <= panel.width()
        row = panel.mcp_status_labels[long_name].parentWidget()
        assert row.sizeHint().width() <= container.width() - 32
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_refreshes_prompt_file_checks(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    settings = Settings(instruction_files=["old.md"])
    panel = SettingsPanel(settings, [("old.md", 10)], [])
    requested = []
    opened = []
    panel.prompt_files_refresh_requested.connect(lambda: requested.append(True))
    panel.prompt_folder_requested.connect(opened.append)
    try:
        panel.instruction_refresh_button.click()
        assert requested == [True]
        panel.instruction_open_button.click()
        panel.skill_open_button.click()
        assert opened == ["instructions", "skills"]
        assert "data\\instructions" in panel.instructions_source_label.text().replace(
            "/", "\\"
        )
        assert "data\\skills" in panel.skills_source_label.text().replace("/", "\\")

        panel.set_prompt_files(
            [("old.md", 10), ("new.md", 20)],
            [("skill.md", 30)],
        )

        assert set(panel.instruction_checks) == {"old.md", "new.md"}
        assert panel.instruction_checks["old.md"].isChecked()
        assert not panel.instruction_checks["new.md"].isChecked()
        assert set(panel.skill_checks) == {"skill.md"}
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_shows_skill_directory_name(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    settings = Settings(skill_files=["figma/SKILL.md"])
    panel = SettingsPanel(settings, [], [("figma/SKILL.md", 20)])
    try:
        check = panel.skill_checks["figma/SKILL.md"]
        assert check.text() == "figma"
        assert check.toolTip() == "figma/SKILL.md"
        assert check.isChecked()
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_tool_step_limit_controls_setting(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    settings = Settings(max_steps=17)
    panel = SettingsPanel(settings, [], [])
    try:
        assert panel.max_steps_spin.value() == 17
        panel.max_steps_spin.setValue(0)
        assert settings.max_steps == 0
        assert panel._save_timer.isActive()
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_prompt_file_toggle_schedules_save(app, monkeypatch):
    saved = []
    monkeypatch.setattr(
        settings_panel_module,
        "save_settings",
        lambda settings: saved.append(settings.instruction_files.copy()),
    )
    settings = Settings(instruction_files=[], skill_files=["b.md"])
    panel = SettingsPanel(settings, [("a.md", 10)], [("b.md", 20)])
    try:
        panel.instruction_checks["a.md"].setChecked(True)
        panel.skill_checks["b.md"].setChecked(False)
        assert settings.instruction_files == ["a.md"]
        assert settings.skill_files == []
        assert panel._save_timer.isActive()
        panel.flush()
        assert saved == [["a.md"]]
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_workspace_picker(app, tmp_path, monkeypatch):
    class FakeFileDialog:
        @staticmethod
        def getExistingDirectory(*args, **kwargs):
            return str(tmp_path)

    monkeypatch.setattr(settings_panel_module, "QFileDialog", FakeFileDialog)
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    settings = Settings()
    panel = SettingsPanel(settings, [], [])
    try:
        assert panel.workspace_label.text() == "未选择"
        assert not panel.workspace_open_button.isEnabled()
        assert not panel.workspace_clear_button.isEnabled()

        panel.workspace_choose_button.click()
        assert settings.workspace_dir == str(tmp_path)
        assert panel.workspace_label.toolTip() == str(tmp_path)
        assert panel.workspace_open_button.isEnabled()
        assert panel.workspace_clear_button.isEnabled()

        panel.workspace_clear_button.click()
        assert settings.workspace_dir == ""
        assert panel.workspace_label.text() == "未选择"
        assert not panel.workspace_open_button.isEnabled()
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_requests_prompt_refresh_when_shown(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    panel = SettingsPanel(Settings(), [], [])
    requested = []
    panel.prompt_files_refresh_requested.connect(lambda: requested.append(True))
    try:
        panel.show()
        app.processEvents()
        assert requested
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_fetch_models(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "ModelsWorker", FakeModelsWorker)
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    settings = Settings(model="Doubao-Seed-2.1-pro")
    panel = SettingsPanel(settings, [], [])
    try:
        panel.base_url_input.setText("https://example.com/v1")
        panel.fetch_models_button.click()
        QTest.qWait(100)
        assert "模型A" in settings.models
        assert "模型B" in settings.models
        assert panel.model_combo.findText("模型A") >= 0
        assert panel.models_status.text().startswith("已获取")
        panel.model_combo.setCurrentText("模型A")
        assert settings.model == "模型A"
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_other_base_url_has_no_preset_models(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "ModelsWorker", FakeModelsWorker)
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    settings = Settings(base_url="https://example.com/v1", model="自定义模型")
    panel = SettingsPanel(settings, [], [])
    try:
        assert panel.model_combo.findText("Doubao-Seed-2.1-pro") < 0
        panel.fetch_models_button.click()
        QTest.qWait(100)
        assert settings.models == ["模型A", "模型B"]
        assert panel.model_combo.findText("模型A") >= 0
        assert panel.model_combo.findText("Doubao-Seed-2.1-pro") < 0
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_volcano_uses_presets_until_fetch_succeeds(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "ModelsWorker", FlakyModelsWorker)
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *a, **k: None)
    FlakyModelsWorker.fail = True
    settings = Settings(base_url=DEFAULT_BASE_URL)
    panel = SettingsPanel(settings, [], [])
    try:
        preset = "Doubao-Seed-2.1-pro"
        assert panel.model_combo.findText(preset) >= 0
        panel.fetch_models_button.click()
        QTest.qWait(100)
        assert panel.model_combo.findText(preset) >= 0
        assert "内置模型" in panel.models_status.text()

        FlakyModelsWorker.fail = False
        panel.fetch_models_button.click()
        QTest.qWait(100)
        assert panel.model_combo.findText("模型A") >= 0
        assert panel.model_combo.findText(preset) < 0
        assert settings.models == ["模型A", "模型B"]
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_main_window_other_base_url_has_no_preset_models(app, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.ui.main_window.save_settings", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        "app.ui.settings_panel.save_settings", lambda *args, **kwargs: None
    )
    window = MainWindow(
        Settings(base_url="https://example.com/v1", model="自定义模型"),
        ConversationStore(tmp_path),
    )
    try:
        choices = window.settings_model_choices()
        assert choices == ["自定义模型"]
        assert "Doubao-Seed-2.1-pro" not in choices
    finally:
        window.close()


def test_main_window_volcano_base_url_uses_presets(app, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.ui.main_window.save_settings", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        "app.ui.settings_panel.save_settings", lambda *args, **kwargs: None
    )
    window = MainWindow(
        Settings(base_url=DEFAULT_BASE_URL, model="DeepSeek-V4.1-Flash"),
        ConversationStore(tmp_path),
    )
    try:
        choices = window.settings_model_choices()
        assert "DeepSeek-V4.1-Flash" in choices
        assert "Doubao-Seed-2.1-pro" in choices
    finally:
        window.close()


def test_send_message_streams_to_disk(app, tmp_path, fake_workers):
    store = ConversationStore(tmp_path)
    window = MainWindow(Settings(model="model-a"), store)
    try:
        window.send_message("hi")
        assert window.generating is True
        assert list(tmp_path.glob("*.json")) == []
        worker = window.worker
        assert worker.tools == []
        assert "当前没有可用的工具" in worker.messages[0]["content"]
        worker.reasoning.emit("思考中")
        worker.delta.emit("你好")
        worker.delta.emit("，世界")
        worker.complete(
            {"role": "assistant", "content": "你好，世界"},
            content="你好，世界",
            reasoning="思考中",
        )
        assert window.generating is False
        assert window.conversation is not None
        last = window.conversation.messages[-1]
        assert last.role == "assistant"
        assert last.content == "你好，世界"
        assert last.reasoning == "思考中"
        saved = store.load(window.conversation.id)
        assert saved is not None
        assert saved.messages[-1].content == "你好，世界"
        assert window.sidebar.list_widget.count() == 1
    finally:
        window.close()


def test_main_window_opens_conversation(app, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.ui.main_window.save_settings", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        "app.ui.settings_panel.save_settings", lambda *args, **kwargs: None
    )
    store = ConversationStore(tmp_path)
    conversation = Conversation()
    conversation.add_user_message("你好")
    call = ToolCall("a", "notes__find", '{"q":"text"}')
    conversation.messages.extend(
        [
            Message(role="assistant", tool_calls=[tool_call_dict(call)]),
            Message(role="tool", tool_call_id=call.id, name=call.name, content="found"),
        ]
    )
    store.save(conversation)

    window = MainWindow(Settings(model="model-a"), store)
    try:
        window._refresh_sidebar()
        assert window.sidebar.list_widget.count() == 1
        window.open_conversation(conversation.id)
        assert window.conversation is not None
        assert window.conversation.id == conversation.id
        assert window.chat_view.stack.currentIndex() == 1
        user, card = chat_rows(window.chat_view)
        assert user.role == "user"
        assert isinstance(card, ToolCallCard)
        assert '"q": "text"' in card.arguments_edit.toPlainText()
        assert card.result_edit.toPlainText() == "found"
        window.new_conversation()
        assert window.conversation is None
        assert window.chat_view.stack.currentIndex() == 0
    finally:
        window.close()


def test_agent_round_displays_ordered_cards_and_persists_tool_metadata(
    app, tmp_path, fake_workers
):
    store = ConversationStore(tmp_path)
    window = MainWindow(Settings(model="model-a", mcp_master_enabled=True), store)
    startup = window._mcp_start_worker
    try:
        assert startup.start_requested and not startup.manager.started
        startup.succeed()
        assert window._mcp_statuses == [ServerStatus("notes", "stdio", True, 1)]
        window.send_message("Find note")
        worker = window.worker
        assert worker.executor is startup.manager
        assert worker.max_steps == window.settings.max_steps
        assert worker.tools == [
            {
                "type": "function",
                "function": {
                    "name": "notes__find",
                    "description": "Find a note",
                    "parameters": {"type": "object"},
                },
            }
        ]
        call = ToolCall("a", "notes__find", '{"q":"test"}')
        worker.reasoning.emit("Looking up")
        worker.delta.emit("Checking")
        worker.tool_started.emit(call)
        worker.tool_finished.emit(call, ToolResult("no match", True))
        worker.reasoning.emit("Summarizing")
        worker.delta.emit("Done")
        assert list(tmp_path.glob("*.json")) == []

        worker.complete(
            {
                "role": "assistant",
                "content": "Checking",
                "reasoning": "intermediate",
                "tool_calls": [tool_call_dict(call)],
            },
            {"role": "tool", "tool_call_id": "a", "content": "no match"},
            {"role": "assistant", "content": "Done"},
            content="Done",
            reasoning="Looking up\n\nSummarizing",
        )

        user, first, card, last = chat_rows(window.chat_view)
        assert isinstance(user, MessageBubble) and user.role == "user"
        assert first.content == "Checking"
        assert isinstance(card, ToolCallCard) and card.status_label.text() == "失败"
        assert card.result_edit.toPlainText() == "no match"
        assert last.content == "Done"
        saved = json.loads(
            store.path_for(window.conversation.id).read_text(encoding="utf-8")
        )["messages"]
        assert [message["role"] for message in saved] == [
            "user",
            "assistant",
            "tool",
            "assistant",
        ]
        assert (
            saved[1]["tool_calls"] == [tool_call_dict(call)]
            and saved[1]["reasoning"] == ""
        )
        assert (
            saved[2]["tool_call_id"] == "a"
            and saved[2]["name"] == call.name
            and saved[2]["is_error"]
        )
        assert saved[3]["reasoning"] == "Looking up\n\nSummarizing"

        window.settings.mcp_master_enabled = False
        window.send_message("Without tools")
        worker = window.worker
        assert worker.tools == [] and worker.executor is not startup.manager
        assert worker.executor.call_tool(call.name, {}).is_error
        worker.complete(stopped=True)
    finally:
        window.close()
        startup.finish()
        app.processEvents()


def test_failed_agent_round_leaves_saved_conversation_untouched(
    app, tmp_path, fake_workers
):
    store = ConversationStore(tmp_path)
    conversation = Conversation()
    conversation.add_user_message("Previous turn")
    store.save(conversation)
    saved_path = store.path_for(conversation.id)
    before = saved_path.read_bytes()
    window = MainWindow(Settings(), store)
    try:
        window.open_conversation(conversation.id)
        window.send_message("This turn fails")
        worker = window.worker
        worker.delta.emit("Partial")
        worker.failed.emit("Backend unavailable")
        worker.finished.emit()

        assert saved_path.read_bytes() == before
        assert window.conversation.messages == conversation.messages
        assert (
            "Backend unavailable" in chat_rows(window.chat_view)[-1].text_label.text()
        )
        assert not window.generating
    finally:
        window.close()


def test_rename_keeps_a_round_completed_while_the_dialog_is_open(
    app, tmp_path, fake_workers, monkeypatch
):
    store = ConversationStore(tmp_path)
    conversation = Conversation()
    conversation.add_user_message("Previous turn")
    store.save(conversation)
    window = MainWindow(Settings(), store)
    try:
        window.open_conversation(conversation.id)
        window.send_message("New question")
        worker = window.worker

        def dialog_returns_after_worker_completes(*args, **kwargs):
            worker.delta.emit("New answer")
            worker.complete(
                {"role": "assistant", "content": "New answer"}, content="New answer"
            )
            return "Renamed", True

        monkeypatch.setattr(
            main_window_module.QInputDialog,
            "getText",
            dialog_returns_after_worker_completes,
        )
        window.rename_conversation(conversation.id)

        saved = store.load(conversation.id)
        assert saved.title == window.conversation.title == "Renamed"
        assert [message.content for message in saved.messages] == [
            "Previous turn",
            "New question",
            "New answer",
        ]
    finally:
        window.close()


def test_filtered_tool_call_does_not_leave_an_unmatched_saved_result(
    app, tmp_path, fake_workers
):
    store = ConversationStore(tmp_path)
    window = MainWindow(Settings(), store)
    try:
        window.send_message("Find notes")
        bad_call = ToolCall("a", "", "{}")
        worker = window.worker
        worker.tool_started.emit(bad_call)
        worker.tool_finished.emit(bad_call, ToolResult("Missing tool name", True))
        worker.delta.emit("Done")
        worker.complete(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call_dict(bad_call)],
            },
            {"role": "tool", "tool_call_id": "a", "content": "Missing tool name"},
            {"role": "assistant", "content": "Done"},
            content="Done",
        )

        saved = store.load(window.conversation.id)
        assert [message.role for message in saved.messages] == ["user", "assistant"]
        assert saved.messages[-1].content == "Done"
    finally:
        window.close()


def test_stop_preserves_completed_tool_and_ends_unfinished_card(
    app, tmp_path, fake_workers
):
    store = ConversationStore(tmp_path)
    window = MainWindow(Settings(), store)
    try:
        window.send_message("Find notes")
        worker = window.worker
        first = ToolCall("a", "notes__find", "{}")
        second = ToolCall("b", "notes__read", "{}")
        worker.tool_started.emit(first)
        worker.tool_finished.emit(first, ToolResult("found"))
        worker.tool_started.emit(second)
        window.stop_generation()
        assert worker.cancelled
        worker.complete(
            {"role": "assistant", "content": "", "tool_calls": [tool_call_dict(first)]},
            {"role": "tool", "tool_call_id": "a", "content": "found"},
            stopped=True,
        )

        saved = store.load(window.conversation.id)
        assert [message.role for message in saved.messages] == [
            "user",
            "assistant",
            "tool",
        ]
        assert saved.messages[1].tool_calls == [tool_call_dict(first)]
        _, done, stopped = chat_rows(window.chat_view)
        assert done.status_label.text() == "完成"
        assert stopped.status_label.text() == "失败"
        assert stopped.result_edit.toPlainText() == "已停止"
    finally:
        window.close()


def test_close_waits_for_agent_before_cancelling_mcp_startup(
    app, tmp_path, fake_workers
):
    window = MainWindow(Settings(mcp_master_enabled=True), ConversationStore(tmp_path))
    startup = window._mcp_start_worker
    window.show()
    try:
        window.send_message("MCP still starting")
        worker = window.worker
        assert worker.tools == [] and worker.executor is not startup.manager
        assert not window.close()
        assert worker.cancelled and not startup.cancelled
        assert window.isVisible()

        worker.complete(stopped=True)
        app.processEvents()
        assert startup.cancelled and not startup.manager.closed
        assert window.isVisible()

        startup.finish()
        app.processEvents()
        assert startup.manager.closed and not window.isVisible()
    finally:
        window.close()


def test_mcp_start_worker_reports_errors_and_closes_the_manager(app):
    from app.worker import MCPStartWorker

    class FailingManager(FakeMCPManager):
        def start(self) -> None:
            raise RuntimeError("startup failed")

    manager = FailingManager()
    worker = MCPStartWorker(manager)
    failures = []
    worker.failed.connect(failures.append)

    worker.run()

    assert failures and "startup failed" in failures[0]
    assert manager.closed


def test_mcp_dialog_builds_stdio_and_http_configs(app):
    dialog = MCPDialog()
    try:
        dialog.name_input.setText(" fs ")
        dialog.command_input.setText("npx")
        dialog.args_input.setText("-y 'server package'")
        dialog.env_edit.setPlainText("TOKEN=abc\nDEBUG=1")
        assert dialog.config() == {
            "name": "fs",
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "server package"],
            "env": {"TOKEN": "abc", "DEBUG": "1"},
            "enabled": True,
        }

        dialog.transport_combo.setCurrentText("http")
        dialog.url_input.setText("https://example.com/mcp")
        dialog.headers_edit.setPlainText("Authorization=Bearer abc")
        assert dialog.config() == {
            "name": "fs",
            "transport": "http",
            "url": "https://example.com/mcp",
            "headers": {"Authorization": "Bearer abc"},
            "enabled": True,
        }
    finally:
        dialog.deleteLater()


def test_mcp_dialog_rejects_invalid_config_without_closing(app):
    from PySide6.QtWidgets import QDialog

    dialog = MCPDialog()
    try:
        dialog.name_input.setText("fs")
        dialog.command_input.setText("")
        dialog.accept()
        assert dialog.result() != QDialog.Accepted
        assert "命令" in dialog.error_label.text()
    finally:
        dialog.deleteLater()


def test_mcp_dialog_preserves_disabled_state_when_editing(app):
    dialog = MCPDialog(
        {"name": "fs", "transport": "stdio", "command": "npx", "enabled": False}
    )
    try:
        assert dialog.config()["enabled"] is False
    finally:
        dialog.deleteLater()


def test_mcp_dialog_json_mode_accepts_single_server_and_wrapper(app):
    from PySide6.QtWidgets import QDialog

    dialog = MCPDialog()
    try:
        dialog.mode_tabs.setCurrentIndex(1)
        dialog.json_edit.setPlainText(
            json.dumps(
                {
                    "name": "fs",
                    "transport": "stdio",
                    "command": "npx",
                    "args": ["-y", "server"],
                    "cwd": "/workspace",
                }
            )
        )
        assert dialog.config() == {
            "name": "fs",
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "server"],
            "cwd": "/workspace",
            "enabled": True,
        }
        dialog.accept()
        assert dialog.result() == QDialog.Accepted

        dialog.json_edit.setPlainText(
            json.dumps(
                {
                    "servers": [
                        {
                            "name": "web",
                            "transport": "http",
                            "url": "https://example.com/mcp",
                        }
                    ]
                }
            )
        )
        assert dialog.config()["name"] == "web"
    finally:
        dialog.deleteLater()


def test_mcp_dialog_json_mode_stays_in_sync_with_form(app):
    dialog = MCPDialog()
    try:
        dialog.name_input.setText("fs")
        dialog.command_input.setText("npx")
        dialog.args_input.setText("-y server")
        dialog.mode_tabs.setCurrentIndex(1)
        shown = json.loads(dialog.json_edit.toPlainText())
        assert shown["name"] == "fs"
        assert shown["command"] == "npx"
        assert shown["args"] == ["-y", "server"]

        shown["name"] = "renamed"
        shown["command"] = "uvx"
        dialog.json_edit.setPlainText(json.dumps(shown))
        dialog.mode_tabs.setCurrentIndex(0)
        assert dialog.name_input.text() == "renamed"
        assert dialog.command_input.text() == "uvx"
        assert dialog.config()["name"] == "renamed"
    finally:
        dialog.deleteLater()


def test_mcp_dialog_json_mode_rejects_invalid_json(app):
    from PySide6.QtWidgets import QDialog

    dialog = MCPDialog()
    try:
        dialog.mode_tabs.setCurrentIndex(1)
        dialog.json_edit.setPlainText("{")
        dialog.accept()
        assert dialog.result() != QDialog.Accepted
        assert "JSON" in dialog.error_label.text()
    finally:
        dialog.deleteLater()


def test_settings_panel_mcp_crud(app, monkeypatch):
    saved = []
    monkeypatch.setattr(settings_panel_module, "load_mcp_servers", lambda: [])
    monkeypatch.setattr(
        settings_panel_module,
        "save_mcp_servers",
        lambda servers: saved.append([dict(item) for item in servers]),
    )
    panel = SettingsPanel(Settings(), [], [])
    changed = []
    panel.mcp_config_changed.connect(lambda: changed.append(True))
    try:
        assert panel.add_mcp_server(
            {"name": "fs", "transport": "stdio", "command": "npx"}
        ) == ""
        assert "已存在" in panel.add_mcp_server(
            {"name": "fs", "transport": "stdio", "command": "npx"}
        )
        assert panel.add_mcp_server({"name": "web", "transport": "http"}) != ""
        assert set(panel.mcp_status_labels) == {"fs"}
        assert changed == [True]

        assert panel.update_mcp_server(
            "fs", {"name": "files", "transport": "stdio", "command": "node"}
        ) == ""
        assert set(panel.mcp_status_labels) == {"files"}
        assert saved[-1][0]["name"] == "files"

        panel.mcp_server_enabled_checks["files"].setChecked(False)
        assert saved[-1][0]["enabled"] is False

        panel.remove_mcp_server("files")
        assert panel.mcp_status_labels == {}
        assert saved[-1] == []
        assert panel.mcp_servers == []
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_mcp_enabled_rolls_back_when_save_fails(app, monkeypatch):
    original = {"name": "notes", "transport": "stdio", "command": "npx"}
    monkeypatch.setattr(
        settings_panel_module,
        "load_mcp_servers",
        lambda: [dict(original)],
    )
    panel = SettingsPanel(Settings(), [], [])
    changed = []
    panel.mcp_config_changed.connect(lambda: changed.append(True))
    panel._save_mcp_servers = lambda: False
    try:
        checkbox = panel.mcp_server_enabled_checks["notes"]
        assert checkbox.isChecked()

        checkbox.setChecked(False)

        assert panel.mcp_servers[0] == original
        assert checkbox.isChecked()
        assert changed == []
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_tool_policy_combo_updates_settings(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *args, **kwargs: None)
    settings = Settings(tool_approval="auto")
    panel = SettingsPanel(settings, [], [])
    try:
        panel.set_available_tools(
            [MCPTool("notes__find", "notes", "find", "Find", {"type": "object"})]
        )
        combo = panel.tool_policy_combos["notes__find"]
        assert combo.currentData() == "allow"
        combo.setCurrentIndex(combo.findData("deny"))
        assert settings.tool_permissions == {"notes__find": "deny"}
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_tool_approval_switch_refreshes_default_policy(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *args, **kwargs: None)
    settings = Settings(tool_approval="ask")
    panel = SettingsPanel(settings, [], [])
    try:
        panel.set_available_tools(
            [MCPTool("notes__find", "notes", "find", "Find", {"type": "object"})]
        )
        assert panel.tool_policy_combos["notes__find"].currentData() == "ask"

        panel.tool_approval_combo.setCurrentIndex(
            panel.tool_approval_combo.findData("auto")
        )

        assert panel.tool_policy_combos["notes__find"].currentData() == "allow"
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_mcp_status_and_tool_approval(app, monkeypatch):
    monkeypatch.setattr(
        settings_panel_module,
        "load_mcp_servers",
        lambda: [
            {"name": "fs", "transport": "stdio"},
            {"name": "bad", "transport": "http"},
        ],
    )
    monkeypatch.setattr(
        settings_panel_module, "save_settings", lambda *args, **kwargs: None
    )
    settings = Settings(mcp_master_enabled=True)
    panel = SettingsPanel(settings, [], [])
    try:
        panel.set_mcp_status(
            [
                ServerStatus("fs", "stdio", True, 3),
                ServerStatus("bad", "http", False, 0, "boom"),
            ]
        )
        assert "已连接" in panel.mcp_status_labels["fs"].text()
        assert "3" in panel.mcp_status_labels["fs"].text()
        assert "失败" in panel.mcp_status_labels["bad"].text()
        assert panel.mcp_status_labels["bad"].toolTip() == "boom"

        panel.set_mcp_connecting()
        assert "连接中" in panel.mcp_status_labels["fs"].text()

        requested = []
        panel.mcp_reconnect_requested.connect(lambda: requested.append(True))
        panel.mcp_check_button.click()
        assert requested == [True]

        panel.tool_approval_combo.setCurrentIndex(
            panel.tool_approval_combo.findData("auto")
        )
        assert settings.tool_approval == "auto"

        settings.mcp_master_enabled = False
        panel.set_mcp_status([])
        assert panel.mcp_status_labels["fs"].text() == "未启用"
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_approval_dialog_shows_full_arguments_and_defaults_to_reject(app):
    arguments = '{"path":"x","content":"' + "a" * 2000 + '"}'
    dialog = ToolApprovalDialog(ToolCall("call", "fs__write", arguments), "fs")
    try:
        assert dialog.arguments_edit.toPlainText() == arguments
        assert dialog.approved is False
        assert dialog.reject_button.isDefault()
        dialog.approve()
        assert dialog.approved is True
    finally:
        dialog.deleteLater()


def test_agent_worker_policy_deny_does_not_emit_approval(app):
    from app.worker import AgentWorker

    worker = AgentWorker(
        object(),
        [],
        [],
        object(),
        tool_permissions={"fs__write": "deny"},
    )
    seen = []
    worker.approval_required.connect(seen.append)
    assert worker._request_approval(ToolCall("c", "fs__write", "{}")) is False
    assert seen == []


def test_agent_worker_policy_allow_bypasses_approval(app):
    from app.worker import AgentWorker

    worker = AgentWorker(
        object(),
        [],
        [],
        object(),
        require_approval=True,
        tool_permissions={"fs__read": "allow"},
    )
    seen = []
    worker.approval_required.connect(seen.append)
    assert worker._request_approval(ToolCall("c", "fs__read", "{}")) is True
    assert seen == []


def test_agent_worker_policy_ask_overrides_auto_mode(app):
    from app.worker import AgentWorker

    worker = AgentWorker(
        object(),
        [],
        [],
        object(),
        require_approval=False,
        tool_permissions={"fs__read": "ask"},
    )
    seen = []
    worker.approval_required.connect(seen.append)
    call = ToolCall("c", "fs__read", "{}")
    result = []
    thread = threading.Thread(
        target=lambda: result.append(worker._request_approval(call))
    )
    thread.start()
    for _ in range(50):
        QTest.qWait(10)
        if seen:
            break
    assert seen == [call]
    worker.resolve_approval(True)
    thread.join(2)
    assert result == [True]


def test_agent_worker_approval_waits_for_resolution(app):
    from app.worker import AgentWorker

    worker = AgentWorker(object(), [], [], object(), require_approval=True)
    seen = []
    worker.approval_required.connect(seen.append)
    call = ToolCall("call", "fs__read", '{"path":"x"}')
    result = []
    thread = threading.Thread(
        target=lambda: result.append(worker._request_approval(call))
    )
    thread.start()
    for _ in range(50):
        QTest.qWait(10)
        if seen:
            break
    assert seen == [call]

    worker.resolve_approval(True)
    thread.join(2)
    assert result == [True]

    worker2 = AgentWorker(object(), [], [], object(), require_approval=True)
    call2 = ToolCall("call2", "fs__write", "{}")
    result2 = []
    thread2 = threading.Thread(
        target=lambda: result2.append(worker2._request_approval(call2))
    )
    thread2.start()
    QTest.qWait(50)
    worker2.cancel()
    thread2.join(2)
    assert result2 == [False]


def test_agent_worker_cancel_interrupts_pending_tool(app):
    from app.worker import AgentWorker

    class Executor:
        called = False

        def call_tool(self, name, arguments, *, timeout=120.0):
            raise AssertionError("not used")

        def cancel_pending(self):
            self.called = True

    executor = Executor()
    worker = AgentWorker(object(), [], [], executor, require_approval=True)
    worker.cancel()
    assert worker.cancelled
    assert executor.called


def test_main_window_mcp_toggle_and_reconnect(app, tmp_path, fake_workers, monkeypatch):
    monkeypatch.setattr(
        settings_panel_module,
        "load_mcp_servers",
        lambda: [{"name": "notes", "transport": "stdio"}],
    )
    settings = Settings(mcp_master_enabled=False)
    window = MainWindow(settings, ConversationStore(tmp_path))
    window.show()
    try:
        settings.mcp_master_enabled = True
        window.settings_panel.settings_applied.emit()
        startup = window._mcp_start_worker
        assert startup is not None and startup.start_requested
        startup.succeed()
        app.processEvents()
        assert window._mcp_ready
        assert "已连接" in window.settings_panel.mcp_status_labels["notes"].text()

        settings.mcp_master_enabled = False
        window.settings_panel.settings_applied.emit()
        assert startup.cancelled
        startup.finish()
        app.processEvents()
        assert startup.manager.closed
        assert window._mcp_manager is None
        assert window.settings_panel.mcp_status_labels["notes"].text() == "未启用"

        settings.mcp_master_enabled = True
        window.settings_panel.settings_applied.emit()
        restarted = window._mcp_start_worker
        assert restarted is not None
        restarted.succeed()
        app.processEvents()

        window.settings_panel.mcp_reconnect_requested.emit()
        assert restarted.cancelled
        restarted.finish()
        app.processEvents()
        replacement = window._mcp_start_worker
        assert replacement is not None and replacement is not restarted
    finally:
        window.close()
        worker = window._mcp_start_worker
        if worker is not None:
            worker.finish()
        window.deleteLater()


def test_main_window_hides_denied_tools_and_passes_tool_policies(
    app, tmp_path, fake_workers, monkeypatch
):
    monkeypatch.setattr(
        settings_panel_module,
        "load_mcp_servers",
        lambda: [{"name": "notes", "transport": "stdio"}],
    )
    settings = Settings(
        mcp_master_enabled=True,
        tool_approval="ask",
        tool_permissions={"notes__find": "deny"},
    )
    window = MainWindow(settings, ConversationStore(tmp_path))
    startup = window._mcp_start_worker
    try:
        startup.succeed()
        app.processEvents()
        assert "notes__find" in window.settings_panel.tool_policy_combos

        window.send_message("hello")
        worker = window.worker
        assert worker.tools == []
        assert worker.tool_permissions == {"notes__find": "deny"}
        worker.complete(stopped=True)
        app.processEvents()
    finally:
        window.close()
        startup.finish()
        app.processEvents()
        window.deleteLater()


def test_main_window_defers_mcp_reload_until_generation_finishes(
    app, tmp_path, fake_workers, monkeypatch
):
    monkeypatch.setattr(
        settings_panel_module,
        "load_mcp_servers",
        lambda: [{"name": "notes", "transport": "stdio"}],
    )
    window = MainWindow(
        Settings(mcp_master_enabled=True), ConversationStore(tmp_path)
    )
    startup = window._mcp_start_worker
    try:
        startup.succeed()
        app.processEvents()
        window.send_message("hello")
        worker = window.worker

        window.settings_panel.mcp_config_changed.emit()
        assert window._mcp_reload_on_idle
        assert not startup.cancelled

        worker.complete(stopped=True)
        app.processEvents()
        assert not window._mcp_reload_on_idle
        assert startup.cancelled
        startup.finish()
        app.processEvents()
        replacement = window._mcp_start_worker
        assert replacement is not None and replacement is not startup
    finally:
        window.close()
        worker = window._mcp_start_worker
        if worker is not None:
            worker.finish()
        window.deleteLater()


def test_main_window_tool_approval_policy(app, tmp_path, fake_workers, monkeypatch):
    seen_dialogs = []

    class FakeDialog:
        def __init__(self, call, server="", parent=None):
            self.call = call
            self.server = server
            self.approved = False
            seen_dialogs.append(self)

        def exec(self):
            return 0

    monkeypatch.setattr(main_window_module, "ToolApprovalDialog", FakeDialog)
    settings = Settings(mcp_master_enabled=False, tool_approval="ask")
    window = MainWindow(settings, ConversationStore(tmp_path))
    try:
        window.send_message("hello")
        worker = window.worker
        assert worker.require_approval
        call = ToolCall("c1", "fs__write", "{}")
        worker.approval_required.emit(call)
        assert worker.approvals == [False]
        assert seen_dialogs[-1].call is call
        worker.complete(stopped=True)
        app.processEvents()

        settings.tool_approval = "auto"
        window.send_message("again")
        worker = window.worker
        assert not worker.require_approval
        worker.complete(stopped=True)
        app.processEvents()
    finally:
        window.close()
        window.deleteLater()


def test_settings_panel_groups_tools_by_server(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *args, **kwargs: None)
    settings = Settings(tool_approval="ask")
    panel = SettingsPanel(settings, [], [])
    try:
        panel.set_available_tools(
            [
                MCPTool("notes__find", "notes", "find", "Find", {"type": "object"}),
                MCPTool("fs__read", "fs", "read", "Read", {"type": "object"}),
                MCPTool("notes__list", "notes", "list", "List", {"type": "object"}),
            ]
        )

        assert list(panel.tool_group_buttons) == ["fs", "notes"]
        assert "notes" in panel.tool_group_buttons["notes"].text()
        assert "2" in panel.tool_group_buttons["notes"].text()
        assert panel.tool_policy_combos["notes__find"].parent() is not None
        assert panel.tool_policy_combos["fs__read"].parent() is not None

        panel.tool_group_buttons["notes"].setChecked(False)
        assert panel.tool_group_boxes["notes"].isHidden()
        panel.tool_group_buttons["notes"].setChecked(True)
        assert not panel.tool_group_boxes["notes"].isHidden()
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_settings_panel_reasoning_mode_combo_updates_settings(app, monkeypatch):
    monkeypatch.setattr(settings_panel_module, "save_settings", lambda *args, **kwargs: None)
    settings = Settings(reasoning_mode="collapsed")
    panel = SettingsPanel(settings, [], [])
    try:
        combo = panel.reasoning_mode_combo
        assert combo.currentData() == "collapsed"
        combo.setCurrentIndex(combo.findData("hidden"))
        assert settings.reasoning_mode == "hidden"
    finally:
        panel.shutdown()
        panel.deleteLater()


def test_message_bubble_reasoning_modes(app):
    message = Message(role="assistant", content="answer", reasoning="thinking")

    hidden = MessageBubble(message, reasoning_mode="hidden")
    assert hidden.reasoning_toggle.isHidden()
    assert hidden.reasoning_box.isHidden()

    collapsed = MessageBubble(message, reasoning_mode="collapsed")
    assert not collapsed.reasoning_toggle.isHidden()
    assert collapsed.reasoning_box.isHidden()

    expanded = MessageBubble(message, reasoning_mode="expanded")
    assert not expanded.reasoning_toggle.isHidden()
    assert not expanded.reasoning_box.isHidden()


def test_chat_view_updates_reasoning_mode_for_existing_messages(app):
    view = ChatView()
    bubble = view.add_message(
        Message(role="assistant", content="answer", reasoning="thinking")
    )
    assert bubble is not None
    assert bubble.reasoning_box.isHidden()

    view.set_reasoning_mode("expanded")
    assert not bubble.reasoning_box.isHidden()

    view.set_reasoning_mode("hidden")
    assert bubble.reasoning_toggle.isHidden()
    assert bubble.reasoning_box.isHidden()


def test_streaming_reasoning_respects_collapsed_and_expanded(app):
    collapsed = MessageBubble(Message(role="assistant"))
    collapsed.start_streaming("collapsed")
    collapsed.append_reasoning("thinking")
    assert not collapsed.reasoning_toggle.isHidden()
    assert collapsed.reasoning_box.isHidden()

    expanded = MessageBubble(Message(role="assistant"))
    expanded.start_streaming("expanded")
    expanded.append_reasoning("thinking")
    assert not expanded.reasoning_box.isHidden()
