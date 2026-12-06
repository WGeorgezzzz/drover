"""Feishu (Lark) Cloud Doc + Publication-Grade PDF Publisher for Auto-Research.

Makes Feishu the default document & paper platform:
1. Compiles Markdown manuscripts (Chinese or English, with LaTeX math, Booktabs tables,
   and local figures) into publication-grade A4 PDFs using local Marked + KaTeX + Chromium Headless.
2. Organizes outputs cleanly in the user's Feishu Drive under a dedicated root folder
   (`自动科研文档与论文库`) with per-campaign subfolders.
3. Uploads BOTH:
   - Native Feishu Cloud Doc (`docx`, via `lark-cli drive +import --type docx`) for online reading & commenting;
   - Compiled Academic PDF (`file`, via `lark-cli drive +upload`, overwriting in-place on updates).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .ledger import now_iso

ENGINE_DIR = Path(__file__).resolve().parent
RENDERER_SCRIPT = ENGINE_DIR / "assets" / "renderer" / "md2html.mjs"
REGISTRY_PATH = ENGINE_DIR / "feishu_registry.json"

DEFAULT_FEISHU_ROOT_FOLDER_NAME = os.getenv("DROVER_FEISHU_RESEARCH_ROOT_NAME", "自动科研文档与论文库")
DEFAULT_FEISHU_USER_OPEN_ID = os.getenv("DROVER_FEISHU_USER_OPEN_ID", "ou_6d5c3f4bef3510b36049813bf38848d1")
DEFAULT_FEISHU_HOST = os.getenv("DROVER_FEISHU_HOST", "https://roboparty.feishu.cn")

CONCURRENCY_ERR_CODES = ("232140101", "232140100", "233523001")


def _find_chromium_binary() -> tuple[str, dict[str, str]]:
    """Locate headless Chromium binary and build LD_LIBRARY_PATH for local shared libs."""
    candidates = [
        os.getenv("DROVER_CHROMIUM_BIN", ""),
        "/home/drover/.cache/ms-playwright/chromium_headless_shell-1255/chrome-headless-shell-linux64/chrome-headless-shell",
        "/home/drover/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome",
        shutil.which("chromium") or "",
        shutil.which("google-chrome") or "",
    ]
    # Also scan ~/.cache/ms-playwright for any newer revision automatically
    pw_root = Path("/home/drover/.cache/ms-playwright")
    if pw_root.is_dir():
        for p in sorted(pw_root.glob("chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell"), reverse=True):
            candidates.append(str(p))
        for p in sorted(pw_root.glob("chromium-*/chrome-linux*/chrome"), reverse=True):
            candidates.append(str(p))

    chrome_bin = ""
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            chrome_bin = c
            break
    if not chrome_bin:
        raise RuntimeError("Chromium headless binary not found for PDF compilation.")

    env = dict(os.environ)
    local_libs = Path("/home/drover/.local/chromium-libs/usr/lib/x86_64-linux-gnu")
    if local_libs.is_dir():
        prev = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = f"{local_libs}:{prev}" if prev else str(local_libs)
    return chrome_bin, env


def _load_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("folders", {})
                data.setdefault("documents", {})
                return data
        except Exception:
            pass
    return {"folders": {}, "documents": {}}


def _save_registry(reg: dict[str, Any], path: Path = REGISTRY_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _extract_title_from_md(md_path: Path) -> str:
    try:
        for line in md_path.read_text(encoding="utf-8", errors="replace").splitlines()[:30]:
            m = re.match(r"^\s*#\s+(.+?)\s*$", line)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return md_path.stem


def _sanitize_filename(name: str, ext: str = "") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", name).strip(" ._")
    if not cleaned:
        cleaned = "document"
    cleaned = cleaned[:90]
    if ext and not cleaned.lower().endswith(ext.lower()):
        cleaned += ext
    return cleaned


def compile_markdown_to_pdf(
    md_path: Path,
    pdf_path: Path | None = None,
    *,
    title: str = "",
    figures_dir: Path | None = None,
    layout: str = "single",
    keep_html: bool = False,
) -> dict[str, Any]:
    """Compile an academic Markdown file (CJK/EN + LaTeX math + figures) to a publication-grade A4 PDF."""
    src = Path(md_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Markdown file not found: {src}")
    if not RENDERER_SCRIPT.is_file():
        raise FileNotFoundError(f"Missing renderer script: {RENDERER_SCRIPT}")

    out_pdf = Path(pdf_path).resolve() if pdf_path else src.with_suffix(".pdf")
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc_title = title.strip() or _extract_title_from_md(src)

    html_path = out_pdf.with_suffix(".print.html") if keep_html else Path(tempfile.mkdtemp(prefix="paper_pdf_")) / "paper.html"
    temp_dir_to_clean = None if keep_html else html_path.parent

    try:
        node_bin = shutil.which("node") or "/usr/bin/node"
        cmd_html = [
            node_bin,
            str(RENDERER_SCRIPT),
            "--input",
            str(src),
            "--output",
            str(html_path),
            "--title",
            doc_title,
            "--layout",
            layout,
        ]
        if figures_dir and Path(figures_dir).is_dir():
            cmd_html.extend(["--figures-dir", str(Path(figures_dir).resolve())])

        res_html = subprocess.run(cmd_html, capture_output=True, text=True, timeout=60, check=False)
        if res_html.returncode != 0:
            raise RuntimeError(f"md2html failed (rc={res_html.returncode}): {res_html.stderr or res_html.stdout}")

        render_meta: dict[str, Any] = {}
        try:
            render_meta = json.loads((res_html.stdout or "").strip().splitlines()[-1])
        except Exception:
            pass

        chrome_bin, env = _find_chromium_binary()
        cmd_pdf = [
            chrome_bin,
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--allow-file-access-from-files",
            "--no-pdf-header-footer",
            f"--print-to-pdf={out_pdf}",
            html_path.as_uri(),
        ]
        res_pdf = subprocess.run(cmd_pdf, env=env, capture_output=True, text=True, timeout=120, check=False)
        if res_pdf.returncode != 0 or not out_pdf.is_file() or out_pdf.stat().st_size == 0:
            raise RuntimeError(f"Chromium PDF compile failed (rc={res_pdf.returncode}): {(res_pdf.stderr or res_pdf.stdout)[:600]}")

        # Count PDF pages deterministically via lightweight PDF byte scan
        pdf_bytes = out_pdf.read_bytes()
        page_count = len(re.findall(rb"/Type\s*/Page\b(?!s)", pdf_bytes))

        return {
            "ok": True,
            "title": doc_title,
            "source_md": str(src),
            "pdf_path": str(out_pdf),
            "size_bytes": out_pdf.stat().st_size,
            "page_count": page_count,
            "math_blocks": int(render_meta.get("math_count") or 0),
            "html_path": str(html_path) if keep_html else "",
        }
    finally:
        if temp_dir_to_clean and temp_dir_to_clean.exists():
            shutil.rmtree(temp_dir_to_clean, ignore_errors=True)


def render_markdown_preview_png(
    md_path: Path,
    png_path: Path,
    *,
    title: str = "",
    figures_dir: Path | None = None,
    layout: str = "single",
    width: int = 1000,
    height: int = 1414,
) -> Path:
    """Render page-1 visual preview PNG of the academic HTML layout for read_file inspection."""
    src = Path(md_path).resolve()
    out_png = Path(png_path).resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    doc_title = title.strip() or _extract_title_from_md(src)

    with tempfile.TemporaryDirectory(prefix="paper_prev_") as td:
        html_path = Path(td) / "preview.html"
        node_bin = shutil.which("node") or "/usr/bin/node"
        cmd_html = [
            node_bin,
            str(RENDERER_SCRIPT),
            "--input",
            str(src),
            "--output",
            str(html_path),
            "--title",
            doc_title,
            "--layout",
            layout,
        ]
        if figures_dir and Path(figures_dir).is_dir():
            cmd_html.extend(["--figures-dir", str(Path(figures_dir).resolve())])
        subprocess.run(cmd_html, capture_output=True, text=True, timeout=60, check=True)

        chrome_bin, env = _find_chromium_binary()
        cmd_png = [
            chrome_bin,
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--allow-file-access-from-files",
            f"--window-size={width},{height}",
            f"--screenshot={out_png}",
            html_path.as_uri(),
        ]
        subprocess.run(cmd_png, env=env, capture_output=True, text=True, timeout=60, check=True)
    return out_png


def _run_lark_cli(args: list[str], *, cwd: Path | None = None, timeout: int = 90) -> dict[str, Any]:
    """Run lark-cli and parse its JSON contract (`ok == true` indicates success)."""
    lark_bin = shutil.which("lark-cli")
    if not lark_bin:
        raise RuntimeError("lark-cli not found on PATH.")
    cmd = [lark_bin] + args
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    raw = (proc.stdout or "").strip()
    parsed: dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            # Handle trailing/leading log lines around JSON payload
            m = re.search(r"\{[\s\S]*\}\s*$", raw)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                except Exception:
                    parsed = {}
    ok = (proc.returncode == 0) and (parsed.get("ok") is True if "ok" in parsed else True)
    if not ok:
        err_msg = json.dumps(parsed.get("error"), ensure_ascii=False) if parsed.get("error") else (proc.stderr or raw)[:600]
        raise RuntimeError(f"lark-cli {' '.join(args[:3])} failed (rc={proc.returncode}): {err_msg}")
    return parsed


def ensure_feishu_folder(
    folder_name: str,
    *,
    parent_folder_token: str = "",
    identity: str = "user",
    registry_path: Path = REGISTRY_PATH,
) -> dict[str, str]:
    """Idempotently locate or create a Feishu Drive folder and cache its token."""
    reg = _load_registry(registry_path)
    cache_key = f"{identity}:{parent_folder_token}:{folder_name}"
    cached = reg["folders"].get(cache_key)
    if isinstance(cached, dict) and cached.get("folder_token"):
        return {
            "folder_token": str(cached["folder_token"]),
            "url": str(cached.get("url") or f"{DEFAULT_FEISHU_HOST}/drive/folder/{cached['folder_token']}"),
            "name": folder_name,
        }

    # Try Drive search for user-owned folder with exact name first (when creating at root)
    if not parent_folder_token and identity == "user":
        try:
            sr = _run_lark_cli(["drive", "+search", "--as", identity, "--mine", "--doc-types", "folder", "--query", folder_name])
            for item in (sr.get("data") or {}).get("results") or []:
                meta = item.get("result_meta") or {}
                raw_title = re.sub(r"</?h>", "", str(item.get("title_highlighted") or "")).strip()
                if raw_title == folder_name and meta.get("token"):
                    tok = str(meta["token"])
                    url = str(meta.get("url") or f"{DEFAULT_FEISHU_HOST}/drive/folder/{tok}")
                    reg["folders"][cache_key] = {"folder_token": tok, "url": url, "name": folder_name, "updated_at": now_iso()}
                    _save_registry(reg, registry_path)
                    return {"folder_token": tok, "url": url, "name": folder_name}
        except Exception:
            pass

    cmd = ["drive", "+create-folder", "--as", identity, "--name", folder_name]
    if parent_folder_token:
        cmd.extend(["--folder-token", parent_folder_token])
    cr = _run_lark_cli(cmd)
    data = cr.get("data") or cr
    tok = str(data.get("folder_token") or data.get("token") or "")
    if not tok:
        raise RuntimeError(f"create-folder did not return folder_token: {cr}")
    url = str(data.get("url") or f"{DEFAULT_FEISHU_HOST}/drive/folder/{tok}")
    reg["folders"][cache_key] = {"folder_token": tok, "url": url, "name": folder_name, "updated_at": now_iso()}
    _save_registry(reg, registry_path)
    return {"folder_token": tok, "url": url, "name": folder_name}


def _upload_file_to_feishu(
    file_path: Path,
    *,
    remote_name: str,
    folder_token: str = "",
    existing_file_token: str = "",
    identity: str = "user",
) -> dict[str, str]:
    """Upload or overwrite a local file in Feishu Drive using a relative path under staging cwd."""
    src = Path(file_path).resolve()
    with tempfile.TemporaryDirectory(prefix="lark_up_") as td:
        stage_dir = Path(td)
        safe_local = _sanitize_filename(remote_name, ext=src.suffix)
        staged = stage_dir / safe_local
        shutil.copy2(src, staged)

        cmd = ["drive", "+upload", "--as", identity, "--file", f"./{safe_local}", "--name", remote_name]
        if existing_file_token:
            cmd.extend(["--file-token", existing_file_token])
        elif folder_token:
            cmd.extend(["--folder-token", folder_token])

        try:
            res = _run_lark_cli(cmd, cwd=stage_dir, timeout=120)
        except RuntimeError:
            # If overwriting a deleted/missing token failed, fall back to fresh upload into folder
            if existing_file_token:
                cmd_fresh = ["drive", "+upload", "--as", identity, "--file", f"./{safe_local}", "--name", remote_name]
                if folder_token:
                    cmd_fresh.extend(["--folder-token", folder_token])
                res = _run_lark_cli(cmd_fresh, cwd=stage_dir, timeout=120)
            else:
                raise

        data = res.get("data") or res
        ftok = str(data.get("file_token") or data.get("token") or existing_file_token or "")
        url = str(data.get("url") or (f"{DEFAULT_FEISHU_HOST}/file/{ftok}" if ftok else ""))
        return {"file_token": ftok, "url": url, "name": remote_name}


def _import_md_as_feishu_docx(
    md_text: str,
    *,
    title: str,
    folder_token: str = "",
    identity: str = "user",
) -> dict[str, str]:
    """Import Markdown into a native Feishu Cloud Doc (`docx`) with serial retry on concurrency errors."""
    with tempfile.TemporaryDirectory(prefix="lark_imp_") as td:
        stage_dir = Path(td)
        safe_local = _sanitize_filename(title, ext=".md")
        staged = stage_dir / safe_local
        staged.write_text(md_text, encoding="utf-8")

        cmd = ["drive", "+import", "--as", identity, "--file", f"./{safe_local}", "--type", "docx", "--name", title]
        if folder_token:
            cmd.extend(["--folder-token", folder_token])

        last_err: Exception | None = None
        res: dict[str, Any] = {}
        for attempt in range(3):
            try:
                res = _run_lark_cli(cmd, cwd=stage_dir, timeout=120)
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if any(code in msg for code in CONCURRENCY_ERR_CODES) and attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise
        if last_err is not None:
            raise last_err

        data = res.get("data") or res
        # Poll if async import timed out in shortcut window
        if data.get("ready") is False and data.get("ticket"):
            ticket = str(data["ticket"])
            for _ in range(10):
                time.sleep(2.5)
                tr = _run_lark_cli(["drive", "+task_result", "--as", identity, "--scenario", "import", "--ticket", ticket], timeout=60)
                tdata = tr.get("data") or tr
                if tdata.get("ready") is True or tdata.get("token") or tdata.get("url"):
                    data = tdata
                    break

        tok = str(data.get("token") or data.get("obj_token") or data.get("document_id") or "")
        url = str(data.get("url") or (f"{DEFAULT_FEISHU_HOST}/docx/{tok}" if tok else ""))
        return {"docx_token": tok, "url": url, "title": title}


from .feishu_router import send_channel_markdown, send_human_brief


def send_feishu_im_notification(
    text: str,
    *,
    open_id: str = DEFAULT_FEISHU_USER_OPEN_ID,
    channel: str = "research",
    thread_key: str = "",
) -> dict[str, Any]:
    """Send a concise Feishu IM notification routed to the appropriate channel (default: research group)."""
    if open_id and open_id != DEFAULT_FEISHU_USER_OPEN_ID:
        return _run_lark_cli(["im", "+messages-send", "--as", "bot", "--user-id", open_id, "--markdown", text], timeout=45)
    return send_channel_markdown(channel, text, thread_key=thread_key)


def publish_document_to_feishu(
    input_path: Path,
    *,
    title: str = "",
    campaign_id: str = "",
    folder_token: str = "",
    root_folder_name: str = DEFAULT_FEISHU_ROOT_FOLDER_NAME,
    compile_pdf: bool = True,
    import_docx: bool = True,
    layout: str = "single",
    figures_dir: Path | None = None,
    notify_im: bool = False,
    identity: str = "user",
    registry_path: Path = REGISTRY_PATH,
) -> dict[str, Any]:
    """Publish a Markdown manuscript (as BOTH Feishu Cloud Doc + compiled PDF) or a raw PDF to Feishu Drive."""
    src = Path(input_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Input document not found: {src}")

    is_pdf_input = src.suffix.lower() == ".pdf"
    doc_title = title.strip() or (src.stem if is_pdf_input else _extract_title_from_md(src))

    # 1. Resolve target Feishu folder: explicit folder_token > root/[campaign_id]
    target_folder_token = folder_token.strip()
    target_folder_url = f"{DEFAULT_FEISHU_HOST}/drive/folder/{target_folder_token}" if target_folder_token else ""
    if not target_folder_token:
        root_info = ensure_feishu_folder(root_folder_name, identity=identity, registry_path=registry_path)
        target_folder_token = root_info["folder_token"]
        target_folder_url = root_info["url"]
        if campaign_id.strip():
            sub_info = ensure_feishu_folder(
                campaign_id.strip(),
                parent_folder_token=target_folder_token,
                identity=identity,
                registry_path=registry_path,
            )
            target_folder_token = sub_info["folder_token"]
            target_folder_url = sub_info["url"]

    reg = _load_registry(registry_path)
    doc_key = f"{campaign_id.strip() or 'general'}::{doc_title}"
    prev_entry = reg["documents"].get(doc_key) or {}

    pdf_compile_info: dict[str, Any] = {}
    pdf_upload_info: dict[str, str] = {}
    docx_import_info: dict[str, str] = {}

    # 2. Compile (if Markdown) & upload PDF to Feishu Drive
    pdf_local_path: Path | None = None
    if is_pdf_input:
        pdf_local_path = src
    elif compile_pdf:
        pdf_local_path = src.with_suffix(".pdf")
        pdf_compile_info = compile_markdown_to_pdf(
            src,
            pdf_local_path,
            title=doc_title,
            figures_dir=figures_dir,
            layout=layout,
        )

    if pdf_local_path and pdf_local_path.is_file():
        pdf_name = doc_title if doc_title.lower().endswith(".pdf") else f"{doc_title}.pdf"
        pdf_upload_info = _upload_file_to_feishu(
            pdf_local_path,
            remote_name=pdf_name,
            folder_token=target_folder_token,
            existing_file_token=str(prev_entry.get("pdf_file_token") or ""),
            identity=identity,
        )

    # 3. Import Markdown as native Feishu Cloud Doc (linked to uploaded PDF)
    if import_docx and not is_pdf_input:
        raw_md = src.read_text(encoding="utf-8")
        md_for_docx = raw_md
        if pdf_upload_info.get("url"):
            banner = f"\n> 配套学术排版 PDF（飞书云盘）：[点击打开 / 下载 PDF]({pdf_upload_info['url']})\n"
            # Insert neatly right after the first H1 title if present
            m_h1 = re.search(r"(?m)^#\s+.+$", raw_md)
            if m_h1:
                idx = m_h1.end()
                md_for_docx = raw_md[:idx] + "\n" + banner + raw_md[idx:]
            else:
                md_for_docx = banner + "\n" + raw_md

        docx_import_info = _import_md_as_feishu_docx(
            md_for_docx,
            title=doc_title,
            folder_token=target_folder_token,
            identity=identity,
        )

    record = {
        "ok": True,
        "title": doc_title,
        "campaign_id": campaign_id.strip(),
        "source_path": str(src),
        "folder_token": target_folder_token,
        "folder_url": target_folder_url,
        "docx_token": docx_import_info.get("docx_token", ""),
        "docx_url": docx_import_info.get("url", ""),
        "pdf_path": str(pdf_local_path) if pdf_local_path else "",
        "pdf_pages": int(pdf_compile_info.get("page_count") or 0),
        "pdf_size_bytes": int(pdf_compile_info.get("size_bytes") or (pdf_local_path.stat().st_size if pdf_local_path and pdf_local_path.is_file() else 0)),
        "pdf_file_token": pdf_upload_info.get("file_token", ""),
        "pdf_url": pdf_upload_info.get("url", ""),
        "published_at": now_iso(),
    }

    reg["documents"][doc_key] = record
    _save_registry(reg, registry_path)

    # 4. Optional Feishu IM notification (routed to research topic group in human-readable format)
    if notify_im:
        links: list[tuple[str, str]] = []
        if record["docx_url"]:
            links.append(("打开飞书云文档", record["docx_url"]))
        if record["pdf_url"]:
            pdf_lbl = f"下载排版 PDF（{record['pdf_pages']} 页）" if record["pdf_pages"] else "下载排版 PDF"
            links.append((pdf_lbl, record["pdf_url"]))
        if record["folder_url"]:
            links.append(("查看课题目录", record["folder_url"]))
        try:
            im_res = send_human_brief(
                channel="research",
                badge="论文与文档归档",
                topic=doc_title,
                reporter="自动科研引擎",
                summary=f"《{doc_title}》已同步生成飞书云文档与排版 PDF，可直接在线阅读或批注。",
                action="请按需审阅；若暂无需修改可忽略",
                links=links,
                thread_key=campaign_id.strip() or doc_title,
            )
            record["im_notified"] = True
            record["im_channel"] = im_res.get("channel", "research")
        except Exception as exc:
            record["im_notified"] = False
            record["im_error"] = str(exc)

    return record
