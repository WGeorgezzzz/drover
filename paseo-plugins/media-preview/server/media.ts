import type { RpcInput } from "@getpaseo/plugin";
import { spawn } from "node:child_process";
import { promises as fs } from "node:fs";
import path from "node:path";
import {
  classifyMediaExt,
  type FolderItem,
  type getMediaStreamRpc,
  mimeForExt,
  type listWorkspaceMediaRpc,
  type MediaItem,
  type parseDocxRpc,
  type parsePptxRpc,
  type parseXlsxRpc,
  type readMediaThumbRpc,
  type readVideoThumbRpc,
  type revealInFolderRpc,
} from "../shared/media";
import { parseDocxFile, parsePptxFile, parseXlsxFile } from "./office";
import { extractVideoThumbDataUrl, registerLocalStream } from "./stream";

const IGNORED_DIRS = new Set([
  ".git",
  "node_modules",
  ".venv",
  "venv",
  "__pycache__",
  ".cache",
  ".next",
  ".nuxt",
  ".turbo",
  ".pytest_cache",
  ".mypy_cache",
  ".tox",
  "target",
  "wandb",
  ".conda",
  ".expo",
  ".paseo",
  "site-packages",
  "dist-info",
]);

const MAX_SCANNED_DIRS = 600;
const MAX_COLLECTED_ITEMS = 1200;
const TIME_BUDGET_MS = 1200;

function toPosixRel(rel: string): string {
  return rel.split(path.sep).join("/");
}

async function resolveSafePath(rootDir: string, targetPath: string): Promise<string | null> {
  const realRoot = await fs.realpath(rootDir).catch(() => path.resolve(rootDir));
  const candidate = path.isAbsolute(targetPath)
    ? path.resolve(targetPath)
    : path.resolve(realRoot, targetPath);
  const rel = path.relative(realRoot, candidate);
  if (rel.startsWith("..") || path.isAbsolute(rel)) return null;
  const realTarget = await fs.realpath(candidate).catch(() => null);
  if (!realTarget) return null;
  const realRel = path.relative(realRoot, realTarget);
  if (realRel.startsWith("..") || path.isAbsolute(realRel)) return null;
  return realTarget;
}

