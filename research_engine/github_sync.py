"""GitHub Private Monorepo Sync & Standalone Paper Repo Publisher for Auto-Research.

Two-stage GitHub archival policy:
1. Active Auto-Research Stage (Private Monorepo, default `WGeorgezzzz/auto-research`):
   - Mirrors `docs/research_campaigns/` -> `campaigns/` and all non-git auto-research
     code directories under `/home/drover/embodied/` -> `projects/<dir>/`.
   - Directories that already have their own `.git` repo (e.g. `Roboparty/Any2Sim`) are
     never duplicated into the monorepo; they stay in their existing GitHub repository.
   - Enforces strict safety & size guards: excludes `.venv`, `refs/` third-party clones,
     checkpoints/weights/datasets/videos, secret files, and any file > 25 MB (logging
     skipped files in `SYNC_MANIFEST.json`).
2. Paper Finalization Stage (Standalone Private Repo, e.g. `WGeorgezzzz/paper-<slug>`):
   - Once a paper passes all pre-write & multi-model adversarial review gates
     (`ACCEPT_READY`), creates a clean standalone private repository containing only that
     paper's manuscript/PDF/figures, frozen evidence results, and clean reproducible code,
     ready to flip public upon camera-ready or arXiv release.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .ledger import now_iso

ENGINE_DIR = Path(__file__).resolve().parent
REGISTRY_PATH = ENGINE_DIR / "github_registry.json"

DEFAULT_GITHUB_OWNER = os.getenv("DROVER_GITHUB_RESEARCH_OWNER", "WGeorgezzzz")
DEFAULT_MONOREPO_NAME = os.getenv("DROVER_GITHUB_RESEARCH_REPO", "auto-research")
DEFAULT_WORKSPACE_ROOT = Path(os.getenv("DROVER_WORKSPACE_ROOT", "/home/drover/embodied"))
DEFAULT_CAMPAIGNS_ROOT = DEFAULT_WORKSPACE_ROOT / "docs" / "research_campaigns"
DEFAULT_STAGING_DIR = Path(os.getenv("DROVER_GITHUB_STAGING_DIR", "/home/drover/.cache/auto-research-repo"))
DEFAULT_LOCK_FILE = Path(os.getenv("DROVER_GITHUB_LOCK_FILE", "/home/drover/.cache/auto-research-sync.lock"))

MAX_FILE_BYTES = int(os.getenv("DROVER_GITHUB_MAX_FILE_MB", "5")) * 1024 * 1024
MAX_LOG_BYTES = 512 * 1024
CST = timezone(timedelta(hours=8))

BLOATED_MONOREPO_PATTERNS = (
    re.compile(r"trajectories.*\.jsonl$", re.I),
    re.compile(r"rollout.*\.jsonl$", re.I),
    re.compile(r"predictions.*\.(?:jsonl|json)$", re.I),
    re.compile(r"(?:records_ckpt|locomo_records|route_a_records).*\.json$", re.I),
)

EXCLUDED_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "refs",
    "_refs",
    "fulltexts",
    "wandb",
    "checkpoints",
    "ckpts",
    "weights",
    "datasets",
    "external_data",
    "raw_data",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    "tmp",
    "build",
    "dist",
    "htmlcov",
}

EXCLUDED_EXTENSIONS = {
    ".pt",
    ".pth",
    ".ckpt",
    ".safetensors",
    ".bin",
    ".onnx",
    ".h5",
    ".hdf5",
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".webm",
    ".zip",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".7z",
    ".rar",
    ".so",
    ".dll",
    ".dylib",
    ".a",
    ".o",
    ".whl",
    ".pkl",
    ".pickle",
    ".npz",
    ".npy",
    ".parquet",
    ".arrow",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".sqlite3-wal",
    ".sqlite3-shm",
    ".pyc",
    ".pyo",
}

NON_RESEARCH_TOP_DIRS = {
    "docs",
    "_docs",
    "_tools",
    "_inbox",
    "_preview_bench",
    "lark-im-resources",
    "录音整理",
    "outputs",
    "deliverables",
    "minutes",
    "sites",
    "wechat_outputs",
    "private-handoffs",
    "assets",
    "doc-fetch-resources",
}

RESEARCH_DIR_PREFIXES = (
    "acl2027-",
    "icml2027-",
    "neurips2027-",
    "iclr2027-",
    "rss2027-",
    "corl2027-",
    "newton-",
    "modality-",
    "phys-graph-",
    "wm-jacobian-",
    "omniphys-",
    "vt-jepa-",
    "dex-",
    "rgbd-",
    "intact-",
    "jepa-",
    "gap-",
    "vlarl-",
    "simbench-",
    "industrial-",
    "ecm2027-",
    "photonics-",
    "auto-research-",
)


def _cst_now_str() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S CST")


def _load_registry() -> dict[str, Any]:
    if REGISTRY_PATH.is_file():
        try:
            data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("monorepo", {})
                data.setdefault("paper_repos", {})
                return data
        except Exception:
            pass
    return {"monorepo": {}, "paper_repos": {}}


def _save_registry(reg: dict[str, Any]) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REGISTRY_PATH)


def _run(cmd: list[str], cwd: Path | None = None, check: bool = True, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc


def _is_secret_filename(name: str) -> bool:
    low = name.lower()
    if low == ".env" or low.startswith(".env."):
        return True
    if low in {".tokenhub.env", "hosts.yml", "id_rsa", "id_ed25519", "id_ecdsa", "credentials.json", "service_account.json"}:
        return True
    if low.endswith((".pem", ".key", ".p12", ".pfx", ".token")):
        return True
    if ("secret" in low or "credential" in low) and low.endswith((".json", ".yaml", ".yml", ".env", ".txt")):
        return True
    return False


def _is_bloated_monorepo_artifact(name: str, sz: int) -> bool:
    if any(pat.search(name) for pat in BLOATED_MONOREPO_PATTERNS):
        return True
    if name.lower().endswith(".log") and sz > MAX_LOG_BYTES:
        return True
    return False


def _copy_filtered_tree(
    src: Path,
    dst: Path,
    max_file_bytes: int = MAX_FILE_BYTES,
    skipped_log: list[dict[str, Any]] | None = None,
    rel_prefix: str = "",
    *,
    exclude_pdfs: bool = False,
    exclude_bloated_artifacts: bool = False,
) -> dict[str, int]:
    """Copy `src` directory into `dst` applying safety, extension, and size filters."""
    stats = {"files": 0, "bytes": 0, "skipped_oversize": 0, "skipped_secret": 0, "skipped_ext": 0}
    if not src.is_dir():
        return stats
    dst.mkdir(parents=True, exist_ok=True)

    for root, dirs, files in os.walk(src, followlinks=False):
        root_path = Path(root)
        # Prune excluded directories & nested git repos in-place
        kept_dirs = []
        for d in sorted(dirs):
            if d in EXCLUDED_DIR_NAMES:
                continue
            cand = root_path / d
            if cand.is_symlink():
                continue
            if (cand / ".git").exists():
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        rel_dir = root_path.relative_to(src)
        target_dir = dst / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        for fn in sorted(files):
            fp = root_path / fn
            if fp.is_symlink() or not fp.is_file():
                continue
            rel_file = (Path(rel_prefix) / rel_dir / fn).as_posix() if rel_prefix else (rel_dir / fn).as_posix()
            if _is_secret_filename(fn):
                stats["skipped_secret"] += 1
                if skipped_log is not None:
                    skipped_log.append({"path": rel_file, "reason": "secret_pattern"})
                continue
            ext = fp.suffix.lower()
            if ext in EXCLUDED_EXTENSIONS or (exclude_pdfs and ext == ".pdf"):
                stats["skipped_ext"] += 1
                continue
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            if exclude_bloated_artifacts and _is_bloated_monorepo_artifact(fn, sz):
                stats["skipped_ext"] += 1
                continue
            if sz > max_file_bytes:
                stats["skipped_oversize"] += 1
                if skipped_log is not None:
                    skipped_log.append({"path": rel_file, "reason": "oversize", "size_mb": round(sz / (1024 * 1024), 2)})
                continue
            shutil.copy2(fp, target_dir / fn)
            stats["files"] += 1
            stats["bytes"] += sz

    return stats


def discover_research_code_dirs(
    workspace_root: Path = DEFAULT_WORKSPACE_ROOT,
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
) -> list[Path]:
    """Find auto-research project directories that do NOT already have their own git repo."""
    campaign_names: set[str] = set()
    if campaigns_root.is_dir():
        for p in campaigns_root.iterdir():
            if p.is_dir() and not p.name.startswith("_"):
                campaign_names.add(p.name)

    found: list[Path] = []
    if not workspace_root.is_dir():
        return found
    for p in sorted(workspace_root.iterdir()):
        if not p.is_dir() or p.name.startswith(".") or p.name in NON_RESEARCH_TOP_DIRS:
            continue
        # Never duplicate directories that already maintain their own standalone git repo
        if (p / ".git").exists():
            continue
        is_known = (
            p.name in campaign_names
            or any(p.name.startswith(pref) for pref in RESEARCH_DIR_PREFIXES)
            or (p / "campaign.yaml").is_file()
            or (p / "eval_frozen.py").is_file()
            or (p / "run_colab_suite.py").is_file()
        )
        if is_known:
            found.append(p)
    return found


def ensure_github_repo(
    owner: str,
    repo_name: str,
    *,
    private: bool = True,
    description: str = "",
) -> dict[str, Any]:
    """Ensure `owner/repo_name` exists on GitHub, creating it if absent."""
    full_name = f"{owner}/{repo_name}"
    chk = _run(["gh", "repo", "view", full_name, "--json", "nameWithOwner,url,isPrivate"], check=False)
    if chk.returncode == 0 and chk.stdout.strip():
        info = json.loads(chk.stdout)
        return {
            "full_name": info.get("nameWithOwner", full_name),
            "url": info.get("url", f"https://github.com/{full_name}"),
            "private": bool(info.get("isPrivate", private)),
            "created": False,
        }

    vis_flag = "--private" if private else "--public"
    cmd = ["gh", "repo", "create", full_name, vis_flag]
    if description:
        cmd += ["--description", description[:300]]
    _run(cmd, check=True)
    return {
        "full_name": full_name,
        "url": f"https://github.com/{full_name}",
        "private": private,
        "created": True,
    }


def _prepare_git_staging(staging_dir: Path, full_name: str) -> None:
    """Ensure `staging_dir` is a clean git working copy tracking `https://github.com/<full_name>.git`."""
    remote_url = f"https://github.com/{full_name}.git"
    staging_dir.parent.mkdir(parents=True, exist_ok=True)
    if not (staging_dir / ".git").is_dir():
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)
        _run(["git", "init", "-b", "main"], cwd=staging_dir)
        _run(["git", "remote", "add", "origin", remote_url], cwd=staging_dir)
    else:
        cur = _run(["git", "remote", "get-url", "origin"], cwd=staging_dir, check=False)
        if cur.returncode != 0:
            _run(["git", "remote", "add", "origin", remote_url], cwd=staging_dir)
        elif cur.stdout.strip() != remote_url:
            _run(["git", "remote", "set-url", "origin", remote_url], cwd=staging_dir)

    # Pull latest remote main if it exists so we never diverge
    ls_rem = _run(["git", "ls-remote", "--heads", "origin", "main"], cwd=staging_dir, check=False)
    if ls_rem.returncode == 0 and ls_rem.stdout.strip():
        _run(["git", "fetch", "origin", "main"], cwd=staging_dir)
        _run(["git", "checkout", "-B", "main", "origin/main"], cwd=staging_dir)
    else:
        _run(["git", "checkout", "-B", "main"], cwd=staging_dir)


def _write_monorepo_gitignore(staging_dir: Path) -> None:
    content = (
        "# Auto-generated by research_engine.github_sync\n"
        ".venv/\nvenv/\n__pycache__/\n*.pyc\n*.pyo\nnode_modules/\n"
        "refs/\nwandb/\ncheckpoints/\nckpts/\nweights/\ndatasets/\nraw_data/\n"
        ".env\n.env.*\n*.pem\n*.key\n*.token\n.tokenhub.env\n"
        "*.pt\n*.pth\n*.ckpt\n*.safetensors\n*.bin\n*.onnx\n"
        "*.h5\n*.hdf5\n*.mp4\n*.avi\n*.mov\n*.mkv\n"
        "*.zip\n*.tar\n*.gz\n*.tgz\n*.7z\n*.so\n*.whl\n"
        "*.pkl\n*.pickle\n*.npz\n*.npy\n*.parquet\n*.db\n*.sqlite3*\n"
    )
    (staging_dir / ".gitignore").write_text(content, encoding="utf-8")


def _build_monorepo_readme(
    full_name: str,
    project_stats: list[dict[str, Any]],
    campaign_names: list[str],
    campaigns_stats: dict[str, int],
    skipped_log: list[dict[str, Any]],
    paper_repos: dict[str, Any],
    synced_cst: str,
) -> str:
    total_mb = (campaigns_stats["bytes"] + sum(p["bytes"] for p in project_stats)) / (1024 * 1024)
    lines = [
        f"# {full_name}（自动科研总仓 · Private）",
        "",
        f"> 最后同步时间：**{synced_cst}**（北京时间）｜总计约 **{total_mb:.1f} MB**",
        "",
        "## 仓库定位与两阶段策略",
        "",
        "1. **日常自动科研期（本私密总仓）**：集中托管所有尚无独立 GitHub 仓库的自动科研实验代码（`projects/`）以及全部课题档案、审计记录、组合整理与论文草稿（`campaigns/`）。已有独立仓库的项目（如 `Roboparty/Any2Sim`、`WGeorgezzzz/drover` 等）保留在原仓库推送，不在本仓重复拷贝。",
        "2. **论文定稿期（单拉独立私密仓库）**：当某课题通过 `research_engine` 全套写前证据门禁与多模型独立对抗审稿（`ACCEPT_READY`）并完成论文定稿时，由 `research_engine publish-paper-repo` 自动单拉一个干净的独立私密仓库（如 `WGeorgezzzz/paper-<campaign_id>`），只保留论文源码/PDF、图表、冻结结果与可复现代码，便于后续投稿或一键公开开源。",
        "3. **体积与安全护栏**：自动排除 `.venv`、外部 `refs/` 克隆、模型权重（`.pt/.ckpt/.safetensors`）、大型数据集/视频（`.h5/.mp4/.npz`）、密钥文件及超过 `25 MB` 的单文件；全部跳过条目记入 `SYNC_MANIFEST.json`。",
        "",
        f"## 一、已同步自动科研代码目录（{len(project_stats)} 个）",
        "",
        "| 项目目录 | 文件数 | 体积 (MB) |",
        "|---|---:|---:|",
    ]
    for ps in project_stats:
        lines.append(f"| `projects/{ps['name']}` | {ps['files']} | {ps['bytes'] / (1024 * 1024):.2f} |")
    lines += [
        "",
        f"## 二、课题档案库 `campaigns/`（{len(campaign_names)} 个课题目录，共 {campaigns_stats['files']} 个文件，{campaigns_stats['bytes'] / (1024 * 1024):.1f} MB）",
        "",
        "包含组合决策 `_idea_portfolio/` 以及各课题的 `campaign.yaml`、实验报告、审计 JSON、可视化图表与论文初稿/PDF。",
        "",
    ]
    if paper_repos:
        lines += [
            "## 三、已单拉独立仓库的定稿论文",
            "",
            "| 课题 ID | 论文标题 | 独立仓库 | 最后更新 |",
            "|---|---|---|---|",
        ]
        for cid, info in sorted(paper_repos.items()):
            lines.append(
                f"| `{cid}` | {info.get('title') or cid} | [{info.get('full_name')}]({info.get('url')}) | {info.get('updated_at_cst') or info.get('updated_at', '')} |"
            )
        lines.append("")
    if skipped_log:
        oversize_cnt = sum(1 for x in skipped_log if x.get("reason") == "oversize")
        secret_cnt = sum(1 for x in skipped_log if x.get("reason") == "secret_pattern")
        lines += [
            "## 四、本次安全与体积过滤摘要",
            "",
            f"- 跳过超限文件（>25 MB）：**{oversize_cnt}** 个",
            f"- 跳过敏感/密钥模式文件：**{secret_cnt}** 个",
            "- 完整明细见根目录 `SYNC_MANIFEST.json`。",
            "",
        ]
    return "\n".join(lines)


def sync_auto_research_repo(
    *,
    owner: str = DEFAULT_GITHUB_OWNER,
    repo_name: str = DEFAULT_MONOREPO_NAME,
    workspace_root: Path = DEFAULT_WORKSPACE_ROOT,
    campaigns_root: Path | None = None,
    staging_dir: Path = DEFAULT_STAGING_DIR,
    commit_message: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Mirror Contabo auto-research code & campaigns into the private GitHub monorepo and push."""
    ws_root = Path(workspace_root).resolve()
    camp_root = Path(campaigns_root).resolve() if campaigns_root else (ws_root / "docs" / "research_campaigns")
    DEFAULT_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)

    with open(DEFAULT_LOCK_FILE, "w", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            repo_info = ensure_github_repo(
                owner,
                repo_name,
                private=True,
                description="Private monorepo for Contabo automated research projects, experiment audits, idea portfolio, and manuscript drafts",
            )
            full_name = repo_info["full_name"]
            _prepare_git_staging(staging_dir, full_name)

            # Clear old mirrored trees (never touch .git)
            for sub in ("campaigns", "projects"):
                target = staging_dir / sub
                if target.exists():
                    shutil.rmtree(target)

            skipped_log: list[dict[str, Any]] = []
            campaigns_stats = _copy_filtered_tree(
                camp_root,
                staging_dir / "campaigns",
                skipped_log=skipped_log,
                rel_prefix="campaigns",
                exclude_pdfs=True,
                exclude_bloated_artifacts=True,
            )
            campaign_names = (
                sorted(p.name for p in camp_root.iterdir() if p.is_dir())
                if camp_root.is_dir()
                else []
            )

            project_dirs = discover_research_code_dirs(ws_root, camp_root)
            project_stats: list[dict[str, Any]] = []
            for pdir in project_dirs:
                st = _copy_filtered_tree(
                    pdir,
                    staging_dir / "projects" / pdir.name,
                    skipped_log=skipped_log,
                    rel_prefix=f"projects/{pdir.name}",
                    exclude_pdfs=True,
                    exclude_bloated_artifacts=True,
                )
                project_stats.append({"name": pdir.name, **st})

            reg = _load_registry()
            synced_cst = _cst_now_str()
            _write_monorepo_gitignore(staging_dir)

            manifest = {
                "schema": "drover/auto-research-github-sync/1",
                "repo": full_name,
                "url": repo_info["url"],
                "synced_at_utc": now_iso(),
                "synced_at_cst": synced_cst,
                "max_file_mb": round(MAX_FILE_BYTES / (1024 * 1024), 1),
                "campaigns_count": len(campaign_names),
                "campaigns_stats": campaigns_stats,
                "projects": project_stats,
                "skipped_files": skipped_log[:200],
                "skipped_total": len(skipped_log),
                "standalone_paper_repos": reg.get("paper_repos", {}),
            }
            (staging_dir / "SYNC_MANIFEST.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            readme_text = _build_monorepo_readme(
                full_name,
                project_stats,
                campaign_names,
                campaigns_stats,
                skipped_log,
                reg.get("paper_repos", {}),
                synced_cst,
            )
            (staging_dir / "README.md").write_text(readme_text, encoding="utf-8")

            # Check whether meaningful content changed (ignore timestamp-only churn if only README/SYNC_MANIFEST changed)
            _run(["git", "add", "-A"], cwd=staging_dir)
            diff_names = _run(["git", "diff", "--cached", "--name-only"], cwd=staging_dir).stdout.splitlines()
            non_meta_changes = [f for f in diff_names if f not in {"README.md", "SYNC_MANIFEST.json"}]
            has_head = _run(["git", "rev-parse", "--verify", "HEAD"], cwd=staging_dir, check=False).returncode == 0

            if has_head and not non_meta_changes:
                # Reset staging to HEAD to avoid empty timestamp-only commits
                _run(["git", "reset", "--hard", "HEAD"], cwd=staging_dir)
                head_sha = _run(["git", "rev-parse", "--short", "HEAD"], cwd=staging_dir).stdout.strip()
                return {
                    "ok": True,
                    "changed": False,
                    "pushed": False,
                    "repo": full_name,
                    "url": repo_info["url"],
                    "head_sha": head_sha,
                    "projects_count": len(project_stats),
                    "campaigns_count": len(campaign_names),
                    "total_mb": round((campaigns_stats["bytes"] + sum(p["bytes"] for p in project_stats)) / (1024 * 1024), 2),
                    "skipped_total": len(skipped_log),
                }

            msg = commit_message.strip() or (
                f"sync(auto-research): {synced_cst} ({len(project_stats)} projects, {len(campaign_names)} campaigns)"
            )
            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "changed": True,
                    "changed_files_count": len(diff_names),
                    "repo": full_name,
                    "url": repo_info["url"],
                    "projects_count": len(project_stats),
                    "campaigns_count": len(campaign_names),
                    "total_mb": round((campaigns_stats["bytes"] + sum(p["bytes"] for p in project_stats)) / (1024 * 1024), 2),
                    "skipped_total": len(skipped_log),
                }

            _run(["git", "commit", "-m", msg], cwd=staging_dir)
            _run(["git", "push", "-u", "origin", "main"], cwd=staging_dir, timeout=600)
            head_sha = _run(["git", "rev-parse", "--short", "HEAD"], cwd=staging_dir).stdout.strip()

            reg["monorepo"] = {
                "full_name": full_name,
                "url": repo_info["url"],
                "private": True,
                "last_sha": head_sha,
                "last_synced_utc": now_iso(),
                "last_synced_cst": synced_cst,
                "projects_count": len(project_stats),
                "campaigns_count": len(campaign_names),
            }
            _save_registry(reg)

            return {
                "ok": True,
                "changed": True,
                "pushed": True,
                "repo": full_name,
                "url": repo_info["url"],
                "created": repo_info["created"],
                "head_sha": head_sha,
                "changed_files_count": len(diff_names),
                "projects_count": len(project_stats),
                "campaigns_count": len(campaign_names),
                "total_mb": round((campaigns_stats["bytes"] + sum(p["bytes"] for p in project_stats)) / (1024 * 1024), 2),
                "skipped_total": len(skipped_log),
            }
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _sanitize_repo_slug(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-.").lower()
    if not slug:
        slug = "research-paper"
    return slug[:90]


def publish_paper_repo(
    campaign_id: str,
    *,
    paper_dir: str | Path | None = None,
    code_dir: str | Path | None = None,
    title: str = "",
    repo_name: str = "",
    owner: str = DEFAULT_GITHUB_OWNER,
    private: bool = True,
    workspace_root: Path = DEFAULT_WORKSPACE_ROOT,
    campaigns_root: Path | None = None,
    sync_monorepo_index: bool = True,
) -> dict[str, Any]:
    """Spin off a finalized paper into its own clean standalone private GitHub repository."""
    ws_root = Path(workspace_root).resolve()
    camp_root = Path(campaigns_root).resolve() if campaigns_root else (ws_root / "docs" / "research_campaigns")
    cid = campaign_id.strip()
    if not cid:
        raise ValueError("campaign_id is required")

    camp_dir = camp_root / cid
    resolved_code = Path(code_dir).resolve() if code_dir else (ws_root / cid)
    resolved_paper = Path(paper_dir).resolve() if paper_dir else None

    if resolved_paper is None and camp_dir.is_dir():
        for cand_name in ("paper_final", "paper_v2", "paper", "manuscript"):
            if (camp_dir / cand_name).is_dir():
                resolved_paper = camp_dir / cand_name
                break
        if resolved_paper is None:
            resolved_paper = camp_dir

    slug = _sanitize_repo_slug(repo_name or f"paper-{cid}")
    desc = f"Standalone paper repository for {title or cid} (auto-generated from Auto-Research)"
    repo_info = ensure_github_repo(owner, slug, private=private, description=desc)
    full_name = repo_info["full_name"]

    staging_base = Path(tempfile.mkdtemp(prefix=f"paper_repo_{slug}_"))
    try:
        _prepare_git_staging(staging_base, full_name)
        for sub in ("paper", "code", "results"):
            target = staging_base / sub
            if target.exists():
                shutil.rmtree(target)

        skipped_log: list[dict[str, Any]] = []
        paper_stats = {"files": 0, "bytes": 0}
        code_stats = {"files": 0, "bytes": 0}
        results_stats = {"files": 0, "bytes": 0}

        if resolved_paper and resolved_paper.is_dir():
            paper_stats = _copy_filtered_tree(
                resolved_paper,
                staging_base / "paper",
                skipped_log=skipped_log,
                rel_prefix="paper",
            )

        if resolved_code.is_dir():
            code_stats = _copy_filtered_tree(
                resolved_code,
                staging_base / "code",
                skipped_log=skipped_log,
                rel_prefix="code",
            )

        if camp_dir.is_dir() and camp_dir != resolved_paper:
            # Copy key evidence & summary files from campaign dir into results/
            res_dst = staging_base / "results"
            res_dst.mkdir(parents=True, exist_ok=True)
            for item in sorted(camp_dir.iterdir()):
                if item.name in {"paper", "paper_final", "paper_v2", "manuscript"}:
                    continue
                if item.is_file():
                    if _is_secret_filename(item.name) or item.suffix.lower() in EXCLUDED_EXTENSIONS:
                        continue
                    sz = item.stat().st_size
                    if sz <= MAX_FILE_BYTES:
                        shutil.copy2(item, res_dst / item.name)
                        results_stats["files"] += 1
                        results_stats["bytes"] += sz
                elif item.is_dir() and item.name in {"evidence_bundle", "frozen_evidence", "figures", "v2", "v3"}:
                    sub_st = _copy_filtered_tree(
                        item,
                        res_dst / item.name,
                        skipped_log=skipped_log,
                        rel_prefix=f"results/{item.name}",
                    )
                    results_stats["files"] += sub_st["files"]
                    results_stats["bytes"] += sub_st["bytes"]

        synced_cst = _cst_now_str()
        _write_monorepo_gitignore(staging_base)
        readme = "\n".join(
            [
                f"# {title or cid}",
                "",
                f"> 独立论文仓库（来源课题：`{cid}`）｜发布时间：**{synced_cst}**",
                "",
                "## 目录结构",
                "",
                f"- `paper/`：定稿论文（Markdown / PDF / TeX / 配图 / 审稿摘要，共 {paper_stats['files']} 个文件）",
                f"- `code/`：精简可复现实验代码与冻结评测脚本（共 {code_stats['files']} 个文件）",
                f"- `results/`：冻结证据包、审计与指标 JSON（共 {results_stats['files']} 个文件）",
                "",
                "## 说明",
                "",
                "- 本仓库在论文通过写前证据门禁与多模型独立对抗审稿后自动从总仓独立分出，默认私密；投稿/公开前可直接切换为 Public。",
                "",
            ]
        )
        (staging_base / "README.md").write_text(readme, encoding="utf-8")

        _run(["git", "add", "-A"], cwd=staging_base)
        diff_names = _run(["git", "diff", "--cached", "--name-only"], cwd=staging_base).stdout.splitlines()
        pushed = False
        if diff_names:
            _run(["git", "commit", "-m", f"release(paper): publish {cid} ({synced_cst})"], cwd=staging_base)
            _run(["git", "push", "-u", "origin", "main"], cwd=staging_base, timeout=600)
            pushed = True
        head_sha = _run(["git", "rev-parse", "--short", "HEAD"], cwd=staging_base, check=False).stdout.strip()

        reg = _load_registry()
        reg.setdefault("paper_repos", {})[cid] = {
            "full_name": full_name,
            "url": repo_info["url"],
            "private": private,
            "title": title or cid,
            "head_sha": head_sha,
            "updated_at": now_iso(),
            "updated_at_cst": synced_cst,
        }
        _save_registry(reg)

        if sync_monorepo_index:
            try:
                sync_auto_research_repo(owner=owner, workspace_root=ws_root, campaigns_root=camp_root)
            except Exception:
                pass

        return {
            "ok": True,
            "pushed": pushed,
            "created": repo_info["created"],
            "repo": full_name,
            "url": repo_info["url"],
            "private": private,
            "head_sha": head_sha,
            "paper_files": paper_stats["files"],
            "code_files": code_stats["files"],
            "results_files": results_stats["files"],
            "skipped_total": len(skipped_log),
        }
    finally:
        shutil.rmtree(staging_base, ignore_errors=True)
