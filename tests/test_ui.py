import pytest
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

import app.ui.main_window as main_window_module
import app.ui.settings_panel as settings_panel_module
from app.config import Settings
from app.models import Conversation, Message
from app.storage import ConversationStore
from app.ui.chat_view import ChatView
from app.ui.composer import Composer
from app.ui.main_window import MainWindow
from app.ui.settings_panel import SettingsPanel, soft_wrap


class FakeWorker(QObject):
    delta = Signal(str)
    reasoning = Signal(str)
    completed = Signal(str)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, client, messages, *, temperature, max_tokens, parent=None) -> None:
        super().__init__(parent)
        self._cancelled = False

    def start(self) -> None:
        QTimer.singleShot(10, self._emit)

    def _emit(self) -> None:
        self.reasoning.emit("思考中")
        self.delta.emit("你好")
        self.delta.emit("，世界")
        self.completed.emit("你好，世界")
        self.finished.emit()

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled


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


def test_send_message_streams_to_disk(app, tmp_path, monkeypatch):
    monkeypatch.setattr(main_window_module, "StreamWorker", FakeWorker)
    monkeypatch.setattr("app.ui.main_window.save_settings", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.ui.settings_panel.save_settings", lambda *args, **kwargs: None)

    store = ConversationStore(tmp_path)
    window = MainWindow(Settings(model="model-a"), store)
    try:
        window.send_message("hi")
        assert window.generating is True
        QTest.qWait(200)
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
    monkeypatch.setattr("app.ui.main_window.save_settings", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.ui.settings_panel.save_settings", lambda *args, **kwargs: None)
    store = ConversationStore(tmp_path)
    conversation = Conversation()
    conversation.add_user_message("你好")
    store.save(conversation)

    window = MainWindow(Settings(model="model-a"), store)
    try:
        window._refresh_sidebar()
        assert window.sidebar.list_widget.count() == 1
        window.open_conversation(conversation.id)
        assert window.conversation is not None
        assert window.conversation.id == conversation.id
        assert window.chat_view.stack.currentIndex() == 1
        window.new_conversation()
        assert window.conversation is None
        assert window.chat_view.stack.currentIndex() == 0
    finally:
        window.close()
