"""The harness's tools: bash, read, write, edit, glob, grep, ls, todo_write.

Each tool has a JSON schema (OpenAI function calling) and a Python handler.
Handlers return a string (the tool result), never raise: errors come back as
text so the model can react to them.
"""
from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import rag as rag_mod

MAX_OUTPUT_CHARS = 30000


def _clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return text[:head] + f"\n... [{len(text) - limit} chars omitted] ...\n" + text[-tail:]


@dataclass
class ToolContext:
    cwd: Path
    todos: list[dict[str, str]] = field(default_factory=list)
    skills: list[Any] = field(default_factory=list)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[ToolContext, dict[str, Any]], str]
    needs_approval: bool = False

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def summary(self, args: dict[str, Any]) -> str:
        """One line for the approval prompt / transcript."""
        if self.name == "bash":
            return f"bash: {str(args.get('command', ''))[:200]}"
        if self.name in ("write", "edit", "read"):
            return f"{self.name}: {args.get('path', '')}"
        if self.name == "skill":
            return f"skill: {args.get('name', '')}"
        if self.name == "rag_index":
            return f"rag_index: {args.get('path', '.')}"
        if self.name == "rag_search":
            return f"rag_search: {str(args.get('query', ''))[:120]}"
        return self.name


def _resolve(ctx: ToolContext, path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (ctx.cwd / p)


# ---------------------------------------------------------------- bash


def _bash(ctx: ToolContext, args: dict[str, Any]) -> str:
    command = str(args.get("command", "")).strip()
    if not command:
        return "error: empty command"
    timeout = float(args.get("timeout") or 120)
    timeout = min(max(timeout, 1.0), 1800.0)
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(ctx.cwd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") if isinstance(e.stdout, str) else ""
        err = (e.stderr or "") if isinstance(e.stderr, str) else ""
        return _clip(f"error: timed out after {timeout:.0f}s\nstdout:\n{out}\nstderr:\n{err}")
    except OSError as e:
        return f"error: {e}"
    parts = [f"exit code: {proc.returncode}"]
    if proc.stdout:
        parts.append("stdout:\n" + proc.stdout)
    if proc.stderr:
        parts.append("stderr:\n" + proc.stderr)
    if not proc.stdout and not proc.stderr:
        parts.append("(no output)")
    return _clip("\n".join(parts))


# ---------------------------------------------------------------- read


def _read(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = _resolve(ctx, str(args.get("path", "")))
    if not path.is_file():
        return f"error: not a file: {path}"
    try:
        raw = path.read_bytes()
    except OSError as e:
        return f"error: {e}"
    if b"\x00" in raw[:4096]:
        return f"error: {path} looks like a binary file ({len(raw)} bytes)"
    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()
    offset = max(int(args.get("offset") or 1), 1)
    limit = int(args.get("limit") or 2000)
    chunk = lines[offset - 1 : offset - 1 + limit]
    out = [f"{i + offset:6d}\t{line}" for i, line in enumerate(chunk)]
    if len(lines) > offset - 1 + limit:
        out.append(f"... [{len(lines) - (offset - 1 + limit)} more lines]")
    return _clip("\n".join(out))


# ---------------------------------------------------------------- write


def _write(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = _resolve(ctx, str(args.get("path", "")))
    content = str(args.get("content", ""))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existed = path.exists()
        path.write_text(content, encoding="utf-8")
    except OSError as e:
        return f"error: {e}"
    return f"wrote {len(content)} chars to {path}" + (" (new file)" if not existed else "")


# ---------------------------------------------------------------- edit


def _edit(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = _resolve(ctx, str(args.get("path", "")))
    old = str(args.get("old", ""))
    new = str(args.get("new", ""))
    replace_all = bool(args.get("replace_all", False))
    if not old:
        return "error: 'old' must not be empty"
    if not path.is_file():
        return f"error: not a file: {path}"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return f"error: {e}"
    count = text.count(old)
    if count == 0:
        return f"error: the text to replace was not found in {path}"
    if count > 1 and not replace_all:
        return (
            f"error: the text occurs {count} times in {path}; make it unique "
            "or set replace_all"
        )
    text = text.replace(old, new) if replace_all else text.replace(old, new, 1)
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as e:
        return f"error: {e}"
    return f"edited {path} ({count if replace_all else 1} replacement)"


# ---------------------------------------------------------------- glob


def _glob(ctx: ToolContext, args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern", "")) or "*"
    root = _resolve(ctx, str(args.get("path", ""))) if args.get("path") else ctx.cwd
    if not root.is_dir():
        return f"error: not a directory: {root}"
    out: list[str] = []
    try:
        for p in root.rglob("*"):
            if any(part in (".git", "node_modules", "__pycache__") for part in p.parts):
                continue
            rel = p.relative_to(root).as_posix()
            if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(p.name, pattern):
                out.append(rel + ("/" if p.is_dir() else ""))
    except OSError as e:
        return f"error: {e}"
    out.sort()
    if not out:
        return "(no matches)"
    if len(out) > 300:
        out = out[:300] + [f"... [{len(out) - 300} more]"]
    return "\n".join(out)


# ---------------------------------------------------------------- grep


def _grep(ctx: ToolContext, args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern", ""))
    if not pattern:
        return "error: empty pattern"
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"error: bad regex: {e}"
    root = _resolve(ctx, str(args.get("path", ""))) if args.get("path") else ctx.cwd
    include = str(args.get("glob") or "")
    files: list[Path]
    if root.is_file():
        files = [root]
    elif root.is_dir():
        files = [
            p
            for p in root.rglob("*")
            if p.is_file()
            and not any(part in (".git", "node_modules", "__pycache__") for part in p.parts)
            and (not include or fnmatch.fnmatch(p.name, include) or fnmatch.fnmatch(p.as_posix(), include))
        ]
    else:
        return f"error: no such path: {root}"
    out: list[str] = []
    for p in sorted(files):
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        for n, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
            if rx.search(line):
                out.append(f"{p}:{n}: {line[:300]}")
                if len(out) >= 300:
                    out.append("... [300 matches, stopped]")
                    return "\n".join(out)
    return "\n".join(out) if out else "(no matches)"


# ---------------------------------------------------------------- ls


def _ls(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = _resolve(ctx, str(args.get("path", ".")))
    if not path.is_dir():
        return f"error: not a directory: {path}"
    try:
        entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as e:
        return f"error: {e}"
    out = [e.name + ("/" if e.is_dir() else "") for e in entries]
    return "\n".join(out) if out else "(empty)"


# ---------------------------------------------------------------- todo_write


def _todo_write(ctx: ToolContext, args: dict[str, Any]) -> str:
    items = args.get("items")
    if not isinstance(items, list):
        return "error: 'items' must be a list of {content, status}"
    clean: list[dict[str, str]] = []
    for it in items[:50]:
        if isinstance(it, dict):
            clean.append(
                {
                    "content": str(it.get("content", ""))[:200],
                    "status": str(it.get("status", "pending")),
                }
            )
    ctx.todos[:] = clean
    return f"todos updated ({len(clean)} items)"


# ---------------------------------------------------------------- skill


def _skill(ctx: ToolContext, args: dict[str, Any]) -> str:
    name = str(args.get("name", "")).strip().lower()
    if not name:
        return "error: 'name' is required"
    skills = ctx.skills or []
    for s in skills:
        if str(s.name).lower() == name:
            body = s.body()
            files = s.files()
            out = body or "(empty skill)"
            if files:
                out += "\n\nFiles in this skill directory:\n" + "\n".join(files)
            return out
    names = ", ".join(str(s.name) for s in skills) or "(none)"
    return f"error: no skill '{name}'. Available skills: {names}"


# ---------------------------------------------------------------- rag


def _rag_index(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = str(args.get("path") or ".")
    root = _resolve(ctx, path)
    try:
        info = rag_mod.index_path(root, force=bool(args.get("force")))
    except Exception as e:  # noqa: BLE001 - the model gets the reason as text
        return f"error: {e}"
    mode = "bm25+embeddings" if info.get("embedded") else "bm25"
    note = " (unchanged)" if info.get("reused") else ""
    extra = f"; embeddings failed: {info['embed_error']}" if info.get("embed_error") else ""
    return f"index '{info['name']}' ready{note}: {info['files']} files, {info['chunks']} chunks, {mode}{extra}"


def _rag_search(ctx: ToolContext, args: dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return "error: 'query' is required"
    k = min(max(int(args.get("k") or 6), 1), 20)
    root = _resolve(ctx, str(args.get("path") or "."))
    try:
        hits = rag_mod.search(root, query, k=k)
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"
    if not hits:
        return "no matches"
    lines: list[str] = []
    for n, h in enumerate(hits, 1):
        lines.append(f"{n}. {h['file']}:{h['line']} (score {h['score']})")
        snippet = h["text"].strip()
        if len(snippet) > 500:
            snippet = snippet[:500] + " ..."
        lines.append("   " + snippet.replace("\n", "\n   "))
    return _clip("\n".join(lines))


# ---------------------------------------------------------------- registry

TOOLS: list[Tool] = [
    Tool(
        "bash",
        "Run a shell command in the working directory. Use with care; check "
        "its output before reporting success. Long output is truncated.",
        {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to run"},
                "timeout": {"type": "number", "description": "Seconds before it is killed (default 120, max 1800)"},
            },
            "required": ["command"],
        },
        _bash,
        needs_approval=True,
    ),
    Tool(
        "read",
        "Read a text file, with line numbers (offset/limit 1-based). Read before editing.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            "required": ["path"],
        },
        _read,
    ),
    Tool(
        "write",
        "Write a file (creates parent folders, overwrites existing content). "
        "Prefer edit for existing files.",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
        _write,
        needs_approval=True,
    ),
    Tool(
        "edit",
        "Replace an exact string in a file. 'old' must occur exactly once "
        "unless replace_all is true. Read the file first.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string"},
                "new": {"type": "string"},
                "replace_all": {"type": "boolean"},
            },
            "required": ["path", "old", "new"],
        },
        _edit,
        needs_approval=True,
    ),
    Tool(
        "glob",
        "List files matching a glob pattern (e.g. '**/*.py'), relative to the working directory.",
        {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern"],
        },
        _glob,
    ),
    Tool(
        "grep",
        "Search files with a regular expression. Returns path:line: text.",
        {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string"},
                "glob": {"type": "string", "description": "Optional file name glob, e.g. '*.py'"},
            },
            "required": ["pattern"],
        },
        _grep,
    ),
    Tool(
        "ls",
        "List a directory.",
        {"type": "object", "properties": {"path": {"type": "string"}}},
        _ls,
    ),
    Tool(
        "todo_write",
        "Keep a short task list for multi-step work (up to 5 items).",
        {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {"type": "string", "enum": ["pending", "in_progress", "done"]},
                        },
                        "required": ["content", "status"],
                    },
                }
            },
            "required": ["items"],
        },
        _todo_write,
    ),
    Tool(
        "skill",
        "Load a skill's instructions (a SKILL.md) by name. Use it when the "
        "task matches a skill listed under Skills in the system prompt; then "
        "follow its instructions.",
        {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Skill name from the list"}},
            "required": ["name"],
        },
        _skill,
    ),
    Tool(
        "rag_index",
        "Build or refresh a search index over a folder or file (uses the "
        "working directory when path is omitted). Only read access; the index "
        "is stored in the harness home. First rag_search builds it too.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Folder or file to index (default: .)"},
                "force": {"type": "boolean", "description": "Rebuild even when files look unchanged"},
            },
        },
        _rag_index,
    ),
    Tool(
        "rag_search",
        "Search the files of a folder by meaning and keywords (BM25, plus "
        "embeddings when configured) and get the best chunks with file:line. "
        "Use it for questions spanning many files instead of many greps; "
        "builds the index on first use.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What you are looking for"},
                "path": {"type": "string", "description": "Folder or file indexed (default: .)"},
                "k": {"type": "integer", "description": "Number of chunks (default 6, max 20)"},
            },
            "required": ["query"],
        },
        _rag_search,
    ),
]

TOOLS_BY_NAME: dict[str, Tool] = {t.name: t for t in TOOLS}


def schemas() -> list[dict[str, Any]]:
    return [t.schema() for t in TOOLS]


def run_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> str:
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        return f"error: unknown tool '{name}'"
    try:
        return _clip(tool.handler(ctx, args))
    except Exception as e:  # never let a tool crash the loop
        return f"error: {type(e).__name__}: {e}"
