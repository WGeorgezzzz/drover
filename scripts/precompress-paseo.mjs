#!/usr/bin/env node
// Precompress large Paseo app-dist assets with Brotli (q11) so droverd can serve
// `<file>.br` sidecars. Usage: node scripts/precompress-paseo.mjs [distDir]
// Default distDir: $DROVER_PASEO_DIST. Skips files whose .br is already newer.
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";

const dir = process.argv[2] || process.env.DROVER_PASEO_DIST;
if (!dir) {
  console.error("usage: precompress-paseo.mjs <paseo-app-dist>");
  process.exit(2);
}
const exts = new Set([".js", ".mjs", ".css", ".json", ".svg", ".html", ".wasm", ".ttf"]);
const walk = (d) =>
  fs.readdirSync(d, { withFileTypes: true }).flatMap((e) => {
    const p = path.join(d, e.name);
    return e.isDirectory() ? walk(p) : [p];
  });
let saved = 0;
for (const file of walk(dir)) {
  if (!exts.has(path.extname(file)) || file.endsWith(".br")) continue;
  const st = fs.statSync(file);
  if (st.size < 8 * 1024) continue;
  const out = file + ".br";
  if (fs.existsSync(out) && fs.statSync(out).mtimeMs >= st.mtimeMs) continue;
  const src = fs.readFileSync(file);
  const br = zlib.brotliCompressSync(src, {
    params: {
      [zlib.constants.BROTLI_PARAM_QUALITY]: 11,
      [zlib.constants.BROTLI_PARAM_SIZE_HINT]: src.length,
    },
  });
  if (br.length >= src.length * 0.9) continue;
  const tmp = out + ".tmp";
  fs.writeFileSync(tmp, br);
  fs.renameSync(tmp, out);
  saved += src.length - br.length;
  console.log(`${path.relative(dir, file)}: ${src.length} -> ${br.length}`);
}
console.log(`done, saved ${(saved / 1048576).toFixed(1)} MiB vs identity`);
