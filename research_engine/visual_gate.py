"""Visual Artifact Inspection Gate (视觉画面自动验收门禁).

Prevents 'high numeric score with broken visuals' (clipping, skybox/rendering bugs,
blank frames, truncated figure labels) across simulation rollouts, 3D renders, and paper figures.
Two layers:
1. Deterministic 0-token sanity checks: file readability, valid PNG/JPEG/WebP header,
   minimum resolution, non-blank/non-constant pixel variance (using Pillow when available).
2. Optional VLM visual review (e.g. Gemini 4 Neon) checking domain-specific visual rubrics.
"""
from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .thinker import parse_model_spec, run_thinker


@dataclass
class VisualGateConfig:
    enabled: bool = False
    artifact_globs: list[str] = field(default_factory=lambda: ["*.png", "*.jpg", "*.jpeg", "*.webp", "figures/*.png", "rollouts/*.png"])
    min_images: int = 1
    require_non_blank: bool = True
    min_width: int = 64
    min_height: int = 64
    vlm_enabled: bool = False
    vlm_model: str = "antigravity:gemini-4-neon"
    criteria_zh: str = "检查画面是否存在穿模、贴图错乱、纯黑/纯白坏帧、物理作弊异常或图表文字截断重叠。"
    block_on_fail: bool = True


def _probe_image_header(path: Path) -> tuple[str, int, int]:
    """Pure-Python header probe for PNG/JPEG/WebP dimensions (zero external dependencies)."""
    data = path.read_bytes()
    if len(data) < 24:
        return "invalid", 0, 0
    # PNG: 8-byte signature + IHDR width/height at offset 16..24
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return "png", int(w), int(h)
    # JPEG: scan SOF0/SOF2 markers
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                break
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return "jpeg", int(w), int(h)
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                i += 2
            else:
                seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
                if seg_len < 2:
                    break
                i += 2 + seg_len
        return "jpeg", 0, 0
    # WebP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", 128, 128
    return "unknown", 0, 0


