"""Hermes-compatible local API server in front of the harness agent loop.

Conduit Desktop (or any client speaking the Hermes Agent API server protocol,
runs mode) connects to this server as if it were a Hermes gateway. Requests
are answered by the local harness: the same agent loop, tools, approvals and
skills as the CLI. Nothing else runs locally, and the model is configured in
the harness config (or by environment), not in the client.

Endpoints (subset of the Hermes API server):

  GET  /health, /health/detailed
  GET  /v1/capabilities, /v1/models, /v1/skills, /v1/toolsets
  GET  /api/sessions, POST /api/sessions, GET/PATCH/DELETE /api/sessions/{id},
  GET  /api/sessions/{id}/messages, POST /api/sessions/{id}/fork
  POST /v1/runs, GET /v1/runs/{id}, GET /v1/runs/{id}/events (SSE),
  POST /v1/runs/{id}/approval, POST /v1/runs/{id}/stop
  GET  /api/jobs (empty), POST /api/platforms/conduit/events (plugin absent)

Auth: ``Authorization: Bearer <key>`` on everything except /health.

Start:  python3 -m harness.shim [--host 127.0.0.1] [--port 8790] [--cwd DIR]
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from . import skills as skills_mod
from . import tools as tools_mod
from .agent import Agent, Policy
from .api import Client
from .config import Config, config_path
from .session import Session
from .ui import UI

DEFAULT_PORT = 8790
MAX_BODY = 8 * 1024 * 1024


class RunStopped(Exception):
    """The client closed the stream or asked the run to stop."""


class Run:
    def __init__(self, rid: str, input_text: str, session_id: str) -> None:
        self.id = rid
        self.input = input_text
        self.session_id = session_id
        self.events: list[dict[str, Any]] = []
        self.seq = 0
        self.cond = threading.Condition()
        self.status = "queued"
        self.output: str | None = None
        self.error: str | None = None
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.approval: dict[str, Any] | None = None
        self.clients = 0

    def emit(self, event: str, **fields: Any) -> None:
        with self.cond:
            self.seq += 1
            ev: dict[str, Any] = {"event": event, "run_id": self.id, "seq": self.seq, **fields}
            self.events.append(ev)
            self.cond.notify_all()

    def set_status(self, status: str) -> None:
        with self.cond:
            self.status = status
            self.cond.notify_all()

    def finish(self, status: str) -> None:
        with self.cond:
            self.status = status
            self.finished.set()
            self.cond.notify_all()


class ShimUI(UI):
    """UI that turns agent output into run events instead of terminal text."""

    def __init__(self, run: Run) -> None:
        super().__init__(stream=io.StringIO(), color=False)
        self.run = run
        self._tool = ""

    def stream_text(self, delta: str) -> None:
        if self.run.stop.is_set():
            raise RunStopped()
        self.run.emit("message.delta", delta=delta)

    def end_stream(self) -> None:
        pass

    def tool_call(self, summary: str) -> None:
        self._tool = summary.split(":", 1)[0].strip() or "tool"
        self.run.emit("tool.started", tool=self._tool, detail=summary)

    def tool_result(self, text: str, ok: bool = True) -> None:
        first = (text.splitlines()[0] if text else "")[:300]
        self.run.emit(
            "tool.completed",
            tool=self._tool or "tool",
            detail=first,
            status="completed" if ok else "failed",
            failed=not ok,
        )

    def write(self, text: str, end: str = "\n") -> None:
        # warnings/info go to the server log, not to the run stream
        pass

    def info(self, text: str) -> None:
        _log(f"[{self.run.id}] {text}")

    def warn(self, text: str) -> None:
        _log(f"[{self.run.id}] warn: {text}")

    def error(self, text: str) -> None:
        _log(f"[{self.run.id}] error: {text}")


class ShimPolicy(Policy):
    """Asks the client for approval through the run's event stream."""

    def __init__(self, run: Run, ui: ShimUI, yolo: bool = False) -> None:
        super().__init__(ui=ui, yolo=yolo)
        self.run = run

    def allow(self, tool: tools_mod.Tool, args: dict[str, Any], summary: str) -> bool:
        if not tool.needs_approval or self.yolo or tool.name in self.always:
            return True
        pid = "apr_" + uuid.uuid4().hex[:10]
        generation = 1
        answer: dict[str, Any] = {"choice": None}
        decided = threading.Event()
        self.run.approval = {
            "prompt_id": pid,
            "generation": generation,
            "answer": answer,
            "event": decided,
        }
        self.run.set_status("waiting_for_approval")
        self.run.emit(
            "approval.request",
            prompt_id=pid,
            execution_generation=generation,
            tool=tool.name,
            command=summary,
            description=summary,
            summary=summary,
        )
        while not decided.wait(0.2):
            if self.run.stop.is_set():
                self.run.approval = None
                raise RunStopped()
        self.run.approval = None
        self.run.set_status("running")
        self.run.emit("approval.responded", prompt_id=pid, execution_generation=generation)
        if self.run.stop.is_set():
            raise RunStopped()
        choice = str(answer.get("choice") or "deny").lower()
        if choice in ("deny", "denied", "no", "n", "reject"):
            return False
        if choice in ("always", "a"):
            self.always.add(tool.name)
        return True


