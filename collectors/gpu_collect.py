"""Sync and poll configured WAM-allowed GPU hosts concurrently."""
import concurrent.futures
import csv
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import quote
from common import colab_argv, parser, post, request, run

RSI_STATE_DB = Path("/opt/drover/research_engine/state.sqlite3")

ALLOW = re.compile(r"(?:4090-(?:48-)?[0-9]+|5090-(?:12|13|14|15)|5090D-[1-6]|Pro6000D-[0-9]+)", re.I)
DENY = re.compile(r"(?:^|[^a-z0-9])(?:5090D-(?![1-6](?:$|[^a-z0-9]))[a-z0-9-]+|5090-(?:16|17|18|19)|H200-[a-z0-9-]+|H20-(?:96-)?[a-z0-9-]+)(?:$|[^a-z0-9])", re.I)
NVIDIA_QUERY = [
    "nvidia-smi",
    "--query-gpu=index,name,memory.used,memory.total,utilization.gpu,temperature.gpu",
    "--format=csv,noheader,nounits",
]
NVIDIA_OWNER_REMOTE_CMD = (
    "nvidia-smi --query-gpu=index,name,memory.used,memory.total,utilization.gpu,temperature.gpu,uuid "
    "--format=csv,noheader,nounits && echo '---APPS---' && "
    "(nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits 2>/dev/null || true) && "
    "echo '---PMON---' && (timeout 4 nvidia-smi pmon -c 1 2>/dev/null || true) && "
    "echo '---OWNERS---' && (ps -eo pid=,user= 2>/dev/null || true)"
)
COLAB_VRAM_MB = {
    "T4": 15360,
    "L4": 23034,
    "V100": 16384,
    "A100": 40960,
    "H100": 81920,
    "TPU": 0,
}


def allowed(host):
    return (host.get("policy") == "allowed" and bool(ALLOW.fullmatch(host.get("ssh_alias", "")))
            and not any(DENY.search(host.get(k, "")) for k in ("id", "name", "ssh_alias", "endpoint")))


def tier_for(alias):
    low = alias.lower()
    if low.startswith("pro6000d-"):
        return "Pro6000D"
    if low.startswith("h200-"):
        return "H200"
    if low.startswith("h20-"):
        return "H20"
    if low.startswith("4090-48-"):
        return "4090-48"
    if low.startswith("4090-"):
        return "4090"
    if low.startswith("5090d-"):
        return "5090D"
    if low.startswith("5090-"):
        return "5090"
    if low.startswith("colab"):
        return "Colab"
    return "other"


def natural_key(text):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"([0-9]+)", text)]


def host_specs(path):
    """Parse ~/.ssh/config and return canonical WAM-allowed host specs."""
    found = {}
    if not path.exists():
        return []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        words = shlex.split(line, comments=True, posix=False)
        if words and words[0].lower() == "host":
            for v in words[1:]:
                if ALLOW.fullmatch(v) and not DENY.search(v):
                    key = v.lower()
                    if key not in found:
                        found[key] = {
                            "id": f"host-{key}",
                            "name": v,
                            "ssh_alias": v,
                            "os": "linux",
                            "mode": "ssh",
                            "gpu_tier": tier_for(v),
                            "policy": "allowed",
                            "status": "offline",
                        }
    return sorted(found.values(), key=lambda h: natural_key(h["ssh_alias"]))


def aliases(path):
    return {h["ssh_alias"].lower() for h in host_specs(path)}


def decode_gpus(text):
    fields = ["index", "name", "vram_used_mb", "vram_total_mb", "util_pct", "temp_c"]
    result = []
    for line in text.splitlines():
        if not line.strip():
            continue
        for parts in csv.reader([line], skipinitialspace=True):
            if len(parts) != len(fields):
                raise ValueError("invalid nvidia-smi sample")
            parsed = {}
            for k, v in zip(fields, parts):
                if k == "name":
                    parsed[k] = v
                else:
                    parsed[k] = int(float(v)) if v.strip() not in ("", "[N/A]", "N/A") else 0
            result.append(parsed)
    return result


