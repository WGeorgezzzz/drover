-- Drover v2 Authoritative SQLite Schema (Single Source of Truth)
-- Requires: PRAGMA foreign_keys = ON; PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS hosts (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    ssh_alias       TEXT NOT NULL DEFAULT '',
    os              TEXT NOT NULL DEFAULT 'linux',         -- windows | linux | darwin
    mode            TEXT NOT NULL DEFAULT 'ssh',           -- local | ssh | hostd
    endpoint        TEXT NOT NULL DEFAULT '',              -- optional http://host:port for hostd
    gpu_tier        TEXT NOT NULL DEFAULT 'local',         -- local | H200 | H20 | 4090 | other
    policy          TEXT NOT NULL DEFAULT 'allowed',       -- allowed | restricted
    status          TEXT NOT NULL DEFAULT 'offline',       -- online | offline | degraded
    gpus_json       TEXT NOT NULL DEFAULT '[]',            -- [{index,name,vram_used_mb,vram_total_mb,util_pct,temp_c,jobs}]
    last_seen_at    TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    host_id TEXT REFERENCES hosts(id) ON DELETE RESTRICT,
    is_git INTEGER NOT NULL DEFAULT 0,
    default_branch TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('heartbeat','new_session')),
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    workspace_id TEXT REFERENCES workspaces(id) ON DELETE CASCADE,
    host_id TEXT REFERENCES hosts(id) ON DELETE RESTRICT,
    provider TEXT NOT NULL DEFAULT 'mock',
    model TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL,
    interval_minutes INTEGER NOT NULL CHECK(interval_minutes BETWEEN 1 AND 525600),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
    last_run_at TEXT NOT NULL DEFAULT '',
    next_run_at TEXT NOT NULL,
    last_status TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_schedules_due ON schedules(enabled,next_run_at);

