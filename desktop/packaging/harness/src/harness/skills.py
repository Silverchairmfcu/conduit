"""Claude-style skills and project instructions.

A skill is a folder with a SKILL.md file:

    ---
    name: my-skill
    description: Use when ...
    ---
    instructions ...

The skill's name and description go into the system prompt; the body is
loaded on demand through the `skill` tool (progressive disclosure).
Also reads CLAUDE.md / AGENTS.md project instructions.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

MEMORY_FILES = ("CLAUDE.md", "AGENTS.md")
MAX_MEMORY_CHARS = 8000
MAX_DESCRIPTION_CHARS = 300


@dataclass
class Skill:
    name: str
    description: str
    path: Path  # SKILL.md
    root: Path  # the skill's folder

    def body(self) -> str:
        text = self.path.read_text(encoding="utf-8", errors="replace")
        _, body = split_frontmatter(text)
        return body.strip()

    def files(self) -> list[str]:
        try:
            entries = sorted(self.root.rglob("*"))
        except OSError:
            return []
        out: list[str] = []
        for p in entries:
            if p.is_file() and p.name != "SKILL.md":
                out.append(p.relative_to(self.root).as_posix())
                if len(out) >= 50:
                    break
        return out


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split a leading --- block into (key, value) pairs and the remaining body."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    meta: dict[str, str] = {}
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            return meta, "\n".join(lines[i + 1 :]).lstrip("\n")
        if ":" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition(":")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            meta[key.strip().lower()] = value
    # no closing marker: treat it all as body
    return {}, text


def _load(path: Path) -> Skill | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    meta, _ = split_frontmatter(text)
    name = (meta.get("name") or path.parent.name).strip()
    description = (meta.get("description") or "").strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        description = description[: MAX_DESCRIPTION_CHARS - 3] + "..."
    return Skill(name=name, description=description, path=path, root=path.parent)


def _skill_dirs(cwd: Path, home: Path, extra: Iterable[str]) -> list[Path]:
    dirs = [
        cwd / ".claude" / "skills",
        cwd / ".harness" / "skills",
        home / ".claude" / "skills",
        home / ".harness" / "skills",
    ]
    # Claude plugin layouts: ~/.claude/plugins/<plugin>/skills/<name>/SKILL.md
    plugins = home / ".claude" / "plugins"
    if plugins.is_dir():
        dirs += sorted(plugins.glob("*/skills"))
        dirs += sorted(plugins.glob("*/*/skills"))
    for d in extra:
        dirs.append(Path(d).expanduser())
    return dirs


def discover(
    cwd: Path, home: Path | None = None, extra: Iterable[str] = ()
) -> list[Skill]:
    home = home or Path.home()
    found: dict[str, Skill] = {}
    for base in _skill_dirs(cwd.resolve(), home, extra):
        try:
            candidates = sorted(base.glob("*/SKILL.md"))
        except OSError:
            continue
        for p in candidates:
            skill = _load(p)
            if skill and skill.name.lower() not in found:
                found[skill.name.lower()] = skill
    return list(found.values())


def index_lines(skills: list[Skill]) -> list[str]:
    return [f"- {s.name}: {s.description}" if s.description else f"- {s.name}" for s in skills]


def project_instructions(cwd: Path, home: Path | None = None) -> str:
    """CLAUDE.md / AGENTS.md from the working directory and the user's home."""
    home = home or Path.home()
    chunks: list[str] = []
    for p in (
        cwd / "CLAUDE.md",
        cwd / ".claude" / "CLAUDE.md",
        cwd / "AGENTS.md",
        home / ".claude" / "CLAUDE.md",
        home / ".harness" / "AGENTS.md",
    ):
        try:
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        if len(text) > MAX_MEMORY_CHARS:
            text = text[:MAX_MEMORY_CHARS] + "\n... [truncated]"
        chunks.append(f"<!-- {p} -->\n{text}")
    return "\n\n".join(chunks)
