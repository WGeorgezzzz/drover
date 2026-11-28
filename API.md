# Drover v2 — REST, WebSocket, CLI & Host Daemon API Specification

All HTTP API routes are served under `/api/v1/` by `droverd` (default `http://127.0.0.1:3020`).
When `DROVER_TOKEN` is set, requests must include `Authorization: Bearer <token>` (or `?token=<token>` for WebSocket / `<video>` Range streaming).
All responses return JSON `{ "ok": true, "data": ... }` on success or `{ "ok": false, "error": { "code": "...", "message": "..." } }` on error.

---

## 1. System & Health

- `GET /api/v1/health`
  - Returns `{ version, uptime_sec, db_path, providers: [...], counts: { active_sessions, pending_approvals, unread_inbox, tasks_ball_me, running_arms } }`.
- `GET /api/v1/providers`
  - Runs local CLI discovery (`claude`, `codex`, `dsh`, `agy`, `mock`) and returns availability, resolved binary paths, and default models.
- `GET /api/v1/search?q=<query>`
  - Unified search for Command Palette (`Ctrl+K`) across `sessions`, `tasks`, `tracks`, `inbox_items` (FTS5), and `ablation_studies`.

---

## 2. Agent Workbench (Sessions, Queue, Side-Chat, Handoff, Approvals)

- `GET /api/v1/sessions?status=&track_id=&host_id=&kind=`
  - Lists sessions with pending queue count and pending approval count.
- `POST /api/v1/sessions`
  - Body: `{ title, provider, model, host_id, cwd, create_worktree, worktree_branch, base_branch, parent_session_id, kind, permission_mode, track_id, task_id, arm_id, initial_prompt }`.
  - If `create_worktree=true`, creates an isolated Git worktree via `internal/worktree` before starting.
  - If `initial_prompt` is non-empty, immediately enqueues and starts execution asynchronously.
- `GET /api/v1/sessions/{id}`
  - Returns session metadata, messages (`session_messages`), queued items (`session_queue`), pending approvals, and linked side-chats.
- `PATCH /api/v1/sessions/{id}`
  - Updates `title`, `model`, `permission_mode`, `queue_paused`, `status` (e.g., archive), `track_id`, `task_id`, `arm_id`.
- `POST /api/v1/sessions/{id}/messages`
  - Body: `{ content, mode: "send" | "queued" | "steer" }`.
  - If idle and `mode="send"` (and queue not paused), starts turn immediately; if busy, persists to `session_queue` in FIFO order (or front if `steer`).
- `POST /api/v1/sessions/{id}/stop`
  - Cancels the active running turn cleanly (leaves queued items intact unless explicitly cleared).
- `DELETE /api/v1/sessions/{id}/queue/{queue_id}`
  - Removes a pending item from the persistent queue.
- `POST /api/v1/sessions/{id}/side-chat`
  - Creates a `kind="side_chat"` session with `parent_session_id={id}` seeded with a compact context summary of the parent conversation.
- `POST /api/v1/sessions/{id}/handoff`
  - Body: `{ target_provider, target_model, target_host_id, note }`.
  - Builds a structured handoff summary (goal, cwd/worktree, git status/diff summary, recent messages, pending queue) and spawns a new main session on the target provider.
- `GET /api/v1/sessions/{id}/worktree/diff`
  - Returns `git status --short` and `git diff` summary for the session's cwd/worktree.
- `POST /api/v1/sessions/{id}/worktree/merge`
  - Merges the isolated worktree branch back or reports conflicts cleanly.
- `GET /api/v1/approvals?status=pending`
  - Global unified approval queue across all sessions.
- `POST /api/v1/approvals/{id}/resolve`
  - Body: `{ decision: "approved" | "denied", note }`. Unblocks waiting runner immediately and broadcasts WS event.

---

## 3. Information Digest (Inbox)

- `GET /api/v1/inbox?source=&triage_status=&topic=&q=&limit=100`
  - Supports FTS5 full-text search (`q`) and grouped topic summaries.
- `POST /api/v1/ingest`
  - Body: `{ items: [{ source, source_key, channel, sender, title, body, url, topic, digest, occurred_at }] }`.
  - Idempotent upsert by `source_key`; returns `{ inserted, updated }`.
- `PATCH /api/v1/inbox/{id}`
  - Updates `triage_status`, `topic`, `digest`.
- `POST /api/v1/inbox/{id}/convert-task`
  - Body: `{ title, track_id, priority, ball_owner, next_step, due_date, dispatch_agent?: { provider, model, host_id, cwd } }`.
  - Atomically creates a `tasks` row, sets `inbox_items.triage_status='converted'` and `converted_task_id`, and optionally launches an Agent session.

---

## 4. Project Board (Tracks)

- `GET /api/v1/tracks?domain=&status=`
  - Returns tracks enriched with counts: `open_tasks_count`, `active_sessions_count`, `studies_count`.
- `POST /api/v1/tracks` / `PATCH /api/v1/tracks/{id}` / `DELETE /api/v1/tracks/{id}`
  - Full CRUD for research/engineering tracks.

---

## 5. Tasks & Todos (Single Source of Truth)

- `GET /api/v1/tasks?ball_owner=&status=&track_id=&priority=&category=`
  - Returns tasks enriched with `track_title` and live `session_status`.
- `POST /api/v1/tasks` / `PATCH /api/v1/tasks/{id}` / `DELETE /api/v1/tasks/{id}`
- `POST /api/v1/tasks/{id}/dispatch`
  - Body: `{ provider, model, host_id, cwd, create_worktree, prompt }`.
  - Creates a linked Agent session, binds `tasks.session_id`, sets `tasks.status='in_progress'` and `tasks.ball_owner='agent'`.
  - When the bound session hits `needs_approval` or finishes a turn requiring human review, `droverd` automatically flips `tasks.ball_owner='me'` (or notifies UI via WS).

