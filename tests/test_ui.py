import pytest
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app.ui.main_window as main_window_module
from app.config import Settings
from app.models import Conversation, Message
from app.storage import ConversationStore
from app.ui.chat_view import ChatView
from app.ui.composer import Composer
from app.ui.main_window import MainWindow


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
