"""把系统提示词、指令文件、技能文件组装成 system message。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import Settings
from .models import Message


def _safe_text(directory: Path, name: str) -> str:
    """只允许读取目录内的普通文件，防止 ../ 逃逸。"""
    try:
        directory = directory.resolve()
        candidate = (directory / name).resolve()
    except OSError:
        return ""
    if candidate.parent != directory or not candidate.is_file():
        return ""
    try:
        return candidate.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def build_system_prompt(
    settings: Settings,
    instructions_dir: Path,
    skills_dir: Path,
) -> str:
    parts: list[str] = []
    if settings.use_system_prompt and settings.system_prompt.strip():
        parts.append(settings.system_prompt.strip())
    for name in settings.instruction_files:
        text = _safe_text(instructions_dir, name)
        if text:
            parts.append(f"## 指令：{Path(name).stem}\n\n{text}")
    for name in settings.skill_files:
        text = _safe_text(skills_dir, name)
        if text:
            parts.append(f"## 技能：{Path(name).stem}\n\n{text}")
    return "\n\n".join(parts)


def build_chat_messages(
    settings: Settings,
    history: list[Message],
    instructions_dir: Path,
    skills_dir: Path,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    system_prompt = build_system_prompt(settings, instructions_dir, skills_dir)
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
