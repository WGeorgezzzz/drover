#!/usr/bin/env node
/**
 * Convert an academic Markdown manuscript (Chinese or English) with LaTeX math,
 * Booktabs tables, and local figures into a self-contained HTML document ready
 * for Chromium Headless PDF compilation.
 */
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { Marked } from "marked";
import katex from "katex";

function parseArgs(argv) {
  const args = { input: "", output: "", title: "", figuresDir: "", layout: "single" };
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i];
    const v = argv[i + 1] ?? "";
    if (k === "--input") { args.input = v; i++; }
    else if (k === "--output") { args.output = v; i++; }
    else if (k === "--title") { args.title = v; i++; }
    else if (k === "--figures-dir") { args.figuresDir = v; i++; }
    else if (k === "--layout") { args.layout = v; i++; }
  }
  if (!args.input || !args.output) {
    console.error("Usage: node md2html.mjs --input in.md --output out.html [--title ...] [--figures-dir ...] [--layout single|two]");
    process.exit(2);
  }
  return args;
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMathSafe(tex, displayMode) {
  const clean = tex.trim();
  try {
    return katex.renderToString(clean, {
      displayMode,
      throwOnError: false,
      strict: false,
      trust: true,
      macros: {
        "\\RR": "\\mathbb{R}",
        "\\EE": "\\mathbb{E}",
        "\\bm": "\\boldsymbol",
      },
    });
  } catch {
    return displayMode
      ? `<pre class="math-fallback">${escapeHtml(clean)}</pre>`
      : `<code class="math-fallback">${escapeHtml(clean)}</code>`;
  }
}

/**
 * Protect fenced code blocks & inline code, extract LaTeX math expressions
 * before Markdown parsing so underscores/asterisks inside equations are never mangled.
 */