VERBOSE = True


def _log(msg: str) -> None:
    if not VERBOSE:
        return
    stamp = time.strftime("%H:%M:%S")
    print(f"{stamp} {msg}", file=os.sys.stderr, flush=True)


class Shim:
    def __init__(
        self,
        cfg: Config,
        cwd: Path,
        key: str,
        use_skills: bool = True,
        yolo: bool = False,
    ) -> None:
        self.cfg = cfg
        self.cwd = cwd.resolve()
        self.key = key
        self.use_skills = use_skills
        self.yolo = yolo
        self.lock = threading.RLock()
        self.sessions: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.hsessions: dict[str, Session] = {}
        self.runs: dict[str, Run] = {}
        self._counter = 0

    # ---------------------------------------------------------------- helpers
    def _id(self, prefix: str) -> str:
        with self.lock:
            self._counter += 1
            return f"{prefix}_{self._counter:06d}"

    def _now(self) -> float:
        return time.time()

    def _row(self, s: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": s["id"],
            "title": s.get("title"),
            "source": s.get("source", "api_server"),
            "updated_at": s.get("updated_at"),
            "last_active": s.get("last_active"),
            "pinned": bool(s.get("pinned", False)),
            "archived": bool(s.get("archived", False)),
            "hidden": bool(s.get("hidden", False)),
            "unread": False,
        }

    def create_session(self, title: str | None = None) -> dict[str, Any]:
        sid = self._id("sess")
        now = self._now()
        with self.lock:
            self.sessions[sid] = {
                "id": sid,
                "title": title,
                "source": "api_server",
                "updated_at": _iso(now),
                "last_active": now,
                "pinned": False,
                "archived": False,
                "hidden": False,
            }
            self.messages[sid] = []
        return self.sessions[sid]

    def _harness_session(self, sid: str) -> Session:
        with self.lock:
            hs = self.hsessions.get(sid)
            if hs is None:
                hs = Session.new(self.cfg.model)
                hs.id = f"shim-{sid}"
                self.hsessions[sid] = hs
            return hs

    def _record(self, sid: str, role: str, content: str) -> None:
        with self.lock:
            if sid not in self.messages:
                return
            self.messages[sid].append(
                {"id": self._id("msg"), "role": role, "content": content}
            )
            if sid in self.sessions:
                self.sessions[sid]["updated_at"] = _iso(self._now())
                self.sessions[sid]["last_active"] = self._now()

    def seed_history(self, sid: str, history: list[Any]) -> None:
        """Preload a fresh harness session from a client-provided history."""
        hs = self._harness_session(sid)
        with self.lock:
            if any(m.get("role") != "system" for m in hs.messages):
                return
            for item in history:
                if not isinstance(item, dict):
                    continue
                role = item.get("role")
                content = item.get("content")
                if role in ("user", "assistant") and isinstance(content, str) and content:
                    hs.messages.append({"role": role, "content": content})
                    self._record(sid, role, content)

    # -------------------------------------------------------------------- runs
    def start_run(self, input_text: str, session_id: str | None) -> Run:
        with self.lock:
            if not session_id or session_id not in self.sessions:
                s = self.create_session()
                session_id = s["id"]
            sess = self.sessions[session_id]
            if not sess.get("title"):
                sess["title"] = _title_from(input_text)
        run = Run(self._id("run"), input_text, session_id)
        with self.lock:
            self.runs[run.id] = run
        t = threading.Thread(target=self._run_worker, args=(run,), daemon=True, name=f"run-{run.id}")
        t.start()
        return run

    def _run_worker(self, run: Run) -> None:
        sid = run.session_id
        hs = self._harness_session(sid)
        ui = ShimUI(run)
        policy = ShimPolicy(run, ui, yolo=self.yolo)
        client = Client(self.cfg.base_url, self.cfg.api_key, self.cfg.model)
        run.set_status("running")
        run.emit("run.started")
        self._record(sid, "user", run.input)
        try:
            agent = Agent(
                client,
                hs,
                self.cwd,
                ui,
                policy,
                max_turns=self.cfg.max_turns,
                max_context_chars=self.cfg.max_context_chars,
                use_skills=self.use_skills,
            )
            before = len(hs.messages)
            agent.run_turn(run.input)
            answer = ""
            for m in reversed(hs.messages[before:]):
                if m.get("role") == "assistant" and m.get("content"):
                    answer = str(m["content"])
                    break
            run.output = answer
            self._record(sid, "assistant", answer)
            run.emit("run.completed", output=answer)
            run.finish("completed")
        except RunStopped:
            run.emit("run.cancelled")
            run.finish("cancelled")
        except Exception as e:  # noqa: BLE001 - the run must always end
            _log(f"[{run.id}] crashed: {e!r}")
            run.error = str(e)
            run.emit("run.failed", error={"message": str(e)})
            run.finish("failed")
        finally:
            run.approval = None

    def resolve_approval(self, run: Run, body: dict[str, Any]) -> dict[str, Any]:
        gate = run.approval
        if gate is None:
            return {"status": "already_resolved"}
        rid = body.get("request_id") or body.get("approval_id") or body.get("prompt_id")
        if rid and str(rid) != gate["prompt_id"]:
            return {"status": "already_resolved"}
        gate["answer"]["choice"] = body.get("choice") or (
            "once" if body.get("approved") or body.get("decision") == "approve" else "deny"
        )
        gate["event"].set()
        return {"status": "resolved"}


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _title_from(text: str) -> str:
    line = " ".join(str(text).split())
    return (line[:60] + "...") if len(line) > 60 else (line or "New chat")


