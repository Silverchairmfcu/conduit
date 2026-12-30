"""Configuration: ~/.harness/config.json, overridden by environment.

Environment variables: HARNESS_BASE_URL, HARNESS_API_KEY, HARNESS_MODEL;
HARNESS_EMBED_MODEL / HARNESS_EMBED_BASE_URL for the optional rag embeddings.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-5"


def home_dir() -> Path:
    return Path(os.environ.get("HARNESS_HOME") or (Path.home() / ".harness"))


def config_path() -> Path:
    return home_dir() / "config.json"


@dataclass
class Config:
    base_url: str
    api_key: str
    model: str
    max_turns: int = 40
    max_context_chars: int = 400_000
    max_output_chars: int = 30_000
    rag_embed_model: str = ""
    rag_embed_base_url: str = ""

    @classmethod
    def load(cls, model_override: str | None = None, base_override: str | None = None) -> "Config":
        data: dict = {}
        p = config_path()
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        base = (
            base_override
            or os.environ.get("HARNESS_BASE_URL")
            or data.get("base_url")
            or DEFAULT_BASE_URL
        )
        key = (
            os.environ.get("HARNESS_API_KEY")
            or data.get("api_key")
            or os.environ.get("OPENAI_API_KEY")
            or ""
        )
        model = (
            model_override
            or os.environ.get("HARNESS_MODEL")
            or data.get("model")
            or DEFAULT_MODEL
        )
        return cls(
            base_url=str(base),
            api_key=str(key),
            model=str(model),
            max_turns=int(data.get("max_turns", 40)),
            max_context_chars=int(data.get("max_context_chars", 400_000)),
            max_output_chars=int(data.get("max_output_chars", 30_000)),
            rag_embed_model=str(os.environ.get("HARNESS_EMBED_MODEL") or data.get("rag_embed_model") or ""),
            rag_embed_base_url=str(os.environ.get("HARNESS_EMBED_BASE_URL") or data.get("rag_embed_base_url") or ""),
        )
