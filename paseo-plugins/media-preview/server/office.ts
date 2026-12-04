import { promises as fs } from "node:fs";
import path from "node:path";
import { inflateRawSync } from "node:zlib";

// ---------------- Pure Zero-Dependency ZIP Reader ----------------

interface ZipEntry {
  name: string;
  compressionMethod: number;
  compressedSize: number;
  uncompressedSize: number;
  localHeaderOffset: number;
}

class SimpleZip {
  private readonly buf: Buffer;
  private readonly entries = new Map<string, ZipEntry>();

  constructor(buf: Buffer) {
    this.buf = buf;
    this.parseCentralDirectory();
  }

  private parseCentralDirectory() {
    // Locate End of Central Directory signature 0x06054b50 from tail
    const minOff = Math.max(0, this.buf.length - 65557);
    let eocdOff = -1;
    for (let i = this.buf.length - 22; i >= minOff; i--) {
      if (this.buf.readUInt32LE(i) === 0x06054b50) {
        eocdOff = i;
        break;
      }
    }
    if (eocdOff < 0) throw new Error("无效的 Office/ZIP 压缩包格式");

    const cdOffset = this.buf.readUInt32LE(eocdOff + 16);
    const totalEntries = this.buf.readUInt16LE(eocdOff + 10);
    let off = cdOffset;

    for (let i = 0; i < totalEntries && off + 46 <= this.buf.length; i++) {
      if (this.buf.readUInt32LE(off) !== 0x02014b50) break;
      const compressionMethod = this.buf.readUInt16LE(off + 10);
      const compressedSize = this.buf.readUInt32LE(off + 20);
      const uncompressedSize = this.buf.readUInt32LE(off + 24);
      const nameLen = this.buf.readUInt16LE(off + 28);
      const extraLen = this.buf.readUInt16LE(off + 30);
      const commentLen = this.buf.readUInt16LE(off + 32);
      const localHeaderOffset = this.buf.readUInt32LE(off + 42);
      const name = this.buf.subarray(off + 46, off + 46 + nameLen).toString("utf8");
      this.entries.set(name, {
        name,
        compressionMethod,
        compressedSize,
        uncompressedSize,
        localHeaderOffset,
      });
      off += 46 + nameLen + extraLen + commentLen;
    }
  }

  list(): string[] {
    return [...this.entries.keys()];
  }

  readEntry(name: string): Buffer | null {
    const clean = name.replace(/^\/+/, "");
    const entry = this.entries.get(clean);
    if (!entry) return null;
    const off = entry.localHeaderOffset;
    if (off + 30 > this.buf.length || this.buf.readUInt32LE(off) !== 0x04034b50) return null;
    const nameLen = this.buf.readUInt16LE(off + 26);
    const extraLen = this.buf.readUInt16LE(off + 28);
    const dataStart = off + 30 + nameLen + extraLen;
    const slice = this.buf.subarray(dataStart, dataStart + entry.compressedSize);
    if (entry.compressionMethod === 0) return Buffer.from(slice);
    if (entry.compressionMethod === 8) return inflateRawSync(slice);
    throw new Error(`不支持的 ZIP 压缩算法: ${entry.compressionMethod}`);
  }

  readText(name: string): string | null {
    const b = this.readEntry(name);
    return b ? b.toString("utf8") : null;
  }
}

// ---------------- Lightweight XML Helpers ----------------

function decodeXmlEntities(s: string): string {
  return s
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&#x([0-9a-fA-F]+);/g, (_, hex) => String.fromCodePoint(parseInt(hex, 16)))
    .replace(/&#([0-9]+);/g, (_, dec) => String.fromCodePoint(parseInt(dec, 10)))
    .replace(/&amp;/g, "&");
}

function getAttr(tag: string, name: string): string | null {
  const re = new RegExp(`(?:^|\\s)${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)')`);
  const m = re.exec(tag);
  return m ? decodeXmlEntities(m[1] ?? m[2] ?? "") : null;
}

function parseRelationships(relsXml: string | null): Map<string, string> {
  const map = new Map<string, string>();
  if (!relsXml) return map;
  const re = /<Relationship\b[^>]*>/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(relsXml))) {
    const id = getAttr(m[0], "Id");
    const target = getAttr(m[0], "Target");
    if (id && target) map.set(id, target);
  }
  return map;
}