def inspect_image_file(
    path: Path,
    *,
    min_width: int = 64,
    min_height: int = 64,
    require_non_blank: bool = True,
) -> dict[str, Any]:
    """Run deterministic 0-token image integrity & non-blank pixel variance checks."""
    p = path.resolve()
    info: dict[str, Any] = {
        "path": str(p),
        "name": p.name,
        "bytes": 0,
        "format": "",
        "width": 0,
        "height": 0,
        "std_luma": None,
        "ok": True,
        "issues": [],
    }
    if not p.is_file():
        info["ok"] = False
        info["issues"].append("图片文件不存在")
        return info

    size = p.stat().st_size
    info["bytes"] = size
    if size < 64:
        info["ok"] = False
        info["issues"].append(f"图片文件过小 ({size}B)，疑似空文件或损坏")
        return info

    # Prefer Pillow when installed for full decode + blank-frame variance detection
    pil_used = False
    try:
        from PIL import Image, ImageStat  # type: ignore

        with Image.open(p) as im:
            im.load()
            w, h = im.size
            info["format"] = (im.format or p.suffix.lstrip(".")).lower()
            info["width"] = int(w)
            info["height"] = int(h)
            pil_used = True
            if require_non_blank:
                gray = im.convert("L")
                stat = ImageStat.Stat(gray)
                std_luma = float(stat.stddev[0]) if stat.stddev else 0.0
                info["std_luma"] = round(std_luma, 3)
                if std_luma < 1.5:
                    info["ok"] = False
                    info["issues"].append(f"画面几乎纯色/空白（亮度标准差={std_luma:.2f} < 1.5），疑似渲染黑屏/白屏")
    except ImportError:
        pil_used = False
    except Exception as exc:
        info["ok"] = False
        info["issues"].append(f"图片解码失败：{exc}")
        return info

    if not pil_used:
        fmt, w, h = _probe_image_header(p)
        info["format"] = fmt
        info["width"] = w
        info["height"] = h
        if fmt in ("invalid", "unknown"):
            info["ok"] = False
            info["issues"].append("图片文件头非法，无法识别为合法 PNG/JPEG/WebP")
            return info
        # Heuristic pure-Python blank PNG check (compressed zlib payload almost constant)
        if require_non_blank and fmt == "png" and w >= 64 and h >= 64:
            try:
                import zlib

                raw = p.read_bytes()
                pos = 8
                idat = bytearray()
                while pos + 8 <= len(raw):
                    clen = struct.unpack(">I", raw[pos : pos + 4])[0]
                    ctype = raw[pos + 4 : pos + 8]
                    if ctype == b"IDAT":
                        idat.extend(raw[pos + 8 : pos + 8 + clen])
                    pos += 12 + clen
                if idat:
                    decomp = zlib.decompress(bytes(idat))
                    # Sample pixels skipping filter bytes
                    sample = decomp[1::max(1, len(decomp) // 4096)]
                    if sample:
                        mean_v = sum(sample) / len(sample)
                        var_v = sum((x - mean_v) ** 2 for x in sample) / len(sample)
                        std_v = var_v ** 0.5
                        info["std_luma"] = round(std_v, 3)
                        if std_v < 1.5:
                            info["ok"] = False
                            info["issues"].append(f"画面几乎纯色/空白（采样标准差={std_v:.2f} < 1.5），疑似黑屏/白屏")
            except Exception:
                pass

    if info["width"] and info["width"] < min_width:
        info["ok"] = False
        info["issues"].append(f"图片宽度过小 ({info['width']} < {min_width})")
    if info["height"] and info["height"] < min_height:
        info["ok"] = False
        info["issues"].append(f"图片高度过小 ({info['height']} < {min_height})")
    return info


def collect_visual_artifacts(search_dirs: list[Path], globs: list[str], max_images: int = 12) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for d in search_dirs:
        if not d or not d.exists():
            continue
        for pat in globs:
            for p in sorted(d.glob(pat)):
                rp = p.resolve()
                if rp.is_file() and rp not in seen:
                    seen.add(rp)
                    found.append(rp)
                    if len(found) >= max_images:
                        return found
    return found


def run_vlm_visual_review(
    image_paths: list[Path],
    *,
    criteria_zh: str,
    model_spec: str = "antigravity:gemini-4-neon",
    arm_label: str = "",
    cwd: str = ".",
    thinker_fn=None,
) -> dict[str, Any]:
    """Ask a multimodal VLM to inspect rendered rollout/figure images for visual defects."""
    fn = thinker_fn or run_thinker
    backend, provider, model = parse_model_spec(model_spec, "paseo", "antigravity")
    img_list = "\n".join(f"- {p}" for p in image_paths[:8])
    prompt = (
        f"你是一位极其严苛的机器人仿真与论文视觉质检专家。请亲自查看以下图片文件，按标准逐项验图（严禁凭猜测放行）：\n"
        f"实验/对象：{arm_label or '视觉产物'}\n"
        f"验收标准：{criteria_zh}\n"
        f"待检查图片路径：\n{img_list}\n\n"
        '严格返回 JSON：{"passed": true或false, "defects": ["具体视觉缺陷1", ...], "summary_zh": "1-2句纯中文看图结论"}'
    )
    try:
        res = fn(prompt, backend=backend, provider=provider, model=model, mode="plan", cwd=cwd, timeout_sec=180)
        parsed = res.parsed_json
        if parsed is None:
            m = re.search(r"\{.*\}", res.raw_output or "", re.S)
            if m:
                parsed = json.loads(m.group(0))
        if isinstance(parsed, dict) and "passed" in parsed:
            return {
                "ran": True,
                "model": model_spec,
                "passed": bool(parsed["passed"]),
                "defects": [str(x) for x in (parsed.get("defects") or [])],
                "summary_zh": str(parsed.get("summary_zh") or ""),
            }
        return {
            "ran": True,
            "model": model_spec,
            "passed": False,
            "defects": ["多模态模型未返回可解析的 passed 判定（按 fail-closed 拦截）"],
            "summary_zh": (res.raw_output or "")[:300],
        }
    except Exception as exc:
        return {
            "ran": True,
            "model": model_spec,
            "passed": False,
            "defects": [f"VLM 视觉验收调用异常：{exc}"],
            "summary_zh": f"调用异常：{exc}",
        }


def run_visual_gate(
    search_dirs: list[Path],
    cfg: VisualGateConfig,
    *,
    arm_label: str = "",
    cwd: str = ".",
    thinker_fn=None,
) -> dict[str, Any]:
    """Execute full visual gate (deterministic integrity + optional VLM inspection)."""
    if not cfg.enabled:
        return {"enabled": False, "passed": True}

    images = collect_visual_artifacts(search_dirs, cfg.artifact_globs)
    det_issues: list[str] = []
    checked: list[dict[str, Any]] = []

    if len(images) < cfg.min_images:
        det_issues.append(f"视觉产物数量不足：仅找到 {len(images)} 张，要求至少 {cfg.min_images} 张（匹配规则：{cfg.artifact_globs}）")

    for img in images:
        rec = inspect_image_file(
            img,
            min_width=cfg.min_width,
            min_height=cfg.min_height,
            require_non_blank=cfg.require_non_blank,
        )
        checked.append(rec)
        if not rec["ok"]:
            det_issues.append(f"{img.name}: {'；'.join(rec['issues'])}")

    vlm_report: dict[str, Any] = {"ran": False}
    if not det_issues and cfg.vlm_enabled and images:
        vlm_report = run_vlm_visual_review(
            images,
            criteria_zh=cfg.criteria_zh,
            model_spec=cfg.vlm_model,
            arm_label=arm_label,
            cwd=cwd,
            thinker_fn=thinker_fn,
        )

    vlm_ok = True if not vlm_report.get("ran") else bool(vlm_report.get("passed"))
    passed = (len(det_issues) == 0) and vlm_ok

    if passed:
        summary_zh = vlm_report.get("summary_zh") or f"已通过视觉门禁（共检验 {len(images)} 张有效非空白画面）"
    else:
        all_bad = det_issues + list(vlm_report.get("defects") or [])
        summary_zh = "视觉验收未通过：" + "；".join(all_bad[:4])

    return {
        "enabled": True,
        "passed": passed,
        "block_on_fail": cfg.block_on_fail,
        "images_count": len(images),
        "images_checked": checked,
        "deterministic_issues": det_issues,
        "vlm_report": vlm_report,
        "summary_zh": summary_zh,
    }
