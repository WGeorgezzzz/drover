export interface ParsedMesh {
  positions: Float32Array; // 3 * vertexCount (triangle soup or point cloud)
  normals: Float32Array | null; // 3 * vertexCount (null for pure point cloud)
  colors: Float32Array | null; // 3 * vertexCount (0..1 RGB)
  isPointCloud: boolean;
  vertexCount: number;
  triangleCount: number;
  boundsMin: [number, number, number];
  boundsMax: [number, number, number];
  center: [number, number, number];
  radius: number;
  formatLabel: string;
}

const MAX_POINTS = 350_000;
const MAX_TRIANGLES = 400_000;

function computeBounds(positions: Float32Array): {
  min: [number, number, number];
  max: [number, number, number];
  center: [number, number, number];
  radius: number;
} {
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (let i = 0; i < positions.length; i += 3) {
    const x = positions[i];
    const y = positions[i + 1];
    const z = positions[i + 2];
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) continue;
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  }
  if (!Number.isFinite(minX)) {
    return { min: [0, 0, 0], max: [0, 0, 0], center: [0, 0, 0], radius: 1 };
  }
  const cx = (minX + maxX) * 0.5;
  const cy = (minY + maxY) * 0.5;
  const cz = (minZ + maxZ) * 0.5;
  const dx = maxX - minX;
  const dy = maxY - minY;
  const dz = maxZ - minZ;
  const radius = Math.max(Math.hypot(dx, dy, dz) * 0.5, 1e-5);
  return {
    min: [minX, minY, minZ],
    max: [maxX, maxY, maxZ],
    center: [cx, cy, cz],
    radius,
  };
}

function computeFlatNormals(positions: Float32Array): Float32Array {
  const normals = new Float32Array(positions.length);
  for (let i = 0; i + 8 < positions.length; i += 9) {
    const ax = positions[i], ay = positions[i + 1], az = positions[i + 2];
    const bx = positions[i + 3], by = positions[i + 4], bz = positions[i + 5];
    const cx = positions[i + 6], cy = positions[i + 7], cz = positions[i + 8];
    const abx = bx - ax, aby = by - ay, abz = bz - az;
    const acx = cx - ax, acy = cy - ay, acz = cz - az;
    let nx = aby * acz - abz * acy;
    let ny = abz * acx - abx * acz;
    let nz = abx * acy - aby * acx;
    const len = Math.hypot(nx, ny, nz);
    if (len > 1e-12) {
      nx /= len;
      ny /= len;
      nz /= len;
    } else {
      nx = 0;
      ny = 1;
      nz = 0;
    }
    normals[i] = nx; normals[i + 1] = ny; normals[i + 2] = nz;
    normals[i + 3] = nx; normals[i + 4] = ny; normals[i + 5] = nz;
    normals[i + 6] = nx; normals[i + 7] = ny; normals[i + 8] = nz;
  }
  return normals;
}

function finalizeMesh(
  positions: Float32Array,
  normals: Float32Array | null,
  colors: Float32Array | null,
  isPointCloud: boolean,
  formatLabel: string,
): ParsedMesh {
  const vertexCount = Math.floor(positions.length / 3);
  if (vertexCount === 0) {
    throw new Error(`模型不包含可渲染的顶点 (${formatLabel})`);
  }
  const finalNormals = isPointCloud ? null : (normals ?? computeFlatNormals(positions));
  const bounds = computeBounds(positions);
  return {
    positions,
    normals: finalNormals,
    colors,
    isPointCloud,
    vertexCount,
    triangleCount: isPointCloud ? 0 : Math.floor(vertexCount / 3),
    boundsMin: bounds.min,
    boundsMax: bounds.max,
    center: bounds.center,
    radius: bounds.radius,
    formatLabel,
  };
}

function decodeUtf8(bytes: Uint8Array): string {
  // Pure JS UTF-8 decoder (works identically on Web, Electron, iOS, Android without DOM/TextDecoder)
  const chunks: string[] = [];
  let out = "";
  let i = 0;
  const len = bytes.length;
  while (i < len) {
    const b0 = bytes[i++];
    if (b0 < 0x80) {
      out += String.fromCharCode(b0);
    } else if ((b0 & 0xe0) === 0xc0 && i < len) {
      const b1 = bytes[i++];
      out += String.fromCharCode(((b0 & 0x1f) << 6) | (b1 & 0x3f));
    } else if ((b0 & 0xf0) === 0xe0 && i + 1 < len) {
      const b1 = bytes[i++];
      const b2 = bytes[i++];
      out += String.fromCharCode(((b0 & 0x0f) << 12) | ((b1 & 0x3f) << 6) | (b2 & 0x3f));
    } else if ((b0 & 0xf8) === 0xf0 && i + 2 < len) {
      const b1 = bytes[i++];
      const b2 = bytes[i++];
      const b3 = bytes[i++];
      const cp = ((b0 & 0x07) << 18) | ((b1 & 0x3f) << 12) | ((b2 & 0x3f) << 6) | (b3 & 0x3f);
      const u = cp - 0x10000;
      out += String.fromCharCode(0xd800 + (u >> 10), 0xdc00 + (u & 0x3ff));
    } else {
      out += "\ufffd";
    }
    if (out.length >= 16384) {
      chunks.push(out);
      out = "";
    }
  }
  if (out) chunks.push(out);
  return chunks.length === 1 ? chunks[0] : chunks.join("");
}

