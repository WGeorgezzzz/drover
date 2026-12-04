import { spawn } from "node:child_process";
import crypto from "node:crypto";
import { createReadStream, promises as fs } from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { classifyMediaExt, mimeForExt, normalizeExt } from "../shared/media";

// ---------------- Pure-JS Virtual MP4 Faststart ----------------

const MAX_FASTSTART_MOOV = 16 * 1024 * 1024;
const MAX_TOP_BOXES = 1024;
const MAX_MOOV_CACHE_ENTRIES = 32;
const MP4_CONTAINERS = new Set(["moov", "trak", "mdia", "minf", "stbl"]);

interface FaststartPlan {
  fileSize: number;
  insertAt: number;
  moovOrigOff: number;
  moovSize: number;
  patchedMoov: Buffer;
}

const moovPlanCache = new Map<string, FaststartPlan | null>();

function patchMoovBuffer(
  buf: Buffer,
  start: number,
  end: number,
  insertAt: number,
  moovOrigOff: number,
  moovSize: number,
  depth = 0,
): { patched: number; hasMvex: boolean } | null {
  if (depth > 12) return null;
  let pos = start;
  let patched = 0;
  let hasMvex = false;

  while (pos + 8 <= end) {
    const size32 = buf.readUInt32BE(pos);
    const boxType = buf.toString("ascii", pos + 4, pos + 8);
    let boxSize = size32;
    let hdrSize = 8;

    if (size32 === 0) {
      boxSize = end - pos;
    } else if (size32 === 1) {
      if (pos + 16 > end) return null;
      const big = buf.readBigUInt64BE(pos + 8);
      if (big < 16n || big > BigInt(end - pos)) return null;
      boxSize = Number(big);
      hdrSize = 16;
    } else if (size32 < 8 || size32 > end - pos) {
      return null;
    }

    const boxEnd = pos + boxSize;
    if (boxType === "mvex") {
      hasMvex = true;
    } else if (boxType === "stco") {
      const payload = pos + hdrSize;
      if (payload + 8 > boxEnd) return null;
      const entryCount = buf.readUInt32BE(payload + 4);
      const entriesStart = payload + 8;
      if (entriesStart + entryCount * 4 > boxEnd) return null;
      for (let i = 0; i < entryCount; i++) {
        const off = entriesStart + i * 4;
        const orig = buf.readUInt32BE(off);
        if (orig >= insertAt && orig < moovOrigOff) {
          const shifted = orig + moovSize;
          if (shifted > 0xffffffff) return null;
          buf.writeUInt32BE(shifted, off);
          patched += 1;
        }
      }
    } else if (boxType === "co64") {
      const payload = pos + hdrSize;
      if (payload + 8 > boxEnd) return null;
      const entryCount = buf.readUInt32BE(payload + 4);
      const entriesStart = payload + 8;
      if (entriesStart + entryCount * 8 > boxEnd) return null;
      const insertBig = BigInt(insertAt);
      const moovOffBig = BigInt(moovOrigOff);
      const moovSizeBig = BigInt(moovSize);
      for (let i = 0; i < entryCount; i++) {
        const off = entriesStart + i * 8;
        const orig = buf.readBigUInt64BE(off);
        if (orig >= insertBig && orig < moovOffBig) {
          buf.writeBigUInt64BE(orig + moovSizeBig, off);
          patched += 1;
        }
      }
    } else if (MP4_CONTAINERS.has(boxType)) {
      const sub = patchMoovBuffer(buf, pos + hdrSize, boxEnd, insertAt, moovOrigOff, moovSize, depth + 1);
      if (!sub) return null;
      patched += sub.patched;
      if (sub.hasMvex) hasMvex = true;
    }
    pos = boxEnd;
  }

  return { patched, hasMvex };
}