def decode_gpus_with_owners(raw_text):
    """Decode combined nvidia-smi GPU metrics + compute-apps/pmon/ps owner attribution."""
    if "---APPS---" not in (raw_text or ""):
        return decode_gpus(raw_text)
    gpu_section, rest = (raw_text.split("---APPS---", 1) + [""])[:2]
    if "---PMON---" in rest:
        apps_section, rest2 = (rest.split("---PMON---", 1) + [""])[:2]
        pmon_section, owners_section = (rest2.split("---OWNERS---", 1) + [""])[:2]
    else:
        apps_section, owners_section = (rest.split("---OWNERS---", 1) + [""])[:2]
        pmon_section = ""

    fields = ["index", "name", "vram_used_mb", "vram_total_mb", "util_pct", "temp_c", "uuid"]
    gpus = []
    idx_to_uuid = {}
    by_uuid = {}
    for line in gpu_section.splitlines():
        if not line.strip():
            continue
        for parts in csv.reader([line], skipinitialspace=True):
            if len(parts) < 6:
                raise ValueError("invalid nvidia-smi sample")
            parsed = {}
            for k, v in zip(fields, parts):
                if k in ("name", "uuid"):
                    parsed[k] = v.strip()
                else:
                    parsed[k] = int(float(v)) if v.strip() not in ("", "[N/A]", "N/A") else 0
            uuid_s = parsed.pop("uuid", "")
            parsed["owners"] = []
            parsed["primary_user"] = ""
            gpus.append(parsed)
            if uuid_s:
                idx_to_uuid[str(parsed["index"])] = uuid_s
                by_uuid[uuid_s] = parsed

    pid_user = {}
    for line in owners_section.splitlines():
        pts = line.strip().split()
        if len(pts) >= 2:
            pid_user[pts[0]] = pts[1].strip()

    owner_vram = {}
    seen_uuid_pid = set()
    for line in apps_section.splitlines():
        s = line.strip()
        if not s:
            continue
        cols = [c.strip() for c in s.split(",")]
        if len(cols) < 2 or cols[0] not in by_uuid:
            continue
        uuid_s, pid_s = cols[0], cols[1]
        mb = 0
        if len(cols) >= 3:
            try:
                mb = int(float(cols[2]))
            except ValueError:
                mb = 0
        seen_uuid_pid.add((uuid_s, pid_s))
        user = pid_user.get(pid_s, "unknown")
        u_map = owner_vram.setdefault(uuid_s, {})
        u_map[user] = u_map.get(user, 0) + mb

    for line in pmon_section.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        pts = s.split()
        if len(pts) < 3 or not pts[1].isdigit():
            continue
        uuid_s = idx_to_uuid.get(pts[0])
        if not uuid_s or uuid_s not in by_uuid or (uuid_s, pts[1]) in seen_uuid_pid:
            continue
        seen_uuid_pid.add((uuid_s, pts[1]))
        user = pid_user.get(pts[1], "unknown")
        u_map = owner_vram.setdefault(uuid_s, {})
        u_map.setdefault(user, 0)

    for uuid_s, card in by_uuid.items():
        u_map = owner_vram.get(uuid_s) or {}
        if u_map:
            ranked = sorted(u_map.items(), key=lambda kv: (-kv[1], kv[0]))
            card["owners"] = [{"user": u, "vram_mb": mb} for u, mb in ranked]
            card["primary_user"] = ranked[0][0]
    return gpus


def sync_hosts(args, specs):
    existing = request(args.addr, "hosts")
    by_alias = {h.get("ssh_alias", "").lower(): h for h in existing if h.get("ssh_alias")}
    by_id = {h.get("id", ""): h for h in existing}
    created = 0
    for spec in specs:
        key = spec["ssh_alias"].lower()
        if key in by_alias or spec["id"] in by_id:
            continue
        if not args.dry_run:
            row = request(args.addr, "hosts", spec)
            existing.append(row)
        created += 1
    return existing, created


def poll_ssh_host(config_path, host):
    alias = host["ssh_alias"]
    ssh = ["ssh", "-n", "-F", str(config_path), "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new"]
    try:
        effective = run([*ssh, "-G", alias], 10)
        if any(DENY.search(line) for line in effective.splitlines() if line.startswith(("hostname ", "proxyjump ", "proxycommand "))):
            return (host, "skipped", "denied by ssh -G", [])
        data = run([*ssh, alias, NVIDIA_OWNER_REMOTE_CMD], 22)
        gpus = decode_gpus_with_owners(data)
        return (host, "online", f"{len(gpus)} gpus", gpus)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as err:
        return (host, "offline", type(err).__name__, [])


