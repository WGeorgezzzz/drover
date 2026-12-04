import { defineRpc } from "@getpaseo/plugin";
import { z } from "zod";

export const VIDEO_EXTENSIONS = ["mp4", "webm", "mov", "m4v", "ogv", "mkv"] as const;
export const AUDIO_EXTENSIONS = ["mp3", "wav", "ogg", "m4a", "flac", "aac", "opus"] as const;
export const PDF_EXTENSIONS = ["pdf"] as const;
export const DOCX_EXTENSIONS = ["docx"] as const;
export const PPTX_EXTENSIONS = ["pptx"] as const;
export const MARKDOWN_EXTENSIONS = ["md", "markdown"] as const;
export const TABLE_EXTENSIONS = ["xlsx", "csv", "tsv"] as const;
export const HTML_EXTENSIONS = ["html", "htm"] as const;
export const MODEL3D_EXTENSIONS = ["glb", "gltf", "obj", "stl", "ply"] as const;
export const EXTRA_IMAGE_EXTENSIONS = ["avif", "bmp", "ico"] as const;
export const BUILTIN_IMAGE_EXTENSIONS = ["png", "jpg", "jpeg", "gif", "webp", "svg"] as const;
export const ALL_IMAGE_EXTENSIONS = [
  ...BUILTIN_IMAGE_EXTENSIONS,
  ...EXTRA_IMAGE_EXTENSIONS,
] as const;

export const mediaKindSchema = z.enum([
  "image",
  "video",
  "audio",
  "pdf",
  "document",
  "table",
  "html",
  "model3d",
]);
export type MediaKind = z.infer<typeof mediaKindSchema>;

const EXT_TO_KIND: Record<string, MediaKind> = {};
for (const e of ALL_IMAGE_EXTENSIONS) EXT_TO_KIND[e] = "image";
for (const e of VIDEO_EXTENSIONS) EXT_TO_KIND[e] = "video";
for (const e of AUDIO_EXTENSIONS) EXT_TO_KIND[e] = "audio";
for (const e of PDF_EXTENSIONS) EXT_TO_KIND[e] = "pdf";
for (const e of [...DOCX_EXTENSIONS, ...PPTX_EXTENSIONS, ...MARKDOWN_EXTENSIONS]) {
  EXT_TO_KIND[e] = "document";
}
for (const e of TABLE_EXTENSIONS) EXT_TO_KIND[e] = "table";
for (const e of HTML_EXTENSIONS) EXT_TO_KIND[e] = "html";
for (const e of MODEL3D_EXTENSIONS) EXT_TO_KIND[e] = "model3d";

const EXT_TO_MIME: Record<string, string> = {
  mp4: "video/mp4",
  m4v: "video/mp4",
  webm: "video/webm",
  mov: "video/quicktime",
  ogv: "video/ogg",
  mkv: "video/x-matroska",
  mp3: "audio/mpeg",
  wav: "audio/wav",
  ogg: "audio/ogg",
  opus: "audio/ogg",
  m4a: "audio/mp4",
  flac: "audio/flac",
  aac: "audio/aac",
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  md: "text/markdown",
  markdown: "text/markdown",
  csv: "text/csv",
  tsv: "text/tab-separated-values",
  html: "text/html",
  htm: "text/html",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  svg: "image/svg+xml",
  avif: "image/avif",
  bmp: "image/bmp",
  ico: "image/x-icon",
  glb: "model/gltf-binary",
  gltf: "model/gltf+json",
  stl: "model/stl",
  obj: "text/plain",
  ply: "application/octet-stream",
};

export function normalizeExt(extOrName: string): string {
  const trimmed = extOrName.trim().toLowerCase();
  const dot = trimmed.lastIndexOf(".");
  if (dot >= 0) return trimmed.slice(dot + 1);
  return trimmed;
}

export function classifyMediaExt(extOrName: string): MediaKind | null {
  return EXT_TO_KIND[normalizeExt(extOrName)] ?? null;
}