async function getFaststartPlan(filePath: string, size: number, mtimeMs: number): Promise<FaststartPlan | null> {
  if (size < 32) return null;
  const key = `${filePath}|${size}|${Math.round(mtimeMs)}`;
  if (moovPlanCache.has(key)) {
    return moovPlanCache.get(key) ?? null;
  }

  let plan: FaststartPlan | null = null;
  let fh: fs.FileHandle | null = null;
  try {
    fh = await fs.open(filePath, "r");
    const hdr = Buffer.alloc(16);
    let offset = 0;
    let firstMdat: { offset: number; size: number } | null = null;
    let moovBox: { offset: number; size: number; hdrSize: number } | null = null;
    let moovCount = 0;

    for (let i = 0; i < MAX_TOP_BOXES && offset < size; i++) {
      if (size - offset < 8) {
        offset = -1;
        break;
      }
      const { bytesRead } = await fh.read(hdr, 0, 8, offset);
      if (bytesRead < 8) {
        offset = -1;
        break;
      }
      const size32 = hdr.readUInt32BE(0);
      const boxType = hdr.toString("ascii", 4, 8);
      let boxSize = size32;
      let hdrSize = 8;

      if (size32 === 0) {
        boxSize = size - offset;
      } else if (size32 === 1) {
        if (size - offset < 16) {
          offset = -1;
          break;
        }
        const r2 = await fh.read(hdr, 8, 8, offset + 8);
        if (r2.bytesRead < 8) {
          offset = -1;
          break;
        }
        const big = hdr.readBigUInt64BE(8);
        if (big < 16n || big > BigInt(size - offset)) {
          offset = -1;
          break;
        }
        boxSize = Number(big);
        hdrSize = 16;
      } else if (size32 < 8 || size32 > size - offset) {
        offset = -1;
        break;
      }

      if (boxType === "mdat" && !firstMdat) {
        firstMdat = { offset, size: boxSize };
      } else if (boxType === "moov") {
        moovCount += 1;
        moovBox = { offset, size: boxSize, hdrSize };
      }
      offset += boxSize;
    }

    if (
      offset === size &&
      firstMdat &&
      moovBox &&
      moovCount === 1 &&
      moovBox.offset > firstMdat.offset &&
      moovBox.size >= 16 &&
      moovBox.size <= MAX_FASTSTART_MOOV
    ) {
      const moovBuf = Buffer.alloc(moovBox.size);
      const r = await fh.read(moovBuf, 0, moovBox.size, moovBox.offset);
      if (r.bytesRead === moovBox.size) {
        const res = patchMoovBuffer(
          moovBuf,
          moovBox.hdrSize,
          moovBox.size,
          firstMdat.offset,
          moovBox.offset,
          moovBox.size,
        );
        if (res && !res.hasMvex && res.patched > 0) {
          plan = {
            fileSize: size,
            insertAt: firstMdat.offset,
            moovOrigOff: moovBox.offset,
            moovSize: moovBox.size,
            patchedMoov: moovBuf,
          };
        }
      }
    }
  } catch {
    plan = null;
  } finally {
    await fh?.close().catch(() => {});
  }

  if (moovPlanCache.size >= MAX_MOOV_CACHE_ENTRIES) {
    const firstKey = moovPlanCache.keys().next().value;
    if (firstKey !== undefined) moovPlanCache.delete(firstKey);
  }
  moovPlanCache.set(key, plan);
  return plan;
}

