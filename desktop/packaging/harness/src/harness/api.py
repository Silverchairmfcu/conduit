"""OpenAI-compatible streaming client (stdlib only).

Calls POST {base_url}/chat/completions with stream=true and tool calling and
reassembles the streamed deltas into one assistant message.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable


class ApiError(RuntimeError):
    pass


class Client:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 300.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_text: Callable[[str], None] | None = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if temperature is not None:
            payload["temperature"] = temperature
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": "Bearer " + self.api_key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        last: ApiError | None = None
        for attempt in range(4):
            try:
                req = urllib.request.Request(
                    self.base_url + "/chat/completions", data=data, headers=headers
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return self._read_stream(resp, on_text)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:500]
                last = ApiError(f"HTTP {e.code}: {body}")
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                last = ApiError(str(e))
                if attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last
        raise last or ApiError("request failed")

    def _read_stream(
        self, resp: Iterable[bytes], on_text: Callable[[str], None] | None
    ) -> dict[str, Any]:
        content: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        usage: dict[str, Any] | None = None
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
                text = delta.get("content")
                if isinstance(text, list):
                    text = "".join(
                        p.get("text", "") for p in text if isinstance(p, dict)
                    )
                if text:
                    content.append(text)
                    if on_text:
                        on_text(text)
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    slot = calls.setdefault(
                        idx,
                        {"id": None, "type": "function",
                         "function": {"name": "", "arguments": ""}},
                    )
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        if not slot["function"]["name"]:
                            slot["function"]["name"] = fn["name"]
                        elif fn["name"] != slot["function"]["name"] and not slot[
                            "function"
                        ]["name"].endswith(fn["name"]):
                            slot["function"]["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += fn["arguments"]
        tool_calls = [calls[i] for i in sorted(calls)]
        for i, tc in enumerate(tool_calls):
            if not tc.get("id"):
                tc["id"] = f"call_{i}"
        return {
            "role": "assistant",
            "content": "".join(content) if content else None,
            "tool_calls": tool_calls,
            "finish_reason": finish_reason,
            "usage": usage,
        }