function findAsciiSequenceEnd(bytes: Uint8Array, seq: string, limit: number): number {
  const max = Math.min(bytes.length, limit);
  const pat = Array.from(seq, (ch) => ch.charCodeAt(0));
  for (let i = 0; i <= max - pat.length; i++) {
    let ok = true;
    for (let j = 0; j < pat.length; j++) {
      if (bytes[i + j] !== pat[j]) {
        ok = false;
        break;
      }
    }
    if (ok) return i + pat.length;
  }
  return -1;
}

// ---------------- STL (Binary & ASCII) ----------------

function parseSTL(bytes: Uint8Array): ParsedMesh {
  if (bytes.byteLength >= 84) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const triCount = view.getUint32(80, true);
    const expectedLen = 84 + triCount * 50;
    if (triCount > 0 && (expectedLen === bytes.byteLength || expectedLen <= bytes.byteLength + 4)) {
      const count = Math.min(triCount, MAX_TRIANGLES);
      const stride = triCount > MAX_TRIANGLES ? triCount / count : 1;
      const positions = new Float32Array(count * 9);
      const normals = new Float32Array(count * 9);
      for (let i = 0; i < count; i++) {
        const triIdx = Math.min(triCount - 1, Math.floor(i * stride));
        const off = 84 + triIdx * 50;
        const nx = view.getFloat32(off, true);
        const ny = view.getFloat32(off + 4, true);
        const nz = view.getFloat32(off + 8, true);
        const base = i * 9;
        for (let v = 0; v < 3; v++) {
          const vOff = off + 12 + v * 12;
          positions[base + v * 3] = view.getFloat32(vOff, true);
          positions[base + v * 3 + 1] = view.getFloat32(vOff + 4, true);
          positions[base + v * 3 + 2] = view.getFloat32(vOff + 8, true);
          normals[base + v * 3] = nx;
          normals[base + v * 3 + 1] = ny;
          normals[base + v * 3 + 2] = nz;
        }
      }
      // If binary STL header has zero normals, recompute flat normals
      let hasZeroNormal = true;
      for (let i = 0; i < Math.min(normals.length, 90); i++) {
        if (Math.abs(normals[i]) > 1e-6) {
          hasZeroNormal = false;
          break;
        }
      }
      return finalizeMesh(positions, hasZeroNormal ? null : normals, null, false, "STL Binary");
    }
  }

  // ASCII STL
  const text = decodeUtf8(bytes);
  const posList: number[] = [];
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (line.startsWith("vertex ")) {
      const parts = line.split(/\s+/);
      if (parts.length >= 4) {
        posList.push(Number(parts[1]), Number(parts[2]), Number(parts[3]));
        if (posList.length >= MAX_TRIANGLES * 9) break;
      }
    }
  }
  const usable = posList.length - (posList.length % 9);
  return finalizeMesh(new Float32Array(posList.slice(0, usable)), null, null, false, "STL ASCII");
}

// ---------------- OBJ ----------------

