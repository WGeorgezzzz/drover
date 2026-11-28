"""Read-only sync from Feishu Base cockpit (internal, external, actions) into Drover v2."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import parser, post

TZ_CN = timezone(timedelta(hours=8))
DEFAULT_CFG = Path(os.environ.get("DROVER_COCKPIT_CONFIG", "")) if os.environ.get("DROVER_COCKPIT_CONFIG") else Path("cockpit_config.json")
URL_RE = re.compile(r"https?://[^\s<>\"'\]）)]+")


def _default_lark_js() -> str:
    if os.environ.get("DROVER_LARK_CLI_JS"):
        return os.environ["DROVER_LARK_CLI_JS"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        return str(Path(appdata) / "npm" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js")
    return str(Path.home() / ".npm-global" / "lib" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js")


def load_cfg(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    base_token = os.environ.get("DROVER_FEISHU_BASE_TOKEN", "")
    return {
        "base_token": base_token,
        "base_url": os.environ.get("DROVER_FEISHU_BASE_URL", f"https://feishu.cn/base/{base_token}" if base_token else ""),
        "tables": {
            "external": os.environ.get("DROVER_FEISHU_TBL_EXT", ""),
            "internal": os.environ.get("DROVER_FEISHU_TBL_INT", ""),
            "actions": os.environ.get("DROVER_FEISHU_TBL_ACT", ""),
        },
        "lark_run_js": _default_lark_js(),
    }


def first_str(val) -> str:
    if isinstance(val, list):
        return str(val[0]) if val else ""
    if isinstance(val, dict):
        return str(val.get("text") or val.get("name") or "")
    return str(val or "").strip()


def join_str(val, sep=" / ") -> str:
    if isinstance(val, list):
        parts = [first_str(x) for x in val if first_str(x)]
        return sep.join(parts)
    return first_str(val)


def parse_date_ymd(val) -> str:
    if not val:
        return ""
    if isinstance(val, (int, float)):
        ts = val / 1000.0 if val > 1e11 else float(val)
        return datetime.fromtimestamp(ts, tz=TZ_CN).strftime("%Y-%m-%d")
    s = str(val).strip()
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        dt = dt.astimezone(TZ_CN) if dt.tzinfo else dt.replace(tzinfo=TZ_CN)
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        m = re.search(r"\d{4}-\d{2}-\d{2}", s)
        return m.group(0) if m else s[:20]


def map_priority(val) -> str:
    s = first_str(val).upper()
    if "P0" in s:
        return "P0"
    if "P2" in s:
        return "P2"
    return "P1"


def map_internal_status(val) -> str:
    s = first_str(val)
    if any(k in s for k in ("终止", "取消", "归档")):
        return "archived"
    if any(k in s for k in ("完成", "已闭环", "结束")):
        return "done"
    if any(k in s for k in ("受阻", "风险", "暂停", "搁置", "阻塞", "观察", "待核实")):
        return "paused"
    return "active"


def map_external_status(val) -> str:
    s = first_str(val)
    if any(k in s for k in ("暂缓", "归档")):
        return "archived"
    if any(k in s for k in ("签约", "落地", "完成", "已闭环")):
        return "done"
    if any(k in s for k in ("等对方", "待核实", "孵化", "观察", "暂停", "搁置")):
        return "paused"
    return "active"


def map_task_status(val) -> str:
    s = first_str(val)
    if "已完成" in s or s == "完成":
        return "done"
    if "已搁置" in s or "取消" in s:
        return "cancelled"
    if any(k in s for k in ("等待", "跟进", "催办", "待核实")):
        return "waiting"
    if any(k in s for k in ("推进中", "进行中")):
        return "in_progress"
    return "todo"


def map_ball_owner(val) -> str:
    s = first_str(val)
    if any(k in s for k in ("Agent", "agent", "AI")):
        return "agent"
    if any(k in s for k in ("我", "共同", "双方")):
        return "me"
    if s:
        return "other"
    return "me"


def extract_links(text: str, base_url: str, table_id: str, record_id: str) -> list[dict]:
    links: list[dict] = []
    seen: set[str] = set()
    if text:
        for m in URL_RE.finditer(text):
            url = m.group(0).rstrip(".,;。，；")
            if url in seen:
                continue
            seen.add(url)
            prefix = text[max(0, m.start() - 28):m.start()].strip()
            label_m = re.search(r"([^\n|｜:：]{2,18})[:：]\s*$", prefix)
            label = label_m.group(1).strip() if label_m else ("飞书文档" if "feishu.cn" in url else "相关链接")
            links.append({"label": label[:24], "url": url})
            if len(links) >= 6:
                break
    feishu_row_url = f"{base_url}?table={table_id}&record={record_id}"
    if feishu_row_url not in seen:
        links.append({"label": "飞书总控台原记录", "url": feishu_row_url})
    return links


def first_url(text: str, fallback: str) -> str:
    if text:
        m = URL_RE.search(text)
        if m:
            return m.group(0).rstrip(".,;。，；")
    return fallback


def fetch_table(cfg: dict, table_id: str, name: str) -> list[dict]:
    env = os.environ.copy()
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    with tempfile.TemporaryDirectory() as tmp:
        out_name = f"base_{name}.ndjson"
        cmd = [
            "node", cfg["lark_run_js"],
            "base", "+record-list",
            "--base-token", cfg["base_token"],
            "--table-id", table_id,
            "--format", "ndjson",
            "--output", f"./{out_name}",
            "--overwrite",
            "--as", "user",
        ]
        proc = subprocess.run(
            cmd, cwd=tmp, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
        )
        out_path = Path(tmp) / out_name
        if proc.returncode != 0 or not out_path.exists():
            raise RuntimeError(f"lark-cli base {name} failed: {(proc.stderr or proc.stdout)[:300]}")
        rows = []
        for line in out_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        return rows


def linked_record_ids(val) -> list[str]:
    if not isinstance(val, list):
        return []
    out = []
    for item in val:
        if isinstance(item, dict) and item.get("id"):
            out.append(str(item["id"]))
        elif isinstance(item, str) and item.startswith("rec"):
            out.append(item)
    return out


def build_payload(cfg: dict) -> tuple[list[dict], list[dict]]:
    base_url = cfg.get("base_url", "")
    internal_rows = fetch_table(cfg, cfg["tables"]["internal"], "internal")
    external_rows = fetch_table(cfg, cfg["tables"]["external"], "external")
    action_rows = fetch_table(cfg, cfg["tables"]["actions"], "actions")

    tracks: list[dict] = []
    track_id_map: dict[str, str] = {}

    for r in internal_rows:
        rid = str(r.get("record_id") or "").strip()
        title = first_str(r.get("主线名称"))
        if not rid or not title:
            continue
        tid = f"fs-int-{rid}"
        track_id_map[rid] = tid
        raw_domain = join_str(r.get("所属赛道")) or "内部研发"
        domain = raw_domain if raw_domain.startswith("内部") else f"内部 · {raw_domain}"
        links_text = first_str(r.get("关键链接与路径"))
        repo_path = ""
        m_path = re.search(r"[A-Za-z]:\\[^\s,，；;]+|/data/[^\s,，；;]+", links_text)
        if m_path:
            repo_path = m_path.group(0)
        feishu_status = first_str(r.get("当前状态"))
        feishu_prio = first_str(r.get("优先级"))
        tracks.append({
            "id": tid,
            "domain": domain,
            "title": title,
            "status": map_internal_status(feishu_status),
            "priority": map_priority(feishu_prio),
            "owner": first_str(r.get("负责人与协作者")) or "王樵之",
            "summary_metric": first_str(r.get("最新进展与实测指标")),
            "blocker": first_str(r.get("核心卡点与跨部门依赖")),
            "ddl": parse_date_ymd(r.get("硬节点/DDL")),
            "repo_path": repo_path,
            "links_json": json.dumps(extract_links(links_text, base_url, cfg["tables"]["internal"], rid), ensure_ascii=False),
            "meta_json": json.dumps({
                "kind": "internal",
                "table_id": cfg["tables"]["internal"],
                "record_id": rid,
                "feishu_domain": raw_domain,
                "feishu_status": feishu_status,
                "feishu_priority": feishu_prio,
                "last_active": parse_date_ymd(r.get("最近活跃日")),
            }, ensure_ascii=False),
        })

    for r in external_rows:
        rid = str(r.get("record_id") or "").strip()
        title = first_str(r.get("主体名称")) or first_str(r.get("对外主体名称"))
        if not rid or not title:
            continue
        tid = f"fs-ext-{rid}"
        track_id_map[rid] = tid
        raw_rels = r.get("关系类型") if isinstance(r.get("关系类型"), list) else ([first_str(r.get("关系类型"))] if first_str(r.get("关系类型")) else [])
        rel = join_str(raw_rels) or "外部合作"
        domain = f"对外 · {rel}"
        stage = first_str(r.get("推进阶段"))
        ball = first_str(r.get("球在谁手里"))
        feishu_prio = first_str(r.get("优先级"))
        prog = first_str(r.get("最新进展与判断"))
        scene = first_str(r.get("核心场景与目标"))
        contacts = first_str(r.get("对方关键人"))
        links_text = first_str(r.get("关键链接与索引"))
        tracks.append({
            "id": tid,
            "domain": domain,
            "title": title,
            "status": map_external_status(stage),
            "priority": map_priority(feishu_prio),
            "owner": first_str(r.get("我方对接")) or "王樵之",
            "summary_metric": prog,
            "blocker": scene,
            "ddl": parse_date_ymd(r.get("下次跟进日")),
            "repo_path": "",
            "links_json": json.dumps(extract_links(links_text, base_url, cfg["tables"]["external"], rid), ensure_ascii=False),
            "meta_json": json.dumps({
                "kind": "external",
                "table_id": cfg["tables"]["external"],
                "record_id": rid,
                "relation_types": [first_str(x) for x in raw_rels if first_str(x)],
                "stage": stage,
                "ball": ball,
                "feishu_priority": feishu_prio,
                "contacts": contacts,
                "scene_target": scene,
                "last_active": parse_date_ymd(r.get("最近活跃日")),
            }, ensure_ascii=False),
        })

    tasks: list[dict] = []
    for r in action_rows:
        rid = str(r.get("record_id") or "").strip()
        title = first_str(r.get("事项名称"))
        if not rid or not title:
            continue
        int_links = linked_record_ids(r.get("关联内部主线"))
        ext_links = linked_record_ids(r.get("关联对外主体"))
        track_id = ""
        category = "internal"
        for lid in int_links:
            if lid in track_id_map:
                track_id = track_id_map[lid]
                category = "internal"
                break
        if not track_id:
            for lid in ext_links:
                if lid in track_id_map:
                    track_id = track_id_map[lid]
                    category = "external"
                    break
        elif ext_links and not int_links:
            category = "external"
        if any(k in title for k in ("论文", "消融", "CVPR", "RSS", "INTACT", "WAM", "实验", "RoboRAS")):
            category = "research"

        feishu_status = first_str(r.get("执行状态"))
        feishu_prio = first_str(r.get("优先级"))
        feishu_ball = first_str(r.get("球在谁手里"))
        last_active = parse_date_ymd(r.get("起始/最后活跃日"))
        src_text = first_str(r.get("来源与链接"))
        fallback_url = f"{base_url}?table={cfg['tables']['actions']}&record={rid}"
        tasks.append({
            "id": f"fs-act-{rid}",
            "title": title,
            "track_id": track_id,
            "status": map_task_status(feishu_status),
            "priority": map_priority(feishu_prio),
            "ball_owner": map_ball_owner(feishu_ball),
            "assignee": first_str(r.get("责任人/催办对象")) or "王樵之",
            "category": category,
            "next_step": first_str(r.get("具体上下文与下一步")),
            "due_date": parse_date_ymd(r.get("下次跟进日")),
            "source_type": "feishu",
            "source_ref": f"feishu:{rid}",
            "source_url": first_url(src_text, fallback_url),
            "meta_json": json.dumps({
                "table_id": cfg["tables"]["actions"],
                "record_id": rid,
                "feishu_status": feishu_status,
                "feishu_priority": feishu_prio,
                "feishu_ball": feishu_ball,
                "last_active": last_active,
            }, ensure_ascii=False),
        })

    return tracks, tasks


def main():
    p = parser(__doc__)
    p.add_argument("--config", type=Path, default=DEFAULT_CFG)
    args = p.parse_args()
    cfg = load_cfg(args.config)
    tracks, tasks = build_payload(cfg)
    if args.dry_run:
        print(f"cockpit_sync dry-run: tracks={len(tracks)}, tasks={len(tasks)}")
        return
    res = post(args, "board/sync", {"tracks": tracks, "tasks": tasks})
    print(f"cockpit_sync: tracks={len(tracks)}, tasks={len(tasks)} -> {res}")


if __name__ == "__main__":
    main()