function protectMath(mdText) {
  const codeHolders = [];
  const mathHolders = [];

  // 1. Protect fenced code blocks (```...```)
  let s = mdText.replace(/```[\s\S]*?```/g, (m) => {
    const idx = codeHolders.length;
    codeHolders.push(m);
    return `@@CODEBLOCK_${idx}@@`;
  });

  // 2. Protect inline code (`...`)
  s = s.replace(/`[^`\n]+`/g, (m) => {
    const idx = codeHolders.length;
    codeHolders.push(m);
    return `@@CODEBLOCK_${idx}@@`;
  });

  // 3. Display math: $$...$$
  s = s.replace(/\$\$([\s\S]+?)\$\$/g, (_, expr) => {
    const idx = mathHolders.length;
    mathHolders.push({ display: true, html: `<div class="math-display">${renderMathSafe(expr, true)}</div>` });
    return `\n\n@@MATHBLOCK_${idx}@@\n\n`;
  });

  // 4. Display math: \[...\]
  s = s.replace(/\\\[([\s\S]+?)\\\]/g, (_, expr) => {
    const idx = mathHolders.length;
    mathHolders.push({ display: true, html: `<div class="math-display">${renderMathSafe(expr, true)}</div>` });
    return `\n\n@@MATHBLOCK_${idx}@@\n\n`;
  });

  // 5. Inline math: $...$ (avoid unclosed currency pairs like "$50 and $100" across prose, while keeping "$0.9339$")
  s = s.replace(/(?<!\\)\$(?!\$)(?!\s)([^\n$]+?)(?<!\s)(?<!\\)\$/g, (full, expr) => {
    const trimmed = expr.trim();
    // Skip accidental currency spans like "$50 for each ... $100" (starts with digits followed by prose words)
    if (/^\d+(?:[.,]\d+)?\s+[a-zA-Z\u4e00-\u9fff]/.test(trimmed)) return full;
    const idx = mathHolders.length;
    mathHolders.push({ display: false, html: renderMathSafe(expr, false) });
    return `@@MATHINLINE_${idx}@@`;
  });

  // 6. Inline math: \(...\)
  s = s.replace(/\\\((.+?)\\\)/g, (_, expr) => {
    const idx = mathHolders.length;
    mathHolders.push({ display: false, html: renderMathSafe(expr, false) });
    return `@@MATHINLINE_${idx}@@`;
  });

  // 7. Restore code blocks so marked parses them normally
  s = s.replace(/@@CODEBLOCK_(\d+)@@/g, (_, i) => codeHolders[Number(i)]);
  return { text: s, mathHolders };
}

function restoreMath(html, mathHolders) {
  let out = html.replace(/<p>\s*@@MATHBLOCK_(\d+)@@\s*<\/p>/g, (_, i) => mathHolders[Number(i)].html);
  out = out.replace(/@@MATHBLOCK_(\d+)@@/g, (_, i) => mathHolders[Number(i)].html);
  out = out.replace(/@@MATHINLINE_(\d+)@@/g, (_, i) => mathHolders[Number(i)].html);
  return out;
}

function resolveImageSrc(href, mdDir, figuresDir) {
  if (!href || /^(https?:|data:|file:)/i.test(href)) return href;
  const candidates = [
    path.resolve(mdDir, href),
    figuresDir ? path.resolve(figuresDir, href) : "",
    figuresDir ? path.resolve(figuresDir, path.basename(href)) : "",
    path.resolve(mdDir, "figures", path.basename(href)),
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) {
      return pathToFileURL(c).href;
    }
  }
  return href;
}

function main() {
  const args = parseArgs(process.argv);
  const inputPath = path.resolve(args.input);
  const outputPath = path.resolve(args.output);
  const mdDir = path.dirname(inputPath);
  const figuresDir = args.figuresDir ? path.resolve(args.figuresDir) : "";

  let rawMd = fs.readFileSync(inputPath, "utf-8");
  // Normalize CRLF
  rawMd = rawMd.replace(/\r\n/g, "\n");

  // Extract document title from first H1 if not explicitly supplied
  let docTitle = args.title.trim();
  if (!docTitle) {
    const m = rawMd.match(/^#\s+(.+)$/m);
    if (m) docTitle = m[1].trim();
    else docTitle = path.basename(inputPath, path.extname(inputPath));
  }

  const { text: protectedMd, mathHolders } = protectMath(rawMd);

  const marked = new Marked({ gfm: true, breaks: false });
  marked.use({
    renderer: {
      image({ href, title, text }) {
        const src = resolveImageSrc(href, mdDir, figuresDir);
        const cap = text || title || "";
        return `<figure class="paper-fig"><img src="${escapeHtml(src)}" alt="${escapeHtml(cap)}" />${
          cap ? `<figcaption>${escapeHtml(cap)}</figcaption>` : ""
        }</figure>`;
      },
    },
  });

  let bodyHtml = marked.parse(protectedMd);
  bodyHtml = restoreMath(bodyHtml, mathHolders);

  // Unwrap <p><figure>...</figure></p>
  bodyHtml = bodyHtml.replace(/<p>\s*(<figure class="paper-fig">[\s\S]*?<\/figure>)\s*<\/p>/g, "$1");

  // In two-column RSS layout, wrap wide tables (>=5 columns) together with their immediately preceding bold caption into a full-width span block so they never clip inside a narrow column, and wrap References section for compact bibliography typography.
  const isTwoCol = args.layout === "two";
  if (isTwoCol) {
    bodyHtml = bodyHtml.replace(
      /(?:<p><strong>(?:表|Table)[\s\S]*?<\/strong><\/p>\s*)?<table>([\s\S]*?)<\/table>/g,
      (match, inner) => {
        const theadMatch = inner.match(/<thead>[\s\S]*?<\/thead>/);
        const colCount = theadMatch ? (theadMatch[0].match(/<th\b/g) || []).length : 0;
        if (colCount >= 5) {
          return `<div class="table-wide">${match}</div>`;
        }
        return `<div class="table-narrow">${match}</div>`;
      }
    );
    bodyHtml = bodyHtml.replace(
      /(<h2[^>]*>(?:参考文献|References)<\/h2>[\s\S]*)$/,
      `<section class="refs-section">$1</section>`
    );
  }

  // Resolve local KaTeX CSS and local CJK fonts
  const katexCssPath = path.resolve(
    path.dirname(new URL(import.meta.url).pathname),
    "node_modules/katex/dist/katex.min.css"
  );
  const katexCssUrl = pathToFileURL(katexCssPath).href;

  const fontCandidates = [
    "/home/drover/.local/share/fonts/NotoSerifSC-Regular.otf",
    "/home/drover/.local/share/fonts/SourceHanSerifCN-Regular.otf",
    "/home/drover/.local/share/fonts/wqy-microhei.ttc",
  ];
  const wqyPath = "/home/drover/.local/share/fonts/wqy-microhei.ttc";
  const fontFaceRules = [];
  if (fs.existsSync(wqyPath)) {
    fontFaceRules.push(`
      @font-face {
        font-family: "PaperCJK";
        src: url("${pathToFileURL(wqyPath).href}");
        font-weight: normal;
        font-style: normal;
      }
    `);
  }
  const serifFont = fontCandidates.find((p) => p !== wqyPath && fs.existsSync(p));
  if (serifFont) {
    fontFaceRules.unshift(`
      @font-face {
        font-family: "PaperCJKSerif";
        src: url("${pathToFileURL(serifFont).href}");
        font-weight: normal;
        font-style: normal;
      }
    `);
  }

  const shortHeader = docTitle.length > 46 ? docTitle.slice(0, 45) + "…" : docTitle;

  const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>${escapeHtml(docTitle)}</title>
<link rel="stylesheet" href="${katexCssUrl}" />
<style>
${fontFaceRules.join("\n")}

@page {
  size: A4 portrait;
  margin: ${isTwoCol ? "14mm 13mm 15mm 13mm" : "20mm 18mm 21mm 18mm"};
  @top-center {
    content: "${escapeHtml(shortHeader)}";
    font-family: "PaperCJKSerif", "PaperCJK", "DejaVu Serif", serif;
    font-size: 8pt;
    color: #666;
    border-bottom: 0.4pt solid #ddd;
    padding-bottom: 2.5pt;
    margin-bottom: 5pt;
  }
  @bottom-center {
    content: "— " counter(page) " / " counter(pages) " —";
    font-family: "PaperCJK", "DejaVu Sans", sans-serif;
    font-size: 8pt;
    color: #555;
  }
}
@page :first {
  @top-center { content: none; border-bottom: none; }
}

* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  color: #1a1a1a;
  font-family: "PaperCJKSerif", "DejaVu Serif", "PaperCJK", "WenQuanYi Micro Hei", Georgia, serif;
  font-size: ${isTwoCol ? "8.5pt" : "10.3pt"};
  line-height: ${isTwoCol ? "1.46" : "1.66"};
  text-rendering: optimizeLegibility;
}

main.paper-body {
  ${isTwoCol ? "column-count: 2; column-gap: 6mm;" : ""}
}

h1 {
  ${isTwoCol ? "column-span: all;" : ""}
  font-family: "PaperCJKSerif", "PaperCJK", "DejaVu Serif", serif;
  font-size: ${isTwoCol ? "13.2pt" : "17.5pt"};
  line-height: 1.28;
  font-weight: 700;
  text-align: center;
  color: #111;
  margin: 0 0 ${isTwoCol ? "5pt" : "8pt"} 0;
  padding-bottom: ${isTwoCol ? "5pt" : "8pt"};
  border-bottom: 1.2pt solid #1f2937;
  break-after: avoid;
}

h1 + p > em:only-child {
  ${isTwoCol ? "column-span: all;" : ""}
  display: block;
  text-align: center;
  font-size: ${isTwoCol ? "8.4pt" : "10pt"};
  color: #4b5563;
  margin: -2pt 0 ${isTwoCol ? "7pt" : "12pt"} 0;
}

h2 {
  font-family: "PaperCJKSerif", "PaperCJK", "DejaVu Sans", sans-serif;
  font-size: ${isTwoCol ? "10.3pt" : "12.6pt"};
  font-weight: 700;
  color: #111827;
  margin: ${isTwoCol ? "9pt 0 4pt 0" : "15pt 0 6pt 0"};
  padding-bottom: 2pt;
  border-bottom: 0.5pt solid #d1d5db;
  break-after: avoid;
}

h3 {
  font-family: "PaperCJKSerif", "PaperCJK", "DejaVu Sans", sans-serif;
  font-size: ${isTwoCol ? "9.1pt" : "10.9pt"};
  font-weight: 700;
  color: #1f2937;
  margin: ${isTwoCol ? "7pt 0 2.5pt 0" : "11pt 0 4pt 0"};
  break-after: avoid;
}

h4 {
  font-size: ${isTwoCol ? "8.6pt" : "10.2pt"};
  font-weight: 700;
  color: #374151;
  margin: ${isTwoCol ? "5pt 0 2pt 0" : "8pt 0 3pt 0"};
  break-after: avoid;
}

p {
  margin: 0 0 ${isTwoCol ? "4.2pt" : "6.5pt"} 0;
  text-align: justify;
  word-break: break-word;
  overflow-wrap: anywhere;
}

hr {
  border: none;
  border-top: 0.5pt solid #e5e7eb;
  margin: ${isTwoCol ? "6pt 0" : "10pt 0"};
}

ul, ol {
  margin: ${isTwoCol ? "2.5pt 0 5pt 0" : "4pt 0 8pt 0"};
  padding-left: ${isTwoCol ? "14pt" : "18pt"};
}
li {
  margin-bottom: ${isTwoCol ? "2pt" : "3.5pt"};
  text-align: justify;
}

blockquote {
  margin: ${isTwoCol ? "5pt 0" : "8pt 0"};
  padding: ${isTwoCol ? "4pt 7pt" : "6pt 10pt"};
  border-left: 2pt solid #374151;
  background: #f8fafc;
  color: #334155;
  font-size: ${isTwoCol ? "8.1pt" : "9.6pt"};
  break-inside: avoid;
}

.table-wide {
  column-span: all;
  margin: 6pt 0 7pt 0;
  break-inside: avoid;
}
.table-narrow {
  margin: 5pt 0 6pt 0;
  break-inside: avoid;
}
.table-wide > p:first-child, .table-narrow > p:first-child {
  margin: 0 0 3pt 0;
  font-size: 7.9pt;
  text-align: left;
}

/* Academic Booktabs three-line table */
table {
  width: 100%;
  border-collapse: collapse;
  margin: ${isTwoCol ? "3pt 0 5pt 0" : "9pt 0 11pt 0"};
  font-size: ${isTwoCol ? "7.4pt" : "8.6pt"};
  line-height: ${isTwoCol ? "1.32" : "1.42"};
  border-top: 1.2pt solid #111;
  border-bottom: 1.2pt solid #111;
  break-inside: auto;
  table-layout: auto;
}
thead {
  display: table-header-group;
  border-bottom: 0.7pt solid #333;
  background: #f9fafb;
}
tr {
  break-inside: avoid;
}
th, td {
  padding: ${isTwoCol ? "2.4pt 3.5pt" : "4pt 5.5pt"};
  text-align: left;
  vertical-align: top;
  word-break: break-word;
}
th {
  font-weight: 700;
  color: #111;
}
tbody tr:nth-child(even) {
  background: #fcfcfd;
}

/* Figures */
figure.paper-fig {
  ${isTwoCol ? "column-span: all;" : ""}
  margin: ${isTwoCol ? "6pt 0 7pt 0" : "10pt 0 12pt 0"};
  text-align: center;
  break-inside: avoid;
}
figure.paper-fig img {
  max-width: ${isTwoCol ? "98%" : "96%"};
  max-height: ${isTwoCol ? "96mm" : "155mm"};
  height: auto;
  border: 0.5pt solid #e5e7eb;
  border-radius: 2pt;
}
figure.paper-fig figcaption {
  margin-top: 3pt;
  font-size: ${isTwoCol ? "7.8pt" : "8.8pt"};
  line-height: 1.35;
  color: #4b5563;
  text-align: justify;
}

/* Equations */
.math-display {
  margin: ${isTwoCol ? "4.5pt 0" : "7pt 0"};
  padding: 1pt 0;
  text-align: center;
  overflow-x: hidden;
  break-inside: avoid;
}
.katex-display {
  margin: 0.25em 0 !important;
}
.katex {
  font-size: ${isTwoCol ? "0.93em" : "1.02em"};
}

.refs-section {
  font-size: 7.4pt;
  line-height: 1.32;
}
.refs-section p {
  margin-bottom: 2pt;
  text-align: left;
}

/* Code / Algorithm blocks */
code {
  font-family: "DejaVu Sans Mono", monospace;
  font-size: 8.8pt;
  background: #f3f4f6;
  padding: 0.5pt 3pt;
  border-radius: 2pt;
}
pre {
  background: #f8fafc;
  border: 0.6pt solid #cbd5e1;
  border-radius: 3pt;
  padding: 7pt 9pt;
  font-family: "DejaVu Sans Mono", "PaperCJK", monospace;
  font-size: 8.3pt;
  line-height: 1.45;
  white-space: pre-wrap;
  word-break: break-word;
  break-inside: avoid;
  margin: 7pt 0 9pt 0;
}
pre code {
  background: transparent;
  padding: 0;
  font-size: inherit;
}

a {
  color: #1d4ed8;
  text-decoration: none;
}
</style>
</head>
<body>
<main class="paper-body">
${bodyHtml}
</main>
</body>
</html>
`;

  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  fs.writeFileSync(outputPath, html, "utf-8");
  console.log(JSON.stringify({ ok: true, title: docTitle, output: outputPath, math_count: mathHolders.length }));
}

main();