function parseOBJ(bytes: Uint8Array): ParsedMesh {
  const text = decodeUtf8(bytes);
  const verts: number[] = [];
  const vColors: number[] = [];
  let hasVertexColor = false;
  const vNormals: number[] = [];
  const outPos: number[] = [];
  const outNorm: number[] = [];
  const outCol: number[] = [];
  let anyNorm = false;

  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (!line || line.charCodeAt(0) === 35) continue; // #
    if (line.startsWith("v ")) {
      const p = line.split(/\s+/);
      if (p.length >= 4) {
        verts.push(Number(p[1]), Number(p[2]), Number(p[3]));
        if (p.length >= 7) {
          hasVertexColor = true;
          let r = Number(p[4]), g = Number(p[5]), b = Number(p[6]);
          if (r > 1 || g > 1 || b > 1) {
            r /= 255; g /= 255; b /= 255;
          }
          vColors.push(r, g, b);
        } else {
          vColors.push(0.75, 0.78, 0.84);
        }
      }
    } else if (line.startsWith("vn ")) {
      const p = line.split(/\s+/);
      if (p.length >= 4) {
        vNormals.push(Number(p[1]), Number(p[2]), Number(p[3]));
      }
    } else if (line.startsWith("f ")) {
      const p = line.split(/\s+/).slice(1);
      if (p.length < 3) continue;
      const vTotal = verts.length / 3;
      const vnTotal = vNormals.length / 3;
      const idxList: Array<{ vi: number; ni: number }> = [];
      for (const tok of p) {
        const segs = tok.split("/");
        let vi = parseInt(segs[0], 10);
        if (!Number.isFinite(vi)) continue;
        vi = vi < 0 ? vTotal + vi : vi - 1;
        let ni = -1;
        if (segs.length >= 3 && segs[2]) {
          ni = parseInt(segs[2], 10);
          ni = Number.isFinite(ni) ? (ni < 0 ? vnTotal + ni : ni - 1) : -1;
        }
        if (vi >= 0 && vi < vTotal) idxList.push({ vi, ni });
      }
      for (let t = 1; t + 1 < idxList.length; t++) {
        if (outPos.length >= MAX_TRIANGLES * 9) break;
        const tri = [idxList[0], idxList[t], idxList[t + 1]];
        for (const item of tri) {
          outPos.push(verts[item.vi * 3], verts[item.vi * 3 + 1], verts[item.vi * 3 + 2]);
          if (hasVertexColor) {
            outCol.push(vColors[item.vi * 3], vColors[item.vi * 3 + 1], vColors[item.vi * 3 + 2]);
          }
          if (item.ni >= 0 && item.ni < vnTotal) {
            anyNorm = true;
            outNorm.push(vNormals[item.ni * 3], vNormals[item.ni * 3 + 1], vNormals[item.ni * 3 + 2]);
          } else {
            outNorm.push(0, 0, 0);
          }
        }
      }
    }
  }

  if (outPos.length === 0 && verts.length > 0) {
    // Point cloud OBJ (vertices without faces)
    return finalizeMesh(
      new Float32Array(verts),
      null,
      hasVertexColor ? new Float32Array(vColors) : null,
      true,
      "OBJ Point Cloud",
    );
  }

  return finalizeMesh(
    new Float32Array(outPos),
    anyNorm ? new Float32Array(outNorm) : null,
    hasVertexColor ? new Float32Array(outCol) : null,
    false,
    "OBJ Mesh",
  );
}

// ---------------- PLY (ASCII & Binary, Mesh & Point Cloud) ----------------

interface PlyProp {
  name: string;
  type: string;
  isList: boolean;
  countType?: string;
}

interface PlyElement {
  name: string;
  count: number;
  props: PlyProp[];
}

function plyTypeSize(t: string): number {
  switch (t) {
    case "char": case "uchar": case "int8": case "uint8": return 1;
    case "short": case "ushort": case "int16": case "uint16": return 2;
    case "int": case "uint": case "float": case "int32": case "uint32": case "float32": return 4;
    case "double": case "float64": return 8;
    default: return 4;
  }
}

function readPlyScalar(view: DataView, offset: number, type: string, le: boolean): number {
  switch (type) {
    case "char": case "int8": return view.getInt8(offset);
    case "uchar": case "uint8": return view.getUint8(offset);
    case "short": case "int16": return view.getInt16(offset, le);
    case "ushort": case "uint16": return view.getUint16(offset, le);
    case "int": case "int32": return view.getInt32(offset, le);
    case "uint": case "uint32": return view.getUint32(offset, le);
    case "float": case "float32": return view.getFloat32(offset, le);
    case "double": case "float64": return view.getFloat64(offset, le);
    default: return 0;
  }
}

