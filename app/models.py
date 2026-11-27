"""会话与消息数据模型（不依赖 Qt，便于单测）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_message_id() -> str:
    return uuid.uuid4().hex[:12]


def new_conversation_id() -> str:
    return uuid.uuid4().hex


def derive_title(text: str, limit: int = 24) -> str:
    title = " ".join(text.strip().split())
    if not title:
        return "未命名会话"
    return title if len(title) <= limit else title[:limit] + "…"


def _parse_tool_calls(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    calls = []
    for call in raw:
        if not isinstance(call, dict) or call.get("type") != "function":
            continue
        call_id = call.get("id")
        function = call.get("function")
        if (
            not isinstance(call_id, str)
            or not call_id.strip()
            or not isinstance(function, dict)
        ):
            continue
        name = function.get("name")
        if (
            isinstance(name, str)
            and name.strip()
            and isinstance(function.get("arguments"), str)
        ):
            calls.append(call)
    return calls


@dataclass
class Message:
    id: str = field(default_factory=new_message_id)
    role: str = "user"
    content: str = ""
    reasoning: str = ""
    model: str = ""
    created_at: str = field(default_factory=now_iso)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_call_id: str = ""
    name: str = ""
    is_error: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "content": self.content,
            "reasoning": self.reasoning,
            "model": self.model,
            "created_at": self.created_at,
            "tool_calls": self.tool_calls,
            "tool_call_id": self.tool_call_id,
            "name": self.name,
            "is_error": self.is_error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Message:
        call_id = data.get("tool_call_id")
        name = data.get("name")
        return cls(
            id=str(data.get("id") or new_message_id()),
            role=str(data.get("role") or "user"),
            content=str(data.get("content") or ""),
            reasoning=str(data.get("reasoning") or ""),
            model=str(data.get("model") or ""),
            created_at=str(data.get("created_at") or now_iso()),
            tool_calls=_parse_tool_calls(data.get("tool_calls")),
            tool_call_id=call_id if isinstance(call_id, str) else "",
            name=name if isinstance(name, str) else "",
            is_error=data.get("is_error") is True,
        )


@dataclass
class Conversation:
    id: str = field(default_factory=new_conversation_id)
    title: str = "新会话"
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    messages: list[Message] = field(default_factory=list)

    def touch(self) -> None:
        self.updated_at = now_iso()

    def add_user_message(self, content: str, model: str = "") -> Message:
        message = Message(role="user", content=content, model=model)
        self.messages.append(message)
        if len(self.messages) == 1:
            self.title = derive_title(content)
        self.touch()
        return message

    def add_assistant_message(self, model: str = "") -> Message:
        message = Message(role="assistant", content="", model=model)
        self.messages.append(message)
        self.touch()
        return message

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "messages": [message.to_dict() for message in self.messages],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Conversation:
        raw_messages = data.get("messages") or []
        messages = [
            Message.from_dict(item) for item in raw_messages if isinstance(item, dict)
        ]
        return cls(
            id=str(data.get("id") or new_conversation_id()),
            title=str(data.get("title") or "未命名会话"),
            created_at=str(data.get("created_at") or now_iso()),
            updated_at=str(data.get("updated_at") or now_iso()),
            messages=messages,
        )