async function streamVirtualFaststartRange(
  filePath: string,
  plan: FaststartPlan,
  start: number,
  end: number,
  res: http.ServerResponse,
): Promise<void> {
  const p1 = plan.insertAt;
  const p2 = p1 + plan.moovSize;
  const p3 = plan.moovOrigOff + plan.moovSize;

  type Segment =
    | { kind: "buf"; buf: Buffer; start: number; end: number }
    | { kind: "file"; start: number; end: number };
  const segments: Segment[] = [];

  let cursor = start;
  while (cursor <= end) {
    if (cursor < p1) {
      const segEnd = Math.min(end, p1 - 1);
      segments.push({ kind: "file", start: cursor, end: segEnd });
      cursor = segEnd + 1;
    } else if (cursor < p2) {
      const segEnd = Math.min(end, p2 - 1);
      segments.push({
        kind: "buf",
        buf: plan.patchedMoov,
        start: cursor - p1,
        end: segEnd - p1 + 1,
      });
      cursor = segEnd + 1;
    } else if (cursor < p3) {
      const segEnd = Math.min(end, p3 - 1);
      segments.push({
        kind: "file",
        start: cursor - plan.moovSize,
        end: segEnd - plan.moovSize,
      });
      cursor = segEnd + 1;
    } else {
      segments.push({ kind: "file", start: cursor, end });
      cursor = end + 1;
    }
  }

  let aborted = false;
  res.once("close", () => {
    aborted = true;
  });

  for (const seg of segments) {
    if (aborted || res.destroyed) return;
    if (seg.kind === "buf") {
      const slice = seg.buf.subarray(seg.start, seg.end);
      if (!res.write(slice)) {
        await new Promise<void>((resolve) => res.once("drain", resolve));
      }
    } else {
      await new Promise<void>((resolve, reject) => {
        const rs = createReadStream(filePath, { start: seg.start, end: seg.end });
        const onClose = () => {
          rs.destroy();
          resolve();
        };
        res.once("close", onClose);
        rs.on("error", (err) => {
          res.off("close", onClose);
          reject(err);
        });
        rs.on("end", () => {
          res.off("close", onClose);
          resolve();
        });
        rs.pipe(res, { end: false });
      });
    }
  }
  if (!aborted && !res.writableEnded) {
    res.end();
  }
}

// ---------------- FFmpeg Discovery & Cache ----------------

let ffmpegCheckedAt = 0;
let ffmpegBinCached: string | null = null;

async function isExecutable(bin: string): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    try {
      const child = spawn(bin, ["-version"], {
        stdio: "ignore",
        shell: false,
        windowsHide: true,
      });
      child.once("error", () => resolve(false));
      child.once("exit", (code) => resolve(code === 0));
    } catch {
      resolve(false);
    }
  });
}

export async function findFfmpegBinary(): Promise<string | null> {
  const now = Date.now();
  if (ffmpegBinCached && now - ffmpegCheckedAt < 5 * 60_000) return ffmpegBinCached;
  if (!ffmpegBinCached && ffmpegCheckedAt > 0 && now - ffmpegCheckedAt < 30_000) return null;
  ffmpegCheckedAt = now;

  const exe = process.platform === "win32" ? "ffmpeg.exe" : "ffmpeg";
  const candidates: string[] = [];
  if (process.env.DROVER_FFMPEG_PATH) candidates.push(process.env.DROVER_FFMPEG_PATH);
  candidates.push(exe);
  candidates.push(path.join(os.homedir(), ".local", "bin", exe));
  if (process.platform !== "win32") {
    candidates.push("/opt/drover/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg");
  }

  for (const c of candidates) {
    if (await isExecutable(c)) {
      ffmpegBinCached = c;
      return c;
    }
  }
  ffmpegBinCached = null;
  return null;
}

class Semaphore {
  private active = 0;
  private queue: Array<() => void> = [];
  constructor(private readonly max: number) {}
  async run<T>(fn: () => Promise<T>): Promise<T> {
    if (this.active >= this.max) {
      await new Promise<void>((resolve) => this.queue.push(resolve));
    }
    this.active += 1;
    try {
      return await fn();
    } finally {
      this.active -= 1;
      const next = this.queue.shift();
      if (next) next();
    }
  }
}

const thumbSem = new Semaphore(2);
const transcodeSem = new Semaphore(2);
const inflightJobs = new Map<string, Promise<string>>();

function getCacheDir(): string {
  return path.join(os.tmpdir(), "paseo-media-cache");
}

function makeCacheKey(filePath: string, size: number, mtimeMs: number, variant: string): string {
  return crypto
    .createHash("sha256")
    .update(`${filePath}|${size}|${Math.round(mtimeMs)}|${variant}`)
    .digest("hex")
    .slice(0, 24);
}

