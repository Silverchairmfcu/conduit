# harness

A small Claude-Code-like local coding agent, stdlib-only Python (3.10+), over any
OpenAI-compatible endpoint (e.g. a LiteLLM gateway). Runs on Windows, macOS and
Linux; no dependencies to install.

## What it does

- Agent loop: model -> tool calls -> tool results -> model, until it answers.
- Tools: `bash`, `read`, `write`, `edit`, `glob`, `grep`, `ls`, `todo_write`, `skill`, `rag_index`, `rag_search`.
- Approvals: `bash`, `write` and `edit` ask first (`y` / `n` / `a`lways per tool);
  `--yolo` or `/yolo` skips asking. Without a terminal on stdin, an approval is denied
  unless `--yolo`.
- Streaming output, token usage per turn, session files under `~/.harness/sessions/`
  (`--continue`, `--resume <id>`, `--list-sessions`).
- Context guard: long tool outputs are clipped; when the conversation gets too big,
  old tool outputs are dropped, then old turns.
- REPL commands: `/help`, `/model [name]`, `/yolo [on|off]`, `/cost`, `/todos`,
  `/skills`, `/sessions`, `/clear`, `/exit`.

## Skills and project instructions

- Reads Claude-style skills: a folder with a `SKILL.md` whose frontmatter has `name`
  and `description`, followed by the instructions body.
- Searched in: `<cwd>/.claude/skills`, `<cwd>/.harness/skills`, `~/.claude/skills`,
  `~/.harness/skills`, plus Claude plugin skill folders
  (`~/.claude/plugins/*/skills`, `~/.claude/plugins/*/*/skills`). The project's
  skill wins over the user's with the same name.
- Only name and description go into the system prompt. The body is loaded on demand
  through the `skill` tool (and the files next to SKILL.md are listed). `/skills`
  prints what was found; `--no-skills` turns it off.
- `CLAUDE.md` / `AGENTS.md` in the working directory (and `~/.claude/CLAUDE.md`,
  `~/.harness/AGENTS.md`) are added to the system prompt as project instructions.

## In Conduit Desktop nutzen (Hermes-kompatibler Server)

Der Harness bringt einen lokalen Server mit, der das Hermes-Agent-API-Protokoll
spricht. Conduit Desktop verbindet sich darueber als "Hermes Agent" und zeigt
Streaming-Antworten, Tool-Zeilen, Approval-Karten und Sessions. Nichts wird
gehostet; das Modell steht nur in der Harness-Konfiguration.

```sh
python3 -m harness.shim --cwd ~/projekte/mein-projekt
```

Der Start druckt URL (Standard `http://127.0.0.1:8790`) und Bearer-Key (liegt als
`shim_key` in `~/.harness/config.json`). In Conduit: **Set Up Conduit -> Hermes
Agent -> API Server**, Server Address `http://127.0.0.1:8790`, API Key = dieser Key,
**Test Connection**, **Connect**. Flags: `--port`, `--host`, `--cwd`, `--key`,
`--yolo`, `--no-skills`. Einzelheiten und Protokoll: [docs/CONDUIT.md](docs/CONDUIT.md).

Getestet mit Conduit Desktop unter Linux: Prompt -> `write` (Approval in der App) ->
`bash cat` (Approval) -> Antwort im Chat; Session erscheint in der Sidebar.

## Search over a folder (RAG)

- `rag_search` ranks chunks of the folder's text files (BM25, words and the
  parts of snake_case/camelCase names) and returns the best ones with
  `file:line`. `rag_index` builds or refreshes it; the first `rag_search` does
  too. The index lives in `$HARNESS_HOME/rag/<name>.json.gz` (gzip JSON); the
  folder itself is only read.
- Embeddings are optional: set `rag_embed_model` in `~/.harness/config.json`
  (or `HARNESS_EMBED_MODEL`) and optionally `rag_embed_base_url`
  / `HARNESS_EMBED_BASE_URL` (default: the chat endpoint and key). Then chunk
  vectors are stored too and queries blend BM25 and cosine ranking (RRF). When
  the embedding endpoint fails, the index stays BM25 and says why.
- Skipped: `.git`, `node_modules`, `target`, `venv`, binaries, files over
  400 KB; at most 4000 files. `/rag <query>` in the REPL searches the working
  directory.

## Install / run

```sh
# no install needed:
python3 -m harness                 # from the repo directory
# or install the command:
pip install .
harness
```

## Configure

`~/.harness/config.json`:

```json
{
  "base_url": "https://your-gateway.example/v1",
  "api_key": "sk-...",
  "model": "claude-proxy/claude-sonnet-5-5"
}
```

Environment overrides: `HARNESS_BASE_URL`, `HARNESS_API_KEY`, `HARNESS_MODEL`.
`OPENAI_API_KEY` is used as the key when `HARNESS_API_KEY` is not set.

## Use

```text
$ harness
› erstelle hello.py, das "hi" druckt, und führe es aus
● write: hello.py
Allow write: hello.py?  [y]es / [n]o / [a]lways for write: y
  wrote 34 chars to /home/me/hello.py (new file)
● bash: python3 hello.py
Allow bash: python3 hello.py?  [y]es / [n]o / [a]lways for bash: y
  exit code: 0
  stdout:
  hi
...
hi
```

One-shot: `harness -p "run the tests" --yolo`.
Other flags: `--model/-m`, `--base-url`, `--cwd`, `--yolo`, `--continue`, `--resume`,
`--list-sessions`.

## Tests

```sh
python3 -m unittest discover -s tests
```

## Limits (on purpose, for now)

No MCP, no subagents, no image input, no `/v1/responses` streaming (so no image/file
attachments in Conduit), no job scheduler, no full-screen TUI, no sandbox beyond the
approval prompts. The shim serves the runs-mode Hermes API; WebSockets (push plugin)
are not provided, Conduit polls the REST sessions instead. The loop and the tools are small and readable on purpose.
