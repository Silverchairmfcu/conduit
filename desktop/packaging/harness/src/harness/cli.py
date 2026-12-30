"""Command line entry: REPL, one-shot (-p), sessions, approvals."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .agent import Agent, Policy
from .api import Client
from .config import Config
from .session import Session
from .ui import UI

VERSION = "0.1.0"

HELP = """Commands:
  /help              this help
  /model [name]      show or switch the model
  /yolo [on|off]     approve every tool call without asking
  /cost              token usage of this session
  /todos             show the task list
  /skills            list the loaded skills
  /rag <query>       search the current folder's index (built on first use)
  /sessions          list saved sessions
  /clear             clear the conversation (keeps the session file)
  /exit              quit

Everything else is sent to the model as a message.
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="harness",
        description="A small Claude-Code-like local agent: bash, files and approvals, "
        "against any OpenAI-compatible endpoint (e.g. a LiteLLM gateway).",
    )
    p.add_argument("-p", "--print", dest="prompt", help="run one prompt and exit")
    p.add_argument("-m", "--model", help="model name (overrides config)")
    p.add_argument("--base-url", help="OpenAI-compatible base URL, ending in /v1")
    p.add_argument("--cwd", help="working directory (default: current)")
    p.add_argument("--yolo", action="store_true", help="approve all tool calls without asking")
    p.add_argument("--no-skills", action="store_true", help="do not load Claude skills or CLAUDE.md")
    p.add_argument("--continue", dest="cont", action="store_true", help="continue the latest session")
    p.add_argument("--resume", metavar="ID", help="resume a session by id")
    p.add_argument("--list-sessions", action="store_true", help="list saved sessions and exit")
    p.add_argument("--version", action="version", version=f"harness {VERSION}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ui = UI()

    if args.list_sessions:
        for s in Session.new("").list_sessions():
            print(f"{s['id']}  {s['model']:<28}  {s['first']}")
        return 0

    cfg = Config.load(model_override=args.model, base_override=args.base_url)
    if not cfg.api_key:
        ui.error(
            "no API key: set HARNESS_API_KEY or put {\"api_key\": ...} in ~/.harness/config.json"
        )
        return 2

    cwd = Path(args.cwd).expanduser().resolve() if args.cwd else Path.cwd()
    if not cwd.is_dir():
        ui.error(f"no such directory: {cwd}")
        return 2

    session: Session | None = None
    if args.resume:
        try:
            session = Session.load(args.resume)
        except FileNotFoundError:
            ui.error(f"no session {args.resume}")
            return 2
        ui.info(f"resumed {session.id} ({len(session.messages)} messages)")
    elif args.cont:
        session = Session.latest()
        if session:
            ui.info(f"continuing {session.id} ({len(session.messages)} messages)")
    if session is None:
        session = Session.new(cfg.model)
    if session.model != cfg.model:
        # an explicit -m wins on resume, otherwise keep the session's model
        session.model = cfg.model if (args.model or not session.model) else session.model

    client = Client(cfg.base_url, cfg.api_key, session.model)
    policy = Policy(ui, yolo=args.yolo)
    agent = Agent(
        client,
        session,
        cwd,
        ui,
        policy,
        max_turns=cfg.max_turns,
        max_context_chars=cfg.max_context_chars,
        use_skills=not args.no_skills,
    )

    def turn(text: str) -> None:
        session.model = client.model
        agent.run_turn(text)
        if agent.last_usage:
            u = agent.last_usage
            ui.info(
                f"[tokens in {u.get('prompt_tokens', '?')} out {u.get('completion_tokens', '?')}]"
            )

    if args.prompt is not None:
        turn(args.prompt)
        return 0

    ui.write(ui.bold(f"harness {VERSION}") + ui.dim(f"  model={client.model}  cwd={cwd}") +
             (ui.yellow("  yolo") if policy.yolo else ""))
    ui.info("type a message, /help for commands, /exit to quit")
    while True:
        try:
            line = input(ui.cyan("› ")).strip()
        except (EOFError, KeyboardInterrupt):
            ui.write("")
            return 0
        if not line:
            continue
        if line in ("/exit", "/quit"):
            return 0
        if line == "/help":
            ui.write(HELP.rstrip())
            continue
        if line == "/clear":
            session.messages.clear()
            session.save()
            ui.info("cleared")
            continue
        if line == "/cost":
            ui.write(str(session.usage or {"total_tokens": 0}))
            continue
        if line == "/todos":
            ui.write("\n".join(f"- [{t.get('status')}] {t.get('content')}" for t in session.todos) or "(empty)")
            continue
        if line.startswith("/rag "):
            from . import rag as rag_mod
            query = line[5:].strip()
            if not query:
                ui.write("usage: /rag <query>")
                continue
            try:
                hits = rag_mod.search(cwd, query, k=6)
            except Exception as e:  # noqa: BLE001
                ui.write(f"rag error: {e}")
                continue
            if not hits:
                ui.write("(no matches)")
            for n, h in enumerate(hits, 1):
                snippet = " ".join(h["text"].split())[:200]
                ui.write(f"{n}. {h['file']}:{h['line']}  ({h['score']})  {snippet}")
            continue
        if line == "/skills":
            if not agent.skills:
                ui.write("(no skills found in .claude/skills, .harness/skills, ~/.claude/skills, ~/.harness/skills)")
            for sk in agent.skills:
                ui.write(f"- {sk.name}: {sk.description}  [{sk.path}]")
            continue
        if line == "/sessions":
            for s in session.list_sessions():
                ui.write(f"{s['id']}  {s['model']:<28}  {s['first']}")
            continue
        if line.startswith("/yolo"):
            arg = line[len("/yolo") :].strip().lower()
            policy.yolo = (arg not in ("off", "0", "false")) if arg else not policy.yolo
            ui.info("yolo " + ("on" if policy.yolo else "off"))
            continue
        if line.startswith("/model"):
            new = line[len("/model") :].strip()
            if new:
                client.model = new
                session.model = new
                ui.info(f"model {new}")
            else:
                ui.write(client.model)
            continue
        turn(line)


if __name__ == "__main__":
    sys.exit(main())