function runFfmpeg(bin: string, args: string[], timeoutMs: number): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    const child = spawn(bin, args, {
      stdio: ["ignore", "ignore", "pipe"],
      shell: false,
      windowsHide: true,
    });
    let stderr = "";
    child.stderr?.on("data", (chunk: Buffer) => {
      if (stderr.length < 2048) stderr += chunk.toString("utf8");
    });
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new Error("ffmpeg timed out"));
    }, timeoutMs);
    child.once("error", (err) => {
      clearTimeout(timer);
      reject(err);
    });
    child.once("exit", (code) => {
      clearTimeout(timer);
      if (code === 0) resolve();
      else reject(new Error(stderr.trim() || `ffmpeg exited with code ${code}`));
    });
  });
}

async function runSingleflightFile(
  cacheFile: string,
  sem: Semaphore,
  builder: (tmpFile: string) => Promise<void>,
): Promise<string> {
  const existing = await fs.stat(cacheFile).catch(() => null);
  if (existing && existing.isFile() && existing.size > 0) return cacheFile;

  const running = inflightJobs.get(cacheFile);
  if (running) return running;

  const promise = sem
    .run(async () => {
      const recheck = await fs.stat(cacheFile).catch(() => null);
      if (recheck && recheck.isFile() && recheck.size > 0) return cacheFile;

      await fs.mkdir(path.dirname(cacheFile), { recursive: true });
      const tmpFile = `${cacheFile}.tmp.${process.pid}.${Date.now()}`;
      try {
        await builder(tmpFile);
        const st = await fs.stat(tmpFile).catch(() => null);
        if (!st || st.size === 0) throw new Error("empty ffmpeg output");
        await fs.rename(tmpFile, cacheFile).catch(async (err) => {
          await fs.unlink(tmpFile).catch(() => {});
          const raced = await fs.stat(cacheFile).catch(() => null);
          if (!raced || raced.size === 0) throw err;
        });
        return cacheFile;
      } catch (err) {
        await fs.unlink(tmpFile).catch(() => {});
        throw err;
      }
    })
    .finally(() => {
      inflightJobs.delete(cacheFile);
    });

  inflightJobs.set(cacheFile, promise);
  return promise;
}

export async function extractVideoThumbDataUrl(filePath: string): Promise<{ ok: boolean; dataUrl?: string; reason?: string }> {
  const ffmpeg = await findFfmpegBinary();
  if (!ffmpeg) {
    return { ok: false, reason: "ffmpeg unavailable" };
  }
  const st = await fs.stat(filePath).catch(() => null);
  if (!st || !st.isFile()) {
    return { ok: false, reason: "Not a file" };
  }
  const key = makeCacheKey(filePath, st.size, st.mtimeMs, "thumb360");
  const cacheFile = path.join(getCacheDir(), `${key}.jpg`);

  try {
    const outPath = await runSingleflightFile(cacheFile, thumbSem, async (tmpFile) => {
      const buildAt = (seek: string) =>
        runFfmpeg(
          ffmpeg,
          [
            "-hide_banner", "-loglevel", "error", "-y",
            "-ss", seek,
            "-i", filePath,
            "-frames:v", "1",
            "-vf", "scale=360:-2:force_original_aspect_ratio=decrease",
            "-q:v", "5",
            "-f", "image2",
            tmpFile,
          ],
          15_000,
        );
      try {
        await buildAt("0.5");
        const outSt = await fs.stat(tmpFile).catch(() => null);
        if (outSt && outSt.size > 0) return;
      } catch {
        // retry at 0s below
      }
      await fs.unlink(tmpFile).catch(() => {});
      await buildAt("0");
    });
    const buf = await fs.readFile(outPath);
    return { ok: true, dataUrl: `data:image/jpeg;base64,${buf.toString("base64")}` };
  } catch (err) {
    return { ok: false, reason: err instanceof Error ? err.message : String(err) };
  }
}

async function ensurePreview720p(filePath: string): Promise<string> {
  const ffmpeg = await findFfmpegBinary();
  if (!ffmpeg) throw new Error("ffmpeg unavailable");
  const st = await fs.stat(filePath);
  const key = makeCacheKey(filePath, st.size, st.mtimeMs, "720p_v1");
  const cacheFile = path.join(getCacheDir(), `${key}.mp4`);

  return runSingleflightFile(cacheFile, transcodeSem, async (tmpFile) => {
    await runFfmpeg(
      ffmpeg,
      [
        "-hide_banner", "-loglevel", "error", "-y",
        "-i", filePath,
        "-vf", "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "28",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "96k",
        "-ac", "2",
        "-movflags", "+faststart",
        "-f", "mp4",
        tmpFile,
      ],
      5 * 60_000,
    );
  });
}

