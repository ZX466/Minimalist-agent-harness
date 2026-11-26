import json
from pathlib import Path

from app import config
from app.config import Settings, load_settings, save_settings, seed_defaults
from app.llm import chat_completions_url, extract_delta, parse_sse_line
from app.models import Conversation, Message, derive_title
from app.prompt import build_chat_messages
from app.storage import ConversationStore


def test_derive_title():
    assert derive_title("  你好   世界 ") == "你好 世界"
    assert derive_title("") == "未命名会话"
    assert derive_title("字" * 30).endswith("…")
    assert len(derive_title("字" * 30)) == 25


def test_settings_clamp():
    settings = Settings(
        temperature=3.5,
        max_tokens=-5,
        chat_width_percent=10,
        composer_width_percent=200,
    )
    settings.clamp()
    assert settings.temperature == 2.0
    assert settings.max_tokens == 0
    assert settings.chat_width_percent == 50
    assert settings.composer_width_percent == 100


def test_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "seed_defaults", lambda: None)
    path = tmp_path / "settings.json"
    settings = Settings(api_key="k", model="m", instruction_files=["a.md"])
    save_settings(settings, path)
    loaded = load_settings(path)
    assert loaded.api_key == "k"
    assert loaded.model == "m"
    assert loaded.instruction_files == ["a.md"]


def test_load_settings_invalid(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "seed_defaults", lambda: None)
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_settings(path).model == "deepseek-chat"


def test_seed_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "CONVERSATIONS_DIR", tmp_path / "conversations")
    monkeypatch.setattr(config, "INSTRUCTIONS_DIR", tmp_path / "instructions")
    monkeypatch.setattr(config, "SKILLS_DIR", tmp_path / "skills")
    monkeypatch.setattr(config, "MCP_FILE", tmp_path / "mcp.json")
    seed_defaults()
    assert (tmp_path / "instructions" / "pi.md").is_file()
    assert (tmp_path / "skills" / "find-skills.md").is_file()
    assert json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8")) == {"servers": []}


def test_conversation_title_and_roundtrip():
    conversation = Conversation()
    conversation.add_user_message("你好世界")
    assert conversation.title == "你好世界"
    restored = Conversation.from_dict(conversation.to_dict())
    assert restored.id == conversation.id
    assert restored.messages[0].content == "你好世界"


def test_store_roundtrip(tmp_path):
    store = ConversationStore(tmp_path)
    conversation = Conversation()
    conversation.add_user_message("hi")
    store.save(conversation)

    loaded = store.load(conversation.id)
    assert loaded is not None
    assert loaded.title == conversation.title
    assert [item.id for item in store.list_summaries()] == [conversation.id]

    store.delete(conversation.id)
    assert store.load(conversation.id) is None
    assert store.list_summaries() == []


def test_build_chat_messages(tmp_path):
    instructions = tmp_path / "instructions"
    skills = tmp_path / "skills"
    instructions.mkdir()
    skills.mkdir()
    (instructions / "pi.md").write_text("使用中文", encoding="utf-8")
    (skills / "s.md").write_text("技能内容", encoding="utf-8")
    settings = Settings(
        system_prompt="系统提示",
        instruction_files=["pi.md"],
        skill_files=["s.md", "../secret.md"],
    )
    messages = build_chat_messages(
        settings,
        [Message(role="user", content="hi")],
        instructions,
        skills,
    )
    assert messages[0]["role"] == "system"
    assert "系统提示" in messages[0]["content"]
    assert "使用中文" in messages[0]["content"]
    assert "技能内容" in messages[0]["content"]
    assert "secret" not in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "hi"}


def test_system_prompt_can_be_disabled():
    settings = Settings(use_system_prompt=False, system_prompt="x")
    assert build_chat_messages(settings, [], Path("."), Path(".")) == []


def test_chat_completions_url():
    assert (
        chat_completions_url("https://api.deepseek.com/v1")
        == "https://api.deepseek.com/v1/chat/completions"
    )
    assert (
        chat_completions_url("https://api.deepseek.com/v1/chat/completions")
        == "https://api.deepseek.com/v1/chat/completions"
    )


def test_parse_sse_line():
    assert parse_sse_line('data: {"a": 1}') == {"a": 1}
    assert parse_sse_line("data: [DONE]") is None
    assert parse_sse_line(": keep-alive") is None
    assert parse_sse_line("event: message") is None


def test_extract_delta():
    content, reasoning = extract_delta(
        {"choices": [{"delta": {"content": "hi", "reasoning_content": "think"}}]}
    )
    assert (content, reasoning) == ("hi", "think")
    assert extract_delta({}) == ("", "")
