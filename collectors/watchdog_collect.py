#!/usr/bin/env python3
"""Deterministic Drover health watchdog + event-triggered Paseo Auto-Repair dispatcher.

Zero LLM tokens when healthy. Runs periodically under droverd's collector scheduler:
1. Inspects /api/v1/health/collectors, /api/v1/quota, /api/v1/hosts, drover.db freshness,
   systemd unit health, disk space, and repo-vs-/opt collector drift.
2. For persistent auto-fixable collector/sync bugs (with 2h per-signature cooldown &
   single-flight check), launches a bounded Paseo Auto-Repair agent that may fix
   collector bugs ONLY after unit/Go tests pass and backups are taken, then reports
   via Feishu.
3. For external/infra-only warnings (disk, Windows asleep, remote SSH), sends a
   deduped Feishu alert without burning LLM tokens.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from common import parser, request

OWNER_OPEN_ID = os.getenv("DROVER_OWNER_OPEN_ID", "ou_6d5c3f4bef3510b36049813bf38848d1")
REPO_DIR = Path(os.getenv("DROVER_REPO_DIR", "/srv/drover/workspace/projects/drover"))
OPT_COLLECTORS_DIR = Path(os.getenv("DROVER_COLLECTORS_DIR", "/opt/drover/collectors"))
DROVER_DB = Path(os.getenv("DROVER_DB", "/opt/drover/drover.db"))
INFOHUB_DB = Path(os.getenv("DROVER_INFOHUB_DB", "/opt/infohub/data/hub.db"))
ABLATION_DOCS_DIR = Path("/home/drover/embodied/docs/automations/ablation")
STATE_FILE = Path(os.getenv("DROVER_WATCHDOG_STATE", "/opt/drover/automations/state/watchdog_state.json"))

REPAIR_COOLDOWN_S = 2 * 3600
ALERT_COOLDOWN_S = 12 * 3600
BOOT_GRACE_S = 5 * 60
INBOX_SYNC_STALE_MIN = 30.0
INFOHUB_POLL_STALE_MIN = 60.0

SYNCED_COLLECTORS = (
    "common.py",
    "cockpit_sync.py",
    "gpu_collect.py",
    "infohub_refresh.py",
    "infohub_sync.py",
    "intact_sheet_sync.py",
    "learn_classifier.py",
    "learn_sync.py",
    "quota_collect.py",
    "research_sync.py",
    "watchdog_collect.py",
)

REQUIRED_UNITS = (
    "droverd.service",
    "infohub.service",
    "paseo-daemon.service",
    "drover-infohub-sync.timer",
    "drover-cockpit-cards.timer",
)


def _parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    try:
        s = ts.strip().replace("Z", "+00:00")
        d = dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc)
    except Exception:
        return None


def _age_minutes(ts: str | None, now: dt.datetime) -> float | None:
    d = _parse_iso(ts)
    if not d:
        return None
    return (now - d).total_seconds() / 60.0


def _unix_age_minutes(ts: float | int | None, now: dt.datetime) -> float | None:
    if ts is None:
        return None
    try:
        val = float(ts)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    if val > 1e11:
        val /= 1000.0
    return (now.timestamp() - val) / 60.0


def _check_inbox_health(
    now: dt.datetime,
    infohub_last_ok_at: str | None,
    max_inbox_ing: str | None,
    infohub_db: Path | None = None,
    uptime_s: float = 99999.0,
) -> list[dict]:
    """Check actual InfoHub->Drover sync & upstream poll freshness instead of only MAX(ingested_at).

    Because inbox_items.ingested_at only advances on INSERT of a brand-new source_key,
    overnight quiet hours with 0 new messages would falsely trigger inbox_stale even when
    infohub.service and drover-infohub-sync.timer are both healthy.
    """
    issues: list[dict] = []

    # Stage B: drover-infohub-sync.timer -> Drover /api/v1/ingest (5m cadence)
    if uptime_s > BOOT_GRACE_S:
        if infohub_last_ok_at:
            sync_age = _age_minutes(infohub_last_ok_at, now)
            if sync_age is not None and sync_age > INBOX_SYNC_STALE_MIN:
                issues.append({
                    "key": "inbox_stale",
                    "detail": f"收件箱同步（drover-infohub-sync）已 {sync_age:.0f} 分钟未成功刷新（last_ok_at={infohub_last_ok_at}）",
                })
        else:
            inbox_age = _age_minutes(max_inbox_ing, now)
            if inbox_age is not None and inbox_age > 120:
                issues.append({
                    "key": "inbox_stale",
                    "detail": f"收件箱已 {inbox_age:.0f} 分钟无任何入库（infohub.service 或 drover-infohub-sync.timer 可能异常）",
                })

    # Stage A: infohub.service upstream sync poll into hub.db (20m cadence)
    if infohub_db is not None and infohub_db.is_file():
        con = None
        try:
            con = sqlite3.connect(f"file:{infohub_db}?mode=ro", uri=True, timeout=5)
            last_ok_ts = con.execute(
                "SELECT MAX(COALESCE(finished_at, started_at)) FROM polls WHERE layer='sync' AND status='ok'"
            ).fetchone()[0]
            latest_row = con.execute(
                "SELECT status, error FROM polls WHERE layer='sync' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            poll_age = _unix_age_minutes(last_ok_ts, now)
            err_hint = ""
            if latest_row and latest_row[0] != "ok":
                err_txt = str(latest_row[1] or latest_row[0] or "").strip()[:180]
                if err_txt:
                    err_hint = f"，最近轮询错误：{err_txt}"
            if poll_age is not None and poll_age > INFOHUB_POLL_STALE_MIN:
                issues.append({
                    "key": "infohub_poll_stale",
                    "detail": f"infohub.service 上游同步轮询已 {poll_age:.0f} 分钟无成功记录{err_hint}",
                })
            elif last_ok_ts is None and latest_row and latest_row[0] != "ok":
                issues.append({
                    "key": "infohub_poll_stale",
                    "detail": f"infohub.service 上游同步轮询无成功记录{err_hint}",
                })
        except Exception as exc:
            issues.append({
                "key": "infohub_db_check_err",
                "detail": f"检查 infohub hub.db 失败：{exc}",
            })
        finally:
            if con is not None:
                con.close()

    return issues


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _ops_chat_id() -> str:
    default_cid = "oc_604949eceb438efd7cc9c0a20554ae7b"
    cfg_path = Path(os.environ.get("DROVER_FEISHU_CHANNELS_PATH", "/opt/drover/feishu_channels.json"))
    try:
        if cfg_path.is_file():
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            cid = str(((data.get("channels") or {}).get("ops") or {}).get("chat_id") or "").strip()
            if cid:
                return cid
    except Exception:
        pass
    return default_cid


def _feishu_send_argv(lark: str, text: str) -> list[str]:
    return [lark, "--as", "bot", "im", "+messages-send", "--chat-id", _ops_chat_id(), "--text", text]


def _send_feishu(text: str) -> bool:
    lark = shutil.which("lark-cli")
    if not lark:
        return False
    env = os.environ.copy()
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    try:
        proc = subprocess.run(
            _feishu_send_argv(lark, text),
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _is_running_repair_agent(agent: dict) -> bool:
    if not isinstance(agent, dict):
        return False
    st = str(agent.get("status") or "").lower()
    label = str(agent.get("name") or agent.get("title") or "")
    return st in ("running", "initializing") and "Drover 自动巡检修复" in label


def _has_running_repair_agent() -> bool:
    paseo = shutil.which("paseo")
    if not paseo:
        return False
    try:
        proc = subprocess.run([paseo, "ls", "--json"], capture_output=True, text=True, timeout=15)
        raw = (proc.stdout or "").strip()
        if "[" not in raw:
            return False
        agents = json.loads(raw[raw.index("[") :])
        return any(_is_running_repair_agent(a) for a in agents)
    except Exception:
        return False


SELF_HEAL_COLLECTORS = ("gpu", "quota", "cockpit", "intact", "research", "learn")
PASEO_QUOTA_PROVIDERS = frozenset({"codex", "claude", "agy"})
PASEO_AUTH_PROBLEM_KINDS = frozenset({"rejected", "unauthenticated", "auth_required", "expired", "login_required"})
PASEO_AUTH_HTTP_STATUSES = frozenset({401, 403})
LEARN_UPSTREAM_HTTP_RE = re.compile(
    r"learn_sync WARN: LLM batch \d+ failed \(HTTP Error (401|402|403|429|502|503|504)\b"
)


def _match_learn_upstream_http_error(last_error: str | None) -> int | None:
    """Return upstream HTTP status if learn failed strictly due to external LLM relay/API status."""
    err = str(last_error or "")
    if not err or "Traceback" in err:
        return None
    m = LEARN_UPSTREAM_HTTP_RE.search(err)
    return int(m.group(1)) if m else None


def _extract_paseo_auth_rejections(docs: list[dict] | None) -> dict[str, dict]:
    """Parse Paseo usage JSON and return providers whose upstream auth was rejected (401/403)."""
    by_prov: dict[str, dict] = {}
    for entry in docs or []:
        if not isinstance(entry, dict):
            continue
        src = str(entry.get("sourceId") or "").lower()
        prov = "agy" if src == "antigravity" else src
        if prov not in PASEO_QUOTA_PROVIDERS:
            continue
        info = by_prov.setdefault(prov, {"available_count": 0, "rejected": []})
        report = entry.get("report") or {}
        status = report.get("status")
        if status == "available":
            info["available_count"] += 1
            continue
        if status != "unavailable":
            continue
        problem = report.get("problem") or {}
        if not problem:
            for le in entry.get("loginErrors") or []:
                cand = ((le or {}).get("report") or {}).get("problem") or {}
                if cand:
                    problem = cand
                    break
        kind = str(problem.get("kind") or "").lower()
        http_status = problem.get("status")
        if kind not in PASEO_AUTH_PROBLEM_KINDS and http_status not in PASEO_AUTH_HTTP_STATUSES:
            continue
        acct = str((entry.get("account") or {}).get("label") or "").strip()
        raw_id = str(entry.get("id") or "")
        short_id = raw_id.split(":", 1)[1][:6] if ":" in raw_id else ""
        parts = [p for p in (f"HTTP {http_status}" if http_status else "", kind) if p]
        detail = " ".join(parts) or "auth rejected"
        reason = f"{acct} 认证被拒 ({detail})" if acct else f"上游认证被拒 ({detail})"
        info["rejected"].append((acct, short_id, reason))
    return by_prov


def _paseo_usage_docs() -> list[dict] | None:
    """Read cached Paseo usage JSON (fast, no upstream refresh); None if unavailable."""
    paseo = shutil.which("paseo")
    if not paseo:
        return None
    try:
        proc = subprocess.run([paseo, "usage", "--json"], capture_output=True, text=True, timeout=15)
        raw = (proc.stdout or "").strip()
        if "[" not in raw:
            return None
        docs = json.loads(raw[raw.index("[") :])
        return docs if isinstance(docs, list) else None
    except Exception:
        return None


def _paseo_auth_rejections() -> dict[str, dict]:
    """Read cached Paseo usage status (fast, no upstream refresh) to detect 401/403 auth expiry."""
    return _extract_paseo_auth_rejections(_paseo_usage_docs())


def _has_local_codex_quota_source(
    paseo_docs: list[dict] | None,
    codex_home: Path | None = None,
) -> bool | None:
    """Return True if this host has a local Codex OAuth quota source, False if provably absent, None if indeterminate.

    When Contabo runs Codex solely via sub2api (no ~/.codex/auth.json and no `codex` source
    in a healthy Paseo usage list), the host-agnostic `Codex (GPT-6.2 Astra)` card is pushed
    exclusively by external edge hosts (e.g. Windows Edge-Push). Returning None when Paseo
    usage cannot be read preserves auto-repair escalation if Paseo itself is unhealthy.
    """
    if not paseo_docs:
        return None
    for entry in paseo_docs:
        if isinstance(entry, dict) and str(entry.get("sourceId") or "").lower() == "codex":
            return True
    home = codex_home if codex_home is not None else Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    if (home / "auth.json").is_file():
        return True
    return False


def _match_paseo_auth_rejection(prov: str, account_label: str, rejections: dict[str, dict]) -> str | None:
    info = rejections.get(prov)
    if not info or not info.get("rejected"):
        return None
    for acct, short_id, reason in info["rejected"]:
        if (acct and acct in account_label) or (short_id and short_id in account_label):
            return reason
    if int(info.get("available_count") or 0) == 0:
        return info["rejected"][0][2]
    return None


def _spawn_repair_agent(auto_issues: list[dict], ext_issues: list[dict], check_running: bool = True) -> tuple[bool, str]:
    paseo = shutil.which("paseo")
    if not paseo:
        return False, "paseo CLI not found"
    if check_running and _has_running_repair_agent():
        return False, "repair agent already running"
    summary_keys = ", ".join(x["key"] for x in auto_issues[:3])
    title = f"Drover 自动巡检修复｜{summary_keys}"[:58]
    lines = ["Drover 确定性看门狗检测到以下持续异常，请按规范定因并修复：", ""]
    lines.append("### 可自动修复异常")
    for it in auto_issues:
        lines.append(f"- [{it['key']}] {it['detail']}")
    if ext_issues:
        lines.append("")
        lines.append("### 伴随外部提醒（仅核实汇报，勿强行修改外部权限）")
        for it in ext_issues:
            lines.append(f"- [{it['key']}] {it['detail']}")
    lines.extend([
        "",
        "### 严格操作护栏（必须遵守）",
        "1. 仅限修复 Drover 采集器/解析/分页/外键/定时刷新类小 bug（源码仓 `/srv/drover/workspace/projects/drover`，生产目录 `/opt/drover/`）。",
        "2. 严禁触碰任何在跑科研 Agent、GPU 训练任务、鉴权/安全策略、外部服务器 SSH 密钥；禁止 `git push --force`。",
        "3. 修改代码后必须全部通过 `python3 -m unittest discover -s /srv/drover/workspace/projects/drover/collectors -p 'test_*.py'`（若改动 Go 代码还须通过 `go test ./internal/api ./internal/runner`），再通过 `/srv/drover/workspace/projects/drover/scripts/deploy_contabo.sh`（自动备份二进制与 SQLite DB）安全发布。",
        "4. 验证 `/api/v1/health/collectors`、`/api/v1/hosts`、`/api/v1/quota` 与 `drover.db` 恢复正常后，commit 并 push 到 `origin/main`。",
        "5. 若排查发现是误报（线上服务实际健康）或无需改动代码，直接静默结束并记录到日志，**不要发飞书消息打扰用户**。",
        "6. 仅当完成了实际代码/服务修复，或确认存在需人工处理的真实故障时，用简洁人话（5 行以内，严禁贴长代码/数据库字段/commit hash）通过 `python3 /opt/drover/feishu_notify.py --channel ops --reporter \"Gemini 4 Neon\" --topic \"Drover 自动巡检修复\" --summary \"<一句话说明修好了什么或卡在哪>\" --bullet \"<关键动作>\" --action \"<仅知会或需人工处理>\"` 发到「系统运维日志」群（时间统一用北京时间 UTC+8）。",
    ])
    prompt = "\n".join(lines)
    try:
        proc = subprocess.run(
            [
                paseo,
                "run",
                "--no-wait",
                "--title",
                title,
                "--provider",
                "antigravity/gemini-4-neon",
                "--thinking",
                "high",
                "--mode",
                "full-access",
                "--cwd",
                "/home/drover/embodied",
                prompt,
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if proc.returncode == 0:
            return True, (proc.stdout or "spawned").strip()[:200]
        return False, ((proc.stderr or proc.stdout or "").strip()[:200])
    except Exception as exc:
        return False, str(exc)


def collect_checks(addr: str) -> tuple[list[dict], list[dict]]:
    now = dt.datetime.now(dt.timezone.utc)
    auto_issues: list[dict] = []
    ext_issues: list[dict] = []

    # 1. Collector health from droverd
    infohub_last_ok_at: str | None = None
    uptime_s = 99999.0
    try:
        health = request(addr, "health/collectors")
        boot_dt = _parse_iso(health.get("boot_at"))
        uptime_s = (now - boot_dt).total_seconds() if boot_dt else 99999.0
        for c in health.get("collectors") or []:
            name = c.get("name", "")
            if name == "infohub":
                infohub_last_ok_at = c.get("last_ok_at") or None
                continue
            if not name or name == "watchdog":
                continue
            interval = int(c.get("interval_minutes") or 0)
            if interval <= 0:
                continue
            fails = int(c.get("consecutive_fails") or 0)
            if fails >= 2:
                last_err = str(c.get("last_error") or "")
                upstream_code = _match_learn_upstream_http_error(last_err) if name == "learn" else None
                if upstream_code is not None:
                    ext_issues.append({
                        "key": f"collector_upstream_http:{name}:{upstream_code}",
                        "detail": f"采集器 {name} 连续失败 {fails} 次（外部 LLM 上游 HTTP {upstream_code}，需检查中转站/上游账号池，非采集脚本故障）：{last_err[:220]}",
                    })
                    continue
                auto_issues.append({
                    "key": f"collector_fail:{name}",
                    "detail": f"采集器 {name} 连续失败 {fails} 次：{last_err[:220]}",
                })
                continue
            age = _age_minutes(c.get("last_ok_at"), now)
            limit = max(interval * 2.5, 45.0)
            if uptime_s > BOOT_GRACE_S and not c.get("running"):
                if age is None or age > limit:
                    auto_issues.append({
                        "key": f"collector_overdue:{name}",
                        "detail": f"采集器 {name}（周期 {interval}m）已超时未成功刷新（last_ok_at={c.get('last_ok_at') or 'never'}）",
                    })
    except Exception as exc:
        auto_issues.append({
            "key": "health_api_err",
            "detail": f"读取 /api/v1/health/collectors 失败：{exc}",
        })

    # 2. Quota freshness
    try:
        quotas = request(addr, "quota")
        paseo_rejections: dict[str, dict] | None = None
        paseo_docs: list[dict] | None = None
        paseo_docs_loaded = False
        for q in quotas or []:
            if int(q.get("stale") or 0) != 1:
                continue
            prov = str(q.get("provider") or "").lower()
            label = str(q.get("account_label") or q.get("provider") or "unknown")
            is_win_edge = ("本机" in label) or ("Windows" in label)
            if not is_win_edge and prov in PASEO_QUOTA_PROVIDERS:
                if paseo_rejections is None:
                    paseo_rejections = _paseo_auth_rejections()
                auth_reason = _match_paseo_auth_rejection(prov, label, paseo_rejections)
                if auth_reason:
                    ext_issues.append({
                        "key": f"quota_auth_rejected:{prov}:{label}",
                        "detail": f"额度卡片「{label}」上游登录态失效（{auth_reason}，需人工重新登录；上次快照 captured_at={q.get('captured_at')}，{q.get('remaining_text')}）",
                    })
                    continue
                if prov == "codex":
                    if not paseo_docs_loaded:
                        paseo_docs = _paseo_usage_docs()
                        paseo_docs_loaded = True
                    if _has_local_codex_quota_source(paseo_docs) is False:
                        ext_issues.append({
                            "key": f"quota_stale:{q.get('provider')}:{label}",
                            "detail": f"额度卡片「{label}」已过期（云端未配置 Codex OAuth，该卡由本机 Edge-Push 同步；captured_at={q.get('captured_at')}，{q.get('remaining_text')}）",
                        })
                        continue
            target = ext_issues if is_win_edge else auto_issues
            target.append({
                "key": f"quota_stale:{q.get('provider')}:{label}",
                "detail": f"额度卡片「{label}」已过期（captured_at={q.get('captured_at')}，{q.get('remaining_text')}）",
            })
    except Exception as exc:
        auto_issues.append({"key": "quota_api_err", "detail": f"读取 /api/v1/quota 失败：{exc}"})

    # 3. Hosts freshness (Contabo-managed allowed hosts)
    try:
        hosts = request(addr, "hosts")
        stale_hosts = []
        for h in hosts or []:
            if h.get("policy") == "restricted":
                continue
            hid = str(h.get("id") or "")
            if hid == "host-colab-win":
                age = _age_minutes(h.get("last_seen_at"), now)
                if age is not None and age > 90:
                    ext_issues.append({
                        "key": "host_stale:host-colab-win",
                        "detail": f"Windows 本机 Colab 心跳已 {age:.0f} 分钟未更新（可能本机休眠或 Edge-Push 未运行）",
                    })
                continue
            age = _age_minutes(h.get("last_seen_at"), now)
            if age is None or age > 45:
                stale_hosts.append(f"{h.get('name')}({int(age) if age is not None else 'never'}m)")
        if stale_hosts:
            auto_issues.append({
                "key": "hosts_stale",
                "detail": f"{len(stale_hosts)} 台允许主机心跳超 45 分钟未更新：{', '.join(stale_hosts[:6])}",
            })
    except Exception as exc:
        auto_issues.append({"key": "hosts_api_err", "detail": f"读取 /api/v1/hosts 失败：{exc}"})

    # 4. DB freshness & silent truncation check (INTACT sheet vs daily ablation report date)
    if DROVER_DB.is_file():
        try:
            con = sqlite3.connect(f"file:{DROVER_DB}?mode=ro", uri=True, timeout=5)
            max_intact_date = con.execute(
                "SELECT MAX(run_date) FROM ablation_arms WHERE id LIKE 'intact-%'"
            ).fetchone()[0] or ""
            max_inbox_ing = con.execute(
                "SELECT MAX(ingested_at) FROM inbox_items WHERE source IN ('feishu','local_ai','wechat')"
            ).fetchone()[0] or ""
            if not infohub_last_ok_at:
                try:
                    row = con.execute("SELECT last_ok_at FROM collector_runs WHERE name='infohub'").fetchone()
                    if row and row[0]:
                        infohub_last_ok_at = str(row[0])
                except sqlite3.OperationalError:
                    pass
            con.close()

            if ABLATION_DOCS_DIR.is_dir():
                md_dates = sorted(p.stem for p in ABLATION_DOCS_DIR.glob("202?-??-??.md"))
                if md_dates and max_intact_date:
                    latest_doc = dt.date.fromisoformat(md_dates[-1])
                    latest_arm_str = max_intact_date[:10]
                    try:
                        latest_arm = dt.date.fromisoformat(latest_arm_str)
                        if (latest_doc - latest_arm).days >= 3:
                            auto_issues.append({
                                "key": "intact_truncated",
                                "detail": f"INTACT 消融明细最新日期 {latest_arm_str} 落后于最新汇总文档 {md_dates[-1]}（疑似飞书表格截断或解析异常）",
                            })
                    except ValueError:
                        pass

            auto_issues.extend(
                _check_inbox_health(
                    now=now,
                    infohub_last_ok_at=infohub_last_ok_at,
                    max_inbox_ing=max_inbox_ing,
                    infohub_db=INFOHUB_DB,
                    uptime_s=uptime_s,
                )
            )
        except Exception as exc:
            auto_issues.append({"key": "db_check_err", "detail": f"检查 drover.db 失败：{exc}"})

    # 5. Required systemd services & timers
    for unit in REQUIRED_UNITS:
        try:
            proc = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=5)
            st = (proc.stdout or "").strip()
            if st != "active":
                ext_issues.append({
                    "key": f"systemd:{unit}",
                    "detail": f"systemd 单元 {unit} 状态异常：{st or proc.returncode}",
                })
        except Exception:
            pass

    # 6. Collector drift between repo and /opt/drover/collectors
    repo_col = REPO_DIR / "collectors"
    if repo_col.is_dir() and OPT_COLLECTORS_DIR.is_dir():
        drifted = []
        for fn in SYNCED_COLLECTORS:
            a, b = repo_col / fn, OPT_COLLECTORS_DIR / fn
            if a.is_file() and b.is_file() and _sha256(a) != _sha256(b):
                drifted.append(fn)
        if drifted:
            auto_issues.append({
                "key": "collector_drift",
                "detail": f"源码仓与运行目录采集脚本不一致：{', '.join(drifted)}",
            })

    # 7. Disk space guard
    for mount in ("/", "/home"):
        try:
            usage = shutil.disk_usage(mount)
            free_gb = usage.free / (1024**3)
            if free_gb < 5.0:
                ext_issues.append({
                    "key": f"disk_low:{mount}",
                    "detail": f"Contabo 磁盘 {mount} 剩余仅 {free_gb:.1f} GB",
                })
        except OSError:
            pass

    return auto_issues, ext_issues


def _self_heal_targets(auto_issues: list[dict]) -> list[str]:
    """Map refreshable auto-fixable issues to deduplicated scheduled collector names."""
    targets: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        if name in SELF_HEAL_COLLECTORS and name not in seen:
            seen.add(name)
            targets.append(name)

    for it in auto_issues:
        key = str(it.get("key") or "")
        if key.startswith("quota_stale:"):
            _add("quota")
        elif key == "hosts_stale":
            _add("gpu")
        elif key.startswith("collector_fail:"):
            _add(key.split(":", 1)[1])
        elif key.startswith("collector_overdue:"):
            _add(key.split(":", 1)[1])
    return targets


def _try_self_heal_quota(addr: str, auto_issues: list[dict]) -> bool:
    """Attempt one bounded deterministic quota refresh before spawning an LLM repair agent."""
    if not any(str(it.get("key") or "").startswith("quota_stale:") for it in auto_issues):
        return False
    try:
        request(addr, "collectors/refresh", {"name": "quota"}, timeout=130)
        return True
    except Exception as exc:
        print(f"watchdog: deterministic quota self-heal failed: {exc}")
        return False


def _try_self_heal_collectors(
    addr: str,
    auto_issues: list[dict],
    max_wait_s: float = 45.0,
    poll_interval_s: float = 3.0,
    sleep_fn=time.sleep,
) -> bool:
    """Wait for in-flight recovery or trigger one bounded deterministic refresh before spawning an LLM agent."""
    targets = _self_heal_targets(auto_issues)
    if not targets:
        return False

    running_seen: set[str] = set()
    still_running: set[str] = set()
    try:
        health = request(addr, "health/collectors")
        running_now = {
            str(c.get("name") or "")
            for c in (health.get("collectors") or [])
            if c.get("running")
        }
        running_seen = running_now.intersection(targets)
        still_running = set(running_seen)
        waited = 0.0
        while still_running and waited < max_wait_s:
            step = min(poll_interval_s, max_wait_s - waited)
            if step <= 0:
                break
            sleep_fn(step)
            waited += step
            health = request(addr, "health/collectors")
            running_now = {
                str(c.get("name") or "")
                for c in (health.get("collectors") or [])
                if c.get("running")
            }
            still_running = running_seen.intersection(running_now)
    except Exception as exc:
        print(f"watchdog: inflight check failed: {exc}")

    finished_inflight = running_seen - still_running
    acted = bool(finished_inflight)
    for name in targets:
        if name in running_seen:
            continue
        timeout = 130 if name in ("quota", "learn") else 90
        try:
            request(addr, "collectors/refresh", {"name": name}, timeout=timeout)
            acted = True
        except Exception as exc:
            print(f"watchdog: deterministic {name} self-heal failed: {exc}")
    return acted


def main() -> None:
    p = parser(__doc__)
    p.add_argument("--no-spawn", action="store_true", help="Do not trigger auto-repair agent or Feishu alerts")
    args = p.parse_args()

    auto_issues, ext_issues = collect_checks(args.addr)
    if not auto_issues and not ext_issues:
        print("watchdog: OK (0 issues)")
        return

    now_ts = time.time()
    state = _load_state()

    if args.dry_run or args.no_spawn:
        print(f"watchdog dry-run: auto_issues={len(auto_issues)}, ext_issues={len(ext_issues)}")
        for x in auto_issues:
            print("  [AUTO]", x["key"], x["detail"])
        for x in ext_issues:
            print("  [EXT ]", x["key"], x["detail"])
        return

    if auto_issues and _try_self_heal_collectors(args.addr, auto_issues):
        auto_issues, ext_issues = collect_checks(args.addr)
        if not auto_issues and not ext_issues:
            print("watchdog: self-healed via deterministic collector refresh (0 issues)")
            return

    # Dispatch bounded Auto-Repair agent for persistent auto-fixable issues (2h cooldown per signature)
    if auto_issues:
        sig = hashlib.sha256("\n".join(sorted(x["key"] for x in auto_issues)).encode()).hexdigest()[:12]
        if _has_running_repair_agent():
            print(f"watchdog: auto_issues={len(auto_issues)} suppressed (repair agent already running, sig={sig})")
            return
        last_rep = state.get("last_repair") or {}
        if last_rep.get("sig") == sig and (now_ts - float(last_rep.get("ts", 0))) < REPAIR_COOLDOWN_S:
            print(f"watchdog: auto_issues={len(auto_issues)} suppressed by 2h repair cooldown (sig={sig})")
        else:
            ok, msg = _spawn_repair_agent(auto_issues, ext_issues, check_running=False)
            print(f"watchdog: spawn_repair ok={ok} sig={sig} msg={msg}")
            if ok:
                state["last_repair"] = {"sig": sig, "ts": now_ts, "keys": [x["key"] for x in auto_issues]}
                _save_state(state)
            elif msg != "repair agent already running":
                # Fallback: notify Feishu directly if agent spawn failed
                alert = "【Drover 看门狗告警｜自动修复触发失败】\n" + "\n".join(
                    f"- {x['detail']}" for x in auto_issues + ext_issues
                ) + f"\n(spawn err: {msg})"
                _send_feishu(alert)
        return

    # External-only warnings: deduped 12h Feishu alert, zero LLM tokens
    if ext_issues:
        sig = hashlib.sha256("\n".join(sorted(x["key"] for x in ext_issues)).encode()).hexdigest()[:12]
        last_ext = state.get("last_ext_alert") or {}
        if last_ext.get("sig") == sig and (now_ts - float(last_ext.get("ts", 0))) < ALERT_COOLDOWN_S:
            print(f"watchdog: ext_issues={len(ext_issues)} suppressed by 12h alert cooldown (sig={sig})")
        else:
            alert = "【Drover 看门狗提醒（外部环境项）】\n" + "\n".join(f"- {x['detail']}" for x in ext_issues)
            sent = _send_feishu(alert)
            print(f"watchdog: ext_alert sent={sent} sig={sig} count={len(ext_issues)}")
            if sent:
                state["last_ext_alert"] = {"sig": sig, "ts": now_ts, "keys": [x["key"] for x in ext_issues]}
                _save_state(state)


if __name__ == "__main__":
    main()
