"""Sessions stored as JSON under ~/.harness/sessions/<id>.json."""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import home_dir


def sessions_dir() -> Path:
    d = home_dir() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Session:
    id: str
    model: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    usage: dict[str, int] = field(default_factory=dict)
    todos: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def new(cls, model: str) -> "Session":
        return cls(id=time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6], model=model)

    @classmethod
    def load(cls, sid: str) -> "Session":
        p = sessions_dir() / f"{sid}.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        return cls(
            id=data.get("id", sid),
            model=data.get("model", ""),
            messages=data.get("messages", []),
            created=data.get("created", time.time()),
            updated=data.get("updated", time.time()),
            usage=data.get("usage", {}),
            todos=data.get("todos", []),
        )

    @classmethod
    def latest(cls) -> "Session | None":
        files = sorted(sessions_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            return None
        return cls.load(files[0].stem)

    def save(self) -> None:
        self.updated = time.time()
        p = sessions_dir() / f"{self.id}.json"
        p.write_text(
            json.dumps(
                {
                    "id": self.id,
                    "model": self.model,
                    "messages": self.messages,
                    "created": self.created,
                    "updated": self.updated,
                    "usage": self.usage,
                    "todos": self.todos,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def add_usage(self, usage: dict[str, Any] | None) -> None:
        if not usage:
            return
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if isinstance(usage.get(key), int):
                self.usage[key] = self.usage.get(key, 0) + usage[key]

    def list_sessions(self, limit: int = 20) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for p in sorted(sessions_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            first_user = next(
                (m.get("content", "")[:80] for m in data.get("messages", []) if m.get("role") == "user"),
                "",
            )
            out.append({"id": p.stem, "model": data.get("model", ""), "first": str(first_user)})
        return out
