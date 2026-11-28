import json
from pathlib import Path

import httpx
import pytest

from app import config
from app.config import (
    Settings,
    load_mcp_servers,
    load_settings,
    save_mcp_servers,
    save_settings,
    seed_defaults,
)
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
        max_steps=500,
        chat_width_percent=10,
        composer_width_percent=200,
        models=["m", "m", " "],
        tool_approval="bogus",
        tool_permissions={"notes__find": "allow", "notes__write": "bogus", 3: "deny"},
        workspace_dir="  E:/workspace  ",
    )
    settings.clamp()
    assert settings.temperature == 2.0
    assert settings.max_tokens == 0
    assert settings.max_steps == 200
    assert settings.chat_width_percent == 50
    assert settings.composer_width_percent == 100
    assert settings.models == ["m"]
    assert settings.tool_approval == "ask"
    assert settings.tool_permissions == {"notes__find": "allow"}
    assert settings.workspace_dir == "E:/workspace"

    settings.tool_approval = "auto"
    settings.clamp()
    assert settings.tool_approval == "auto"

    settings.max_steps = -3
    settings.clamp()
    assert settings.max_steps == 0


def test_volcano_agent_plan_url_detection():
    assert config.is_volcano_agent_plan_base_url(config.DEFAULT_BASE_URL)
    assert config.is_volcano_agent_plan_base_url(config.DEFAULT_BASE_URL + "/")
    assert not config.is_volcano_agent_plan_base_url("https://example.com/v1")
    assert not config.is_volcano_agent_plan_base_url(
        "https://ark.cn-beijing.volces.com/api/v3"
    )
    assert not config.is_volcano_agent_plan_base_url("")


def test_model_choices_only_use_presets_for_volcano():
    assert config.build_model_choices(
        "https://example.com/v1",
        ["模型A"],
        include_presets=True,
    ) == ["模型A"]
    assert "Doubao-Seed-2.1-pro" in config.build_model_choices(
        config.DEFAULT_BASE_URL,
        [],
        "自定义模型",
        include_presets=True,
    )
    choices = config.build_model_choices(
        config.DEFAULT_BASE_URL,
        ["模型A"],
        include_presets=True,
    )
    assert choices[: len(config.MODEL_PRESETS)] == config.MODEL_PRESETS
    assert choices[-1] == "模型A"


def test_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "seed_defaults", lambda: None)
    path = tmp_path / "settings.json"
    settings = Settings(
        api_key="k",
        model="m",
        instruction_files=["a.md"],
        models=["m1", "m2"],
        tool_approval="auto",
        tool_permissions={"notes__find": "ask"},
        max_steps=20,
        workspace_dir="E:/workspace",
    )
    save_settings(settings, path)
    loaded = load_settings(path)
    assert loaded.api_key == "k"
    assert loaded.model == "m"
    assert loaded.instruction_files == ["a.md"]
    assert loaded.models == ["m1", "m2"]
    assert loaded.tool_approval == "auto"
    assert loaded.tool_permissions == {"notes__find": "ask"}
    assert loaded.max_steps == 20
    assert loaded.workspace_dir == "E:/workspace"


def test_load_settings_invalid(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "seed_defaults", lambda: None)
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_settings(path).model == config.DEFAULT_MODEL


def test_load_settings_sanitizes_malformed_values(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "seed_defaults", lambda: None)
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "base_url": None,
                "api_key": 123,
                "model": None,
                "system_prompt": None,
                "instruction_files": "a.md",
                "skill_files": None,
                "models": "m1",
                "temperature": "hot",
                "max_tokens": None,
                "max_steps": "many",
                "chat_width_percent": "wide",
                "composer_width_percent": None,
                "use_system_prompt": "false",
                "window_geometry": ["x", 1, 2, 3],
                "tool_permissions": {
                    "notes__find": "allow",
                    "notes__write": "bogus",
                },
                "mcp_master_enabled": "false",
            }
        ),
        encoding="utf-8",
    )

    loaded = load_settings(path)
    assert loaded.base_url == config.DEFAULT_BASE_URL
    assert loaded.api_key == "123"
    assert loaded.model == config.DEFAULT_MODEL
    assert loaded.system_prompt == Settings().system_prompt
    assert loaded.instruction_files == []
    assert loaded.skill_files == []
    assert loaded.models == []
    assert loaded.temperature == pytest.approx(0.7)
    assert loaded.max_tokens == 0
    assert loaded.max_steps == 50
    assert loaded.chat_width_percent == 72
    assert loaded.composer_width_percent == 70
    assert loaded.use_system_prompt is False
    assert loaded.window_geometry == []
    assert loaded.tool_permissions == {"notes__find": "allow"}
    assert loaded.mcp_master_enabled is False