function resolveZipTarget(baseDir: string, target: string): string {
  if (target.startsWith("/")) return target.slice(1);
  return path.posix.normalize(path.posix.join(baseDir, target));
}

function mediaDataUrlFromZip(zip: SimpleZip, entryPath: string, maxBytes = 600_000): string | null {
  const ext = path.posix.extname(entryPath).toLowerCase();
  const mimeMap: Record<string, string> = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
  };
  const mime = mimeMap[ext];
  if (!mime) return null;
  const bytes = zip.readEntry(entryPath);
  if (!bytes || bytes.length > maxBytes) return null;
  return `data:${mime};base64,${bytes.toString("base64")}`;
}

function extractInlineText(xml: string, textTagRegex: RegExp): string {
  const parts: string[] = [];
  let m: RegExpExecArray | null;
  while ((m = textTagRegex.exec(xml))) {
    if (m[1] !== undefined) parts.push(decodeXmlEntities(m[1]));
    else if (m[0].includes("br") || m[0].includes("cr")) parts.push("\n");
    else if (m[0].includes("tab")) parts.push("\t");
  }
  return parts.join("");
}

// ---------------- DOCX Parser ----------------

export type DocxBlock =
  | { type: "heading"; level: number; text: string }
  | { type: "paragraph"; text: string; isList?: boolean }
  | { type: "table"; rows: string[][] }
  | { type: "image"; dataUrl: string; alt: string };