def _input_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in ("input_text", "text", "output_text"):
                    parts.append(str(item.get("text") or ""))
                elif "content" in item:
                    parts.append(_input_text(item.get("content")))
        return "\n".join(p for p in parts if p)
    return json.dumps(value, ensure_ascii=False)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "harness-shim/0.1"

    @property
    def shim(self) -> Shim:
        return self.server.shim  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        _log("%s %s" % (self.address_string(), fmt % args))

    # ---------------------------------------------------------------- plumbing
    def _read_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("body too large")
        raw = self.rfile.read(length)
        if not raw.strip():
            return {}
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {"value": data}

    def _json(self, body: Any, status: int = 200) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def _error(self, status: int, message: str, code: str | None = None) -> None:
        err: dict[str, Any] = {"message": message}
        if code:
            err["code"] = code
        self._json({"error": err}, status)

    def _authed(self) -> bool:
        if self.path.split("?", 1)[0] == "/health":
            return True
        header = self.headers.get("Authorization") or ""
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        return bool(self.shim.key) and token == self.shim.key

    def _dispatch(self, method: str) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        if (self.headers.get("Upgrade") or "").lower() == "websocket":
            # Conduit's push plugin uses a WebSocket on the gateway; the shim
            # has none, and the client handles that (it polls the REST state).
            self.close_connection = True
            return self._error(404, "websocket endpoints are not provided by the harness shim", "no_websocket")
        if not self._authed():
            return self._error(401, "unauthorized")
        try:
            self._route(method, path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except ValueError as e:
            self._error(400, str(e))
        except Exception as e:  # noqa: BLE001 - keep the server alive
            _log(f"handler error {method} {path}: {e!r}")
            try:
                self._error(500, str(e))
            except OSError:
                pass

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    # ------------------------------------------------------------------ routes
    def _route(self, method: str, path: str) -> None:
        shim = self.shim
        seg = [unquote(s) for s in path.split("/") if s]

        if path == "/health":
            return self._json({"status": "ok"})
        if path == "/health/detailed":
            return self._json(
                {
                    "status": "ok",
                    "active_sessions": len(shim.sessions),
                    "running_agents": sum(1 for r in shim.runs.values() if not r.finished.is_set()),
                    "model": shim.cfg.model,
                }
            )
        if method == "GET" and path == "/v1/capabilities":
            return self._json(
                {
                    "features": {
                        "run_approval_response": True,
                        "skills_api": True,
                        "toolsets": True,
                        "jobs": False,
                        "jobs_admin": False,
                        "session_resources": True,
                        "run_unknown_resolution": True,
                    },
                    "endpoints": {},
                }
            )
        if method == "GET" and path == "/v1/models":
            return self._json(
                {
                    "object": "list",
                    "data": [
                        {"id": shim.cfg.model, "object": "model", "owned_by": "harness"},
                        {"id": "hermes-agent", "object": "model", "owned_by": "harness"},
                    ],
                }
            )
        if method == "GET" and path == "/v1/skills":
            with shim.lock:
                found = skills_mod.discover(shim.cwd) if shim.use_skills else []
            return self._json(
                {
                    "skills": [
                        {
                            "name": s.name,
                            "description": s.description,
                            "path": str(s.path),
                        }
                        for s in found
                    ]
                }
            )
        if method == "GET" and path == "/v1/toolsets":
            return self._json(
                {
                    "toolsets": [
                        {
                            "name": "harness",
                            "label": "Harness",
                            "description": "Local shell and file tools",
                            "enabled": True,
                            "tools": [t.name for t in tools_mod.TOOLS],
                        }
                    ]
                }
            )
        if method == "GET" and path == "/api/jobs":
            return self._json({"jobs": []})
        if method == "POST" and path == "/api/platforms/conduit/events":
            return self._error(503, "plugin not available", "platform_unavailable")

        # ---------------- sessions
        if seg[:2] == ["api", "sessions"]:
            return self._sessions(method, seg[2:])
        # ---------------- runs
        if seg[:2] == ["v1", "runs"]:
            return self._runs(method, seg[2:])
        return self._error(404, f"not found: {method} {path}")

    def _sessions(self, method: str, rest: list[str]) -> None:
        shim = self.shim
        if not rest:
            if method == "GET":
                with shim.lock:
                    rows = [shim._row(s) for s in shim.sessions.values() if not s.get("archived")]
                rows.sort(key=lambda r: r.get("last_active") or 0, reverse=True)
                return self._json({"sessions": rows})
            if method == "POST":
                body = self._read_body()
                s = shim.create_session(body.get("title"))
                return self._json({"id": s["id"], "session": shim._row(s)})
            return self._error(405, "method not allowed")
        sid = rest[0]
        with shim.lock:
            sess = shim.sessions.get(sid)
        if sess is None:
            return self._error(404, "session not found")
        if len(rest) == 1:
            if method == "GET":
                return self._json({"session": shim._row(sess)})
            if method == "PATCH":
                body = self._read_body()
                with shim.lock:
                    for key in ("title", "pinned", "archived", "hidden"):
                        if key in body:
                            sess[key] = body[key]
                    if body.get("unread") is False:
                        sess["last_active"] = sess.get("last_active") or shim._now()
                    row = shim._row(sess)
                return self._json({"object": "hermes.session", "session": row})
            if method == "DELETE":
                with shim.lock:
                    shim.sessions.pop(sid, None)
                    shim.messages.pop(sid, None)
                    shim.hsessions.pop(sid, None)
                return self._json({"ok": True})
            return self._error(405, "method not allowed")
        if rest[1] == "messages" and method == "GET":
            with shim.lock:
                msgs = list(shim.messages.get(sid, []))
            return self._json({"messages": msgs})
        if rest[1] == "fork" and method == "POST":
            with shim.lock:
                new = shim.create_session((sess.get("title") or "Chat") + " (fork)")
                shim.messages[new["id"]] = [dict(m) for m in shim.messages.get(sid, [])]
            return self._json({"id": new["id"]})
        return self._error(404, "not found")

    def _runs(self, method: str, rest: list[str]) -> None:
        shim = self.shim
        if not rest:
            if method != "POST":
                return self._error(405, "method not allowed")
            body = self._read_body()
            text = _input_text(body.get("input"))
            if not text.strip():
                return self._error(400, "input is required")
            history = body.get("conversation_history")
            session_id = body.get("session_id")
            run = shim.start_run(text, str(session_id) if session_id else None)
            if isinstance(history, list) and history:
                shim.seed_history(run.session_id, history)
            return self._json({"run_id": run.id, "status": "queued", "session_id": run.session_id})
        rid = rest[0]
        run = shim.runs.get(rid)
        if run is None:
            return self._error(404, "run not found")
        if len(rest) == 1:
            if method != "GET":
                return self._error(405, "method not allowed")
            return self._json(
                {
                    "run_id": run.id,
                    "status": run.status,
                    "session_id": run.session_id,
                    "output": run.output,
                    "error": run.error,
                }
            )
        action = rest[1]
        if action == "events" and method == "GET":
            return self._events(run)
        if action == "approval" and method == "POST":
            body = self._read_body()
            return self._json(shim.resolve_approval(run, body))
        if action == "stop" and method == "POST":
            run.stop.set()
            return self._json({"ok": True})
        if action == "clarify":
            return self._error(400, "clarify is not supported")
        return self._error(404, "not found")

    def _events(self, run: Run) -> None:
        try:
            last = int(self.headers.get("Last-Event-ID") or 0)
        except ValueError:
            last = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        cursor = max(0, last)
        try:
            while True:
                with run.cond:
                    batch = run.events[cursor:] if cursor < len(run.events) else []
                    done = run.finished.is_set()
                if batch:
                    for ev in batch:
                        line = "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
                        self.wfile.write(line.encode("utf-8"))
                    self.wfile.flush()
                    cursor += len(batch)
                    continue
                if done:
                    break
                with run.cond:
                    if cursor >= len(run.events) and not run.finished.is_set():
                        run.cond.wait(10)
                with run.cond:
                    quiet = cursor >= len(run.events) and not run.finished.is_set()
                if quiet:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            run.stop.set()


def make_server(shim: Shim, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    httpd.shim = shim  # type: ignore[attr-defined]
    return httpd


def _raw_config() -> dict[str, Any]:
    p = config_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_setting(key: str, value: Any) -> None:
    data = _raw_config()
    data[key] = value
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def resolve_key(explicit: str | None = None) -> str:
    key = (
        explicit
        or os.environ.get("HARNESS_SHIM_KEY")
        or str(_raw_config().get("shim_key") or "")
    )
    if not key:
        key = "hkey_" + uuid.uuid4().hex[:24]
        _save_setting("shim_key", key)
    return key


def _exit_on_stdin_eof() -> None:
    """Wait for stdin to close (the parent app exited) and leave."""
    try:
        sys.stdin.buffer.read()
    except Exception:
        pass
    os._exit(0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="harness-shim",
        description="Local Hermes-compatible API server for the harness agent (for Conduit Desktop).",
    )
    raw = _raw_config()
    ap.add_argument("--host", default=os.environ.get("HARNESS_SHIM_HOST") or raw.get("shim_host") or "127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("HARNESS_SHIM_PORT") or raw.get("shim_port") or DEFAULT_PORT))
    ap.add_argument("--cwd", default=os.getcwd(), help="working directory for the tools (default: current directory)")
    ap.add_argument("--key", default=None, help="bearer key clients must send (default: shim_key in config, else generated)")
    ap.add_argument("--no-skills", action="store_true", help="do not load Claude skills or CLAUDE.md")
    ap.add_argument("--yolo", action="store_true", help="run tools without asking the client for approval")
    ap.add_argument(
        "--exit-on-stdin-eof",
        action="store_true",
        help="exit when stdin closes (used when started by an app: the app owns the pipe)",
    )
    args = ap.parse_args(argv)

    if args.exit_on_stdin_eof:
        threading.Thread(target=_exit_on_stdin_eof, daemon=True).start()
    cfg = Config.load()
    key = resolve_key(args.key)
    shim = Shim(cfg=cfg, cwd=Path(args.cwd), key=key, use_skills=not args.no_skills, yolo=args.yolo)
    httpd = make_server(shim, args.host, args.port)
    _log(f"harness shim on http://{args.host}:{args.port}  model={cfg.model}  cwd={shim.cwd}")
    _log(f"bearer key: {key}  (stored as shim_key in {config_path()})")
    _log("Connect Conduit as Hermes gateway with that URL and key.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        _log("stopping")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