export async function listWorkspaceMedia(
  input: RpcInput<typeof listWorkspaceMediaRpc>,
) {
  const root = path.resolve(input.workspaceDir);
  const rawSubDir = (input.subDir ?? "").trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  const maxDepth = input.maxDepth ?? 5;
  const limit = input.limit ?? 200;
  const kindFilter = input.kind ?? "all";
  const query = (input.query ?? "").trim().toLowerCase();
  const sort = input.sort ?? "newest";

  const counts = {
    image: 0,
    video: 0,
    audio: 0,
    pdf: 0,
    document: 0,
    table: 0,
    html: 0,
    model3d: 0,
  };
  const allItems: MediaItem[] = [];
  const immediateDirs: FolderItem[] = [];
  let truncated = false;

  let startDir = root;
  if (rawSubDir) {
    const resolvedSub = await resolveSafePath(root, rawSubDir);
    if (!resolvedSub) {
      return { root, subDir: rawSubDir, total: 0, truncated: false, counts, dirs: [], items: [] };
    }
    startDir = resolvedSub;
  }

  const startStat = await fs.stat(startDir).catch(() => null);
  if (!startStat || !startStat.isDirectory()) {
    return { root, subDir: rawSubDir, total: 0, truncated: false, counts, dirs: [], items: [] };
  }

  const deadline = Date.now() + TIME_BUDGET_MS;
  const queue: Array<{ dir: string; depth: number }> = [{ dir: startDir, depth: 0 }];
  let visitedDirs = 0;

  while (queue.length > 0) {
    if (Date.now() > deadline || visitedDirs >= MAX_SCANNED_DIRS || allItems.length >= MAX_COLLECTED_ITEMS) {
      truncated = true;
      break;
    }

    const current = queue.shift()!;
    visitedDirs += 1;

    const entries = await fs.readdir(current.dir, { withFileTypes: true }).catch(() => null);
    if (!entries) continue;

    const childDirs: string[] = [];
    const candidateFiles: Array<{ fullPath: string; name: string; ext: string; kind: MediaItem["kind"] }> = [];

    for (const entry of entries) {
      if (entry.name.startsWith(".") && entry.name !== ".media") {
        if (entry.isDirectory()) continue;
      }
      if (entry.isDirectory()) {
        if (IGNORED_DIRS.has(entry.name)) continue;
        if (current.depth < maxDepth) {
          childDirs.push(path.join(current.dir, entry.name));
        }
        continue;
      }
      if (!entry.isFile()) continue;

      const dot = entry.name.lastIndexOf(".");
      if (dot < 0) continue;
      const ext = entry.name.slice(dot + 1).toLowerCase();
      const kind = classifyMediaExt(ext);
      if (!kind) continue;

      const fullPath = path.join(current.dir, entry.name);
      if (query) {
        const relLower = toPosixRel(path.relative(root, fullPath)).toLowerCase();
        if (!relLower.includes(query)) continue;
      }
      candidateFiles.push({ fullPath, name: entry.name, ext, kind });
    }

    if (current.depth === 0 && childDirs.length > 0) {
      const dirStats = await Promise.all(
        childDirs.map(async (d) => {
          const st = await fs.stat(d).catch(() => null);
          return { d, mtime: st?.mtimeMs ?? 0, iso: st?.mtime.toISOString() ?? "" };
        }),
      );
      dirStats.sort((a, b) => b.mtime - a.mtime);
      for (const ds of dirStats) {
        if (immediateDirs.length < 60) {
          immediateDirs.push({
            name: path.basename(ds.d),
            relPath: toPosixRel(path.relative(root, ds.d)),
            modifiedAt: ds.iso,
          });
        }
        queue.push({ dir: ds.d, depth: 1 });
      }
    } else {
      for (const d of childDirs) {
        queue.push({ dir: d, depth: current.depth + 1 });
      }
    }

    const BATCH = 32;
    for (let i = 0; i < candidateFiles.length; i += BATCH) {
      if (Date.now() > deadline || allItems.length >= MAX_COLLECTED_ITEMS) {
        truncated = true;
        break;
      }
      const slice = candidateFiles.slice(i, i + BATCH);
      const results = await Promise.all(
        slice.map(async (f) => {
          const st = await fs.stat(f.fullPath).catch(() => null);
          if (!st || !st.isFile()) return null;
          return { f, st };
        }),
      );
      for (const r of results) {
        if (!r) continue;
        counts[r.f.kind] += 1;
        if (kindFilter === "all" || kindFilter === r.f.kind) {
          const relPath = toPosixRel(path.relative(root, r.f.fullPath));
          const dirRel = toPosixRel(path.dirname(relPath));
          allItems.push({
            relPath,
            absPath: r.f.fullPath,
            name: r.f.name,
            dir: dirRel === "." ? "" : dirRel,
            ext: r.f.ext,
            kind: r.f.kind,
            mimeType: mimeForExt(r.f.ext),
            size: r.st.size,
            modifiedAt: r.st.mtime.toISOString(),
          });
          if (allItems.length >= MAX_COLLECTED_ITEMS) {
            truncated = true;
            break;
          }
        }
      }
    }
  }

  if (sort === "newest") {
    allItems.sort((a, b) => b.modifiedAt.localeCompare(a.modifiedAt) || a.name.localeCompare(b.name));
  } else if (sort === "size") {
    allItems.sort((a, b) => b.size - a.size || a.name.localeCompare(b.name));
  } else {
    allItems.sort((a, b) => a.relPath.localeCompare(b.relPath));
  }

  const total = allItems.length;
  const items = allItems.slice(0, limit);
  if (total > limit) truncated = true;

  return {
    root,
    subDir: rawSubDir,
    total,
    truncated,
    counts,
    dirs: immediateDirs,
    items,
  };
}

export async function readMediaThumb(input: RpcInput<typeof readMediaThumbRpc>) {
  const maxBytes = input.maxBytes ?? 1.5 * 1024 * 1024;
  const resolved = await resolveSafePath(input.workspaceDir, input.relPath);
  if (!resolved) {
    return { ok: false, size: 0, reason: "Path outside workspace or missing" };
  }
  const st = await fs.stat(resolved).catch(() => null);
  if (!st || !st.isFile()) {
    return { ok: false, size: 0, reason: "Not a file" };
  }
  const kind = classifyMediaExt(resolved);
  if (kind !== "image") {
    return { ok: false, size: st.size, reason: "Only image thumbnails are inlined" };
  }
  if (st.size > maxBytes) {
    return { ok: false, size: st.size, reason: "File exceeds thumbnail inline limit" };
  }
  const buf = await fs.readFile(resolved);
  const mimeType = mimeForExt(resolved);
  return {
    ok: true,
    dataUrl: `data:${mimeType};base64,${buf.toString("base64")}`,
    mimeType,
    size: st.size,
  };
}