export async function parseDocxFile(filePath: string): Promise<{
  title: string;
  wordCount: number;
  blockCount: number;
  truncated: boolean;
  blocks: DocxBlock[];
}> {
  const buf = await fs.readFile(filePath);
  const zip = new SimpleZip(buf);
  const docXml = zip.readText("word/document.xml");
  if (!docXml) throw new Error("DOCX 缺少 word/document.xml");
  const rels = parseRelationships(zip.readText("word/_rels/document.xml.rels"));

  const bodyMatch = /<w:body\b[^>]*>([\s\S]*?)<\/w:body>/.exec(docXml);
  const body = bodyMatch ? bodyMatch[1] : docXml;

  const blocks: DocxBlock[] = [];
  let wordCount = 0;
  let embeddedImages = 0;
  let truncated = false;
  const MAX_BLOCKS = 600;

  // Walk top-level <w:p> and <w:tbl> inside <w:body> respecting nesting depth
  let pos = 0;
  while (pos < body.length && blocks.length < MAX_BLOCKS) {
    const nextP = body.indexOf("<w:p", pos);
    const nextTbl = body.indexOf("<w:tbl", pos);
    const candidates = [
      nextP >= 0 ? { kind: "p" as const, idx: nextP } : null,
      nextTbl >= 0 ? { kind: "tbl" as const, idx: nextTbl } : null,
    ].filter((x): x is { kind: "p" | "tbl"; idx: number } => x !== null);

    if (candidates.length === 0) break;
    candidates.sort((a, b) => a.idx - b.idx);
    const pick = candidates[0];

    if (pick.kind === "tbl") {
      const charAfter = body[pick.idx + 6];
      if (charAfter !== " " && charAfter !== ">") {
        pos = pick.idx + 6;
        continue;
      }
      // Find matching </w:tbl> with depth counting for nested tables
      let depth = 0;
      let scan = pick.idx;
      let endIdx = -1;
      const tblToken = /<w:tbl(?:\s|>)|<\/w:tbl>/g;
      tblToken.lastIndex = scan;
      let tm: RegExpExecArray | null;
      while ((tm = tblToken.exec(body))) {
        if (tm[0].startsWith("</")) {
          depth -= 1;
          if (depth === 0) {
            endIdx = tm.index + tm[0].length;
            break;
          }
        } else {
          depth += 1;
        }
      }
      if (endIdx < 0) break;
      const tblXml = body.slice(pick.idx, endIdx);
      pos = endIdx;

      const rows: string[][] = [];
      const rowRe = /<w:tr\b[^>]*>([\s\S]*?)<\/w:tr>/g;
      let rm: RegExpExecArray | null;
      while ((rm = rowRe.exec(tblXml))) {
        const cells: string[] = [];
        const cellRe = /<w:tc\b[^>]*>([\s\S]*?)<\/w:tc>/g;
        let cm: RegExpExecArray | null;
        while ((cm = cellRe.exec(rm[1]))) {
          const pTexts: string[] = [];
          const pRe = /<w:p\b[^>]*>([\s\S]*?)<\/w:p>/g;
          let pm: RegExpExecArray | null;
          while ((pm = pRe.exec(cm[1]))) {
            const t = extractInlineText(
              pm[1],
              /<w:t\b[^>]*>([\s\S]*?)<\/w:t>|<w:br\b[^>]*\/>|<w:tab\b[^>]*\/>/g,
            ).trim();
            if (t) pTexts.push(t);
          }
          const cellVal = pTexts.join("\n");
          wordCount += cellVal.length;
          cells.push(cellVal);
        }
        if (cells.length > 0) rows.push(cells);
      }
      if (rows.length > 0) {
        blocks.push({ type: "table", rows: rows.slice(0, 120) });
      }
    } else {
      const charAfter = body[pick.idx + 4];
      if (charAfter !== " " && charAfter !== ">" && charAfter !== "/") {
        pos = pick.idx + 4;
        continue;
      }
      const selfCloseEnd = body.indexOf(">", pick.idx);
      if (selfCloseEnd < 0) break;
      if (body[selfCloseEnd - 1] === "/") {
        pos = selfCloseEnd + 1;
        continue;
      }
      const closeIdx = body.indexOf("</w:p>", selfCloseEnd);
      if (closeIdx < 0) break;
      const pXml = body.slice(pick.idx, closeIdx + 6);
      pos = closeIdx + 6;

      // Check embedded images (a:blip r:embed="rIdX")
      if (embeddedImages < 24) {
        const blipRe = /<a:blip\b[^>]*r:embed="([^"]+)"[^>]*>/g;
        let bm: RegExpExecArray | null;
        while ((bm = blipRe.exec(pXml))) {
          const target = rels.get(bm[1]);
          if (target) {
            const mediaPath = resolveZipTarget("word", target);
            const dataUrl = mediaDataUrlFromZip(zip, mediaPath);
            if (dataUrl) {
              embeddedImages += 1;
              blocks.push({ type: "image", dataUrl, alt: path.posix.basename(mediaPath) });
            }
          }
        }
      }

      const styleMatch = /<w:pStyle\b[^>]*w:val="([^"]+)"/.exec(pXml);
      const styleVal = styleMatch ? styleMatch[1] : "";
      const isList = /<w:numPr\b/.test(pXml) || /List/i.test(styleVal);
      const text = extractInlineText(
        pXml,
        /<w:t\b[^>]*>([\s\S]*?)<\/w:t>|<w:br\b[^>]*\/>|<w:tab\b[^>]*\/>/g,
      ).trim();

      if (!text) continue;
      wordCount += text.length;

      const headingMatch = /^(?:Heading|标题|Title)(\d)?$/i.exec(styleVal);
      if (headingMatch) {
        const level = styleVal.toLowerCase() === "title" ? 1 : Math.min(4, Math.max(1, Number(headingMatch[1] || 1)));
        blocks.push({ type: "heading", level, text });
      } else {
        blocks.push({ type: "paragraph", text, isList });
      }
    }
  }

  if (pos < body.length && blocks.length >= MAX_BLOCKS) truncated = true;

  const firstHeading = blocks.find((b) => b.type === "heading");
  return {
    title: firstHeading && firstHeading.type === "heading" ? firstHeading.text : path.basename(filePath),
    wordCount,
    blockCount: blocks.length,
    truncated,
    blocks,
  };
}

// ---------------- XLSX Parser ----------------

export interface ParsedSheet {
  name: string;
  rowCount: number;
  colCount: number;
  truncated: boolean;
  rows: string[][];
}

function colRefToIndex(ref: string): number {
  const letters = /^([A-Z]+)/.exec(ref.toUpperCase())?.[1] ?? "";
  let idx = 0;
  for (let i = 0; i < letters.length; i++) {
    idx = idx * 26 + (letters.charCodeAt(i) - 64);
  }
  return Math.max(0, idx - 1);
}

function parseSharedStrings(xml: string | null): string[] {
  if (!xml) return [];
  const out: string[] = [];
  const siRe = /<si\b[^>]*>([\s\S]*?)<\/si>/g;
  let m: RegExpExecArray | null;
  while ((m = siRe.exec(xml))) {
    const tRe = /<t\b[^>]*>([\s\S]*?)<\/t>/g;
    const parts: string[] = [];
    let tm: RegExpExecArray | null;
    while ((tm = tRe.exec(m[1]))) parts.push(decodeXmlEntities(tm[1]));
    out.push(parts.join(""));
  }
  return out;
}

