import type { PluginTheme } from "@getpaseo/plugin";
import { createElement, useCallback, useEffect, useRef, useState } from "react";
import { Linking, Platform } from "react-native";
import { formatDuration } from "../shared/media";
import type { ParsedMesh } from "./mesh-parsers";

// Minimal DOM declarations so the plugin typechecks cleanly without the DOM lib.
declare const window: {
  __DROVER_MEDIA_STREAM_BASE__?: string;
  devicePixelRatio?: number;
  location?: { hostname?: string; protocol?: string };
  sessionStorage?: { getItem(key: string): string | null };
  open(url: string, target: string, features: string): unknown;
  requestAnimationFrame(cb: () => void): number;
  cancelAnimationFrame(id: number): void;
};

declare const document: {
  createElement(tag: string): any;
  body?: { appendChild(el: any): void; removeChild(el: any): void };
};

declare const ResizeObserver: {
  new (cb: () => void): { observe(el: any): void; disconnect(): void };
};

const streamProbeCache = new Map<string, boolean>();

export function isWebPlatform(): boolean {
  return Platform.OS === "web";
}

export function isLocalBrowserHost(): boolean {
  if (Platform.OS !== "web") return false;
  try {
    const proto = (window.location?.protocol ?? "").toLowerCase();
    if (proto === "file:" || proto === "app:" || proto === "capacitor:") return true;
    const host = (window.location?.hostname ?? "").toLowerCase();
    return host === "localhost" || host === "127.0.0.1" || host === "::1" || host === "[::1]";
  } catch {
    return false;
  }
}

export function resolveDroverStreamUrl(
  absPath: string,
  opts?: { thumb?: boolean; preview?: "720p" },
): string | null {
  if (Platform.OS !== "web" || !absPath) return null;
  try {
    const base = window.__DROVER_MEDIA_STREAM_BASE__;
    if (!base) return null;
    const token = window.sessionStorage?.getItem("drover-token") ?? "";
    const parts = [`path=${encodeURIComponent(absPath)}`];
    if (opts?.thumb) parts.push("thumb=1");
    if (opts?.preview === "720p") parts.push("preview=720p");
    if (token) parts.push(`token=${encodeURIComponent(token)}`);
    return `${base}?${parts.join("&")}`;
  } catch {
    return null;
  }
}

export async function probeDroverStream(url: string): Promise<boolean> {
  if (Platform.OS !== "web") return false;
  const cached = streamProbeCache.get(url);
  if (cached !== undefined) return cached;
  try {
    const res = await fetch(url, { method: "HEAD" });
    const ok = res.ok;
    streamProbeCache.set(url, ok);
    return ok;
  } catch {
    streamProbeCache.set(url, false);
    return false;
  }
}

export async function openExternalUrl(url: string): Promise<void> {
  if (Platform.OS === "web") {
    window.open(url, "_blank", "noopener,noreferrer");
    return;
  }
  await Linking.openURL(url);
}

export function downloadUrl(url: string, fileName: string): void {
  if (Platform.OS !== "web") {
    void Linking.openURL(url);
    return;
  }
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = fileName;
    a.rel = "noopener noreferrer";
    a.style.display = "none";
    document.body?.appendChild(a);
    a.click();
    document.body?.removeChild(a);
  } catch {
    window.open(url, "_blank", "noopener,noreferrer");
  }
}

// ---------------- Shared Color Helpers ----------------

function parseHexColor(color: string): [number, number, number] {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color.trim());
  if (!m) return [0.1, 0.11, 0.12];
  const hex = m[1];
  if (hex.length === 3) {
    return [
      parseInt(hex[0] + hex[0], 16) / 255,
      parseInt(hex[1] + hex[1], 16) / 255,
      parseInt(hex[2] + hex[2], 16) / 255,
    ];
  }
  return [
    parseInt(hex.slice(0, 2), 16) / 255,
    parseInt(hex.slice(2, 4), 16) / 255,
    parseInt(hex.slice(4, 6), 16) / 255,
  ];
}

function isDarkSurface(color: string): boolean {
  const [r, g, b] = parseHexColor(color);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b < 0.45;
}

// ---------------- Video Player ----------------

export interface WebVideoViewProps {
  src: string;
  fileName: string;
  theme: PluginTheme;
  playbackRate: number;
  loop: boolean;
  initialSeek?: number;
  loadingLabel?: string;
  onMeta?: (meta: { width: number; height: number; duration: number }) => void;
  onTimeUpdate?: (currentTime: number) => void;
  onError?: () => void;
  controlRef?: {
    current: {
      stepFrame: (delta: number) => void;
      captureFrame: () => void;
      togglePlay: () => void;
    } | null;
  };
}