def test_seed_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "CONVERSATIONS_DIR", tmp_path / "conversations")
    monkeypatch.setattr(config, "INSTRUCTIONS_DIR", tmp_path / "instructions")
    monkeypatch.setattr(config, "SKILLS_DIR", tmp_path / "skills")
    monkeypatch.setattr(config, "MCP_FILE", tmp_path / "mcp.json")
    seed_defaults()
    assert (tmp_path / "instructions").is_dir()
    assert (tmp_path / "skills").is_dir()
    assert list((tmp_path / "instructions").iterdir()) == []
    assert list((tmp_path / "skills").iterdir()) == []
    assert json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8")) == {"servers": []}


def test_save_mcp_servers_roundtrip_is_atomic(tmp_path):
    path = tmp_path / "mcp.json"
    servers = [
        {"name": "fs", "transport": "stdio", "command": "npx", "args": ["-y"]},
        {"name": "web", "transport": "http", "url": "https://example.com/mcp"},
    ]
    save_mcp_servers(servers, path)

    assert load_mcp_servers(path) == servers
    assert not path.with_suffix(".json.tmp").exists()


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
        workspace_dir=str(tmp_path),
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
    assert str(tmp_path) in messages[0]["content"]
    content = messages[0]["content"]
    assert (
        content.index("系统提示")
        < content.index(str(tmp_path))
        < content.index("使用中文")
        < content.index("技能内容")
    )
    assert "secret" not in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "hi"}


def test_build_chat_messages_loads_skill_directories(tmp_path):
    skills = tmp_path / "skills"
    skill = skills / "figma"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("Figma 工作流", encoding="utf-8")
    settings = Settings(skill_files=["figma/SKILL.md"])

    messages = build_chat_messages(settings, [], tmp_path, skills)

    assert "## 技能：figma" in messages[0]["content"]
    assert "Figma 工作流" in messages[0]["content"]


def test_system_prompt_can_be_disabled():
    settings = Settings(use_system_prompt=False, system_prompt="x")
    assert build_chat_messages(settings, [], Path("."), Path(".")) == []


def test_workspace_is_included_when_custom_prompt_is_disabled():
    settings = Settings(use_system_prompt=False, workspace_dir="E:/workspace")
    messages = build_chat_messages(settings, [], Path("."), Path("."))
    assert messages == [
        {
            "role": "system",
            "content": "当前工作文件夹：E:/workspace\n处理文件相关任务时，以此目录作为默认路径基准。",
        }
    ]


def test_build_chat_messages_declares_tool_availability():
    settings = Settings(use_system_prompt=False)
    without_tools = build_chat_messages(
        settings, [], Path("."), Path("."), tools_available=False
    )
    assert without_tools[0]["role"] == "system"
    assert "当前没有可用的工具" in without_tools[0]["content"]
    assert "DSML" in without_tools[0]["content"]
    assert "Bash" in without_tools[0]["content"]

    with_tools = build_chat_messages(
        settings, [], Path("."), Path("."), tools_available=True
    )
    assert "只能使用本轮接口提供的工具" in with_tools[0]["content"]
    assert "当前没有可用的工具" not in with_tools[0]["content"]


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


def test_settings_reasoning_mode_defaults_and_migrates():
    assert Settings().reasoning_mode == "collapsed"
    assert Settings.from_dict({"show_reasoning": True}).reasoning_mode == "expanded"
    assert Settings.from_dict({"show_reasoning": False}).reasoning_mode == "hidden"

    settings = Settings(reasoning_mode="bogus")
    settings.clamp()
    assert settings.reasoning_mode == "collapsed"