export async function parseXlsxFile(
  filePath: string,
  maxRowsPerSheet = 500,
): Promise<{ sheets: ParsedSheet[] }> {
  const buf = await fs.readFile(filePath);
  const zip = new SimpleZip(buf);

  const wbXml = zip.readText("xl/workbook.xml");
  if (!wbXml) throw new Error("XLSX 缺少 xl/workbook.xml");
  const rels = parseRelationships(zip.readText("xl/_rels/workbook.xml.rels"));
  const sharedStrings = parseSharedStrings(zip.readText("xl/sharedStrings.xml"));

  const sheetDefs: Array<{ name: string; target: string }> = [];
  const sheetRe = /<sheet\b[^>]*>/g;
  let sm: RegExpExecArray | null;
  while ((sm = sheetRe.exec(wbXml))) {
    const name = getAttr(sm[0], "name") ?? `Sheet ${sheetDefs.length + 1}`;
    const rid = getAttr(sm[0], "r:id");
    const target = rid ? rels.get(rid) : null;
    if (target) {
      sheetDefs.push({ name, target: resolveZipTarget("xl", target) });
    }
  }

  const sheets: ParsedSheet[] = [];

  for (const def of sheetDefs.slice(0, 20)) {
    const xml = zip.readText(def.target);
    if (!xml) continue;
    const rows: string[][] = [];
    let totalRows = 0;
    let maxCol = 0;
    let truncated = false;

    const rowRe = /<row\b[^>]*>([\s\S]*?)<\/row>/g;
    let rm: RegExpExecArray | null;
    while ((rm = rowRe.exec(xml))) {
      totalRows += 1;
      if (rows.length >= maxRowsPerSheet) {
        truncated = true;
        continue;
      }
      const rowCells: string[] = [];
      const cellRe = /<c\b([^>]*)>([\s\S]*?)<\/c>|<c\b([^>]*)\/>/g;
      let cm: RegExpExecArray | null;
      let fallbackCol = 0;
      while ((cm = cellRe.exec(rm[1]))) {
        const attrs = cm[1] ?? cm[3] ?? "";
        const inner = cm[2] ?? "";
        const ref = getAttr(attrs, "r");
        const colIdx = ref ? colRefToIndex(ref) : fallbackCol;
        fallbackCol = colIdx + 1;
        if (colIdx > 200) continue;

        const cellType = getAttr(attrs, "t") ?? "";
        let value = "";
        if (cellType === "inlineStr") {
          value = extractInlineText(inner, /<t\b[^>]*>([\s\S]*?)<\/t>/g);
        } else {
          const vm = /<v\b[^>]*>([\s\S]*?)<\/v>/.exec(inner);
          const raw = vm ? decodeXmlEntities(vm[1]) : "";
          if (cellType === "s") {
            const idx = parseInt(raw, 10);
            value = Number.isFinite(idx) && sharedStrings[idx] !== undefined ? sharedStrings[idx] : raw;
          } else if (cellType === "b") {
            value = raw === "1" ? "TRUE" : "FALSE";
          } else {
            value = raw;
          }
        }

        while (rowCells.length <= colIdx) rowCells.push("");
        rowCells[colIdx] = value;
        if (colIdx + 1 > maxCol) maxCol = colIdx + 1;
      }
      rows.push(rowCells);
    }

    // Pad rows to uniform width
    for (const r of rows) {
      while (r.length < maxCol) r.push("");
    }

    sheets.push({
      name: def.name,
      rowCount: totalRows,
      colCount: maxCol,
      truncated,
      rows,
    });
  }

  return { sheets };
}

// ---------------- PPTX Parser ----------------

export interface ParsedSlide {
  index: number;
  title: string;
  texts: string[];
  tables: string[][][];
  images: Array<{ dataUrl: string; alt: string }>;
  notes: string;
}