CREATE TABLE IF NOT EXISTS tracks (
    id              TEXT PRIMARY KEY,
    domain          TEXT NOT NULL DEFAULT '',              -- e.g. '1 · INTACT / SADL 表征与策略'
    title           TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',        -- active | paused | done | archived
    priority        TEXT NOT NULL DEFAULT 'P1',            -- P0 | P1 | P2
    owner           TEXT NOT NULL DEFAULT '王樵之',
    summary_metric  TEXT NOT NULL DEFAULT '',
    blocker         TEXT NOT NULL DEFAULT '',
    ddl             TEXT NOT NULL DEFAULT '',
    repo_path       TEXT NOT NULL DEFAULT '',
    host_id         TEXT REFERENCES hosts(id) ON DELETE SET NULL,
    links_json      TEXT NOT NULL DEFAULT '[]',            -- [{label,url}]
    meta_json       TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id                  TEXT PRIMARY KEY,
    title               TEXT NOT NULL,
    provider            TEXT NOT NULL,                     -- claude | codex | dsh | agy | mock
    model               TEXT NOT NULL DEFAULT '',
    host_id             TEXT REFERENCES hosts(id) ON DELETE SET NULL,
    cwd                 TEXT NOT NULL DEFAULT '',
    worktree_branch     TEXT NOT NULL DEFAULT '',
    worktree_path       TEXT NOT NULL DEFAULT '',
    parent_session_id   TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    kind                TEXT NOT NULL DEFAULT 'main',      -- main | side_chat
    status              TEXT NOT NULL DEFAULT 'idle',      -- idle | running | needs_approval | error | archived
    permission_mode     TEXT NOT NULL DEFAULT 'default',   -- default | auto_approve | plan
    queue_paused        INTEGER NOT NULL DEFAULT 0,
    track_id            TEXT REFERENCES tracks(id) ON DELETE SET NULL,
    task_id             TEXT,                              -- linked task (no circular FK constraint)
    arm_id              TEXT,                              -- linked ablation arm
    provider_session_id TEXT NOT NULL DEFAULT '',
    token_in            INTEGER NOT NULL DEFAULT 0,
    token_out           INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_messages (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role            TEXT NOT NULL,                         -- user | assistant | system | tool
    content         TEXT NOT NULL DEFAULT '',
    tool_calls_json TEXT NOT NULL DEFAULT '[]',            -- [{id,name,input,output,status,duration_ms}]
    artifacts_json  TEXT NOT NULL DEFAULT '[]',            -- [{label,path,kind}]
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_messages_session ON session_messages(session_id, created_at);

CREATE TABLE IF NOT EXISTS session_queue (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    content         TEXT NOT NULL,
    mode            TEXT NOT NULL DEFAULT 'queued',        -- queued | steer
    status          TEXT NOT NULL DEFAULT 'pending',       -- pending | running | done | cancelled
    position        INTEGER NOT NULL DEFAULT 0,
    source_session_id TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_queue_session ON session_queue(session_id, status, position);

CREATE TABLE IF NOT EXISTS approvals (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    tool_name       TEXT NOT NULL,
    summary         TEXT NOT NULL,
    payload_json    TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'pending',       -- pending | approved | denied
    created_at      TEXT NOT NULL,
    resolved_at     TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, created_at);

CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    track_id        TEXT REFERENCES tracks(id) ON DELETE SET NULL,
    status          TEXT NOT NULL DEFAULT 'todo',          -- inbox | todo | in_progress | waiting | done | cancelled
    priority        TEXT NOT NULL DEFAULT 'P1',            -- P0 | P1 | P2
    ball_owner      TEXT NOT NULL DEFAULT 'me',            -- me | agent | other
    assignee        TEXT NOT NULL DEFAULT '王樵之',
    category        TEXT NOT NULL DEFAULT 'internal',      -- internal | external | research
    next_step       TEXT NOT NULL DEFAULT '',
    due_date        TEXT NOT NULL DEFAULT '',
    source_type     TEXT NOT NULL DEFAULT 'manual',        -- manual | feishu | wechat | github | recording | research
    source_ref      TEXT NOT NULL DEFAULT '',
    source_url      TEXT NOT NULL DEFAULT '',
    meta_json       TEXT NOT NULL DEFAULT '{}',
    session_id      TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_owner ON tasks(status, ball_owner, priority);

CREATE TABLE IF NOT EXISTS inbox_items (
    id                  TEXT PRIMARY KEY,
    source              TEXT NOT NULL,                     -- feishu | wechat | github | recording | manual
    source_key          TEXT NOT NULL UNIQUE,              -- idempotent deduplication key
    channel             TEXT NOT NULL DEFAULT '',
    sender              TEXT NOT NULL DEFAULT '',
    title               TEXT NOT NULL,
    body                TEXT NOT NULL DEFAULT '',
    url                 TEXT NOT NULL DEFAULT '',
    topic               TEXT NOT NULL DEFAULT '未分类',
    digest              TEXT NOT NULL DEFAULT '',
    kind                TEXT NOT NULL DEFAULT 'note',      -- decision | todo | question | event | digest | resource | announcement | topic | note
    priority            TEXT NOT NULL DEFAULT 'P2',        -- P0 | P1 | P2 | P3
    ai_organized        INTEGER NOT NULL DEFAULT 0,        -- 1 = InfoHub/Agent card, 0 = raw message
    tags_json           TEXT NOT NULL DEFAULT '[]',
    meta_json           TEXT NOT NULL DEFAULT '{}',
    triage_status       TEXT NOT NULL DEFAULT 'unread',    -- unread | triaged | converted | archived
    converted_task_id   TEXT REFERENCES tasks(id) ON DELETE SET NULL,
    occurred_at         TEXT NOT NULL,
    ingested_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_inbox_triage ON inbox_items(triage_status, source, occurred_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS inbox_fts USING fts5(
    title,
    body,
    topic,
    digest,
    channel,
    sender,
    content='inbox_items',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS inbox_ai AFTER INSERT ON inbox_items BEGIN
    INSERT INTO inbox_fts(rowid, title, body, topic, digest, channel, sender)
    VALUES (new.rowid, new.title, new.body, new.topic, new.digest, new.channel, new.sender);
END;

CREATE TRIGGER IF NOT EXISTS inbox_ad AFTER DELETE ON inbox_items BEGIN
    INSERT INTO inbox_fts(inbox_fts, rowid, title, body, topic, digest, channel, sender)
    VALUES ('delete', old.rowid, old.title, old.body, old.topic, old.digest, old.channel, old.sender);
END;

CREATE TRIGGER IF NOT EXISTS inbox_au AFTER UPDATE ON inbox_items BEGIN
    INSERT INTO inbox_fts(inbox_fts, rowid, title, body, topic, digest, channel, sender)
    VALUES ('delete', old.rowid, old.title, old.body, old.topic, old.digest, old.channel, old.sender);
    INSERT INTO inbox_fts(rowid, title, body, topic, digest, channel, sender)
    VALUES (new.rowid, new.title, new.body, new.topic, new.digest, new.channel, new.sender);
END;

CREATE TABLE IF NOT EXISTS ablation_studies (
    id              TEXT PRIMARY KEY,
    track_id        TEXT REFERENCES tracks(id) ON DELETE SET NULL,
    dataset_task    TEXT NOT NULL,
    eval_protocol   TEXT NOT NULL DEFAULT '',
    sota_arm        TEXT NOT NULL DEFAULT '',
    sota_score      TEXT NOT NULL DEFAULT '',
    baseline_arm    TEXT NOT NULL DEFAULT '',
    baseline_score  TEXT NOT NULL DEFAULT '',
    delta_text      TEXT NOT NULL DEFAULT '',
    owner           TEXT NOT NULL DEFAULT '',
    takeaways       TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'active',        -- active | done | parked
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ablation_arms (
    id                  TEXT PRIMARY KEY,
    study_id            TEXT NOT NULL REFERENCES ablation_studies(id) ON DELETE CASCADE,
    parent_arm_id       TEXT REFERENCES ablation_arms(id) ON DELETE SET NULL,
    arm_name            TEXT NOT NULL,
    single_change       TEXT NOT NULL DEFAULT '',
    primary_metric      TEXT NOT NULL DEFAULT '',
    aux_metric          TEXT NOT NULL DEFAULT '',
    delta_vs_baseline   TEXT NOT NULL DEFAULT '',
    seeds_done          INTEGER NOT NULL DEFAULT 0,
    seeds_total         INTEGER NOT NULL DEFAULT 0,
    seed_details_json   TEXT NOT NULL DEFAULT '[]',        -- [{seed,status,score,host,log_path}]
    status              TEXT NOT NULL DEFAULT 'done',      -- queued | running | done | failed | discarded
    confound_warning    TEXT NOT NULL DEFAULT '',          -- optional warning if eval gate / seed unpaired
    host_id             TEXT REFERENCES hosts(id) ON DELETE SET NULL,
    session_id          TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    data_source         TEXT NOT NULL DEFAULT '',
    artifacts_json      TEXT NOT NULL DEFAULT '[]',        -- [{label,kind,path}] kind: video|image|diff|json|markdown
    owner               TEXT NOT NULL DEFAULT '',
    run_date            TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ablation_arms_study ON ablation_arms(study_id, status);

CREATE TABLE IF NOT EXISTS quota_snapshots (
    id              TEXT PRIMARY KEY,
    provider        TEXT NOT NULL,                         -- claude | codex | sub2api | gemini | deepseek
    account_label   TEXT NOT NULL,
    window_label    TEXT NOT NULL DEFAULT '',
    used_pct        REAL NOT NULL DEFAULT 0,
    remaining_text  TEXT NOT NULL DEFAULT '',
    reset_at        TEXT NOT NULL DEFAULT '',
    stale           INTEGER NOT NULL DEFAULT 0,
    raw_json        TEXT NOT NULL DEFAULT '{}',
    captured_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_quota_provider ON quota_snapshots(provider, captured_at DESC);

CREATE TABLE IF NOT EXISTS learning_items (
    id              TEXT PRIMARY KEY,
    source          TEXT NOT NULL DEFAULT 'manual',        -- shanqiao | wechat | feishu | local_ai | manual | web
    source_key      TEXT NOT NULL UNIQUE,                  -- idempotent dedup key (url / arxiv / source:channel:id)
    category        TEXT NOT NULL DEFAULT 'emerging',      -- foundation | rl | control | emerging | hardware | tool
    gap_focus       TEXT NOT NULL DEFAULT '',              -- fine-grained gap tag (e.g. 'RL骨架', 'MBRL·BPTT', '运控·控制论', 'ACP·Contact')
    status          TEXT NOT NULL DEFAULT 'to_learn',      -- to_learn | learning | learned | archived
    priority        TEXT NOT NULL DEFAULT 'P1',            -- P0 | P1 | P2
    title           TEXT NOT NULL,
    summary         TEXT NOT NULL DEFAULT '',              -- concise takeaway / why worth learning
    notes           TEXT NOT NULL DEFAULT '',              -- full context, group critiques, personal study notes
    url             TEXT NOT NULL DEFAULT '',
    channel         TEXT NOT NULL DEFAULT '',              -- group/chat/source name
    sender          TEXT NOT NULL DEFAULT '',              -- recommender name (e.g. 徐灵昀, 王樵之George, 孙俊涵)
    tags_json       TEXT NOT NULL DEFAULT '[]',
    meta_json       TEXT NOT NULL DEFAULT '{}',            -- {extra_urls, groups, mention_count, arxiv_id, curated, user_edited}
    occurred_at     TEXT NOT NULL,
    ingested_at     TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_learning_status_cat ON learning_items(status, category, priority, occurred_at DESC);

CREATE TABLE IF NOT EXISTS learning_entries (
    id            TEXT PRIMARY KEY,
    block_id      TEXT REFERENCES learning_items(id) ON DELETE SET NULL,
    source_key    TEXT NOT NULL UNIQUE,                  -- canonical url key (arxiv:/gh:/bili:/x:/wxart:/url:)
    review_status TEXT NOT NULL DEFAULT 'pending',       -- pending | accepted | needs_review | rejected
    review_score  INTEGER NOT NULL DEFAULT 0,            -- 0..100 AI score
    review_reason TEXT NOT NULL DEFAULT '',              -- AI review justification
    kind          TEXT NOT NULL DEFAULT 'article',       -- paper | repo | blog | video | post | doc | article
    title         TEXT NOT NULL DEFAULT '',              -- fetched + AI cleaned title
    summary       TEXT NOT NULL DEFAULT '',              -- concise Chinese takeaway
    url           TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT 'wechat',        -- wechat | feishu | shanqiao | manual | web
    channel       TEXT NOT NULL DEFAULT '',              -- primary channel/group
    sender        TEXT NOT NULL DEFAULT '',              -- canonical primary recommender
    raw_text      TEXT NOT NULL DEFAULT '',              -- original chat excerpt
    tags_json     TEXT NOT NULL DEFAULT '[]',
    mentions_json TEXT NOT NULL DEFAULT '[]',            -- [{sender, channel, source, shared_at, comment}]
    meta_json     TEXT NOT NULL DEFAULT '{}',
    occurred_at   TEXT NOT NULL,
    ingested_at   TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_learning_entries_block ON learning_entries(block_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_learning_entries_review ON learning_entries(review_status, occurred_at DESC);

CREATE TABLE IF NOT EXISTS learning_people (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,                   -- canonical display name
    aliases_json TEXT NOT NULL DEFAULT '[]',             -- alias list (wxid, nickname, group suffix)
    pinned       INTEGER NOT NULL DEFAULT 0,             -- 1 = shown as top quick tab
    pinned_by    TEXT NOT NULL DEFAULT 'user',           -- user | ai_suggested
    note         TEXT NOT NULL DEFAULT '',               -- expertise / reason
    sort_order   INTEGER NOT NULL DEFAULT 100,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS learning_categories (
    slug        TEXT PRIMARY KEY,                        -- dynamic slug (e.g. foundation, rl, control, optics, real2sim)
    label       TEXT NOT NULL,                           -- Chinese display label (e.g. 基础与数学, 光学与光子学)
    description TEXT NOT NULL DEFAULT '',                -- short scope hint for UI & LLM classifier
    tone        TEXT NOT NULL DEFAULT 'blue',            -- purple | blue | green | amber | teal | rose | indigo | slate
    sort_order  INTEGER NOT NULL DEFAULT 100,
    managed_by  TEXT NOT NULL DEFAULT 'ai',              -- user | ai | seed
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS learning_fts USING fts5(
    title,
    summary,
    notes,
    gap_focus,
    channel,
    sender,
    content='learning_items',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS learning_ai AFTER INSERT ON learning_items BEGIN
    INSERT INTO learning_fts(rowid, title, summary, notes, gap_focus, channel, sender)
    VALUES (new.rowid, new.title, new.summary, new.notes, new.gap_focus, new.channel, new.sender);
END;

CREATE TRIGGER IF NOT EXISTS learning_ad AFTER DELETE ON learning_items BEGIN
    INSERT INTO learning_fts(learning_fts, rowid, title, summary, notes, gap_focus, channel, sender)
    VALUES ('delete', old.rowid, old.title, old.summary, old.notes, old.gap_focus, old.channel, old.sender);
END;

CREATE TRIGGER IF NOT EXISTS learning_au AFTER UPDATE ON learning_items BEGIN
    INSERT INTO learning_fts(learning_fts, rowid, title, summary, notes, gap_focus, channel, sender)
    VALUES ('delete', old.rowid, old.title, old.summary, old.notes, old.gap_focus, old.channel, old.sender);
    INSERT INTO learning_fts(rowid, title, summary, notes, gap_focus, channel, sender)
    VALUES (new.rowid, new.title, new.summary, new.notes, new.gap_focus, new.channel, new.sender);
END;

CREATE TABLE IF NOT EXISTS collector_runs (
    name              TEXT PRIMARY KEY,
    last_started_at   TEXT NOT NULL DEFAULT '',
    last_ok_at        TEXT NOT NULL DEFAULT '',
    last_err_at       TEXT NOT NULL DEFAULT '',
    last_error        TEXT NOT NULL DEFAULT '',
    consecutive_fails INTEGER NOT NULL DEFAULT 0,
    last_duration_ms  INTEGER NOT NULL DEFAULT 0,
    updated_at        TEXT NOT NULL DEFAULT ''
);
