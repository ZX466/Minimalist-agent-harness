"""应用路径、配置模型与首次运行的数据种子。"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CONVERSATIONS_DIR = DATA_DIR / "conversations"
INSTRUCTIONS_DIR = DATA_DIR / "instructions"
SKILLS_DIR = DATA_DIR / "skills"
MCP_FILE = DATA_DIR / "mcp.json"
SETTINGS_FILE = DATA_DIR / "settings.json"

APP_NAME = "极简 Agent"
APP_VERSION = "0.1.0"

DEFAULT_BASE_URL = "https://ark.cn-beijing.volces.com/api/plan/v3"
DEFAULT_MODEL = "DeepSeek-V4.1-Flash"
MODEL_PRESETS = [
    "Doubao-Seed-2.1-pro",
    "Doubao-Seed-2.1-lite",
    "Doubao-Seed-2.0-mini",
    "Doubao-Seed-Evolving",
    "GLM-5.4",
    "Kimi-K3.1-Pro",
    "Kimi-K2.8-Preview",
    "DeepSeek-V4.1-Flash",
    "DeepSeek-V4.1-Flash-Economy",
]


@dataclass
class Settings:
    """用户配置，全部持久化到 data/settings.json。"""

    # 接口
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    model: str = DEFAULT_MODEL
    models: list[str] = field(default_factory=list)

    # prompt 组装
    system_prompt: str = "你是一个极简、可靠的智能助手。回答直接、准确，必要时才展开细节。"
    use_system_prompt: bool = True
    instruction_files: list[str] = field(default_factory=list)
    skill_files: list[str] = field(default_factory=list)

    # MCP
    mcp_master_enabled: bool = False
    tool_approval: str = "ask"

    # 生成参数
    temperature: float = 0.7
    max_tokens: int = 0
    show_reasoning: bool = True

    # 布局
    chat_width_percent: int = 72
    composer_width_percent: int = 70
    sync_widths: bool = True
    sidebar_visible: bool = True
    settings_visible: bool = True
    window_geometry: list[int] = field(default_factory=list)

    version: str = APP_VERSION

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Settings:
        known = {item.name for item in fields(cls)}
        clean = {key: value for key, value in data.items() if key in known}
        return cls(**clean)

    def clamp(self) -> None:
        self.temperature = min(2.0, max(0.0, float(self.temperature)))
        self.max_tokens = max(0, int(self.max_tokens))
        if self.tool_approval not in ("ask", "auto"):
            self.tool_approval = "ask"
        self.chat_width_percent = min(100, max(50, int(self.chat_width_percent)))
        self.composer_width_percent = min(100, max(40, int(self.composer_width_percent)))
        self.instruction_files = [str(name) for name in self.instruction_files]
        self.skill_files = [str(name) for name in self.skill_files]
        if not isinstance(self.models, list):
            self.models = []
        self.models = list(
            dict.fromkeys(
                str(name).strip() for name in self.models if str(name).strip()
            )
        )


def ensure_data_dirs() -> None:
    for directory in (DATA_DIR, CONVERSATIONS_DIR, INSTRUCTIONS_DIR, SKILLS_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def _write_if_missing(path: Path, content: str) -> None:
    if not path.exists():
        path.write_text(content, encoding="utf-8")


def seed_defaults() -> None:
    """首次运行时生成示例指令、技能与 MCP 配置模板。"""
    ensure_data_dirs()
    _write_if_missing(
        INSTRUCTIONS_DIR / "pi.md",
        "# 工作方式\n\n"
        "- 使用简体中文回答。\n"
        "- 先给结论，再给必要说明。\n"
        "- 不确定时明确说明，不编造。\n",
    )
    _write_if_missing(
        SKILLS_DIR / "find-skills.md",
        "---\n"
        "name: find-skills\n"
        "description: 动手前先检索已有技能，命中则按技能步骤执行。\n"
        "---\n\n"
        "# find-skills\n\n"
        "在开始实现前，先检查技能目录中是否有匹配的说明；命中时优先遵循技能内容。\n",
    )
    _write_if_missing(
        SKILLS_DIR / "orchestration.md",
        "---\n"
        "name: orchestration\n"
        "description: 任务可拆分时，先列计划再分步执行。\n"
        "---\n\n"
        "# orchestration\n\n"
        "面对多步骤任务时，先给出简短计划，再逐项完成并汇报结果。\n",
    )
    _write_if_missing(MCP_FILE, '{\n  "servers": []\n}\n')


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    seed_defaults()
    if not path.exists():
        settings = Settings()
        save_settings(settings, path)
        return settings
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    settings = Settings.from_dict(raw)
    settings.clamp()
    return settings


def save_settings(settings: Settings, path: Path = SETTINGS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    payload = json.dumps(asdict(settings), ensure_ascii=False, indent=2)
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def load_mcp_servers(path: Path = MCP_FILE) -> list[dict[str, Any]]:
    """读取 MCP 配置；第一阶段只做展示与本地校验。"""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    servers = raw.get("servers") if isinstance(raw, dict) else None
    if not isinstance(servers, list):
        return []
    return [item for item in servers if isinstance(item, dict)]