export function WebVideoView({
  src,
  fileName,
  theme,
  playbackRate,
  loop,
  initialSeek,
  loadingLabel,
  onMeta,
  onTimeUpdate,
  onError,
  controlRef,
}: WebVideoViewProps) {
  const videoRef = useRef<any>(null);
  const [buffering, setBuffering] = useState(true);
  const appliedSeekRef = useRef(false);

  useEffect(() => {
    setBuffering(true);
    appliedSeekRef.current = false;
  }, [src]);

  useEffect(() => {
    if (Platform.OS !== "web" || !videoRef.current) return;
    videoRef.current.playbackRate = playbackRate;
  }, [playbackRate, src]);

  useEffect(() => {
    if (Platform.OS !== "web" || !videoRef.current) return;
    videoRef.current.loop = loop;
  }, [loop, src]);

  useEffect(() => {
    if (Platform.OS !== "web" || !controlRef) return;
    controlRef.current = {
      stepFrame(delta: number) {
        const el = videoRef.current;
        if (!el) return;
        try {
          el.pause();
          const step = delta / 30;
          const next = Math.max(0, Math.min(el.duration || Infinity, (el.currentTime || 0) + step));
          el.currentTime = next;
          onTimeUpdate?.(next);
        } catch {
          // ignore
        }
      },
      togglePlay() {
        const el = videoRef.current;
        if (!el) return;
        if (el.paused) void el.play?.();
        else el.pause?.();
      },
      captureFrame() {
        const el = videoRef.current;
        if (!el || !el.videoWidth || !el.videoHeight) return;
        try {
          const canvas = document.createElement("canvas");
          canvas.width = el.videoWidth;
          canvas.height = el.videoHeight;
          const ctx = canvas.getContext("2d");
          if (!ctx) return;
          ctx.drawImage(el, 0, 0, canvas.width, canvas.height);
          const pngUrl = canvas.toDataURL("image/png");
          const stem = fileName.replace(/\.[^.]+$/, "");
          const ts = formatDuration(el.currentTime || 0).replace(/:/g, "-");
          downloadUrl(pngUrl, `${stem}_${ts}.png`);
        } catch {
          // cross-origin tainted canvas fallback ignored
        }
      },
    };
    return () => {
      controlRef.current = null;
    };
  }, [controlRef, fileName, onTimeUpdate]);

  if (Platform.OS !== "web") return null;

  return createElement(
    "div",
    {
      style: {
        flex: 1,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        backgroundColor: "#0a0c0e",
        overflow: "hidden",
        minHeight: 0,
        position: "relative",
        borderRadius: 10,
        border: `1px solid ${theme.colors.border}`,
      },
    },
    createElement("video", {
      ref: videoRef,
      key: src,
      src,
      controls: true,
      playsInline: true,
      preload: "metadata",
      loop,
      style: {
        maxWidth: "100%",
        maxHeight: "100%",
        width: "100%",
        height: "100%",
        objectFit: "contain",
        outline: "none",
      },
      onLoadedMetadata: (e: any) => {
        const el = e?.currentTarget;
        if (!el) return;
        el.playbackRate = playbackRate;
        setBuffering(false);
        if (
          !appliedSeekRef.current &&
          initialSeek &&
          initialSeek > 0.2 &&
          Number.isFinite(el.duration) &&
          initialSeek < el.duration - 0.2
        ) {
          appliedSeekRef.current = true;
          try {
            el.currentTime = initialSeek;
          } catch {
            // ignore
          }
        }
        onMeta?.({
          width: el.videoWidth || 0,
          height: el.videoHeight || 0,
          duration: Number.isFinite(el.duration) ? el.duration : 0,
        });
      },
      onLoadedData: () => setBuffering(false),
      onCanPlay: () => setBuffering(false),
      onPlaying: () => setBuffering(false),
      onWaiting: () => setBuffering(true),
      onTimeUpdate: (e: any) => {
        const el = e?.currentTarget;
        if (el) onTimeUpdate?.(el.currentTime || 0);
      },
      onError: () => {
        setBuffering(false);
        onError?.();
      },
    }),
    buffering
      ? createElement(
          "div",
          {
            style: {
              position: "absolute",
              top: 12,
              left: "50%",
              transform: "translateX(-50%)",
              padding: "6px 12px",
              borderRadius: 999,
              backgroundColor: "rgba(15, 18, 22, 0.82)",
              color: "#eef2f7",
              fontSize: 12,
              fontWeight: 500,
              border: "1px solid rgba(255,255,255,0.14)",
              pointerEvents: "none",
              whiteSpace: "nowrap",
            },
          },
          loadingLabel || "正在缓冲首帧…",
        )
      : null,
  );
}

// ---------------- Audio Player ----------------

export interface WebAudioViewProps {
  src: string;
  theme: PluginTheme;
  playbackRate: number;
  loop: boolean;
  onMeta?: (meta: { duration: number }) => void;
  onPlayStateChange?: (playing: boolean) => void;
  onError?: () => void;
}

export function WebAudioView({
  src,
  theme,
  playbackRate,
  loop,
  onMeta,
  onPlayStateChange,
  onError,
}: WebAudioViewProps) {
  const audioRef = useRef<any>(null);

  useEffect(() => {
    if (Platform.OS !== "web" || !audioRef.current) return;
    audioRef.current.playbackRate = playbackRate;
  }, [playbackRate, src]);

  useEffect(() => {
    if (Platform.OS !== "web" || !audioRef.current) return;
    audioRef.current.loop = loop;
  }, [loop, src]);

  if (Platform.OS !== "web") return null;

  return createElement(
    "div",
    {
      style: {
        width: "100%",
        maxWidth: 560,
        padding: "12px 14px",
        borderRadius: 12,
        backgroundColor: theme.colors.surface1,
        border: `1px solid ${theme.colors.border}`,
        display: "flex",
        alignItems: "center",
      },
    },
    createElement("audio", {
      ref: audioRef,
      key: src,
      src,
      controls: true,
      preload: "metadata",
      loop,
      style: { width: "100%", outline: "none" },
      onLoadedMetadata: (e: any) => {
        const el = e?.currentTarget;
        if (!el) return;
        el.playbackRate = playbackRate;
        onMeta?.({ duration: Number.isFinite(el.duration) ? el.duration : 0 });
      },
      onPlay: () => onPlayStateChange?.(true),
      onPause: () => onPlayStateChange?.(false),
      onEnded: () => onPlayStateChange?.(false),
      onError: () => onError?.(),
    }),
  );
}