// ---------------- Loopback 127.0.0.1 HTTP Range Media Server ----------------

interface TokenEntry {
  filePath: string;
  mimeType: string;
  ext: string;
  isVideo: boolean;
  expiresAt: number;
}

const TOKEN_TTL_MS = 30 * 60_000;
const MAX_TOKENS = 128;

const tokenMap = new Map<string, TokenEntry>();
const pathToToken = new Map<string, string>();

let httpServer: http.Server | null = null;
let serverPort = 0;
let serverStarting: Promise<number> | null = null;

function parseByteRange(rangeHeader: string | undefined, size: number): { start: number; end: number } | null | "invalid" {
  if (!rangeHeader) return null;
  const m = /^bytes=(\d*)-(\d*)$/i.exec(rangeHeader.trim());
  if (!m) return "invalid";
  const [, rawStart, rawEnd] = m;
  if (!rawStart && !rawEnd) return "invalid";
  let start = 0;
  let end = size - 1;
  if (!rawStart) {
    const suffix = Number.parseInt(rawEnd, 10);
    if (!Number.isFinite(suffix) || suffix <= 0) return "invalid";
    start = Math.max(0, size - suffix);
  } else {
    start = Number.parseInt(rawStart, 10);
    if (rawEnd) end = Number.parseInt(rawEnd, 10);
  }
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start >= size || end < start) {
    return "invalid";
  }
  end = Math.min(end, size - 1);
  return { start, end };
}

async function serveFileWithRange(
  req: http.IncomingMessage,
  res: http.ServerResponse,
  filePath: string,
  mimeType: string,
  allowFaststart: boolean,
  extraHeaders?: Record<string, string>,
): Promise<void> {
  const st = await fs.stat(filePath).catch(() => null);
  if (!st || !st.isFile()) {
    res.writeHead(404);
    res.end("Not found");
    return;
  }

  const size = st.size;
  const plan = allowFaststart ? await getFaststartPlan(filePath, size, st.mtimeMs) : null;
  const parsedRange = parseByteRange(req.headers.range, size);

  if (parsedRange === "invalid") {
    res.writeHead(416, { "Content-Range": `bytes */${size}` });
    res.end();
    return;
  }

  const baseHeaders: Record<string, string | number> = {
    "Content-Type": mimeType,
    "Accept-Ranges": "bytes",
    "Cache-Control": "private, max-age=300",
    "X-Content-Type-Options": "nosniff",
    ...(plan ? { "X-Paseo-Faststart": "virtual" } : {}),
    ...(extraHeaders ?? {}),
  };

  const start = parsedRange ? parsedRange.start : 0;
  const end = parsedRange ? parsedRange.end : Math.max(0, size - 1);
  const length = size === 0 ? 0 : end - start + 1;

  if (parsedRange) {
    res.writeHead(206, {
      ...baseHeaders,
      "Content-Range": `bytes ${start}-${end}/${size}`,
      "Content-Length": length,
    });
  } else {
    res.writeHead(200, {
      ...baseHeaders,
      "Content-Length": size,
    });
  }

  if (req.method === "HEAD" || size === 0) {
    res.end();
    return;
  }

  if (plan) {
    await streamVirtualFaststartRange(filePath, plan, start, end, res);
    return;
  }

  const rs = createReadStream(filePath, { start, end });
  req.once("close", () => rs.destroy());
  rs.on("error", () => {
    if (!res.destroyed) res.destroy();
  });
  rs.pipe(res);
}