function parsePLY(bytes: Uint8Array): ParsedMesh {
  // Locate "end_header\n" or "end_header\r\n" directly on raw bytes
  const probeLen = Math.min(bytes.byteLength, 32768);
  let bodyOffset = findAsciiSequenceEnd(bytes, "end_header\r\n", probeLen);
  if (bodyOffset < 0) bodyOffset = findAsciiSequenceEnd(bytes, "end_header\n", probeLen);
  if (bodyOffset < 0) throw new Error("无效的 PLY 文件头");
  const headerText = decodeUtf8(bytes.subarray(0, bodyOffset));

  let format: "ascii" | "binary_le" | "binary_be" = "ascii";
  const elements: PlyElement[] = [];
  let curEl: PlyElement | null = null;

  for (const rawLine of headerText.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("comment") || line === "ply") continue;
    const p = line.split(/\s+/);
    if (p[0] === "format") {
      if (p[1] === "binary_little_endian") format = "binary_le";
      else if (p[1] === "binary_big_endian") format = "binary_be";
      else format = "ascii";
    } else if (p[0] === "element" && p.length >= 3) {
      curEl = { name: p[1], count: parseInt(p[2], 10) || 0, props: [] };
      elements.push(curEl);
    } else if (p[0] === "property" && curEl) {
      if (p[1] === "list" && p.length >= 5) {
        curEl.props.push({ name: p[4], type: p[3], isList: true, countType: p[2] });
      } else if (p.length >= 3) {
        curEl.props.push({ name: p[2], type: p[1], isList: false });
      }
    }
  }

  const vEl = elements.find((e) => e.name === "vertex");
  if (!vEl || vEl.count <= 0) throw new Error("PLY 文件缺少 vertex 数据");
  const fEl = elements.find((e) => e.name === "face");
  const hasFaces = Boolean(fEl && fEl.count > 0);

  const hasColor = vEl.props.some((p) => p.name === "red" || p.name === "r" || p.name === "f_dc_0");
  const isShColor = !vEl.props.some((p) => p.name === "red" || p.name === "r") && vEl.props.some((p) => p.name === "f_dc_0");
  const hasNorm = vEl.props.some((p) => p.name === "nx") && vEl.props.some((p) => p.name === "ny");

  const sampleStep = !hasFaces && vEl.count > MAX_POINTS ? vEl.count / MAX_POINTS : 1;
  const keptVerts = hasFaces ? vEl.count : Math.min(vEl.count, MAX_POINTS);
  const vPos = new Float32Array(keptVerts * 3);
  const vCol = hasColor ? new Float32Array(keptVerts * 3) : null;
  const vNorm = hasNorm ? new Float32Array(keptVerts * 3) : null;
  const faceIndices: number[] = [];

  const SH_C0 = 0.28209479177387814;

  if (format === "ascii") {
    const bodyText = decodeUtf8(bytes.subarray(bodyOffset));
    const lines = bodyText.split(/\r?\n/);
    let lineIdx = 0;

    for (const el of elements) {
      if (el.name === "vertex") {
        let outIdx = 0;
        let nextSample = 0;
        const propIndex = new Map<string, number>();
        el.props.forEach((pr, idx) => propIndex.set(pr.name, idx));
        const ix = propIndex.get("x") ?? 0;
        const iy = propIndex.get("y") ?? 1;
        const iz = propIndex.get("z") ?? 2;
        const ir = propIndex.get("red") ?? propIndex.get("r") ?? propIndex.get("f_dc_0");
        const ig = propIndex.get("green") ?? propIndex.get("g") ?? propIndex.get("f_dc_1");
        const ib = propIndex.get("blue") ?? propIndex.get("b") ?? propIndex.get("f_dc_2");
        const inx = propIndex.get("nx");
        const iny = propIndex.get("ny");
        const inz = propIndex.get("nz");
        const rProp = ir !== undefined ? el.props[ir] : null;
        const colorIsByte = rProp ? /char|int8|uint8/.test(rProp.type) : false;

        for (let i = 0; i < el.count && lineIdx < lines.length; i++) {
          let line = lines[lineIdx++].trim();
          while (!line && lineIdx < lines.length) line = lines[lineIdx++].trim();
          if (i < Math.floor(nextSample)) continue;
          if (outIdx >= keptVerts) continue;
          const tok = line.split(/\s+/);
          vPos[outIdx * 3] = Number(tok[ix]) || 0;
          vPos[outIdx * 3 + 1] = Number(tok[iy]) || 0;
          vPos[outIdx * 3 + 2] = Number(tok[iz]) || 0;
          if (vCol && ir !== undefined && ig !== undefined && ib !== undefined) {
            let r = Number(tok[ir]) || 0;
            let g = Number(tok[ig]) || 0;
            let b = Number(tok[ib]) || 0;
            if (isShColor) {
              r = Math.min(1, Math.max(0, 0.5 + SH_C0 * r));
              g = Math.min(1, Math.max(0, 0.5 + SH_C0 * g));
              b = Math.min(1, Math.max(0, 0.5 + SH_C0 * b));
            } else if (colorIsByte || r > 1 || g > 1 || b > 1) {
              r /= 255; g /= 255; b /= 255;
            }
            vCol[outIdx * 3] = r;
            vCol[outIdx * 3 + 1] = g;
            vCol[outIdx * 3 + 2] = b;
          }
          if (vNorm && inx !== undefined && iny !== undefined && inz !== undefined) {
            vNorm[outIdx * 3] = Number(tok[inx]) || 0;
            vNorm[outIdx * 3 + 1] = Number(tok[iny]) || 0;
            vNorm[outIdx * 3 + 2] = Number(tok[inz]) || 0;
          }
          outIdx += 1;
          nextSample += sampleStep;
        }
      } else if (el.name === "face") {
        for (let i = 0; i < el.count && lineIdx < lines.length; i++) {
          let line = lines[lineIdx++].trim();
          while (!line && lineIdx < lines.length) line = lines[lineIdx++].trim();
          const tok = line.split(/\s+/);
          const n = parseInt(tok[0], 10);
          if (!Number.isFinite(n) || n < 3) continue;
          const a = parseInt(tok[1], 10);
          for (let k = 1; k + 1 < n; k++) {
            if (faceIndices.length >= MAX_TRIANGLES * 3) break;
            faceIndices.push(a, parseInt(tok[1 + k], 10), parseInt(tok[2 + k], 10));
          }
        }
      } else {
        lineIdx += el.count;
      }
    }
  } else {
    const le = format === "binary_le";
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    let offset = bodyOffset;

    for (const el of elements) {
      if (el.name === "vertex") {
        let stride = 0;
        const propOffsets = new Map<string, { off: number; type: string }>();
        for (const pr of el.props) {
          propOffsets.set(pr.name, { off: stride, type: pr.type });
          stride += plyTypeSize(pr.type);
        }
        const px = propOffsets.get("x");
        const py = propOffsets.get("y");
        const pz = propOffsets.get("z");
        const pr = propOffsets.get("red") ?? propOffsets.get("r") ?? propOffsets.get("f_dc_0");
        const pg = propOffsets.get("green") ?? propOffsets.get("g") ?? propOffsets.get("f_dc_1");
        const pb = propOffsets.get("blue") ?? propOffsets.get("b") ?? propOffsets.get("f_dc_2");
        const pnx = propOffsets.get("nx");
        const pny = propOffsets.get("ny");
        const pnz = propOffsets.get("nz");
        const colorIsByte = pr ? /char|int8|uint8/.test(pr.type) : false;

        let outIdx = 0;
        let nextSample = 0;
        for (let i = 0; i < el.count; i++) {
          const rowOff = offset + i * stride;
          if (rowOff + stride > bytes.byteLength) break;
          if (i < Math.floor(nextSample)) continue;
          if (outIdx >= keptVerts) break;
          vPos[outIdx * 3] = px ? readPlyScalar(view, rowOff + px.off, px.type, le) : 0;
          vPos[outIdx * 3 + 1] = py ? readPlyScalar(view, rowOff + py.off, py.type, le) : 0;
          vPos[outIdx * 3 + 2] = pz ? readPlyScalar(view, rowOff + pz.off, pz.type, le) : 0;
          if (vCol && pr && pg && pb) {
            let r = readPlyScalar(view, rowOff + pr.off, pr.type, le);
            let g = readPlyScalar(view, rowOff + pg.off, pg.type, le);
            let b = readPlyScalar(view, rowOff + pb.off, pb.type, le);
            if (isShColor) {
              r = Math.min(1, Math.max(0, 0.5 + SH_C0 * r));
              g = Math.min(1, Math.max(0, 0.5 + SH_C0 * g));
              b = Math.min(1, Math.max(0, 0.5 + SH_C0 * b));
            } else if (colorIsByte) {
              r /= 255; g /= 255; b /= 255;
            }
            vCol[outIdx * 3] = r;
            vCol[outIdx * 3 + 1] = g;
            vCol[outIdx * 3 + 2] = b;
          }
          if (vNorm && pnx && pny && pnz) {
            vNorm[outIdx * 3] = readPlyScalar(view, rowOff + pnx.off, pnx.type, le);
            vNorm[outIdx * 3 + 1] = readPlyScalar(view, rowOff + pny.off, pny.type, le);
            vNorm[outIdx * 3 + 2] = readPlyScalar(view, rowOff + pnz.off, pnz.type, le);
          }
          outIdx += 1;
          nextSample += sampleStep;
        }
        offset += el.count * stride;
      } else if (el.name === "face") {
        for (let i = 0; i < el.count; i++) {
          for (const pr of el.props) {
            if (pr.isList && pr.countType) {
              if (offset + plyTypeSize(pr.countType) > bytes.byteLength) break;
              const n = readPlyScalar(view, offset, pr.countType, le);
              offset += plyTypeSize(pr.countType);
              const itemSize = plyTypeSize(pr.type);
              const isVertIdx = pr.name.includes("vertex") || pr.name.includes("index");
              if (isVertIdx && n >= 3 && offset + n * itemSize <= bytes.byteLength) {
                const a = readPlyScalar(view, offset, pr.type, le);
                for (let k = 1; k + 1 < n; k++) {
                  if (faceIndices.length >= MAX_TRIANGLES * 3) break;
                  const b = readPlyScalar(view, offset + k * itemSize, pr.type, le);
                  const c = readPlyScalar(view, offset + (k + 1) * itemSize, pr.type, le);
                  faceIndices.push(a, b, c);
                }
              }
              offset += n * itemSize;
            } else {
              offset += plyTypeSize(pr.type);
            }
          }
        }
      } else {
        for (let i = 0; i < el.count; i++) {
          for (const pr of el.props) {
            if (pr.isList && pr.countType) {
              const n = readPlyScalar(view, offset, pr.countType, le);
              offset += plyTypeSize(pr.countType) + n * plyTypeSize(pr.type);
            } else {
              offset += plyTypeSize(pr.type);
            }
          }
        }
      }
    }
  }

  if (faceIndices.length >= 3) {
    const outPos = new Float32Array(faceIndices.length * 3);
    const outCol = vCol ? new Float32Array(faceIndices.length * 3) : null;
    const outNorm = vNorm ? new Float32Array(faceIndices.length * 3) : null;
    for (let i = 0; i < faceIndices.length; i++) {
      const vi = faceIndices[i];
      if (vi < 0 || vi >= keptVerts) continue;
      outPos[i * 3] = vPos[vi * 3];
      outPos[i * 3 + 1] = vPos[vi * 3 + 1];
      outPos[i * 3 + 2] = vPos[vi * 3 + 2];
      if (outCol && vCol) {
        outCol[i * 3] = vCol[vi * 3];
        outCol[i * 3 + 1] = vCol[vi * 3 + 1];
        outCol[i * 3 + 2] = vCol[vi * 3 + 2];
      }
      if (outNorm && vNorm) {
        outNorm[i * 3] = vNorm[vi * 3];
        outNorm[i * 3 + 1] = vNorm[vi * 3 + 1];
        outNorm[i * 3 + 2] = vNorm[vi * 3 + 2];
      }
    }
    return finalizeMesh(outPos, outNorm, outCol, false, "PLY Mesh");
  }

  return finalizeMesh(vPos, null, vCol, true, isShColor ? "PLY 3DGS Point Cloud" : "PLY Point Cloud");
}