// ---------------- Extra Image Viewer ----------------

export interface WebExtraImageViewProps {
  src: string;
  alt: string;
  zoom: number | "fit";
  checkerboard: boolean;
  theme: PluginTheme;
  onMeta?: (meta: { width: number; height: number }) => void;
  onError?: () => void;
}

export function WebExtraImageView({
  src,
  alt,
  zoom,
  checkerboard,
  theme,
  onMeta,
  onError,
}: WebExtraImageViewProps) {
  if (Platform.OS !== "web") return null;

  const dark = isDarkSurface(theme.colors.surface0);
  const bgStyle = checkerboard
    ? {
        backgroundImage: dark
          ? "linear-gradient(45deg, #25282c 25%, transparent 25%), linear-gradient(-45deg, #25282c 25%, transparent 25%), linear-gradient(45deg, transparent 75%, #25282c 75%), linear-gradient(-45deg, transparent 75%, #25282c 75%)"
          : "linear-gradient(45deg, #e2e5ea 25%, transparent 25%), linear-gradient(-45deg, #e2e5ea 25%, transparent 25%), linear-gradient(45deg, transparent 75%, #e2e5ea 75%), linear-gradient(-45deg, transparent 75%, #e2e5ea 75%)",
        backgroundSize: "16px 16px",
        backgroundPosition: "0 0, 0 8px, 8px -8px, -8px 0px",
        backgroundColor: dark ? "#181b1e" : "#f6f7f9",
      }
    : { backgroundColor: theme.colors.surface1 };

  return createElement(
    "div",
    {
      style: {
        flex: 1,
        minHeight: 0,
        overflow: "auto",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        borderRadius: 10,
        border: `1px solid ${theme.colors.border}`,
        padding: 16,
        ...bgStyle,
      },
    },
    createElement("img", {
      src,
      alt,
      style:
        zoom === "fit"
          ? { maxWidth: "100%", maxHeight: "100%", objectFit: "contain", display: "block" }
          : {
              width: `${Math.round(zoom * 100)}%`,
              maxWidth: "none",
              height: "auto",
              display: "block",
            },
      onLoad: (e: any) => {
        const img = e?.currentTarget;
        if (img) onMeta?.({ width: img.naturalWidth || 0, height: img.naturalHeight || 0 });
      },
      onError: () => onError?.(),
    }),
  );
}

// ---------------- Gallery Thumbnail ----------------

export interface WebGalleryThumbProps {
  kind: "image" | "video" | "audio" | "pdf" | "document" | "table" | "html" | "model3d";
  src: string | null;
  hoverVideoSrc?: string | null;
  alt: string;
  theme: PluginTheme;
  onImageError?: () => void;
}

export function WebGalleryThumb({
  kind,
  src,
  hoverVideoSrc,
  alt,
  theme,
  onImageError,
}: WebGalleryThumbProps) {
  const [hoverPlay, setHoverPlay] = useState(false);
  const [imgFailed, setImgFailed] = useState(false);
  const [videoFailed, setVideoFailed] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    setImgFailed(false);
  }, [src]);

  useEffect(() => {
    setVideoFailed(false);
    setHoverPlay(false);
  }, [hoverVideoSrc]);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  if (Platform.OS !== "web") return null;

  if (kind === "image") {
    if (!src || imgFailed) return null;
    return createElement("img", {
      src,
      alt,
      loading: "lazy",
      decoding: "async",
      style: {
        width: "100%",
        height: "100%",
        objectFit: "cover",
        display: "block",
        backgroundColor: theme.colors.surface2,
      },
      onError: () => {
        setImgFailed(true);
        onImageError?.();
      },
    });
  }

  if (kind === "video") {
    const showPoster = Boolean(src && !imgFailed);
    const showHoverVideo = Boolean(hoverPlay && hoverVideoSrc && !videoFailed);
    if (!showPoster && !hoverVideoSrc) return null;

    return createElement(
      "div",
      {
        style: {
          width: "100%",
          height: "100%",
          position: "relative",
          backgroundColor: showPoster ? "#0c0e11" : "transparent",
          overflow: "hidden",
        },
        onMouseEnter: () => {
          if (!hoverVideoSrc || videoFailed) return;
          if (timerRef.current) clearTimeout(timerRef.current);
          timerRef.current = setTimeout(() => setHoverPlay(true), 350);
        },
        onMouseLeave: () => {
          if (timerRef.current) {
            clearTimeout(timerRef.current);
            timerRef.current = null;
          }
          setHoverPlay(false);
        },
      },
      showPoster
        ? createElement("img", {
            src,
            alt,
            loading: "lazy",
            decoding: "async",
            style: {
              width: "100%",
              height: "100%",
              objectFit: "cover",
              display: "block",
            },
            onError: () => {
              setImgFailed(true);
              onImageError?.();
            },
          })
        : null,
      showHoverVideo
        ? createElement("video", {
            src: hoverVideoSrc,
            autoPlay: true,
            muted: true,
            loop: true,
            playsInline: true,
            preload: "metadata",
            style: {
              position: "absolute",
              inset: 0,
              width: "100%",
              height: "100%",
              objectFit: "cover",
              display: "block",
              backgroundColor: "#0c0e11",
            },
            onError: () => {
              setVideoFailed(true);
              setHoverPlay(false);
            },
          })
        : null,
      showPoster && !showHoverVideo
        ? createElement(
            "div",
            {
              style: {
                position: "absolute",
                left: 8,
                bottom: 8,
                width: 24,
                height: 24,
                borderRadius: 999,
                backgroundColor: "rgba(10, 12, 16, 0.72)",
                color: "#ffffff",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                fontSize: 10,
                pointerEvents: "none",
                border: "1px solid rgba(255,255,255,0.22)",
              },
            },
            "▶",
          )
        : null,
    );
  }

  return null;
}

