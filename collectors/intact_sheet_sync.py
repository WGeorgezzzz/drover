"""Read-only sync from a Feishu ablation spreadsheet into Drover v2."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from common import parser, post, request

SPREADSHEET_TOKEN = os.environ.get("DROVER_FEISHU_SHEET_TOKEN", "")
OVERVIEW_SHEET_ID = os.environ.get("DROVER_FEISHU_OVERVIEW_SHEET_ID", "e494a2")
DETAIL_SHEET_ID = os.environ.get("DROVER_FEISHU_DETAIL_SHEET_ID", "ViVcK7")
_APPDATA = os.environ.get("APPDATA", "")
LARK_RUN_JS = os.environ.get(
    "DROVER_LARK_CLI_JS",
    str(Path(_APPDATA) / "npm" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js")
    if _APPDATA
    else str(Path.home() / ".npm-global" / "lib" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"),
)

HOST_RE = re.compile(r"\b(H200-[12]|H20-(?:96-)?[123]|4090-(?:48-)?[0-9]+)\b", re.I)
SEEDS_RE = re.compile(r"(\d+)\s*(?:seeds?|s)\b", re.I)


def slug_id(prefix: str, text: str) -> str:
    h = hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{h}"


def fetch_csv(sheet_id: str, rng: str) -> list[tuple[int, list[str]]]:
    env = os.environ.copy()
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    cmd = [
        "node", LARK_RUN_JS,
        "sheets", "+csv-get",
        "--spreadsheet-token", SPREADSHEET_TOKEN,
        "--sheet-id", sheet_id,
        "--range", rng,
        "--as", "user",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=60)
    out = proc.stdout or ""
    idx = out.find("{")
    if proc.returncode != 0 or idx == -1:
        raise RuntimeError(f"sheets +csv-get {sheet_id}!{rng} failed: {(proc.stderr or out)[:300]}")
    doc = json.loads(out[idx:])
    if not doc.get("ok"):
        raise RuntimeError(f"sheets +csv-get error: {doc.get('error')}")
    raw = doc["data"]["annotated_csv"]
    rows: list[tuple[int, list[str]]] = []
    for line in raw.splitlines():
        if line.startswith("[row="):
            end = line.find("] ")
            rnum = int(line[5:end])
            parsed = next(csv.reader([line[end + 2 :]]))
            if any(c.strip() for c in parsed):
                rows.append((rnum, [c.strip() for c in parsed]))
    return rows


def map_arm_status(raw: str) -> str:
    s = raw.strip()
    if any(k in s for k in ("进行中", "训练中", "评测中", "运行中", "running")):
        return "running"
    if any(k in s for k in ("排队", "待跑", "计划", "待补", "queued")):
        return "queued"
    if any(k in s for k in ("失败", "崩塌", "报错", "failed")):
        return "failed"
    if any(k in s for k in ("证伪", "废弃", "淘汰", "discarded")):
        return "discarded"
    return "done"


def infer_seeds(metric: str, aux: str) -> tuple[int, int]:
    for txt in (metric, aux):
        m = SEEDS_RE.search(txt)
        if m:
            n = int(m.group(1))
            if 1 <= n <= 20:
                return n, n
    return 1, 1


def normalize_key(text: str) -> str:
    return re.sub(r"[\s()（）【】\[\]\-_/·,，]+", "", text.lower())


def match_overview(task_name: str, overview_rows: list[dict]) -> dict | None:
    nk = normalize_key(task_name)
    for ov in overview_rows:
        onk = normalize_key(ov["dataset_task"])
        if nk == onk or nk in onk or onk in nk:
            return ov
    # Fuzzy keyword fallback for closely related sub-tables
    tokens = [t for t in re.split(r"[\s()（）/\-]+", task_name.lower()) if len(t) >= 3]
    best, best_score = None, 0
    for ov in overview_rows:
        target = ov["dataset_task"].lower()
        score = sum(1 for t in tokens if t in target)
        if score >= 2 and score > best_score:
            best, best_score = ov, score
    return best


def fetch_all_rows(sheet_id: str, end_col: str, page_size: int = 400, max_rows: int = 8000) -> list[tuple[int, list[str]]]:
    """Paginate across the full sheet so growth past 400/60 rows never truncates."""
    all_rows: list[tuple[int, list[str]]] = []
    start = 1
    while start <= max_rows:
        end = start + page_size - 1
        rng = f"A{start}:{end_col}{end}"
        try:
            chunk = fetch_csv(sheet_id, rng)
        except RuntimeError as exc:
            msg = str(exc)
            if "900015206" in msg or "outside sheet bounds" in msg:
                break
            raise
        if not chunk:
            break
        all_rows.extend(chunk)
        # If the highest returned row number is below the requested end, we hit the bottom of the sheet.
        if chunk[-1][0] < end:
            break
        start = end + 1
    return all_rows


def main():
    p = parser(__doc__)
    args = p.parse_args()

    known_hosts: set[str] = set()
    if not args.dry_run:
        try:
            known_hosts = {h["id"] for h in request(args.addr, "hosts")}
        except Exception:
            known_hosts = set()

    # 1. Read ALL rows of Overview sheet (e494a2)
    ov_raw = fetch_all_rows(OVERVIEW_SHEET_ID, "H", page_size=200, max_rows=2000)
    overview_list: list[dict] = []
    for rnum, cols in ov_raw[1:]:
        if len(cols) < 4 or not cols[0]:
            continue
        padded = cols + [""] * (8 - len(cols))
        overview_list.append({
            "dataset_task": padded[0],
            "eval_protocol": padded[1],
            "sota_arm": padded[2],
            "sota_score": padded[3],
            "baseline_arm": padded[4],
            "baseline_score": "",
            "delta_text": padded[5],
            "owner": padded[6],
            "takeaways": padded[7],
        })

    # 2. Read ALL rows of Full Detail sheet (ViVcK7) with automatic pagination
    det_raw = fetch_all_rows(DETAIL_SHEET_ID, "K", page_size=400, max_rows=8000)
    grouped_arms: dict[str, list[tuple[int, list[str]]]] = {}
    group_order: list[str] = []
    for rnum, cols in det_raw[1:]:
        if len(cols) < 3 or not cols[0] or not cols[2]:
            continue
        padded = cols + [""] * (11 - len(cols))
        key = padded[0]
        if key not in grouped_arms:
            grouped_arms[key] = []
            group_order.append(key)
        grouped_arms[key].append((rnum, padded))

    studies: list[dict] = []
    total_arms = 0
    for task_name in group_order:
        rows = grouped_arms[task_name]
        study_id = slug_id("intact-study", task_name)
        ov = match_overview(task_name, overview_list)

        arms_payload: list[dict] = []
        best_arm = rows[0][1][2]
        best_score = rows[0][1][4]
        baseline_arm = ""
        baseline_score = ""
        owners_seen: list[str] = []
        protocols_seen: list[str] = []

        for rnum, c in rows:
            # c = [task, protocol, arm, single_change, primary, aux, delta, owner, date, status, source]
            if c[1] and c[1] not in protocols_seen:
                protocols_seen.append(c[1])
            if c[7] and c[7] not in owners_seen:
                owners_seen.append(c[7])
            if ("基线" in c[2] or "基线" in c[6] or "baseline" in c[2].lower()) and not baseline_arm:
                baseline_arm = c[2]
                baseline_score = c[4]

            host_id = ""
            m_host = HOST_RE.search(c[10])
            if m_host:
                cand = f"host-{m_host.group(1).lower()}"
                if cand in known_hosts:
                    host_id = cand

            sd, st = infer_seeds(c[4], c[5])
            status = map_arm_status(c[9])
            if status in ("running", "queued"):
                sd = 0
            confound = ""
            if any(w in (c[5] + " " + c[9]) for w in ("塌缩", "证伪", "泄露", "异常", "漂移")):
                confound = c[5][:100] or c[9]

            arms_payload.append({
                "id": f"intact-arm-r{rnum}",
                "study_id": study_id,
                "arm_name": c[2],
                "single_change": c[3],
                "primary_metric": c[4],
                "aux_metric": c[5],
                "delta_vs_baseline": c[6],
                "seeds_done": sd,
                "seeds_total": st,
                "status": status,
                "confound_warning": confound,
                "host_id": host_id,
                "data_source": c[10] or "INTACT 飞书汇总表",
                "owner": c[7],
                "run_date": c[8],
            })

        total_arms += len(arms_payload)
        studies.append({
            "id": study_id,
            "dataset_task": task_name,
            "eval_protocol": (ov["eval_protocol"] if ov and normalize_key(ov["dataset_task"]) == normalize_key(task_name) else " / ".join(protocols_seen[:2]))[:160],
            "sota_arm": (ov["sota_arm"] if ov and normalize_key(ov["dataset_task"]) == normalize_key(task_name) else best_arm)[:140],
            "sota_score": (ov["sota_score"] if ov and normalize_key(ov["dataset_task"]) == normalize_key(task_name) else best_score)[:120],
            "baseline_arm": (ov["baseline_arm"] if ov and normalize_key(ov["dataset_task"]) == normalize_key(task_name) else (baseline_arm or "同组基线"))[:120],
            "baseline_score": baseline_score[:80],
            "delta_text": (ov["delta_text"] if ov and normalize_key(ov["dataset_task"]) == normalize_key(task_name) else rows[0][1][6])[:100],
            "owner": (ov["owner"] if ov else " / ".join(owners_seen[:3]))[:80],
            "takeaways": (ov["takeaways"] if ov else f"共 {len(arms_payload)} 组同口径消融记录（来自 INTACT 全员消融明细表）")[:400],
            "status": "active",
            "arms": arms_payload,
        })

    if args.dry_run:
        print(f"intact_sheet_sync dry-run: overview={len(overview_list)}, studies={len(studies)}, arms={total_arms}")
        return

    # Sync in batches so JSON stays well under 4MB limit
    synced = 0
    batch_size = 10
    for i in range(0, len(studies), batch_size):
        res = post(args, "ablation/sync", {"studies": studies[i : i + batch_size]})
        if isinstance(res, dict):
            synced += int(res.get("synced", 0))
    print(f"intact_sheet_sync: studies={len(studies)}, arms={total_arms}, synced={synced}")


if __name__ == "__main__":
    main()