// ---------------- GLB / GLTF 2.0 ----------------

type Mat4 = Float32Array;

function mat4Identity(): Mat4 {
  const m = new Float32Array(16);
  m[0] = 1; m[5] = 1; m[10] = 1; m[15] = 1;
  return m;
}

function mat4Multiply(a: Mat4, b: Mat4): Mat4 {
  const out = new Float32Array(16);
  for (let c = 0; c < 4; c++) {
    for (let r = 0; r < 4; r++) {
      out[c * 4 + r] =
        a[0 * 4 + r] * b[c * 4 + 0] +
        a[1 * 4 + r] * b[c * 4 + 1] +
        a[2 * 4 + r] * b[c * 4 + 2] +
        a[3 * 4 + r] * b[c * 4 + 3];
    }
  }
  return out;
}

function mat4FromTRS(t?: number[], q?: number[], s?: number[]): Mat4 {
  const tx = t?.[0] ?? 0, ty = t?.[1] ?? 0, tz = t?.[2] ?? 0;
  const x = q?.[0] ?? 0, y = q?.[1] ?? 0, z = q?.[2] ?? 0, w = q?.[3] ?? 1;
  const sx = s?.[0] ?? 1, sy = s?.[1] ?? 1, sz = s?.[2] ?? 1;
  const x2 = x + x, y2 = y + y, z2 = z + z;
  const xx = x * x2, xy = x * y2, xz = x * z2;
  const yy = y * y2, yz = y * z2, zz = z * z2;
  const wx = w * x2, wy = w * y2, wz = w * z2;
  const out = new Float32Array(16);
  out[0] = (1 - (yy + zz)) * sx;
  out[1] = (xy + wz) * sx;
  out[2] = (xz - wy) * sx;
  out[3] = 0;
  out[4] = (xy - wz) * sy;
  out[5] = (1 - (xx + zz)) * sy;
  out[6] = (yz + wx) * sy;
  out[7] = 0;
  out[8] = (xz + wy) * sz;
  out[9] = (yz - wx) * sz;
  out[10] = (1 - (xx + yy)) * sz;
  out[11] = 0;
  out[12] = tx;
  out[13] = ty;
  out[14] = tz;
  out[15] = 1;
  return out;
}