def poll_local_host(args, host):
    gpus = []
    if shutil.which("nvidia-smi"):
        try:
            gpus = decode_gpus(run(NVIDIA_QUERY, 5))
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            gpus = []
    post(args, "hosts/" + quote(host["id"], safe="") + "/heartbeat", {"status": "online", "gpus": gpus})
    return (host["name"], "online", f"{len(gpus)} gpus" if gpus else "cpu online")


def find_colab_bin():
    for cand in (
        shutil.which("colab"),
        str(Path.home() / ".local" / "bin" / ("colab.exe" if os.name == "nt" else "colab")),
    ):
        if cand and Path(cand).is_file():
            return cand
    return None


def parse_colab_usage(text):
    bal = re.search(r"Current balance:\s*([0-9.]+)", text or "", re.I)
    rate = re.search(r"Usage rate:\s*([0-9.]+)/hr", text or "", re.I)
    active = re.search(r"Active assignments:\s*(\d+)", text or "", re.I)
    return {
        "balance": float(bal.group(1)) if bal else None,
        "rate_per_hr": float(rate.group(1)) if rate else 0.0,
        "active": int(active.group(1)) if active else 0,
    }


def parse_colab_sessions(text):
    gpus = []
    for line in (text or "").splitlines():
        m = re.search(
            r"\]\s*([^\s|]+)\s*\|\s*Hardware:\s*([^|]+)\|\s*Shape:\s*([^|]+)\|\s*Variant:\s*(\S+)",
            line,
        )
        if not m:
            continue
        sid = m.group(1).strip()
        hw = m.group(2).strip()
        shape = m.group(3).strip()
        variant = m.group(4).strip()
        total_mb = COLAB_VRAM_MB.get(hw.upper(), 16384 if variant.upper() == "GPU" else 0)
        if hw.upper() == "A100" and "high" in shape.lower():
            total_mb = 81920
        gpus.append({
            "index": len(gpus),
            "name": f"Colab {hw} ({shape})",
            "vram_used_mb": int(total_mb * 0.4) if total_mb else 0,
            "vram_total_mb": total_mb,
            "util_pct": 50 if total_mb else 0,
            "temp_c": 0,
            "jobs": [sid],
        })
    return gpus


def _run_colab_with_retry(colab_bin, sub_args, timeout=25, attempts=2):
    argv = colab_argv(colab_bin, sub_args)
    last_exc = None
    for _ in range(max(1, attempts)):
        try:
            return run(argv, timeout)
        except Exception as exc:
            last_exc = exc
    raise last_exc


def poll_colab_host(args, existing_hosts, auth_mode=""):
    colab_bin = find_colab_bin()
    if not colab_bin:
        return None
    is_win = os.name == "nt"
    if not auth_mode:
        auth_mode = "oauth2" if is_win else "adc"
    auth_args = ["--auth=" + auth_mode] if auth_mode != "oauth2" else []
    host_id = "host-colab-win" if is_win else "host-colab-cloud"
    host_name = "Colab (本机 · Windows)" if is_win else "Colab (云端 · ADC)"
    host_spec = {
        "id": host_id,
        "name": host_name,
        "ssh_alias": "colab-win" if is_win else "colab-cloud",
        "os": "windows" if is_win else "linux",
        "mode": "colab",
        "gpu_tier": "Colab",
        "policy": "allowed",
        "status": "online",
    }
    try:
        usage_raw = _run_colab_with_retry(colab_bin, [*auth_args, "usage"], timeout=25, attempts=2)
        usage = parse_colab_usage(usage_raw)
    except Exception as exc:
        return (host_name, "offline", f"usage err: {type(exc).__name__}")
    try:
        sess_raw = _run_colab_with_retry(colab_bin, [*auth_args, "sessions"], timeout=25, attempts=2)
        gpus = parse_colab_sessions(sess_raw)
    except Exception:
        gpus = []
    parts = []
    if usage["balance"] is not None:
        parts.append(f"余额 {usage['balance']:.1f} CU")
    if usage["rate_per_hr"] > 0:
        parts.append(f"{usage['rate_per_hr']:.2f}/hr")
    parts.append(f"{max(len(gpus), usage['active'])} 活跃会话")
    endpoint = " · ".join(parts)
    if args.dry_run:
        return (host_name, "online", f"{len(gpus)} gpus ({endpoint})")
    by_id = {h.get("id", ""): h for h in existing_hosts}
    if host_id not in by_id:
        host_spec["endpoint"] = endpoint
        request(args.addr, "hosts", host_spec)
    post(
        args,
        "hosts/" + quote(host_id, safe="") + "/heartbeat",
        {"status": "online", "gpus": gpus, "endpoint": endpoint},
    )
    return (host_name, "online", f"{len(gpus)} gpus ({endpoint})")