export function mimeForExt(extOrName: string): string {
  return EXT_TO_MIME[normalizeExt(extOrName)] ?? "application/octet-stream";
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2)} ${units[idx]}`;
}

export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "00:00";
  const total = Math.floor(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

export const mediaItemSchema = z.object({
  relPath: z.string(),
  absPath: z.string(),
  name: z.string(),
  dir: z.string(),
  ext: z.string(),
  kind: mediaKindSchema,
  mimeType: z.string(),
  size: z.number(),
  modifiedAt: z.string(),
});

export type MediaItem = z.infer<typeof mediaItemSchema>;

export const folderItemSchema = z.object({
  name: z.string(),
  relPath: z.string(),
  modifiedAt: z.string(),
});

export type FolderItem = z.infer<typeof folderItemSchema>;

export const listWorkspaceMediaRpc = defineRpc({
  name: "media.list_workspace",
  input: z.object({
    workspaceDir: z.string().min(1),
    subDir: z.string().optional(),
    kind: z
      .enum(["all", "image", "video", "audio", "pdf", "document", "table", "html", "model3d"])
      .optional(),
    query: z.string().optional(),
    maxDepth: z.number().int().min(1).max(10).optional(),
    limit: z.number().int().min(1).max(500).optional(),
    sort: z.enum(["newest", "name", "size"]).optional(),
  }),
  output: z.object({
    root: z.string(),
    subDir: z.string(),
    total: z.number(),
    truncated: z.boolean(),
    counts: z.object({
      image: z.number(),
      video: z.number(),
      audio: z.number(),
      pdf: z.number(),
      document: z.number(),
      table: z.number(),
      html: z.number(),
      model3d: z.number(),
    }),
    dirs: z.array(folderItemSchema),
    items: z.array(mediaItemSchema),
  }),
});

export const revealInFolderRpc = defineRpc({
  name: "media.reveal_in_folder",
  input: z.object({
    workspaceDir: z.string().min(1),
    targetPath: z.string().optional(),
  }),
  output: z.object({
    opened: z.boolean(),
    headless: z.boolean(),
    path: z.string(),
    message: z.string().optional(),
  }),
});

export const readMediaThumbRpc = defineRpc({
  name: "media.read_thumb",
  input: z.object({
    workspaceDir: z.string().min(1),
    relPath: z.string().min(1),
    maxBytes: z.number().int().min(1024).max(3 * 1024 * 1024).optional(),
  }),
  output: z.object({
    ok: z.boolean(),
    dataUrl: z.string().optional(),
    mimeType: z.string().optional(),
    size: z.number(),
    reason: z.string().optional(),
  }),
});

export const readVideoThumbRpc = defineRpc({
  name: "media.read_video_thumb",
  input: z.object({
    workspaceDir: z.string().min(1),
    relPath: z.string().min(1),
  }),
  output: z.object({
    ok: z.boolean(),
    dataUrl: z.string().optional(),
    reason: z.string().optional(),
  }),
});

export const getMediaStreamRpc = defineRpc({
  name: "media.get_stream_url",
  input: z.object({
    workspaceDir: z.string().min(1),
    filePath: z.string().min(1),
  }),
  output: z.object({
    localUrl: z.string(),
    preview720Url: z.string().optional(),
    hasFfmpeg: z.boolean(),
    size: z.number(),
  }),
});

export const docxBlockSchema = z.discriminatedUnion("type", [
  z.object({ type: z.literal("heading"), level: z.number(), text: z.string() }),
  z.object({ type: z.literal("paragraph"), text: z.string(), isList: z.boolean().optional() }),
  z.object({ type: z.literal("table"), rows: z.array(z.array(z.string())) }),
  z.object({ type: z.literal("image"), dataUrl: z.string(), alt: z.string() }),
]);

export const parseDocxRpc = defineRpc({
  name: "media.parse_docx",
  input: z.object({
    workspaceDir: z.string().min(1),
    filePath: z.string().min(1),
  }),
  output: z.object({
    title: z.string(),
    wordCount: z.number(),
    blockCount: z.number(),
    truncated: z.boolean(),
    blocks: z.array(docxBlockSchema),
  }),
});

export const parseXlsxRpc = defineRpc({
  name: "media.parse_xlsx",
  input: z.object({
    workspaceDir: z.string().min(1),
    filePath: z.string().min(1),
    maxRows: z.number().int().min(10).max(2000).optional(),
  }),
  output: z.object({
    sheets: z.array(
      z.object({
        name: z.string(),
        rowCount: z.number(),
        colCount: z.number(),
        truncated: z.boolean(),
        rows: z.array(z.array(z.string())),
      }),
    ),
  }),
});

export const parsePptxRpc = defineRpc({
  name: "media.parse_pptx",
  input: z.object({
    workspaceDir: z.string().min(1),
    filePath: z.string().min(1),
  }),
  output: z.object({
    slideCount: z.number(),
    slides: z.array(
      z.object({
        index: z.number(),
        title: z.string(),
        texts: z.array(z.string()),
        tables: z.array(z.array(z.array(z.string()))),
        images: z.array(z.object({ dataUrl: z.string(), alt: z.string() })),
        notes: z.string(),
      }),
    ),
  }),
});
