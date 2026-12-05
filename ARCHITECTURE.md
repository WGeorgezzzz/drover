# Drover v2 — System Architecture Specification

> Single-operator, lightweight, multi-session AI Agent workbench with unified Information Digest, Project Board, Task Tracking, AutoResearch Ablation Console, and GPU/Quota Fleet visibility.

## 1. Core Design Philosophy & Non-Goals

Drover v2 is a **clean-room rewrite** created to eliminate the inherited complexity of Drover v1 (`claudecodeui`, 1,330+ files, 9.3 MB source, 3 overlapping task systems, iframe-embedded InfoHub, and AGPL-3.0 constraints).

### Guiding Principles
1. **Single Source of Truth**: Every domain concept exists in exactly ONE SQLite table. There is only one `tasks` table, one `tracks` table, one `inbox_items` table, one `ablation_studies`/`ablation_arms` pair, and one `sessions` table.
2. **Agent-First Workbench**: The primary daily view is the parallel multi-session Agent workbench. Information Digest, Project Board, Tasks, Research/Ablations, and Compute/Quota are tightly integrated views that feed into and read from Agent execution.
3. **Human-Readable Granularity**: Match the crisp operational granularity of the user's Feishu boards (Tracks + Actions + 2-level Ablation Summary/Arms) rather than heavy 14-entity ontology graphs.
4. **Hub + Thin Host Daemon + Decoupled Collectors**:
   - `droverd` (Go single binary, `CGO_ENABLED=0`) is the central Hub: SQLite WAL storage, REST/WebSocket API, CLI session orchestration, and embedded static React frontend (`go:embed`).
   - `drover-hostd` (Go single binary, cross-compiled for Linux amd64 & Windows amd64) is an optional ultra-thin remote runner for Linux GPU servers (process execution, worktree ops, `nvidia-smi` telemetry, HTTP Range video/artifact streaming).
   - `drover` (Go CLI binary) lets any Agent (Claude, Codex, DeepSeek, etc.) programmatically manage sessions, push inbox items, update tasks, and log ablation runs via standard shell commands.
   - `collectors/` holds standalone, read-only ingestion scripts (Feishu, WeChat local DB, GPU SSH polling, Ablation sync, Quota snapshots) that push normalized JSON into `droverd` via `POST /api/v1/...`. Failures in external sources never affect core stability.
5. **Strict Complexity Ceiling**: Keep backend clean, modular, and under ~40–50 Go source files; keep frontend clean and strictly reusable with zero duplicated layout paradigms.

### Explicit Non-Goals (Do NOT Build)
- NO multi-tenant / multi-user RBAC / team permission subsystem (single-operator local-first; optional single bearer token when exposed via tunnel/Cloudflare Access).
- NO embedded full code editor / IDE (Monaco/CodeMirror), NO PRD editor, NO `<iframe>`-embedded external web apps.
- NO multi-language i18n bundle (clean Chinese-primary UI with crisp English technical terms where standard, e.g., `SOTA`, `Δ`, `Worktree`, `Seed`).
- NO native iOS/Android App Store apps (responsive Web/PWA + optional Feishu outbound notifications).
- NO Electron wrapper in v2.0 (single native binary + browser / PWA app mode).
- Runs standalone on its own port (`127.0.0.1:3020` by default) without interfering with other local agent tools.

---

## 2. Technology Stack

| Layer | Choice | Rationale |
| :--- | :--- | :--- |
| **Core Backend (`droverd`, `drover`, `drover-hostd`)** | **Go 1.24+**, `CGO_ENABLED=0` | Single static binary for Windows and Linux GPU servers; ~20–40 MB RAM; clean concurrency for multi-session streaming; zero Node/GCC requirement on remote hosts. |
| **Database** | **SQLite** via `modernc.org/sqlite` (pure Go, WAL mode, FTS5, foreign keys) | Single-file durable storage, zero external DB service, full-text search for Inbox/Tasks/Sessions. |
| **HTTP & Realtime** | Go `net/http` (1.22+ ServeMux) + `github.com/gorilla/websocket` | Minimal dependencies, predictable routing, low-latency streaming of agent events and live status updates. |
| **Frontend (`web/`)** | **React 19 + TypeScript + Vite + Tailwind CSS + Lucide React** | Fast build, strict typing, clean minimalist aesthetic; compiled `web/dist` embedded into `droverd` via `go:embed`. |
| **Collectors (`collectors/`)** | Standalone Python 3 / PowerShell scripts | Decoupled read-only adapters for local Feishu CLI, local WeChat DB reader, SSH `nvidia-smi`, and ablation sheets. |

