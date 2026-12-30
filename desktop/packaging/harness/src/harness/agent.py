"""The agent loop: model <-> tools until the model stops, with approvals."""
from __future__ import annotations

import json
import platform
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from . import skills as skills_mod
from . import tools as tools_mod
from .api import ApiError, Client
from .session import Session
from .ui import UI

SYSTEM_PROMPT = """You are a coding agent working on the user's machine, in the working directory {cwd}.

Tools: bash (run a shell command), read (lines of a file), write (new/overwritten file), edit (exact string replace), glob, grep, ls, rag_index/rag_search (ranked search over the files of a folder), todo_write (a short task list for multi-step work).

Guidelines:
- Inspect before you change: read a file before editing it, check paths before running commands.
- Prefer edit over write for existing files; keep edits small and exact.
- Do not invent file contents, command output or test results; if something failed, say so.
- Use todo_write for tasks with more than two steps.
- For questions that span many files (where is X handled, how does Y work), use rag_search before broad greps; it returns the best chunks with file:line.
- Answer in the user's language, concise. Show the result (file path, command output excerpt), not a narration of the tool calls.
- On Windows use PowerShell-compatible shell commands; on Linux and macOS POSIX shell.
- Current directory: {cwd}
- Platform: {platform}
- Date: {date}
"""

APPROVAL_WORDS = {"y": True, "yes": True, "j": True, "ja": True, "a": "always", "always": "always", "n": False, "no": False, "nein": False}


class Policy:
    """Decides whether a tool may run: yolo, per-run 'always', or a prompt."""

    def __init__(self, ui: UI, yolo: bool = False) -> None:
        self.ui = ui
        self.yolo = yolo
        self.always: set[str] = set()

    def allow(self, tool: tools_mod.Tool, args: dict[str, Any], summary: str) -> bool:
        if not tool.needs_approval or self.yolo or tool.name in self.always:
            return True
        if not self.ui.tty:
            self.ui.warn(f"denied (no terminal to ask): {summary}  — use --yolo to allow")
            return False
        while True:
            answer = self.ui.ask(
                f"Allow {summary}?  [y]es / [n]o / [a]lways for {tool.name}: "
            ).strip().lower()
            verdict = APPROVAL_WORDS.get(answer)
            if verdict is True:
                return True
            if verdict == "always":
                self.always.add(tool.name)
                return True
            if verdict is False:
                return False
            self.ui.write("please answer y, n or a")


class Agent:
    def __init__(
        self,
        client: Client,
        session: Session,
        cwd: Path,
        ui: UI,
        policy: Policy,
        max_turns: int = 40,
        max_context_chars: int = 400_000,
        use_skills: bool = True,
    ) -> None:
        self.client = client
        self.session = session
        self.cwd = cwd.resolve()
        self.ui = ui
        self.policy = policy
        self.max_turns = max_turns
        self.max_context_chars = max_context_chars
        self.skills = skills_mod.discover(self.cwd) if use_skills else []
        self.ctx = tools_mod.ToolContext(cwd=self.cwd, todos=session.todos, skills=self.skills)
        self.last_usage: dict[str, Any] | None = None

    # ------------------------------------------------------------------ prompt
    def system_prompt(self) -> str:
        prompt = SYSTEM_PROMPT.format(
            cwd=self.cwd,
            platform=f"{platform.system()} {platform.release()}",
            date=datetime.now().strftime("%Y-%m-%d"),
        )
        memory = skills_mod.project_instructions(self.cwd)
        if memory:
            prompt += "\n# Project instructions (CLAUDE.md / AGENTS.md)\n\n" + memory + "\n"
        if self.skills:
            prompt += (
                "\n# Skills\n"
                "Skills hold instructions for specific tasks. When the task matches a skill's "
                "description, call the skill tool with its name first, then follow it.\n"
                + "\n".join(skills_mod.index_lines(self.skills))
                + "\n"
            )
        return prompt

    def _ensure_system(self) -> None:
        if not self.session.messages or self.session.messages[0].get("role") != "system":
            self.session.messages.insert(0, {"role": "system", "content": self.system_prompt()})
        else:
            # keep cwd/platform/date current without losing compaction history
            self.session.messages[0] = {"role": "system", "content": self.system_prompt()}

    # ------------------------------------------------------------------ loop
    def run_turn(self, user_text: str) -> None:
        self._ensure_system()
        self.session.messages.append({"role": "user", "content": user_text})
        for _ in range(self.max_turns):
            self._compact_if_needed()
            try:
                res = self.client.stream_chat(
                    self.session.messages,
                    tools=tools_mod.schemas(),
                    on_text=self.ui.stream_text,
                )
            except ApiError as e:
                self.ui.error(f"API error: {e}")
                # drop the unanswered user turn from the model's view? keep for retry
                return
            self.ui.end_stream()
            self.last_usage = res.get("usage")
            self.session.add_usage(res.get("usage"))
            msg: dict[str, Any] = {"role": "assistant", "content": res.get("content") or ""}
            calls = res.get("tool_calls") or []
            if calls:
                msg["tool_calls"] = calls
            self.session.messages.append(msg)
            if not calls:
                self.session.save()
                return
            for tc in calls:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                raw = fn.get("arguments") or "{}"
                tool = tools_mod.TOOLS_BY_NAME.get(name)
                try:
                    args = json.loads(raw) if raw.strip() else {}
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be an object")
                except (json.JSONDecodeError, ValueError) as e:
                    result = f"error: invalid arguments for {name}: {e}"
                    self.ui.warn(result)
                else:
                    result = self._run_one(tool, name, args)
                self.session.messages.append(
                    {"role": "tool", "tool_call_id": tc.get("id") or "", "content": result}
                )
            self.session.save()
        self.ui.warn(f"stopped after {self.max_turns} steps")

    def _run_one(self, tool: tools_mod.Tool | None, name: str, args: dict[str, Any]) -> str:
        if tool is None:
            self.ui.warn(f"unknown tool '{name}'")
            return f"error: unknown tool '{name}'"
        summary = tool.summary(args)
        self.ui.tool_call(summary)
        if not self.policy.allow(tool, args, summary):
            result = "error: the user denied this tool call"
            self.ui.tool_result(result, ok=False)
            return result
        result = tools_mod.run_tool(self.ctx, name, args)
        ok = not result.startswith("error:")
        self.ui.tool_result(result, ok=ok)
        self.session.todos = self.ctx.todos
        return result

    # ------------------------------------------------------------------ context
    def _chars(self) -> int:
        total = 0
        for m in self.session.messages:
            total += len(str(m.get("content") or ""))
            for tc in m.get("tool_calls") or []:
                total += len(str((tc.get("function") or {}).get("arguments") or ""))
        return total

    def _compact_if_needed(self) -> None:
        if self._chars() <= self.max_context_chars:
            return
        msgs = self.session.messages
        # 1) replace large old tool outputs with a marker
        for m in msgs[1:]:
            if m.get("role") == "tool" and len(str(m.get("content") or "")) > 400:
                m["content"] = "[earlier tool output omitted to save context]"
            if self._chars() <= self.max_context_chars:
                return
        # 2) drop the oldest user/assistant/tool turns, keeping the last 12
        while len(msgs) > 13 and self._chars() > self.max_context_chars:
            del msgs[1:4]
        self.ui.info(f"[context compacted: {self._chars()} chars]")
