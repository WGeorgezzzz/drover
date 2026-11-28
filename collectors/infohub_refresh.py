#!/usr/bin/env python3
"""Contabo one-click incremental InfoHub sync + AI card organize + Drover Inbox ingest."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import infohub_sync  # noqa: E402
from common import parser, post  # noqa: E402


def main() -> None:
    p = parser(__doc__)
    p.add_argument("--infohub-dir", type=Path, default=Path(os.environ.get("DROVER_INFOHUB_DIR", "/opt/infohub")))
    p.add_argument("--infohub-cfg", type=Path, default=Path(os.environ.get("DROVER_INFOHUB_CFG", "/opt/infohub/config/hub.local.yaml")))
    p.add_argument("--hub-db", type=Path, default=Path(os.environ.get("DROVER_INFOHUB_DB", "/opt/infohub/data/hub.db")))
    args = p.parse_args()

    # 1. Trigger incremental Layer 1 Feishu sync + Layer 2 rule & AI organize on Contabo InfoHub primary
    if args.infohub_dir.exists() and args.infohub_cfg.exists():
        env = os.environ.copy()
        env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
        env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
        env_file = Path.home() / ".codex" / "sub2api.env"
        if env_file.exists():
            for ln in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "=" in ln and not ln.lstrip().startswith("#"):
                    k, v = ln.split("=", 1)
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        subprocess.run(
            [sys.executable, "-m", "infohub", "--config", str(args.infohub_cfg), "sync"],
            cwd=str(args.infohub_dir),
            env=env,
            timeout=90,
            check=False,
        )
        subprocess.run(
            [sys.executable, "-m", "infohub", "--config", str(args.infohub_cfg), "organize", "--ai"],
            cwd=str(args.infohub_dir),
            env=env,
            timeout=120,
            check=False,
        )

    # 2. Push fresh structured InfoHub cards directly into Drover Inbox
    items = infohub_sync.collect_infohub(args.hub_db, (), ai_limit=220, raw_limit=40)
    if args.dry_run:
        print(f"infohub_refresh dry-run: {len(items)} items")
        return
    for i in range(0, len(items), 50):
        post(args, "ingest", {"items": items[i : i + 50]})
    print(f"infohub_refresh: synced {len(items)} items")


if __name__ == "__main__":
    main()
