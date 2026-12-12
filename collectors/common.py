"""Shared, bounded HTTP I/O. Collectors never change an upstream source."""
import argparse
import datetime as dt
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

_COLAB_IPV4_SHIM = (
    "import socket, sys\n"
    "_orig = socket.getaddrinfo\n"
    "def _ipv4_first(*a, **kw):\n"
    "    res = _orig(*a, **kw)\n"
    "    return [r for r in res if r[0] == socket.AF_INET] + [r for r in res if r[0] != socket.AF_INET]\n"
    "socket.getaddrinfo = _ipv4_first\n"
    "from colab_cli.cli import main\n"
    "sys.argv = ['colab', *sys.argv[1:]]\n"
    "sys.exit(main())\n"
)


def colab_argv(colab_bin, sub_args):
    """Build argv for colab CLI, preferring IPv4-first DNS on POSIX Python shims.

    Avoids 20s+ stalls when dual-stack Google endpoints return unreachable IPv6
    AAAA records ahead of IPv4 A records (urllib3/requests has no Happy Eyeballs).
    """
    if os.name != "nt" and colab_bin:
        try:
            p = Path(colab_bin)
            if p.is_file():
                head = p.read_bytes()[:512].decode("utf-8", errors="ignore")
                lines = head.splitlines()
                if lines and lines[0].startswith("#!") and "from colab_cli.cli import main" in head:
                    shebang = shlex.split(lines[0][2:].strip())
                    if shebang:
                        interp = shebang[0]
                        if Path(interp).name == "env" and len(shebang) >= 2:
                            interp = shutil.which(shebang[1]) or ""
                        if interp and Path(interp).is_file() and "python" in Path(interp).name.lower():
                            return [interp, "-c", _COLAB_IPV4_SHIM, *sub_args]
        except OSError:
            pass
    return [colab_bin, *sub_args]


def parser(description):
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--addr", default=os.getenv("DROVER_ADDR", "http://127.0.0.1:3020"))
    p.add_argument("--dry-run", action="store_true", help="Preview counts without posting")
    return p


def _is_local_addr(addr):
    host = (urllib.parse.urlparse(addr).hostname or "").lower()
    local_hosts = {"127.0.0.1", "localhost", "::1", "172.29.250.1"}
    if bind_ip := os.getenv("DROVER_LOCAL_BIND_IP", "").strip().lower():
        local_hosts.add(bind_ip)
    return host in local_hosts


def _open(req, addr, timeout=15):
    if _is_local_addr(addr):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def request(addr, path, data=None, timeout=15):
    headers = {"Content-Type": "application/json"}
    if token := os.getenv("DROVER_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    elif "172.29.250.1" in addr:
        headers["Host"] = "127.0.0.1:18097"
    body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
    req = urllib.request.Request(addr.rstrip("/") + "/api/v1/" + path, body, headers)
    with _open(req, addr, timeout=timeout) as response:
        result = json.load(response)
    if not result["ok"]:
        raise ValueError("Drover rejected the batch")
    return result["data"]


def post(args, path, data):
    if not args.dry_run:
        request(args.addr, path, data)
    count = sum(len(v) for v in data.values() if isinstance(v, list))
    print(f"{'preview' if args.dry_run else 'posted'} {path} ({count or 1} records)")


def run(argv, timeout=30):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout


def message(source, channel, record):
    text = record.get("text") or record.get("content") or record.get("title") or record.get("body")
    if not text:
        return None
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    sender = record.get("sender") or ""
    if isinstance(sender, dict):
        sender = sender.get("name") or sender.get("id") or ""
    stamp = record.get("time") or record.get("create_time") or record.get("timestamp") or ""
    if str(stamp).isdigit():
        seconds = int(stamp) / (1000 if len(str(stamp)) >= 13 else 1)
        stamp = dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()
    key = record.get("message_id") or record.get("server_id")
    if not key or str(key) == "0":
        stable = [channel, stamp, sender, record.get("local_id"), record.get("database"), text]
        key = hashlib.sha256(json.dumps(stable, ensure_ascii=False).encode()).hexdigest()
    item = dict(source=source, source_key=f"{source}:{channel}:{key}", channel=channel,
                sender=sender, title=text.strip()[:90], body=text, topic=channel)
    if stamp:
        item["occurred_at"] = str(stamp)
    return item