---

## 3. Repository Layout

```text
drover/
├── ARCHITECTURE.md
├── DESIGN.md
├── API.md
├── README.md
├── go.mod
├── go.sum
├── schema/
│   └── schema.sql                 # Authoritative SQLite DDL (embedded into droverd)
├── cmd/
│   ├── droverd/main.go            # Hub daemon (HTTP/WS + SQLite + Scheduler + embedded web)
│   ├── drover/main.go             # CLI for humans & agents (session/task/inbox/ablation/host)
│   └── drover-hostd/main.go       # Thin remote host daemon (Linux/Windows single binary)
├── internal/
│   ├── config/                    # Env & JSON config loading (default 127.0.0.1:3020)
│   ├── db/                        # SQLite init, migrations, WAL, query helpers
│   ├── domain/                    # Shared Go structs & validation constants
│   ├── store/                     # Repository layer (hosts, tracks, tasks, inbox, ablation, sessions, quota)
│   ├── runner/                    # Provider adapters (claude, codex, dsh, ssh, hostd, mock) + event normalizer
│   ├── worktree/                  # Git worktree create/list/diff/merge/remove
│   ├── hub/                       # Realtime WS pubsub hub + FIFO queue worker + approval manager
│   ├── api/                       # REST + WS handlers + static embedded SPA + artifact Range streaming
│   └── seed/                      # Seed demo/real snapshot loader for first-run & tests
├── web/                           # React + TypeScript + Tailwind SPA
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
│       ├── api/                   # Typed REST + WebSocket client
│       ├── components/ui/         # Shared minimal primitives (Button, Badge, Drawer, Table, Modal, CommandPalette)
│       ├── layout/                # AppShell (60px left rail + top status/approval bar)
│       └── views/
│           ├── AgentsView.tsx     # Primary parallel multi-session workbench (single/split, queue, side-chat, handoff)
│           ├── InboxView.tsx      # Information digest (Feishu/WeChat/GitHub/Recordings -> convert to Task/Agent)
│           ├── BoardView.tsx      # Project tracks board (mirrors Feishu 内部研究与工程主线)
│           ├── TasksView.tsx      # Unified todo & action progress (ball_owner filters + dispatch to Agent)
│           ├── ResearchView.tsx   # 2-level Ablation Overview + Arm Details + Video/Diff Drawer
│           └── FleetView.tsx      # GPU hosts (WAM policy-aware) + Model/Relay quota cards
├── collectors/                    # Standalone decoupled read-only collectors
│   ├── README.md
│   ├── gpu_collect.py             # SSH nvidia-smi poller (WAM-allowed hosts only)
│   ├── wechat_collect.py          # Read-only bridge from local wechat-skill DB exporter
│   ├── feishu_collect.py          # Read-only bridge via headless Codex-package node lark-cli
│   ├── ablation_sync.py           # Syncs Feishu ablation sheet / LabWeft JSON into Drover v2
│   └── quota_collect.py           # Local Claude/Codex/sub2api read-only quota collector
├── fixtures/                      # Sanitized real-structure seed JSON derived from user's boards
└── scripts/
    ├── build.ps1                  # Builds web/dist, droverd.exe, drover.exe, drover-hostd (win+linux)
    └── verify_e2e.ps1             # Full automated backend + frontend + live server + Playwright/API verification
```

---

## 4. Provider & Multi-Host Execution Model

