"""应用路径、配置模型与首次运行的数据种子。"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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


def is_volcano_agent_plan_base_url(base_url: str) -> bool:
    """判断地址是否为火山引擎 Agent Plan 的内置模型兜底地址。"""
    value = (base_url or "").strip()
    if not value:
        return False
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return (
        host == "ark.cn-beijing.volces.com"
        and parsed.path.rstrip("/") == "/api/plan/v3"
    )


def build_model_choices(
    base_url: str,
    fetched_models: list[str],
    current_model: str = "",
    *,
    include_presets: bool = False,
) -> list[str]:
    """按地址生成模型候选；预设只作为火山 Agent Plan 拉取失败时的兜底。"""
    models = [str(name).strip() for name in fetched_models if str(name).strip()]
    if include_presets and is_volcano_agent_plan_base_url(base_url):
        models = [*MODEL_PRESETS, *models]
    choices = list(dict.fromkeys(models))
    current = (current_model or "").strip()
    if current and current not in choices:
        choices.insert(0, current)
    return choices


DEFAULT_SYSTEM_PROMPT = (
    "你是一个极简、可靠的智能助手。回答直接、准确，必要时才展开细节。"
)


def _as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def _as_float(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes", "on"):
            return True
        if normalized in ("false", "0", "no", "off", ""):
            return False
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    names = [_as_str(item).strip() for item in value if item is not None]
    return list(dict.fromkeys(name for name in names if name))


@dataclass
class Settings:
    """用户配置，全部持久化到 data/settings.json。"""

    # 接口
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    model: str = DEFAULT_MODEL
    models: list[str] = field(default_factory=list)

    # prompt 组装
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    use_system_prompt: bool = True
    workspace_dir: str = ""
    instruction_files: list[str] = field(default_factory=list)
    skill_files: list[str] = field(default_factory=list)

    # MCP
    mcp_master_enabled: bool = False
    tool_approval: str = "ask"
    tool_permissions: dict[str, str] = field(default_factory=dict)

    # 生成参数
    temperature: float = 0.7
    max_tokens: int = 0
    max_steps: int = 50
    reasoning_mode: str = "collapsed"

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
        data = dict(data)
        if "reasoning_mode" not in data:
            legacy = data.get("show_reasoning")
            if legacy is not None:
                data["reasoning_mode"] = "expanded" if legacy else "hidden"
        known = {item.name for item in fields(cls)}
        clean = {key: value for key, value in data.items() if key in known}
        return cls(**clean)

    @property
    def show_reasoning(self) -> bool:
        """兼容旧配置：是否显示思考过程。"""
        return self.reasoning_mode != "hidden"

    @show_reasoning.setter
    def show_reasoning(self, value: bool) -> None:
        self.reasoning_mode = "expanded" if value else "hidden"

    def clamp(self) -> None:
        self.base_url = _as_str(self.base_url, DEFAULT_BASE_URL)
        self.api_key = _as_str(self.api_key)
        self.model = _as_str(self.model, DEFAULT_MODEL)
        self.system_prompt = _as_str(self.system_prompt, DEFAULT_SYSTEM_PROMPT)
        self.use_system_prompt = _as_bool(self.use_system_prompt, True)
        self.workspace_dir = _as_str(self.workspace_dir).strip()
        self.instruction_files = _as_str_list(self.instruction_files)
        self.skill_files = _as_str_list(self.skill_files)
        self.models = _as_str_list(self.models)

        self.mcp_master_enabled = _as_bool(self.mcp_master_enabled, False)
        if self.tool_approval not in ("ask", "auto"):
            self.tool_approval = "ask"
        if not isinstance(self.tool_permissions, dict):
            self.tool_permissions = {}
        self.tool_permissions = {
            name: value
            for name, value in self.tool_permissions.items()
            if isinstance(name, str) and value in ("allow", "ask", "deny")
        }

        self.temperature = min(2.0, max(0.0, _as_float(self.temperature, 0.7)))
        self.max_tokens = max(0, _as_int(self.max_tokens, 0))
        self.max_steps = min(200, max(0, _as_int(self.max_steps, 50)))
        if self.reasoning_mode not in ("expanded", "collapsed", "hidden"):
            self.reasoning_mode = "collapsed"

        self.chat_width_percent = min(
            100, max(50, _as_int(self.chat_width_percent, 72))
        )
        self.composer_width_percent = min(
            100, max(40, _as_int(self.composer_width_percent, 70))
        )
        self.sync_widths = _as_bool(self.sync_widths, True)
        self.sidebar_visible = _as_bool(self.sidebar_visible, True)
        self.settings_visible = _as_bool(self.settings_visible, True)
        geometry: list[int] = []
        if isinstance(self.window_geometry, (list, tuple)) and len(
            self.window_geometry
        ) == 4:
            try:
                geometry = [int(value) for value in self.window_geometry]
            except (TypeError, ValueError, OverflowError):
                geometry = []
        self.window_geometry = geometry
        self.version = _as_str(self.version, APP_VERSION)


def ensure_data_dirs() -> None:
    for directory in (DATA_DIR, CONVERSATIONS_DIR, INSTRUCTIONS_DIR, SKILLS_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def _write_if_missing(path: Path, content: str) -> None:
    if not path.exists():
        path.write_text(content, encoding="utf-8")


def seed_defaults() -> None:
    """首次运行时只创建目录和空的 MCP 配置，不生成指令或技能内容。"""
    ensure_data_dirs()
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
    """读取 MCP 服务器配置。"""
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


def save_mcp_servers(
    servers: list[dict[str, Any]],
    path: Path = MCP_FILE,
) -> None:
    """原子写入 MCP 服务器配置。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    payload = json.dumps({"servers": servers}, ensure_ascii=False, indent=2)
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
