# Drover v2 · 驭手

> Single-binary personal Agent & Research Workbench — Go + SQLite + React/TypeScript + Embedded [Paseo](https://paseo.sh/) Workbench.

Drover v2 is a ground-up rewrite designed as a lightweight, self-hosted command center for coding agents, daily project cockpits, research ablations, and GPU fleets. Six views share a single SQLite database with real-time WebSocket sync and zero heavy runtime dependencies.

## Highlights

- **Single-Binary Architecture (`droverd`)**: Embedded static React/TypeScript frontend (`go:embed`), pure-Go SQLite (`modernc.org/sqlite`, `CGO_ENABLED=0`), REST + WebSocket API, and headless process management.
- **Embedded Paseo Workbench (`/`)**: Mounts Paseo's official web frontend same-origin (`/_paseo/`, `/_expo/`, and `/ws` reverse proxy to local `paseo daemon`) so both local HTTP and remote HTTPS origins work seamlessly with zero mixed-content issues.
- **Six Integrated Views**:
  1. **工作台 (`/`)**: Embedded Paseo multi-provider agent workspace (Claude Code, Codex, Antigravity, etc.).
  2. **信息 (`/inbox`)**: Unified inbox with FTS5 full-text search, deduplicated ingestion, archiving, and one-click task conversion or Paseo dispatch.
  3. **看板 (`/board`)**: Dual-schema cockpit for internal R&D tracks and external partnerships, KPI risk filters, DDL urgency highlights, grouping / table / kanban views, and optional bidirectional Feishu Base write-back.
  4. **任务 (`/tasks`)**: Responsibility-oriented daily action list (Ball on Me / Waiting / Overdue / Stale), collapsible daily patrol brief, quick-add, and direct agent dispatch.
  5. **研究 (`/research`)**: Live AI sessions + active GPU jobs overview strip, dynamic project-line overview grid with drill-down into ablation studies, arms, seeds, takeaways, and native `Range` image/video evidence preview.
  6. **算力 (`/fleet`)**: GPU cluster heartbeats, utilization bars, restricted-host safety policy, and multi-provider quota tracking.
- **CLI & Remote Executor**:
  - `drover`: CLI client for humans and agents (`status`, `session`, `task`, `inbox`, `ablation`, `host`).
  - `drover-hostd`: Remote Linux/Windows executor supporting worktrees, streaming turns, replay on reconnect, and HTTP `Range` artifact proxy.
- **Zero-Trust Remote Deployment**: Built-in origin verification for Cloudflare Access (`Cf-Access-Jwt-Assertion` + `Cf-Access-Authenticated-User-Email` allowlist via `DROVER_ALLOWED_EMAILS`) or Bearer token (`DROVER_TOKEN`), fail-closed on non-loopback hosts.

## Quick Start

Requirements: Go 1.24+, Node.js 22+/24+, Git.

```powershell
# Build all binaries (droverd, drover, drover-hostd Windows & Linux)
.\scripts\build.ps1

# Launch with demo seed data
.\bin\droverd.exe --seed
```

Open `http://127.0.0.1:3020/`.

For a clean production database without demo fixtures:

```powershell
.\bin\droverd.exe -listen 127.0.0.1:3020 -db drover.db
```

## Configuration & Collectors

Copy `.env.production.example` to `.env.production` (gitignored) to configure optional integrations:

- `DROVER_ALLOWED_EMAILS`: Comma-separated email allowlist for Cloudflare Access remote logins (required for non-loopback hosts without `DROVER_TOKEN`).
- `DROVER_TOKEN`: Optional Bearer token authentication for API/CLI access.
- `DROVER_ALLOWED_ROOTS`: Allowed filesystem roots for artifact previews (`GET /api/v1/artifacts/stream`).
- Optional read-only Python collectors in `collectors/` (configured via `collectors.json`): GPU fleet, quota snapshots, Feishu Base / Sheet sync, InfoHub / Minutes inbox sync, and ARK Studio sync. See [collectors/README.md](collectors/README.md).

### Production Supervision (Windows)

`scripts/start_production.ps1` loads `.env.production` and supervises `bin/droverd.exe` with single-instance mutex protection. On Windows, launch via headless `conhost.exe` in Task Scheduler to avoid visible console windows:

```powershell
C:\Windows\System32\conhost.exe --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_production.ps1
```

## CLI Examples

```powershell
.\bin\drover.exe status
.\bin\drover.exe task list
.\bin\drover.exe inbox push --source manual --title "Follow up" --body "Verify eval logs"
.\bin\drover.exe ablation log --study <study-id> --arm "baseline" --change "init" --metric "92.4%"
.\bin\drover.exe host list
```

## Verification

```powershell
.\scripts\verify_e2e.ps1
```

Runs Go unit/API tests, Python collector tests, TypeScript typecheck (`tsc --noEmit`), frontend unit tests, and full live headless browser + CLI + WebSocket + media range verification.

## Documentation

- [Architecture](ARCHITECTURE.md)
- [API Reference](API.md)
- [Design Notes](DESIGN.md)
- [Collectors Guide](collectors/README.md)

## License

Copyright (C) 2026 WGeorgezzzz

Licensed under the [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE). See [NOTICE](NOTICE) for details.