export async function handleParseDocx(input: RpcInput<typeof parseDocxRpc>) {
  const resolved = await resolveSafePath(input.workspaceDir, input.filePath);
  if (!resolved) throw new Error("文件不在当前工作区内或不存在");
  return parseDocxFile(resolved);
}

export async function handleParseXlsx(input: RpcInput<typeof parseXlsxRpc>) {
  const resolved = await resolveSafePath(input.workspaceDir, input.filePath);
  if (!resolved) throw new Error("文件不在当前工作区内或不存在");
  return parseXlsxFile(resolved, input.maxRows ?? 500);
}

export async function handleParsePptx(input: RpcInput<typeof parsePptxRpc>) {
  const resolved = await resolveSafePath(input.workspaceDir, input.filePath);
  if (!resolved) throw new Error("文件不在当前工作区内或不存在");
  return parsePptxFile(resolved);
}

export async function handleReadVideoThumb(input: RpcInput<typeof readVideoThumbRpc>) {
  const resolved = await resolveSafePath(input.workspaceDir, input.relPath);
  if (!resolved) return { ok: false, reason: "Path outside workspace or missing" };
  if (classifyMediaExt(resolved) !== "video") return { ok: false, reason: "Not a video file" };
  return extractVideoThumbDataUrl(resolved);
}

export async function handleGetMediaStream(input: RpcInput<typeof getMediaStreamRpc>) {
  const resolved = await resolveSafePath(input.workspaceDir, input.filePath);
  if (!resolved) throw new Error("文件不在当前工作区内或不存在");
  return registerLocalStream(resolved);
}

export async function handleRevealInFolder(input: RpcInput<typeof revealInFolderRpc>) {
  const target = (input.targetPath ?? "").trim();
  const resolved = target
    ? await resolveSafePath(input.workspaceDir, target)
    : await resolveSafePath(input.workspaceDir, ".");
  if (!resolved) {
    throw new Error("目标路径不在当前工作区内或不存在");
  }
  const st = await fs.stat(resolved).catch(() => null);
  if (!st) throw new Error("目标路径不存在");
  const isFile = st.isFile();
  const dirPath = isFile ? path.dirname(resolved) : resolved;

  const spawnDetached = (cmd: string, args: string[]) =>
    new Promise<boolean>((resolve) => {
      try {
        const child = spawn(cmd, args, {
          detached: true,
          stdio: "ignore",
          shell: false,
        });
        child.once("error", () => resolve(false));
        child.unref();
        // Give spawn a brief tick to surface ENOENT errors
        setTimeout(() => resolve(true), 80);
      } catch {
        resolve(false);
      }
    });

  if (process.platform === "win32") {
    const args = isFile ? [`/select,${resolved}`] : [dirPath];
    const ok = await spawnDetached("explorer.exe", args);
    return {
      opened: ok,
      headless: false,
      path: dirPath,
      message: ok ? undefined : "无法启动资源管理器",
    };
  }

  if (process.platform === "darwin") {
    const args = isFile ? ["-R", resolved] : [dirPath];
    const ok = await spawnDetached("open", args);
    return {
      opened: ok,
      headless: false,
      path: dirPath,
      message: ok ? undefined : "无法启动 Finder",
    };
  }

  // Linux: check graphical desktop session before attempting xdg-open
  if (!process.env.DISPLAY && !process.env.WAYLAND_DISPLAY) {
    return {
      opened: false,
      headless: true,
      path: dirPath,
      message: "远端服务器无图形桌面环境",
    };
  }
  const ok = await spawnDetached("xdg-open", [dirPath]);
  return {
    opened: ok,
    headless: !ok,
    path: dirPath,
    message: ok ? undefined : "未找到可用的文件管理器 (xdg-open)",
  };
}