export async function parsePptxFile(filePath: string): Promise<{
  slideCount: number;
  slides: ParsedSlide[];
}> {
  const buf = await fs.readFile(filePath);
  const zip = new SimpleZip(buf);

  const slideNames = zip
    .list()
    .filter((n) => /^ppt\/slides\/slide\d+\.xml$/.test(n))
    .sort((a, b) => {
      const na = parseInt(/slide(\d+)\.xml$/.exec(a)?.[1] ?? "0", 10);
      const nb = parseInt(/slide(\d+)\.xml$/.exec(b)?.[1] ?? "0", 10);
      return na - nb;
    });

  const slides: ParsedSlide[] = [];

  for (let i = 0; i < Math.min(slideNames.length, 100); i++) {
    const slidePath = slideNames[i];
    const xml = zip.readText(slidePath);
    if (!xml) continue;
    const baseName = path.posix.basename(slidePath);
    const rels = parseRelationships(zip.readText(`ppt/slides/_rels/${baseName}.rels`));

    // Extract paragraphs from shapes (a:p)
    const texts: string[] = [];
    const tables: string[][][] = [];

    // Tables first (<a:tbl>)
    const tblRe = /<a:tbl\b[^>]*>([\s\S]*?)<\/a:tbl>/g;
    let tm: RegExpExecArray | null;
    while ((tm = tblRe.exec(xml))) {
      const rows: string[][] = [];
      const rowRe = /<a:tr\b[^>]*>([\s\S]*?)<\/a:tr>/g;
      let rm: RegExpExecArray | null;
      while ((rm = rowRe.exec(tm[1]))) {
        const cells: string[] = [];
        const tcRe = /<a:tc\b[^>]*>([\s\S]*?)<\/a:tc>/g;
        let cm: RegExpExecArray | null;
        while ((cm = tcRe.exec(rm[1]))) {
          cells.push(extractInlineText(cm[1], /<a:t\b[^>]*>([\s\S]*?)<\/a:t>|<a:br\b[^>]*\/>/g).trim());
        }
        if (cells.length > 0) rows.push(cells);
      }
      if (rows.length > 0) tables.push(rows);
    }

    // Text outside tables
    const xmlNoTbl = xml.replace(/<a:tbl\b[^>]*>[\s\S]*?<\/a:tbl>/g, "");
    const pRe = /<a:p\b[^>]*>([\s\S]*?)<\/a:p>/g;
    let pm: RegExpExecArray | null;
    while ((pm = pRe.exec(xmlNoTbl))) {
      const line = extractInlineText(pm[1], /<a:t\b[^>]*>([\s\S]*?)<\/a:t>|<a:br\b[^>]*\/>/g).trim();
      if (line) texts.push(line);
    }

    // Embedded images (<a:blip r:embed="rIdX">)
    const images: Array<{ dataUrl: string; alt: string }> = [];
    const seenImg = new Set<string>();
    const blipRe = /<a:blip\b[^>]*r:embed="([^"]+)"[^>]*>/g;
    let bm: RegExpExecArray | null;
    while ((bm = blipRe.exec(xml)) && images.length < 6) {
      const target = rels.get(bm[1]);
      if (!target) continue;
      const mediaPath = resolveZipTarget("ppt/slides", target);
      if (seenImg.has(mediaPath)) continue;
      seenImg.add(mediaPath);
      const dataUrl = mediaDataUrlFromZip(zip, mediaPath, 450_000);
      if (dataUrl) images.push({ dataUrl, alt: path.posix.basename(mediaPath) });
    }

    // Speaker notes if linked
    let notes = "";
    for (const target of rels.values()) {
      if (target.includes("notesSlides/")) {
        const notesXml = zip.readText(resolveZipTarget("ppt/slides", target));
        if (notesXml) {
          const noteLines: string[] = [];
          const npRe = /<a:p\b[^>]*>([\s\S]*?)<\/a:p>/g;
          let nm: RegExpExecArray | null;
          while ((nm = npRe.exec(notesXml))) {
            const t = extractInlineText(nm[1], /<a:t\b[^>]*>([\s\S]*?)<\/a:t>/g).trim();
            if (t && !/^\d+$/.test(t)) noteLines.push(t);
          }
          notes = noteLines.join("\n");
        }
        break;
      }
    }

    slides.push({
      index: i + 1,
      title: texts[0] ?? `幻灯片 ${i + 1}`,
      texts: texts.length > 1 ? texts.slice(1) : [],
      tables,
      images,
      notes,
    });
  }

  return { slideCount: slideNames.length, slides };
}
