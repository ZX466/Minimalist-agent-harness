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


@dataclass
class Message:
    id: str = field(default_factory=new_message_id)
    role: str = "user"
    content: str = ""
    reasoning: str = ""
    model: str = ""
    created_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "content": self.content,
            "reasoning": self.reasoning,
            "model": self.model,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Message:
        return cls(
            id=str(data.get("id") or new_message_id()),
            role=str(data.get("role") or "user"),
            content=str(data.get("content") or ""),
            reasoning=str(data.get("reasoning") or ""),
            model=str(data.get("model") or ""),
            created_at=str(data.get("created_at") or now_iso()),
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