---

## 6. Research & Ablation Console

- `GET /api/v1/ablation/studies?track_id=&status=`
  - Returns Tier-1 Study overview rows enriched with `arms_count`, `running_arms_count`, `failed_arms_count`.
- `POST /api/v1/ablation/studies` / `PATCH /api/v1/ablation/studies/{id}`
- `GET /api/v1/ablation/studies/{id}/arms`
  - Returns Tier-2 Arm detail rows for the selected study.
- `POST /api/v1/ablation/arms` / `PATCH /api/v1/ablation/arms/{id}`
- `POST /api/v1/ablation/sync`
  - Bulk idempotent upsert of studies and arms (used by `collectors/ablation_sync.py` and `drover ablation log`).
- `POST /api/v1/ablation/arms/{id}/dispatch`
  - Body: `{ action: "fill_seeds" | "debug_failure" | "new_ablation", provider, model, host_id, cwd, extra_prompt }`.
  - Automatically constructs a context-rich prompt with study protocol, arm delta, missing/failed seeds, and data paths, creates a linked Task + Agent Session, and starts it.

---

## 7. Compute Fleet, Quotas & Artifact Streaming

- `GET /api/v1/hosts` / `POST /api/v1/hosts` / `PATCH /api/v1/hosts/{id}`
- `POST /api/v1/hosts/{id}/heartbeat`
  - Pushes fresh `status`, `gpus_json`, `last_seen_at` from `drover-hostd` or `collectors/gpu_collect.py`.
- `GET /api/v1/quota` / `POST /api/v1/quota/snapshot`
  - Lists latest snapshots per `(provider, account_label)` with server-computed staleness flag (>30 min old).
- `GET /api/v1/artifacts/stream?path=<abs_or_workspace_path>`
  - Streams local `.mp4`, `.png`, `.jpg`, `.svg`, `.json`, `.md`, `.log` files using `http.ServeContent` (native HTTP `Range` support for video seeking). Strictly rejects paths outside configured allowed roots.

---

## 8. Realtime WebSocket (`/api/v1/ws`)

Server broadcasts JSON envelopes:
```json
{ "type": "session.event" | "session.updated" | "approval.created" | "approval.resolved" | "task.updated" | "inbox.updated" | "ablation.updated" | "host.updated" | "quota.updated", "payload": { ... }, "ts": "2026-11-28T02:00:00Z" }
```
Frontend maintains an auto-reconnecting WebSocket client that updates live transcripts, status dots, approval badges, and fleet stats without full-page reloads.

---

## 9. `drover` CLI Commands (For Humans & Agent Self-Orchestration)

`DROVER_ADDR` defaults to `http://127.0.0.1:3020`.
- `drover status`
- `drover session list|create|read|send|wait|handoff`
- `drover task list|create|update|dispatch`
- `drover inbox push --source ... --title ... --body ...`
- `drover ablation log --study ... --arm ... --change ... --metric ... --delta ... --status ...`
- `drover host list|heartbeat`

---

## Workspace and schedule APIs

All routes below use the `/api/v1` prefix and the existing JSON envelope.

| Method and resource | Request and result |
| --- | --- |
| `GET, POST /workspaces` | List projects or register `{name,path,host_id?}`. Local paths are checked for Git metadata. |
| `GET, PATCH, DELETE /workspaces/{id}` | Read, edit or unregister a project. Deletion removes its schedules and retains the directory and sessions. |
| `POST /sessions` | Optional `workspace_id` supplies the host and cwd. |
| `GET /sessions/{id}/files?subpath=…` | Relative directory entries, UTF-8 preview up to 128 KiB, or media metadata. `/files/stream` serves image/video bytes with Range support. Bare SSH hosts use POSIX Python 3. |
| `POST /sessions/{id}/exec` | `{command}` executes in the worktree or cwd. Returns `exit_code, stdout, stderr, duration_ms, truncated`. Output is capped at 256 KiB per stream and recorded as a transcript tool card. |
| `POST /sessions/{id}/ask-peer` | `{target_session_id,prompt,wait?}`. Returns the target queue ID as `turn_id`. A waiting caller receives the correlated response or a timeout after 30 seconds. Completion posts a reply card to the source even if the caller disconnected. |
| `GET, POST /schedules` | List or create `{name,kind,prompt,interval_minutes,enabled?}`. Heartbeats require a session. New sessions require a workspace and accept provider/model and its host. |
| `PATCH, DELETE /schedules/{id}` | Edit, pause, resume or remove a schedule. |
| `POST /schedules/{id}/run` | Enqueue immediately, including for paused schedules. Returns the queue entry. Automatic dispatch checks due schedules every 15 seconds. Both paths preserve the session queue's pause state. |

Provider processes receive `DROVER_SESSION_ID`, `DROVER_ADDR` and a CLI search path. Install the CLI alongside the daemon. For SSH, place it in `~/.local/bin` or set `DROVER_BIN_DIR` on the remote host. Configure a reachable Hub address and Hub token on remote hosts that need authenticated CLI collaboration.

## 10. `drover-hostd` Thin Remote Daemon Protocol

Listens on `--listen 127.0.0.1:3021` (intended for SSH port-forward or tailnet access, protected by `--token`):
- `GET /health`
- `GET /gpus` (runs `nvidia-smi --query-gpu=... --format=csv,noheader,nounits`)
- `POST /exec/stream` (runs local CLI command in specified `cwd` and streams NDJSON events)
- `GET /artifacts/stream?path=...` (HTTP Range file streaming under allowed roots)