const B64_LOOKUP = (() => {
  const table = new Int16Array(128).fill(-1);
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  for (let i = 0; i < chars.length; i++) table[chars.charCodeAt(i)] = i;
  return table;
})();

function decodeBase64ToBytes(b64: string): Uint8Array {
  const clean = b64.replace(/[^A-Za-z0-9+/=]/g, "");
  const pad = clean.endsWith("==") ? 2 : clean.endsWith("=") ? 1 : 0;
  const outLen = Math.max(0, ((clean.length * 3) >> 2) - pad);
  const out = new Uint8Array(outLen);
  let o = 0;
  for (let i = 0; i + 3 < clean.length; i += 4) {
    const a = B64_LOOKUP[clean.charCodeAt(i)] & 63;
    const b = B64_LOOKUP[clean.charCodeAt(i + 1)] & 63;
    const c = clean.charCodeAt(i + 2) === 61 ? 0 : B64_LOOKUP[clean.charCodeAt(i + 2)] & 63;
    const d = clean.charCodeAt(i + 3) === 61 ? 0 : B64_LOOKUP[clean.charCodeAt(i + 3)] & 63;
    const n = (a << 18) | (b << 12) | (c << 6) | d;
    if (o < outLen) out[o++] = (n >> 16) & 0xff;
    if (o < outLen) out[o++] = (n >> 8) & 0xff;
    if (o < outLen) out[o++] = n & 0xff;
  }
  return out;
}

function gltfComponentSize(componentType: number): number {
  switch (componentType) {
    case 5120: case 5121: return 1;
    case 5122: case 5123: return 2;
    case 5125: case 5126: return 4;
    default: return 4;
  }
}