// ---------------- Self-Contained WebGL 3D Viewer ----------------

export type RenderMode3D = "solid" | "wireframe" | "points";

export interface Web3DViewProps {
  mesh: ParsedMesh;
  mode: RenderMode3D;
  showGrid: boolean;
  theme: PluginTheme;
  cameraActionRef?: {
    current: {
      setView: (preset: "iso" | "front" | "top" | "side") => void;
    } | null;
  };
}

function mat4Perspective(fovRad: number, aspect: number, near: number, far: number): Float32Array {
  const f = 1.0 / Math.tan(fovRad / 2);
  const nf = 1 / (near - far);
  const out = new Float32Array(16);
  out[0] = f / aspect;
  out[5] = f;
  out[10] = (far + near) * nf;
  out[11] = -1;
  out[14] = 2 * far * near * nf;
  return out;
}

function mat4LookAt(
  eye: [number, number, number],
  target: [number, number, number],
  up: [number, number, number],
): Float32Array {
  let zx = eye[0] - target[0];
  let zy = eye[1] - target[1];
  let zz = eye[2] - target[2];
  let len = Math.hypot(zx, zy, zz) || 1;
  zx /= len; zy /= len; zz /= len;

  let xx = up[1] * zz - up[2] * zy;
  let xy = up[2] * zx - up[0] * zz;
  let xz = up[0] * zy - up[1] * zx;
  len = Math.hypot(xx, xy, xz) || 1;
  xx /= len; xy /= len; xz /= len;

  const yx = zy * xz - zz * xy;
  const yy = zz * xx - zx * xz;
  const yz = zx * xy - zy * xx;

  const out = new Float32Array(16);
  out[0] = xx; out[1] = yx; out[2] = zx; out[3] = 0;
  out[4] = xy; out[5] = yy; out[6] = zy; out[7] = 0;
  out[8] = xz; out[9] = yz; out[10] = zz; out[11] = 0;
  out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
  out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
  out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
  out[15] = 1;
  return out;
}

