"""把系统提示词、指令文件、技能文件组装成 system message。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import Settings
from .models import Message

_NO_TOOLS_NOTICE = (
    "当前没有可用的工具，不能调用 Bash、终端、文件或任何外部工具，"
    "也不能查看工作文件夹或假装执行命令。如果任务需要文件内容，"
    "请说明无法访问并请用户提供；直接基于现有信息回答，"
    "不要输出工具调用语法（如 DSML/XML 标记）。"
)
_TOOLS_NOTICE = (
    "只能使用本轮接口提供的工具。不要编造或调用未提供的工具，"
    "也不要输出原始工具调用语法（如 DSML/XML 标记）。"
)


def _safe_text(directory: Path, name: str) -> str:
    """只允许读取目录内的普通文件，防止 ../ 或符号链接逃逸。"""
    try:
        root = directory.resolve()
        candidate = (root / name).resolve()
    except (OSError, ValueError):
        return ""
    if (
        candidate == root
        or not candidate.is_relative_to(root)
        or not candidate.is_file()
    ):
        return ""
    try:
        return candidate.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _prompt_label(name: str) -> str:
    """技能目录使用文件夹名展示，普通文件使用去掉后缀的文件名。"""
    path = Path(name)
    if path.name.lower() == "skill.md" and path.parent.name:
        return path.parent.name
    return path.stem or path.name


def build_system_prompt(
    settings: Settings,
    instructions_dir: Path,
    skills_dir: Path,
    *,
    tools_available: bool | None = None,
) -> str:
    parts: list[str] = []
    if settings.use_system_prompt and settings.system_prompt.strip():
        parts.append(settings.system_prompt.strip())
    workspace = settings.workspace_dir.strip()
    if workspace:
        parts.append(
            f"当前工作文件夹：{workspace}\n处理文件相关任务时，以此目录作为默认路径基准。"
        )
    for name in settings.instruction_files:
        text = _safe_text(instructions_dir, name)
        if text:
            parts.append(f"## 指令：{_prompt_label(name)}\n\n{text}")
    for name in settings.skill_files:
        text = _safe_text(skills_dir, name)
        if text:
            parts.append(f"## 技能：{_prompt_label(name)}\n\n{text}")
    # 工具可用性是运行时事实，放在最后，避免被指令或技能文件覆盖。
    if tools_available is False:
        parts.append(_NO_TOOLS_NOTICE)
    elif tools_available:
        parts.append(_TOOLS_NOTICE)
    return "\n\n".join(parts)


def build_chat_messages(
    settings: Settings,
    history: list[Message],
    instructions_dir: Path,
    skills_dir: Path,
    *,
    tools_available: bool | None = None,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    system_prompt = build_system_prompt(
        settings,
        instructions_dir,
        skills_dir,
        tools_available=tools_available,
    )
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    for message in history:
        payload: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.role == "tool":
            if not message.tool_call_id.strip():
                continue
            payload["tool_call_id"] = message.tool_call_id
            if message.name.strip():
                payload["name"] = message.name
        elif message.role == "assistant" and message.tool_calls:
            payload["tool_calls"] = message.tool_calls
        elif message.role not in ("user", "assistant") or not message.content.strip():
            continue
        messages.append(payload)
    return messages