function gltfTypeCount(type: string): number {
  switch (type) {
    case "SCALAR": return 1;
    case "VEC2": return 2;
    case "VEC3": return 3;
    case "VEC4": return 4;
    default: return 1;
  }
}

function readGltfComponent(view: DataView, off: number, componentType: number, normalized: boolean): number {
  switch (componentType) {
    case 5120: { const v = view.getInt8(off); return normalized ? Math.max(-1, v / 127) : v; }
    case 5121: { const v = view.getUint8(off); return normalized ? v / 255 : v; }
    case 5122: { const v = view.getInt16(off, true); return normalized ? Math.max(-1, v / 32767) : v; }
    case 5123: { const v = view.getUint16(off, true); return normalized ? v / 65535 : v; }
    case 5125: return view.getUint32(off, true);
    case 5126: return view.getFloat32(off, true);
    default: return 0;
  }
}

function readGltfAccessor(
  gltf: Record<string, any>,
  buffers: Array<Uint8Array | null>,
  accessorIdx: number,
): { data: Float32Array; count: number; comps: number } | null {
  const acc = gltf.accessors?.[accessorIdx];
  if (!acc || acc.bufferView === undefined) return null;
  const bv = gltf.bufferViews?.[acc.bufferView];
  if (!bv) return null;
  const buf = buffers[bv.buffer ?? 0];
  if (!buf) return null;
  const comps = gltfTypeCount(acc.type);
  const compSize = gltfComponentSize(acc.componentType);
  const stride = bv.byteStride ?? comps * compSize;
  const baseOff = (bv.byteOffset ?? 0) + (acc.byteOffset ?? 0);
  const view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const out = new Float32Array(acc.count * comps);
  const norm = Boolean(acc.normalized);
  for (let i = 0; i < acc.count; i++) {
    const row = baseOff + i * stride;
    if (row + comps * compSize > buf.byteLength) break;
    for (let c = 0; c < comps; c++) {
      out[i * comps + c] = readGltfComponent(view, row + c * compSize, acc.componentType, norm);
    }
  }
  return { data: out, count: acc.count, comps };
}

