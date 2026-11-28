"""Sync and poll configured WAM-allowed GPU hosts concurrently."""
import concurrent.futures
import csv
import json
import re
import shlex
import shutil
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import quote
from common import parser, post, request, run

ARK_QUEUE_DB = Path.home() / ".ark/gpu_servers.yaml.queue.sqlite3"

ALLOW = re.compile(r"(?:H200-[12]|H20-(?:96-)?[123]|4090-(?:48-)?[0-9]+)", re.I)
DENY = re.compile(r"(?:^|[^a-z0-9])(?:5090D-[a-z0-9-]+|H20-(?:96-)?4)(?:$|[^a-z0-9])", re.I)
NVIDIA_QUERY = [
    "nvidia-smi",
    "--query-gpu=index,name,memory.used,memory.total,utilization.gpu,temperature.gpu",
    "--format=csv,noheader,nounits",
]


def allowed(host):
    return (host.get("policy") == "allowed" and bool(ALLOW.fullmatch(host.get("ssh_alias", "")))
            and not any(DENY.search(host.get(k, "")) for k in ("id", "name", "ssh_alias", "endpoint")))


def tier_for(alias):
    low = alias.lower()
    if low.startswith("h200-"):
        return "H200"
    if low.startswith("h20-"):
        return "H20"
    if low.startswith("4090-48-"):
        return "4090-48"
    if low.startswith("4090-"):
        return "4090"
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
        data = run([*ssh, alias, *NVIDIA_QUERY], 15)
        gpus = decode_gpus(data)
        return (host, "online", f"{len(gpus)} gpus", gpus)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as err:
        return (host, "offline", type(err).__name__, [])


def poll_local_host(args, host):
    if not shutil.which("nvidia-smi"):
        return None
    try:
        data = run(NVIDIA_QUERY, 5)
        gpus = decode_gpus(data)
        if gpus:
            post(args, "hosts/" + quote(host["id"], safe="") + "/heartbeat", {"status": "online", "gpus": gpus})
            return (host["name"], "online", f"{len(gpus)} gpus")
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        return None
    return None


def load_ark_running_jobs():
    """Read-only lookup of active ARK GPU jobs keyed by (server_lower, gpu_index)."""
    jobs = {}
    if not ARK_QUEUE_DB.exists():
        return jobs
    try:
        con = sqlite3.connect(f"file:{ARK_QUEUE_DB}?mode=ro", uri=True)
        for status, server, idxs, job in con.execute(
            "SELECT status, server, gpu_indices, job FROM gpu_jobs WHERE status IN ('running', 'queued')"
        ).fetchall():
            if not server or not job:
                continue
            try:
                parsed = json.loads(idxs) if isinstance(idxs, str) else list(idxs or [])
            except Exception:
                parsed = []
            label = f"ARK:{job}" if status == "running" else f"ARK(排队):{job}"
            for idx in parsed:
                jobs.setdefault((server.lower(), int(idx)), []).append(label)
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
    args = p.parse_args()
    specs = host_specs(args.config)
    configured = {h["ssh_alias"].lower() for h in specs}
    if args.dry_run:
        print(f"configured WAM candidates ({len(specs)}, no SSH):", ", ".join(h["ssh_alias"] for h in specs))
        return
    hosts, created = sync_hosts(args, specs)
    active_jobs = load_ark_running_jobs()
    for host in hosts:
        if host.get("mode") == "local" and host.get("policy") == "allowed":
            poll_local_host(args, host)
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
    print(f"gpu_collect: synced +{created} hosts, online {len(online)}/{len(targets)}, offline {len(offline)}")
    if offline:
        print("offline:", ", ".join(sorted(offline, key=natural_key)))


if __name__ == "__main__":
    main()
