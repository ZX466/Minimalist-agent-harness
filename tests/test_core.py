import json
from pathlib import Path

import httpx
import pytest

from app import config
from app.config import Settings, load_settings, save_settings, seed_defaults
from app.llm import (
    ChatError,
    chat_completions_url,
    effective_temperature,
    extract_delta,
    fetch_models,
    models_url,
    parse_model_ids,
    parse_sse_line,
)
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
        models=["m", "m", " "],
        tool_approval="bogus",
    )
    settings.clamp()
    assert settings.temperature == 2.0
    assert settings.max_tokens == 0
    assert settings.chat_width_percent == 50
    assert settings.composer_width_percent == 100
    assert settings.models == ["m"]
    assert settings.tool_approval == "ask"

    settings.tool_approval = "auto"
    settings.clamp()
    assert settings.tool_approval == "auto"


def test_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "seed_defaults", lambda: None)
    path = tmp_path / "settings.json"
    settings = Settings(
        api_key="k",
        model="m",
        instruction_files=["a.md"],
        models=["m1", "m2"],
        tool_approval="auto",
    )
    save_settings(settings, path)
    loaded = load_settings(path)
    assert loaded.api_key == "k"
    assert loaded.model == "m"
    assert loaded.instruction_files == ["a.md"]
    assert loaded.models == ["m1", "m2"]
    assert loaded.tool_approval == "auto"


def test_load_settings_invalid(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "seed_defaults", lambda: None)
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_settings(path).model == config.DEFAULT_MODEL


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


def test_legacy_and_tool_messages_roundtrip(tmp_path):
    legacy = Message.from_dict(
        {"id": "legacy", "role": "assistant", "content": "old answer"}
    )
    assert (legacy.tool_calls, legacy.tool_call_id, legacy.name, legacy.is_error) == (
        [],
        "",
        "",
        False,
    )

    call = {
        "id": "call_0",
        "type": "function",
        "function": {"name": "notes__find", "arguments": "{"},
    }
    assistant = Message.from_dict(
        {
            "role": "assistant",
            "tool_calls": [
                call,
                None,
                {"id": "bad"},
                {
                    "id": "wrong_args",
                    "type": "function",
                    "function": {"name": "find", "arguments": {}},
                },
            ],
        }
    )
    assert assistant.tool_calls == [call]

    tool = Message(
        role="tool",
        content="bad JSON",
        tool_call_id="call_0",
        name="notes__find",
        is_error=True,
    )
    conversation = Conversation(messages=[legacy, assistant, tool])
    store = ConversationStore(tmp_path)
    store.save(conversation)
    saved = store.load(conversation.id)
    assert saved is not None
    assert saved.messages == conversation.messages
    assert (
        Message.from_dict(
            {"tool_calls": {}, "tool_call_id": 9, "is_error": "false"}
        ).to_dict()["is_error"]
        is False
    )


def test_build_chat_messages_keeps_tool_transcript_and_filters_empty_messages(tmp_path):
    call = {
        "id": "a",
        "type": "function",
        "function": {"name": "notes__find", "arguments": "{}"},
    }
    messages = build_chat_messages(
        Settings(system_prompt="System"),
        [
            Message(role="user", content="  "),
            Message(role="user", content="Find it"),
            Message(role="assistant", reasoning="private thought"),
            Message(role="assistant", tool_calls=[call]),
            Message(role="tool", content="discard", tool_call_id=" "),
            Message(
                role="tool",
                content="",
                tool_call_id="a",
                name="notes__find",
                is_error=True,
            ),
            Message(role="assistant", content="Done"),
            Message(role="tool", content="other result", tool_call_id="b"),
        ],
        tmp_path,
        tmp_path,
    )

    assert messages == [
        {"role": "system", "content": "System"},
        {"role": "user", "content": "Find it"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "content": "", "tool_call_id": "a", "name": "notes__find"},
        {"role": "assistant", "content": "Done"},
        {"role": "tool", "content": "other result", "tool_call_id": "b"},
    ]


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


def test_effective_temperature_lock():
    assert effective_temperature("Kimi-K3.1-Pro", 0.3) == 1.0
    assert effective_temperature("kimi-k3.1-pro", 0.0) == 1.0
    assert effective_temperature("DeepSeek-V4.1-Flash", 0.3) == 0.3


def test_models_url():
    assert (
        models_url("https://api.deepseek.com/v1")
        == "https://api.deepseek.com/v1/models"
    )
    assert models_url("https://x/v1/") == "https://x/v1/models"
    assert models_url("https://x/v1/models") == "https://x/v1/models"
    with pytest.raises(ChatError):
        models_url("   ")


def test_parse_model_ids():
    assert parse_model_ids({"data": [{"id": "a"}, {"id": "b"}, {"id": "a"}]}) == ["a", "b"]
    assert parse_model_ids({"models": [{"name": "x"}, "y"]}) == ["x", "y"]
    assert parse_model_ids([{"model": "z"}]) == ["z"]
    assert parse_model_ids({"data": []}) == []


def test_fetch_models():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models")
        assert request.headers["authorization"] == "Bearer k"
        return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})

    models = fetch_models(
        "https://example.com/v1",
        "k",
        transport=httpx.MockTransport(handler),
    )
    assert models == ["m1", "m2"]


def test_fetch_models_http_error():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(404, json={"error": "nope"})
    )
    with pytest.raises(ChatError) as excinfo:
        fetch_models("https://example.com/v1", "", transport=transport)
    assert "404" in str(excinfo.value)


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