async function ensureLoopbackServer(): Promise<number> {
  if (httpServer && serverPort > 0) return serverPort;
  if (serverStarting) return serverStarting;

  serverStarting = new Promise<number>((resolve, reject) => {
    const srv = http.createServer((req, res) => {
      void (async () => {
        if (req.method !== "GET" && req.method !== "HEAD") {
          res.writeHead(405);
          res.end();
          return;
        }
        const urlPath = (req.url ?? "/").split("?")[0];
        const m = /^\/(stream|preview720)\/([a-f0-9]{48})$/.exec(urlPath);
        if (!m) {
          res.writeHead(404);
          res.end();
          return;
        }
        const [, route, token] = m;
        const entry = tokenMap.get(token);
        if (!entry || entry.expiresAt < Date.now()) {
          if (entry) {
            tokenMap.delete(token);
            pathToToken.delete(entry.filePath);
          }
          res.writeHead(404);
          res.end();
          return;
        }

        if (route === "preview720") {
          if (!entry.isVideo) {
            res.writeHead(400);
            res.end();
            return;
          }
          try {
            const proxyFile = await ensurePreview720p(entry.filePath);
            await serveFileWithRange(req, res, proxyFile, "video/mp4", false, {
              "X-Paseo-Preview": "720p",
            });
          } catch (err) {
            res.writeHead(502);
            res.end(err instanceof Error ? err.message : "720p preview failed");
          }
          return;
        }

        const isMp4 = entry.ext === "mp4" || entry.ext === "m4v" || entry.ext === "mov";
        await serveFileWithRange(req, res, entry.filePath, entry.mimeType, isMp4);
      })().catch(() => {
        if (!res.headersSent) res.writeHead(500);
        if (!res.writableEnded) res.end();
      });
    });

    srv.once("error", (err) => {
      serverStarting = null;
      reject(err);
    });

    // Bind strictly to 127.0.0.1 loopback with OS-assigned ephemeral port
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      if (!addr || typeof addr === "string") {
        srv.close();
        serverStarting = null;
        reject(new Error("Failed to bind loopback media server"));
        return;
      }
      srv.unref();
      httpServer = srv;
      serverPort = addr.port;
      serverStarting = null;
      resolve(serverPort);
    });
  });

  return serverStarting;
}

export async function registerLocalStream(filePath: string): Promise<{
  localUrl: string;
  preview720Url?: string;
  hasFfmpeg: boolean;
  size: number;
}> {
  const st = await fs.stat(filePath);
  if (!st.isFile()) throw new Error("Not a file");

  const port = await ensureLoopbackServer();
  const ext = normalizeExt(filePath);
  const kind = classifyMediaExt(ext);
  const isVideo = kind === "video";
  const now = Date.now();

  let token = pathToToken.get(filePath);
  if (token) {
    const ent = tokenMap.get(token);
    if (ent && ent.expiresAt > now) {
      ent.expiresAt = now + TOKEN_TTL_MS;
    } else {
      token = undefined;
    }
  }

  if (!token) {
    if (tokenMap.size >= MAX_TOKENS) {
      const oldestKey = tokenMap.keys().next().value;
      if (oldestKey) {
        const oldEnt = tokenMap.get(oldestKey);
        tokenMap.delete(oldestKey);
        if (oldEnt) pathToToken.delete(oldEnt.filePath);
      }
    }
    token = crypto.randomBytes(24).toString("hex");
    tokenMap.set(token, {
      filePath,
      mimeType: mimeForExt(ext),
      ext,
      isVideo,
      expiresAt: now + TOKEN_TTL_MS,
    });
    pathToToken.set(filePath, token);
  }

  const hasFfmpeg = isVideo ? (await findFfmpegBinary()) !== null : false;
  return {
    localUrl: `http://127.0.0.1:${port}/stream/${token}`,
    preview720Url: isVideo && hasFfmpeg ? `http://127.0.0.1:${port}/preview720/${token}` : undefined,
    hasFfmpeg,
    size: st.size,
  };
}

export function disposeMediaStreamServer(): void {
  tokenMap.clear();
  pathToToken.clear();
  moovPlanCache.clear();
  if (httpServer) {
    try {
      httpServer.close();
    } catch {
      // ignore
    }
    httpServer = null;
    serverPort = 0;
  }
}