### 4.1 Unified CLI Protocol (No Heavy Vendor SDKs)
Every provider implements one small Go interface:
```go
type Runner interface {
    Name() string
    Discover(ctx context.Context) ProviderStatus
    RunTurn(ctx context.Context, req TurnRequest, emit func(Event)) (TurnResult, error)
}
```
Supported runners in v2.0:
1. **`claude`**: Invokes local `claude.exe` (`claude -p --output-format stream-json --verbose`, `--resume <provider_session_id>` when continuing, configurable `--model` and permission mode).
2. **`codex`**: Invokes local `codex.exe` (`codex exec --json -m <model> -C <cwd>`, `codex exec resume` when continuing).
3. **`dsh`**: Invokes local `dsh` CLI when present.
4. **`ssh`**: Runs `claude` / `codex` / shell commands over non-interactive SSH on any configured host in `hosts` table (reusing `~/.ssh/config` aliases).
5. **`hostd`**: Connects to `drover-hostd` over HTTP/WS on remote Linux servers for persistent process survival, remote worktree management, and HTTP Range artifact streaming.
6. **`mock`**: Built-in deterministic streaming runner (simulates thinking, tool call, optional approval pause, and markdown response) used by automated tests and offline UI walkthroughs.

### 4.2 Windows & WAM Environment Rules (Mandatory)
- Any Windows background process launched by Go or PowerShell scripts MUST avoid popping up visible console windows (use `CREATE_NO_WINDOW` / `SysProcAttr{HideWindow: true}` in Go, and `C:\Windows\System32\conhost.exe --headless` in PowerShell scripts).
- Any Feishu `lark-cli` invocation in collectors MUST invoke native `node <path-to-@larksuite/cli/scripts/run.js>` (configured via `DROVER_LARK_CLI_JS`) — NEVER `lark-cli.cmd`.
- **WAM GPU Group Policy**:
  - Allowed H-series & shared GPUs: `H20-1`, `H20-2`, `H20-3`, `H20-96-1`, `H20-96-2`, `H20-96-3`, `H200-1`, `H200-2`, and `4090-*` / `4090-48-*`.
  - **Policy-Excluded (DO NOT schedule or auto-dispatch)**: `H200-*`, `H20-*`, `5090-16..19`, and `5090D-*` outside `1..6` (`5090D-1..6` and `5090-12..15` are WAM-allowed). In `hosts`, mark restricted nodes as `policy = 'restricted'` if ever listed, and never auto-poll or dispatch jobs to them by default.

### 4.3 Parallel Session Capabilities
- **Worktree Isolation**: Creating a session can optionally check out a dedicated Git worktree (`<repo>/.drover-worktrees/<branch>`) so parallel agents never clobber files.
- **Persistent FIFO Queue**: Messages submitted while a session is `running` are persisted in `session_queue`. Users can pause the queue, reorder/delete pending items, or mark an item as `steer` (priority next turn).
- **Side-Chat Branching**: Any main session can open a linked `kind = 'side_chat'` session (`parent_session_id`) seeded with a bounded context summary; responses can be inserted back into the main composer as a draft without auto-sending.
- **Cross-Provider Handoff**: One-click `POST /api/v1/sessions/{id}/handoff` generates a structured handoff packet (goal, cwd/worktree, git diff summary, recent key messages, remaining queue) and creates a new session on a chosen target provider/model (e.g., Claude -> Codex).
- **Inter-Agent Bridge (`drover` CLI)**: Any agent can invoke `drover session list|read|create|send|wait|handoff` against `DROVER_ADDR` so parallel sessions can coordinate cleanly across providers.
- **Global Approval Queue**: Whenever a runner requests approval (or a mock/interactive tool gate fires), an `approvals` row is created, broadcasted via WebSocket, and surfaced in the persistent top approval drawer across ALL views.

---

## 5. Security & Operational Boundaries

- Default bind address: `127.0.0.1:3020` (loopback only).
- Optional remote access bearer token (`DROVER_TOKEN`): when bound beyond loopback or proxied via Cloudflare Access / Tailscale, all `/api/*` endpoints enforce authentication.
- Artifact streaming (`GET /api/v1/artifacts/stream?path=...`) strictly validates paths against configured allowed roots (`DROVER_ALLOWED_ROOTS`, defaulting to the current working directory and registered workspace/worktree paths) to prevent path traversal, and supports HTTP `Range` headers for smooth `.mp4` playback.
- Secrets (API keys, Feishu/Cloudflare tokens, OAuth tokens) are NEVER stored in the repo or returned in API responses or logs.