function mat4Mul(a: Float32Array, b: Float32Array): Float32Array {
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

function buildWireframePositions(triPos: Float32Array): Float32Array {
  const triCount = Math.floor(triPos.length / 9);
  const maxWireTris = Math.min(triCount, 120_000);
  const out = new Float32Array(maxWireTris * 18);
  for (let i = 0; i < maxWireTris; i++) {
    const s = i * 9;
    const d = i * 18;
    // a-b
    out[d] = triPos[s]; out[d + 1] = triPos[s + 1]; out[d + 2] = triPos[s + 2];
    out[d + 3] = triPos[s + 3]; out[d + 4] = triPos[s + 4]; out[d + 5] = triPos[s + 5];
    // b-c
    out[d + 6] = triPos[s + 3]; out[d + 7] = triPos[s + 4]; out[d + 8] = triPos[s + 5];
    out[d + 9] = triPos[s + 6]; out[d + 10] = triPos[s + 7]; out[d + 11] = triPos[s + 8];
    // c-a
    out[d + 12] = triPos[s + 6]; out[d + 13] = triPos[s + 7]; out[d + 14] = triPos[s + 8];
    out[d + 15] = triPos[s]; out[d + 16] = triPos[s + 1]; out[d + 17] = triPos[s + 2];
  }
  return out;
}

function buildGridGeometry(yLevel: number): { pos: Float32Array; col: Float32Array; count: number } {
  const half = 1.6;
  const steps = 16;
  const pos: number[] = [];
  const col: number[] = [];
  const pushLine = (
    x1: number, y1: number, z1: number,
    x2: number, y2: number, z2: number,
    r: number, g: number, b: number,
  ) => {
    pos.push(x1, y1, z1, x2, y2, z2);
    col.push(r, g, b, r, g, b);
  };
  for (let i = -steps; i <= steps; i++) {
    const t = (i / steps) * half;
    const major = i % 4 === 0;
    const c = major ? 0.42 : 0.28;
    if (i !== 0) {
      pushLine(t, yLevel, -half, t, yLevel, half, c, c, c);
      pushLine(-half, yLevel, t, half, yLevel, t, c, c, c);
    }
  }
  // X (red), Y (green), Z (blue) axes
  pushLine(0, yLevel, 0, half * 0.8, yLevel, 0, 0.9, 0.32, 0.32);
  pushLine(0, yLevel, 0, 0, yLevel + half * 0.55, 0, 0.3, 0.82, 0.42);
  pushLine(0, yLevel, 0, 0, yLevel, half * 0.8, 0.34, 0.58, 0.96);
  return { pos: new Float32Array(pos), col: new Float32Array(col), count: pos.length / 3 };
}

export function Web3DView({ mesh, mode, showGrid, theme, cameraActionRef }: Web3DViewProps) {
  const containerRef = useRef<any>(null);
  const canvasRef = useRef<any>(null);
  const [webglError, setWebglError] = useState<string | null>(null);

  const stateRef = useRef({
    yaw: 0.72,
    pitch: 0.44,
    distance: 2.8,
    panX: 0,
    panY: 0,
    dragging: false,
    panning: false,
    lastX: 0,
    lastY: 0,
    mode,
    showGrid,
    dark: isDarkSurface(theme.colors.surface0),
    render: () => {},
  });

  stateRef.current.mode = mode;
  stateRef.current.showGrid = showGrid;
  stateRef.current.dark = isDarkSurface(theme.colors.surface0);

  const requestDraw = useCallback(() => {
    stateRef.current.render();
  }, []);

  useEffect(() => {
    requestDraw();
  }, [mode, showGrid, theme.colors.surface0, requestDraw]);

  useEffect(() => {
    if (Platform.OS !== "web" || !cameraActionRef) return;
    cameraActionRef.current = {
      setView(preset) {
        const s = stateRef.current;
        s.panX = 0;
        s.panY = 0;
        s.distance = 2.8;
        if (preset === "iso") {
          s.yaw = 0.72; s.pitch = 0.44;
        } else if (preset === "front") {
          s.yaw = 0; s.pitch = 0.02;
        } else if (preset === "top") {
          s.yaw = 0; s.pitch = 1.52;
        } else if (preset === "side") {
          s.yaw = Math.PI / 2; s.pitch = 0.02;
        }
        s.render();
      },
    };
    return () => {
      cameraActionRef.current = null;
    };
  }, [cameraActionRef]);

  useEffect(() => {
    if (Platform.OS !== "web") return;
    const canvas = canvasRef.current;
    const container = containerRef.current;
    if (!canvas || !container) return;

    const gl = canvas.getContext("webgl", { antialias: true, alpha: false });
    if (!gl) {
      setWebglError("当前浏览器环境不支持 WebGL 渲染");
      return;
    }
    setWebglError(null);

    const compileShader = (type: number, src: string) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        const err = gl.getShaderInfoLog(sh) || "shader compile error";
        gl.deleteShader(sh);
        throw new Error(err);
      }
      return sh;
    };

    const createProgram = (vs: string, fs: string) => {
      const p = gl.createProgram();
      const vsh = compileShader(gl.VERTEX_SHADER, vs);
      const fsh = compileShader(gl.FRAGMENT_SHADER, fs);
      gl.attachShader(p, vsh);
      gl.attachShader(p, fsh);
      gl.linkProgram(p);
      gl.deleteShader(vsh);
      gl.deleteShader(fsh);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
        throw new Error(gl.getProgramInfoLog(p) || "program link error");
      }
      return p;
    };

    const meshProgram = createProgram(
      `attribute vec3 aPos;
       attribute vec3 aNorm;
       attribute vec3 aCol;
       uniform mat4 uMvp;
       uniform float uPointSize;
       varying vec3 vNorm;
       varying vec3 vCol;
       void main() {
         vNorm = aNorm;
         vCol = aCol;
         gl_Position = uMvp * vec4(aPos, 1.0);
         gl_PointSize = uPointSize;
       }`,
      `precision mediump float;
       uniform int uLit;
       uniform vec3 uOverrideColor;
       uniform float uUseOverride;
       varying vec3 vNorm;
       varying vec3 vCol;
       void main() {
         vec3 base = mix(vCol, uOverrideColor, uUseOverride);
         if (uLit == 0) {
           gl_FragColor = vec4(base, 1.0);
           return;
         }
         vec3 n = normalize(vNorm);
         vec3 l1 = normalize(vec3(0.6, 0.85, 0.65));
         vec3 l2 = normalize(vec3(-0.7, 0.35, -0.5));
         vec3 l3 = normalize(vec3(0.0, -0.8, 0.4));
         float d1 = abs(dot(n, l1));
         float d2 = abs(dot(n, l2));
         float d3 = abs(dot(n, l3));
         float light = 0.26 + 0.56 * d1 + 0.24 * d2 + 0.10 * d3;
         gl_FragColor = vec4(clamp(base * light, 0.0, 1.0), 1.0);
       }`,
    );

    const lineProgram = createProgram(
      `attribute vec3 aPos;
       attribute vec3 aCol;
       uniform mat4 uMvp;
       varying vec3 vCol;
       void main() {
         vCol = aCol;
         gl_Position = uMvp * vec4(aPos, 1.0);
       }`,
      `precision mediump float;
       varying vec3 vCol;
       void main() { gl_FragColor = vec4(vCol, 1.0); }`,
    );

    // Normalize mesh into unit sphere centered at origin
    const scale = 1.0 / mesh.radius;
    const [cx, cy, cz] = mesh.center;
    const normPos = new Float32Array(mesh.positions.length);
    for (let i = 0; i < mesh.positions.length; i += 3) {
      normPos[i] = (mesh.positions[i] - cx) * scale;
      normPos[i + 1] = (mesh.positions[i + 1] - cy) * scale;
      normPos[i + 2] = (mesh.positions[i + 2] - cz) * scale;
    }

    const defaultColors = new Float32Array(mesh.vertexCount * 3);
    if (mesh.colors && mesh.colors.length === mesh.vertexCount * 3) {
      defaultColors.set(mesh.colors);
    } else {
      for (let i = 0; i < defaultColors.length; i += 3) {
        defaultColors[i] = 0.68;
        defaultColors[i + 1] = 0.77;
        defaultColors[i + 2] = 0.88;
      }
    }

    const defaultNormals = mesh.normals ?? new Float32Array(mesh.vertexCount * 3);

    const posBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
    gl.bufferData(gl.ARRAY_BUFFER, normPos, gl.STATIC_DRAW);

    const normBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, normBuf);
    gl.bufferData(gl.ARRAY_BUFFER, defaultNormals, gl.STATIC_DRAW);

    const colBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, colBuf);
    gl.bufferData(gl.ARRAY_BUFFER, defaultColors, gl.STATIC_DRAW);

    let wireBuf: any = null;
    let wireCount = 0;
    if (!mesh.isPointCloud) {
      const wirePos = buildWireframePositions(normPos);
      wireCount = wirePos.length / 3;
      wireBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, wireBuf);
      gl.bufferData(gl.ARRAY_BUFFER, wirePos, gl.STATIC_DRAW);
    }

    const minYNorm = (mesh.boundsMin[1] - cy) * scale;
    const gridGeo = buildGridGeometry(minYNorm - 0.01);
    const gridPosBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, gridPosBuf);
    gl.bufferData(gl.ARRAY_BUFFER, gridGeo.pos, gl.STATIC_DRAW);

    const gridColBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, gridColBuf);
    gl.bufferData(gl.ARRAY_BUFFER, gridGeo.col, gl.STATIC_DRAW);

    const mLoc = {
      aPos: gl.getAttribLocation(meshProgram, "aPos"),
      aNorm: gl.getAttribLocation(meshProgram, "aNorm"),
      aCol: gl.getAttribLocation(meshProgram, "aCol"),
      uMvp: gl.getUniformLocation(meshProgram, "uMvp"),
      uPointSize: gl.getUniformLocation(meshProgram, "uPointSize"),
      uLit: gl.getUniformLocation(meshProgram, "uLit"),
      uOverrideColor: gl.getUniformLocation(meshProgram, "uOverrideColor"),
      uUseOverride: gl.getUniformLocation(meshProgram, "uUseOverride"),
    };

    const lLoc = {
      aPos: gl.getAttribLocation(lineProgram, "aPos"),
      aCol: gl.getAttribLocation(lineProgram, "aCol"),
      uMvp: gl.getUniformLocation(lineProgram, "uMvp"),
    };

    let rafId = 0;
    const drawNow = () => {
      rafId = 0;
      const rect = container.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(1, Math.floor(rect.width * dpr));
      const h = Math.max(1, Math.floor(rect.height * dpr));
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }

      gl.viewport(0, 0, w, h);
      const s = stateRef.current;
      if (s.dark) {
        gl.clearColor(0.085, 0.095, 0.11, 1);
      } else {
        gl.clearColor(0.945, 0.955, 0.97, 1);
      }
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);

      const cp = Math.cos(s.pitch);
      const eye: [number, number, number] = [
        s.panX + s.distance * cp * Math.sin(s.yaw),
        s.panY + s.distance * Math.sin(s.pitch),
        s.distance * cp * Math.cos(s.yaw),
      ];
      const target: [number, number, number] = [s.panX, s.panY, 0];
      const proj = mat4Perspective((42 * Math.PI) / 180, w / Math.max(1, h), 0.02, 100);
      const view = mat4LookAt(eye, target, [0, 1, 0]);
      const mvp = mat4Mul(proj, view);

      if (s.showGrid) {
        gl.useProgram(lineProgram);
        gl.uniformMatrix4fv(lLoc.uMvp, false, mvp);
        gl.bindBuffer(gl.ARRAY_BUFFER, gridPosBuf);
        gl.enableVertexAttribArray(lLoc.aPos);
        gl.vertexAttribPointer(lLoc.aPos, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, gridColBuf);
        gl.enableVertexAttribArray(lLoc.aCol);
        gl.vertexAttribPointer(lLoc.aCol, 3, gl.FLOAT, false, 0, 0);
        gl.drawArrays(gl.LINES, 0, gridGeo.count);
      }

      gl.useProgram(meshProgram);
      gl.uniformMatrix4fv(mLoc.uMvp, false, mvp);

      const effectiveMode: RenderMode3D = mesh.isPointCloud ? "points" : s.mode;

      if (effectiveMode === "wireframe" && wireBuf && wireCount > 0) {
        gl.uniform1f(mLoc.uPointSize, 2.0);
        gl.uniform1i(mLoc.uLit, 0);
        gl.uniform1f(mLoc.uUseOverride, 1.0);
        if (s.dark) {
          gl.uniform3f(mLoc.uOverrideColor, 0.45, 0.78, 0.98);
        } else {
          gl.uniform3f(mLoc.uOverrideColor, 0.16, 0.38, 0.68);
        }
        gl.bindBuffer(gl.ARRAY_BUFFER, wireBuf);
        gl.enableVertexAttribArray(mLoc.aPos);
        gl.vertexAttribPointer(mLoc.aPos, 3, gl.FLOAT, false, 0, 0);
        gl.disableVertexAttribArray(mLoc.aNorm);
        gl.disableVertexAttribArray(mLoc.aCol);
        gl.drawArrays(gl.LINES, 0, wireCount);
      } else {
        gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
        gl.enableVertexAttribArray(mLoc.aPos);
        gl.vertexAttribPointer(mLoc.aPos, 3, gl.FLOAT, false, 0, 0);

        gl.bindBuffer(gl.ARRAY_BUFFER, normBuf);
        gl.enableVertexAttribArray(mLoc.aNorm);
        gl.vertexAttribPointer(mLoc.aNorm, 3, gl.FLOAT, false, 0, 0);

        gl.bindBuffer(gl.ARRAY_BUFFER, colBuf);
        gl.enableVertexAttribArray(mLoc.aCol);
        gl.vertexAttribPointer(mLoc.aCol, 3, gl.FLOAT, false, 0, 0);

        gl.uniform1f(mLoc.uUseOverride, 0.0);
        gl.uniform3f(mLoc.uOverrideColor, 0.7, 0.78, 0.88);
        if (effectiveMode === "points") {
          gl.uniform1i(mLoc.uLit, 0);
          gl.uniform1f(mLoc.uPointSize, Math.max(2.0, dpr * 2.2));
          gl.drawArrays(gl.POINTS, 0, mesh.vertexCount);
        } else {
          gl.uniform1i(mLoc.uLit, 1);
          gl.uniform1f(mLoc.uPointSize, 2.0);
          gl.drawArrays(gl.TRIANGLES, 0, mesh.vertexCount);
        }
      }
    };

    const scheduleDraw = () => {
      if (!rafId) rafId = window.requestAnimationFrame(drawNow);
    };
    stateRef.current.render = scheduleDraw;

    const ro = new ResizeObserver(scheduleDraw);
    ro.observe(container);
    scheduleDraw();

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      ro.disconnect();
      gl.deleteBuffer(posBuf);
      gl.deleteBuffer(normBuf);
      gl.deleteBuffer(colBuf);
      if (wireBuf) gl.deleteBuffer(wireBuf);
      gl.deleteBuffer(gridPosBuf);
      gl.deleteBuffer(gridColBuf);
      gl.deleteProgram(meshProgram);
      gl.deleteProgram(lineProgram);
    };
  }, [mesh]);

  if (Platform.OS !== "web") return null;

  if (webglError) {
    return createElement(
      "div",
      {
        style: {
          flex: 1,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: theme.colors.foregroundMuted,
        },
      },
      webglError,
    );
  }

  return createElement(
    "div",
    {
      ref: containerRef,
      style: {
        flex: 1,
        minHeight: 0,
        position: "relative",
        borderRadius: 10,
        overflow: "hidden",
        border: `1px solid ${theme.colors.border}`,
        cursor: "grab",
        userSelect: "none",
      },
      onContextMenu: (e: any) => e.preventDefault(),
      onMouseDown: (e: any) => {
        const s = stateRef.current;
        s.dragging = true;
        s.panning = e.button === 2 || Boolean(e.shiftKey);
        s.lastX = e.clientX;
        s.lastY = e.clientY;
      },
      onMouseMove: (e: any) => {
        const s = stateRef.current;
        if (!s.dragging) return;
        const dx = e.clientX - s.lastX;
        const dy = e.clientY - s.lastY;
        s.lastX = e.clientX;
        s.lastY = e.clientY;
        if (s.panning) {
          const factor = s.distance * 0.0022;
          s.panX -= dx * factor;
          s.panY += dy * factor;
        } else {
          s.yaw -= dx * 0.008;
          s.pitch = Math.max(-1.52, Math.min(1.52, s.pitch + dy * 0.008));
        }
        s.render();
      },
      onMouseUp: () => {
        stateRef.current.dragging = false;
      },
      onMouseLeave: () => {
        stateRef.current.dragging = false;
      },
      onWheel: (e: any) => {
        e.preventDefault();
        const s = stateRef.current;
        const factor = Math.exp((e.deltaY || 0) * 0.0012);
        s.distance = Math.max(0.55, Math.min(18, s.distance * factor));
        s.render();
      },
      onDoubleClick: () => {
        const s = stateRef.current;
        s.yaw = 0.72;
        s.pitch = 0.44;
        s.distance = 2.8;
        s.panX = 0;
        s.panY = 0;
        s.render();
      },
    },
    createElement("canvas", {
      ref: canvasRef,
      style: { width: "100%", height: "100%", display: "block" },
    }),
    createElement(
      "div",
      {
        style: {
          position: "absolute",
          left: 12,
          bottom: 10,
          fontSize: 11,
          color: theme.colors.foregroundMuted,
          backgroundColor: theme.colors.surface1,
          border: `1px solid ${theme.colors.border}`,
          borderRadius: 6,
          padding: "4px 8px",
          pointerEvents: "none",
          opacity: 0.9,
        },
      },
      "左键旋转 · 右键/Shift 平移 · 滚轮缩放 · 双击重置",
    ),
  );
}

