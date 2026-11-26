"""会话持久化：每个会话一个 JSON 文件，写入使用临时文件 + 原子替换。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import CONVERSATIONS_DIR
from .models import Conversation


@dataclass
class ConversationSummary:
    id: str
    title: str
    updated_at: str

    @property
    def date_label(self) -> str:
        try:
            return datetime.fromisoformat(self.updated_at).strftime("%m-%d")
        except ValueError:
            return ""


class ConversationStore:
    def __init__(self, root: Path = CONVERSATIONS_DIR) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, conversation_id: str) -> Path:
        return self.root / f"{conversation_id}.json"

    def list_summaries(self) -> list[ConversationSummary]:
        summaries: list[ConversationSummary] = []
        for path in self.root.glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            conversation = Conversation.from_dict(raw)
            summaries.append(
                ConversationSummary(
                    id=conversation.id,
                    title=conversation.title,
                    updated_at=conversation.updated_at,
                )
            )
        summaries.sort(key=lambda item: item.updated_at, reverse=True)
        return summaries

    def load(self, conversation_id: str) -> Conversation | None:
        path = self.path_for(conversation_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        return Conversation.from_dict(raw)

    def save(self, conversation: Conversation) -> None:
        path = self.path_for(conversation.id)
        tmp = path.with_suffix(".json.tmp")
        payload = json.dumps(conversation.to_dict(), ensure_ascii=False, indent=2)
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)

    def delete(self, conversation_id: str) -> None:
        path = self.path_for(conversation_id)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