function parseGltfJson(gltf: Record<string, any>, binChunk: Uint8Array | null, label: string): ParsedMesh {
  const buffers: Array<Uint8Array | null> = [];
  const rawBuffers: Array<Record<string, any>> = gltf.buffers ?? [];
  for (let i = 0; i < rawBuffers.length; i++) {
    const uri = rawBuffers[i]?.uri;
    if (!uri && i === 0 && binChunk) {
      buffers.push(binChunk);
    } else if (typeof uri === "string" && uri.startsWith("data:")) {
      const comma = uri.indexOf(",");
      buffers.push(comma >= 0 ? decodeBase64ToBytes(uri.slice(comma + 1)) : null);
    } else {
      buffers.push(null);
    }
  }
  if (buffers.length === 0 && binChunk) buffers.push(binChunk);

  const outPos: number[] = [];
  const outNorm: number[] = [];
  const outCol: number[] = [];
  let anyNorm = false;
  let anyColor = false;
  let pointOnly = true;

  const emitPrimitive = (prim: Record<string, any>, worldMat: Mat4) => {
    const mode = prim.mode ?? 4; // 4 = TRIANGLES, 0 = POINTS
    if (mode !== 4 && mode !== 0) return;
    if (mode === 4) pointOnly = false;
    const posAcc = prim.attributes?.POSITION !== undefined
      ? readGltfAccessor(gltf, buffers, prim.attributes.POSITION)
      : null;
    if (!posAcc) return;
    const normAcc = prim.attributes?.NORMAL !== undefined
      ? readGltfAccessor(gltf, buffers, prim.attributes.NORMAL)
      : null;
    const colAcc = prim.attributes?.COLOR_0 !== undefined
      ? readGltfAccessor(gltf, buffers, prim.attributes.COLOR_0)
      : null;
    const mat = prim.material !== undefined ? gltf.materials?.[prim.material] : null;
    const baseFactor: number[] = mat?.pbrMetallicRoughness?.baseColorFactor ?? [0.76, 0.80, 0.86, 1];
    if (colAcc || mat?.pbrMetallicRoughness?.baseColorFactor) anyColor = true;

    const idxAcc = prim.indices !== undefined
      ? readGltfAccessor(gltf, buffers, prim.indices)
      : null;

    const indices: number[] = [];
    if (idxAcc) {
      for (let i = 0; i < idxAcc.count; i++) indices.push(idxAcc.data[i]);
    } else {
      for (let i = 0; i < posAcc.count; i++) indices.push(i);
    }

    const m = worldMat;
    const maxVerts = mode === 4 ? MAX_TRIANGLES * 3 : MAX_POINTS;
    for (let i = 0; i < indices.length; i++) {
      if (outPos.length / 3 >= maxVerts) break;
      const vi = indices[i];
      const px = posAcc.data[vi * 3], py = posAcc.data[vi * 3 + 1], pz = posAcc.data[vi * 3 + 2];
      outPos.push(
        m[0] * px + m[4] * py + m[8] * pz + m[12],
        m[1] * px + m[5] * py + m[9] * pz + m[13],
        m[2] * px + m[6] * py + m[10] * pz + m[14],
      );
      if (normAcc) {
        anyNorm = true;
        const nx = normAcc.data[vi * 3], ny = normAcc.data[vi * 3 + 1], nz = normAcc.data[vi * 3 + 2];
        const rx = m[0] * nx + m[4] * ny + m[8] * nz;
        const ry = m[1] * nx + m[5] * ny + m[9] * nz;
        const rz = m[2] * nx + m[6] * ny + m[10] * nz;
        const len = Math.hypot(rx, ry, rz) || 1;
        outNorm.push(rx / len, ry / len, rz / len);
      } else {
        outNorm.push(0, 0, 0);
      }
      if (colAcc) {
        const cOff = vi * colAcc.comps;
        outCol.push(
          colAcc.data[cOff] * baseFactor[0],
          colAcc.data[cOff + 1] * baseFactor[1],
          colAcc.data[cOff + 2] * baseFactor[2],
        );
      } else {
        outCol.push(baseFactor[0], baseFactor[1], baseFactor[2]);
      }
    }
  };

  const nodes: Array<Record<string, any>> = gltf.nodes ?? [];
  const meshes: Array<Record<string, any>> = gltf.meshes ?? [];

  const visitNode = (nodeIdx: number, parentMat: Mat4) => {
    const node = nodes[nodeIdx];
    if (!node) return;
    const localMat = Array.isArray(node.matrix) && node.matrix.length === 16
      ? new Float32Array(node.matrix)
      : mat4FromTRS(node.translation, node.rotation, node.scale);
    const worldMat = mat4Multiply(parentMat, localMat);
    if (node.mesh !== undefined && meshes[node.mesh]) {
      for (const prim of meshes[node.mesh].primitives ?? []) {
        emitPrimitive(prim, worldMat);
      }
    }
    if (Array.isArray(node.children)) {
      for (const child of node.children) visitNode(child, worldMat);
    }
  };

  const sceneIdx = gltf.scene ?? 0;
  const sceneNodes: number[] | undefined = gltf.scenes?.[sceneIdx]?.nodes;
  if (Array.isArray(sceneNodes) && sceneNodes.length > 0) {
    for (const rootIdx of sceneNodes) visitNode(rootIdx, mat4Identity());
  } else if (meshes.length > 0) {
    for (const mesh of meshes) {
      for (const prim of mesh.primitives ?? []) emitPrimitive(prim, mat4Identity());
    }
  }

  if (outPos.length === 0) {
    throw new Error("GLB/GLTF 未找到可解析的几何数据（外部 .bin 引用请改用打包后的 .glb）");
  }

  return finalizeMesh(
    new Float32Array(outPos),
    !pointOnly && anyNorm ? new Float32Array(outNorm) : null,
    anyColor ? new Float32Array(outCol) : null,
    pointOnly,
    label,
  );
}

function parseGLB(bytes: Uint8Array): ParsedMesh {
  if (bytes.byteLength < 20) throw new Error("GLB 文件过短");
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const magic = view.getUint32(0, true);
  if (magic !== 0x46546c67) throw new Error("不是有效的 GLB 文件头");
  let offset = 12;
  let gltfJson: Record<string, any> | null = null;
  let binChunk: Uint8Array | null = null;

  while (offset + 8 <= bytes.byteLength) {
    const chunkLen = view.getUint32(offset, true);
    const chunkType = view.getUint32(offset + 4, true);
    const chunkData = bytes.subarray(offset + 8, offset + 8 + chunkLen);
    if (chunkType === 0x4e4f534a) {
      gltfJson = JSON.parse(decodeUtf8(chunkData));
    } else if (chunkType === 0x004e4942) {
      binChunk = chunkData;
    }
    offset += 8 + chunkLen;
  }
  if (!gltfJson) throw new Error("GLB 缺少 JSON 数据块");
  return parseGltfJson(gltfJson, binChunk, "glTF Binary (GLB)");
}

function parseGLTF(bytes: Uint8Array): ParsedMesh {
  const gltfJson = JSON.parse(decodeUtf8(bytes));
  return parseGltfJson(gltfJson, null, "glTF JSON");
}

export function parse3DModel(bytes: Uint8Array, ext: string): ParsedMesh {
  const lower = ext.toLowerCase().replace(/^\./, "");
  switch (lower) {
    case "stl": return parseSTL(bytes);
    case "obj": return parseOBJ(bytes);
    case "ply": return parsePLY(bytes);
    case "glb": return parseGLB(bytes);
    case "gltf": return parseGLTF(bytes);
    default: throw new Error(`暂不支持的 3D 格式: .${lower}`);
  }
}