// ---------------- Interactive Table Viewer (XLSX / CSV / TSV) ----------------

export interface WebTableViewProps {
  headers: string[];
  rows: string[][];
  sortCol: number | null;
  sortDir: "asc" | "desc";
  selectedCell: { row: number; col: number } | null;
  onSort: (col: number) => void;
  onSelectCell: (row: number, col: number, value: string) => void;
  theme: PluginTheme;
}

export function WebTableView({
  headers,
  rows,
  sortCol,
  sortDir,
  selectedCell,
  onSort,
  onSelectCell,
  theme,
}: WebTableViewProps) {
  if (Platform.OS !== "web") return null;

  const dark = isDarkSurface(theme.colors.surface0);
  const zebraBg = dark ? "rgba(255,255,255,0.025)" : "rgba(0,0,0,0.022)";
  const selectedBg = dark ? "rgba(56, 189, 248, 0.16)" : "rgba(32, 116, 74, 0.12)";

  return createElement(
    "div",
    {
      style: {
        flex: 1,
        minHeight: 0,
        overflow: "auto",
        borderRadius: 8,
        border: `1px solid ${theme.colors.border}`,
        backgroundColor: theme.colors.surface0,
      },
    },
    createElement(
      "table",
      {
        style: {
          width: "100%",
          borderCollapse: "separate",
          borderSpacing: 0,
          fontSize: 12.5,
          color: theme.colors.foreground,
          fontFamily: "ui-sans-serif, system-ui, -apple-system, sans-serif",
        },
      },
      createElement(
        "thead",
        null,
        createElement(
          "tr",
          null,
          createElement(
            "th",
            {
              style: {
                position: "sticky",
                top: 0,
                left: 0,
                zIndex: 3,
                width: 44,
                minWidth: 44,
                padding: "7px 8px",
                textAlign: "right",
                fontWeight: 600,
                fontSize: 11,
                color: theme.colors.foregroundMuted,
                backgroundColor: theme.colors.surface2,
                borderBottom: `1px solid ${theme.colors.border}`,
                borderRight: `1px solid ${theme.colors.border}`,
              },
            },
            "#",
          ),
          ...headers.map((h, ci) => {
            const active = sortCol === ci;
            const arrow = active ? (sortDir === "asc" ? " ▲" : " ▼") : "";
            return createElement(
              "th",
              {
                key: ci,
                title: `${h || `列 ${ci + 1}`}（点击排序）`,
                onClick: () => onSort(ci),
                style: {
                  position: "sticky",
                  top: 0,
                  zIndex: 2,
                  padding: "7px 10px",
                  textAlign: "left",
                  fontWeight: 600,
                  whiteSpace: "nowrap",
                  cursor: "pointer",
                  userSelect: "none",
                  backgroundColor: theme.colors.surface2,
                  color: active ? theme.colors.accent : theme.colors.foreground,
                  borderBottom: `1px solid ${theme.colors.border}`,
                  borderRight: `1px solid ${theme.colors.border}`,
                  maxWidth: 280,
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                },
              },
              `${h || `Col ${ci + 1}`}${arrow}`,
            );
          }),
        ),
      ),
      createElement(
        "tbody",
        null,
        ...rows.map((r, ri) =>
          createElement(
            "tr",
            {
              key: ri,
              style: { backgroundColor: ri % 2 === 1 ? zebraBg : "transparent" },
            },
            createElement(
              "td",
              {
                style: {
                  position: "sticky",
                  left: 0,
                  zIndex: 1,
                  padding: "5px 8px",
                  textAlign: "right",
                  fontSize: 11,
                  color: theme.colors.foregroundMuted,
                  backgroundColor: theme.colors.surface1,
                  borderBottom: `1px solid ${theme.colors.border}`,
                  borderRight: `1px solid ${theme.colors.border}`,
                  userSelect: "none",
                },
              },
              String(ri + 1),
            ),
            ...headers.map((_, ci) => {
              const val = r[ci] ?? "";
              const isNum = val !== "" && !Number.isNaN(Number(val.replace(/,/g, "")));
              const isSel = selectedCell?.row === ri && selectedCell?.col === ci;
              return createElement(
                "td",
                {
                  key: ci,
                  title: val,
                  onClick: () => onSelectCell(ri, ci, val),
                  style: {
                    padding: "5px 10px",
                    borderBottom: `1px solid ${theme.colors.border}`,
                    borderRight: `1px solid ${theme.colors.border}`,
                    maxWidth: 320,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    textAlign: isNum ? "right" : "left",
                    fontVariantNumeric: isNum ? "tabular-nums" : undefined,
                    backgroundColor: isSel ? selectedBg : undefined,
                    cursor: "pointer",
                  },
                },
                val,
              );
            }),
          ),
        ),
      ),
    ),
  );
}

// ---------------- Enhanced HTML Preview Frame ----------------

export interface WebHtmlFrameProps {
  html: string;
  title: string;
  theme: PluginTheme;
  allowScripts: boolean;
}

export function WebHtmlFrame({ html, title, theme, allowScripts }: WebHtmlFrameProps) {
  if (Platform.OS !== "web") return null;

  return createElement(
    "div",
    {
      style: {
        flex: 1,
        minHeight: 0,
        display: "flex",
        borderRadius: 10,
        overflow: "hidden",
        border: `1px solid ${theme.colors.border}`,
        backgroundColor: "#ffffff",
      },
    },
    createElement("iframe", {
      title,
      srcDoc: html,
      sandbox: allowScripts ? "allow-scripts allow-forms allow-popups" : "",
      referrerPolicy: "no-referrer",
      style: {
        flex: 1,
        width: "100%",
        height: "100%",
        border: "none",
        backgroundColor: "#ffffff",
      },
    }),
  );
}