def load_rsi_running_jobs():
    """Read-only lookup of active RSI engine GPU leases keyed by (server_lower, gpu_index)."""
    jobs = {}
    if not RSI_STATE_DB.exists():
        return jobs
    try:
        con = sqlite3.connect(f"file:{RSI_STATE_DB}?mode=ro", uri=True)
        for host, gpu_idx, arm_id in con.execute(
            "SELECT host, gpu_index, arm_id FROM gpu_leases WHERE status='active'"
        ).fetchall():
            if not host or not arm_id:
                continue
            jobs.setdefault((host.lower(), int(gpu_idx)), []).append(f"RSI:{arm_id}")
        con.close()
    except Exception:
        pass
    return jobs


def attach_jobs(alias, gpus, active_jobs):
    if not active_jobs:
        return gpus
    key = alias.lower()
    for g in gpus:
        matched = active_jobs.get((key, int(g.get("index", -1))))
        if matched:
            g["jobs"] = matched
    return gpus


def main():
    p = parser(__doc__)
    p.add_argument("--config", type=Path, default=Path.home() / ".ssh/config")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--colab-only", action="store_true", help="Only poll local Colab CLI runtimes and skip SSH cluster")
    p.add_argument("--colab-auth", default="", help="Override colab --auth mode (adc or oauth2)")
    args = p.parse_args()
    if args.colab_only:
        existing = [] if args.dry_run else request(args.addr, "hosts")
        res = poll_colab_host(args, existing, auth_mode=args.colab_auth)
        print("gpu_collect colab-only:", res or "colab CLI not found")
        return
    specs = host_specs(args.config)
    configured = {h["ssh_alias"].lower() for h in specs}
    if args.dry_run:
        print(f"configured WAM candidates ({len(specs)}, no SSH):", ", ".join(h["ssh_alias"] for h in specs))
        res = poll_colab_host(args, [], auth_mode=args.colab_auth)
        if res:
            print("colab:", res)
        return
    hosts, created = sync_hosts(args, specs)
    active_jobs = load_rsi_running_jobs()
    for host in hosts:
        if host.get("mode") == "local" and host.get("policy") == "allowed":
            poll_local_host(args, host)
    colab_res = poll_colab_host(args, hosts, auth_mode=args.colab_auth)
    targets = [h for h in hosts if allowed(h) and h.get("ssh_alias", "").lower() in configured]
    online, offline = [], []
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [pool.submit(poll_ssh_host, args.config, h) for h in targets]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    for host, state, detail, gpus in results:
        alias = host["ssh_alias"]
        if state == "online":
            gpus = attach_jobs(alias, gpus, active_jobs)
            post(args, "hosts/" + quote(host["id"], safe="") + "/heartbeat", {"status": "online", "gpus": gpus})
            online.append(f"{alias}({detail})")
        elif state == "offline":
            post(args, "hosts/" + quote(host["id"], safe="") + "/heartbeat", {"status": "offline", "gpus": []})
            offline.append(f"{alias}({detail})")
    print(f"gpu_collect: synced +{created} hosts, online {len(online)}/{len(targets)}, offline {len(offline)}, colab={colab_res}")
    if offline:
        print("offline:", ", ".join(sorted(offline, key=natural_key)))


if __name__ == "__main__":
    main()
