# Conduit Desktop an den Harness anschließen

Conduit Desktop (cogwheel0) kennt den Verbindungstyp **Hermes Agent** (API Server).
Der Harness bringt dafür einen lokalen Server mit (`harness/shim.py`), der genau
dieses Protokoll spricht und die Anfragen an die eigene Agent-Schleife gibt.
Damit gilt: Conduit installieren, Modell im Harness konfigurieren, verbinden —
kein Hermes irgendwo hosten.

```
Conduit Desktop ──HTTP/SSE──▶ harness shim (127.0.0.1:8790) ──▶ LiteLLM/OpenAI-kompatibler Endpoint
                                   │
                                   ├─ Agent-Loop (harness/agent.py)
                                   ├─ Tools bash/read/write/edit/glob/grep/ls/todo/skill
                                   ├─ Approvals (Conduit-Karte: Allow Once / Deny)
                                   └─ Skills (.claude/skills, ~/.claude/skills, CLAUDE.md)
```

## Einrichten

1. Harness-Konfiguration (`~/.harness/config.json`) mit `base_url`, `api_key`, `model`
   (siehe README). Das Modell wird nur hier gesetzt, nicht in Conduit.
2. Shim starten:

   ```sh
   python3 -m harness.shim --cwd ~/projekte/mein-projekt
   ```

   Ausgabe: URL (Standard `http://127.0.0.1:8790`) und Bearer-Key. Der Key wird beim
   ersten Start erzeugt und als `shim_key` in `~/.harness/config.json` gespeichert.
3. In Conduit: **Set Up Conduit → Hermes Agent → API Server**
   - Server Address: `http://127.0.0.1:8790`
   - API Key: der Key aus Schritt 2
   - **Test Connection** (grünes „Connected to Hermes Agent."), dann **Connect**.

Danach: Chat mit Streaming-Antworten, Tool-Zeilen („Explored write, bash"), Approval-Karten
für `bash`/`write`/`edit` und die Sessions des Shims in der Sidebar.

Flags: `--port`, `--host`, `--cwd`, `--key`, `--yolo` (ohne Rückfrage ausführen),
`--no-skills`. Der cwd ist das Arbeitsverzeichnis der Tools.

## Was der Shim spricht

Runs-Modus des Hermes-API-Servers (wie ihn Conduit für Hermes-Verbindungen nutzt),
Authentifizierung `Authorization: Bearer <shim_key>` außer `/health`.

| Methode | Pfad | Antwort |
|---|---|---|
| GET | `/health`, `/health/detailed` | Status, Sessions, laufende Runs |
| GET | `/v1/capabilities` | `run_approval_response`, `skills_api`, `toolsets`, `session_resources`, `run_unknown_resolution`; `jobs`/`jobs_admin` false; keine `responses_streaming` |
| GET | `/v1/models` | konfiguriertes Modell und `hermes-agent` |
| GET | `/v1/skills` | gefundene Claude-Skills (Name, Beschreibung, Pfad) |
| GET | `/v1/toolsets` | Toolset `harness` mit allen Toolnamen |
| GET/POST | `/api/sessions`, `/api/sessions/{id}` (GET/PATCH/DELETE), `/api/sessions/{id}/messages`, `/api/sessions/{id}/fork` | Session-Liste und Verlauf; Titel kommt aus der ersten Nachricht |
| POST | `/v1/runs` | `{run_id, status, session_id}`; startet den Agent-Turn |
| GET | `/v1/runs/{id}` | `status`: `queued`/`running`/`waiting_for_approval`/`completed`/`cancelled`/`failed`, `output`, `error` |
| GET | `/v1/runs/{id}/events` | SSE, jedes Event `data: {event, run_id, seq, ...}`; `Last-Event-ID` setzt fort |
| POST | `/v1/runs/{id}/approval` | `{request_id, execution_generation, choice}` → `{status: resolved|already_resolved}` |
| POST | `/v1/runs/{id}/stop` | bricht den Run ab (auch: Event-Stream schließen) |
| GET | `/api/jobs` | `{jobs: []}` |
| POST | `/api/platforms/conduit/events` | 503 `platform_unavailable` (Push-Plugin fehlt) |

Event-Typen im Stream: `run.started`, `message.delta`, `tool.started`
(`tool`, `detail`), `tool.completed` (`tool`, `detail`, `status`, `failed`),
`approval.request` (`prompt_id`, `execution_generation`, `tool`, `command`,
`description`, `summary`), `approval.responded`, `run.completed` (`output`),
`run.failed`, `run.cancelled`.

Nicht angeboten: `/v1/responses`-Streaming (Bilder/Dateien), Jobs-Verwaltung,
Clarify-Fragen, Dashboard-Routen, WebSockets (der Push-Plugin-Watch bekommt 404;
Conduit pollt dann die REST-Sessions). Deshalb bleibt Conduit im Runs-Modus.

## Getestet (Linux, Conduit-Desktop-Build aus dem Repo)

- Setup: Hermes Agent → API Server → `http://127.0.0.1:8790` + Key → „Connected to Hermes Agent." → Connect.
- Session-Liste aus dem Shim erscheint in der Sidebar; „127.0.0.1 · connected".
- Prompt „Erstelle die Datei notiz.txt mit dem Inhalt conduit ok und lies sie danach mit cat."
  → Tool-Zeile `write · write: <cwd>/notiz.txt` → Approval-Karte (Deny / Allow Once) →
  Allow Once → Tool-Zeile `bash: cat <cwd>/notiz.txt` → Approval-Karte → Allow Once →
  Antwort im Chat mit Codeblock `conduit ok`, Tool-Zusammenfassung „Explored write, bash".
- Session-Verlauf danach auch über `GET /api/sessions/{id}/messages` abrufbar.
