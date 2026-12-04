import type { PluginTheme } from "@getpaseo/plugin";
import {
  type PluginFile,
  type PluginFilePanelProps,
  type PluginWorkspacePanelProps,
  useRpc,
  useWorkspace,
  useWorkspaceLayout,
} from "@getpaseo/plugin/client";
import {
  copyText,
  DocumentFrame,
  Icon,
  Loading,
  ScrollView,
  TextInput,
  useToast,
} from "@getpaseo/plugin/client/ui";
import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Image, Pressable, Text, View } from "react-native";
import {
  formatBytes,
  formatDuration,
  getMediaStreamRpc,
  listWorkspaceMediaRpc,
  type MediaItem,
  type MediaKind,
  readMediaThumbRpc,
  readVideoThumbRpc,
  revealInFolderRpc,
} from "../shared/media";
import { type ParsedMesh, parse3DModel } from "./mesh-parsers";
import {
  downloadUrl,
  isLocalBrowserHost,
  isWebPlatform,
  openExternalUrl,
  type RenderMode3D,
  resolveDroverStreamUrl,
  Web3DView,
  WebAudioView,
  WebExtraImageView,
  WebGalleryThumb,
  WebVideoView,
} from "./web";

// ---------------- Shared Media Source Hook (Optimistic Direct Stream + Local Range + Blob) ----------------

type StreamTransport = "drover" | "drover-720p" | "local-range" | "local-720p" | "blob";

type ResolvedMediaUrl =
  | { status: "loading" }
  | {
      status: "ready";
      url: string;
      downloadUrl: string;
      mode: StreamTransport;
      canToggle720p: boolean;
    }
  | { status: "error"; message: string };

function useMediaSourceUrl(
  file: PluginFile,
  workspaceId: string,
  preferStream: boolean,
  quality: "original" | "720p" = "original",
): {
  state: ResolvedMediaUrl;
  fallbackNext: () => "downgraded-quality" | "fallback" | "exhausted";
} {
  const workspaceDir = useWorkspace(workspaceId, (w) => w.directory);
  const getMediaStream = useRpc(getMediaStreamRpc);
  // 0 = try drover, 1 = try local loopback Range server, 2 = force Paseo blob
  const [stage, setStage] = useState<0 | 1 | 2>(0);
  const [proxyFailed, setProxyFailed] = useState(false);
  const [version, setVersion] = useState(0);
  const [state, setState] = useState<ResolvedMediaUrl>({ status: "loading" });

  useEffect(() => {
    setStage(0);
    setProxyFailed(false);
    setVersion(0);
  }, [file]);

  useEffect(() => {
    setProxyFailed(false);
  }, [quality]);

  useEffect(() => {
    return file.watch((ev) => {
      if (ev.type === "deleted") {
        setState({ status: "error", message: "文件已在磁盘上被删除。" });
      } else {
        setVersion((v) => v + 1);
      }
    });
  }, [file]);

  useEffect(() => {
    let active = true;

    const load = async () => {
      const want720p = quality === "720p" && !proxyFailed;
      const bust = version > 0 ? `&v=${version}` : "";

      // Tier 1: Optimistic direct Drover HTTP Range stream (0 HEAD RTT!)
      if (preferStream && stage === 0) {
        const origUrl = resolveDroverStreamUrl(file.path);
        if (origUrl) {
          const playUrl = want720p
            ? resolveDroverStreamUrl(file.path, { preview: "720p" }) ?? origUrl
            : origUrl;
          setState({
            status: "ready",
            url: `${playUrl}${bust}`,
            downloadUrl: `${origUrl}${bust}`,
            mode: want720p ? "drover-720p" : "drover",
            canToggle720p: true,
          });
          return;
        }
      }

      // Tier 2: Localhost loopback HTTP Range server (instant seek in Paseo Desktop / local web)
      if (preferStream && stage <= 1 && isLocalBrowserHost() && workspaceDir) {
        setState({ status: "loading" });
        try {
          const info = await getMediaStream({ workspaceDir, filePath: file.path });
          if (!active) return;
          const qBust = version > 0 ? `?v=${version}` : "";
          const use720 = want720p && Boolean(info.preview720Url);
          setState({
            status: "ready",
            url: `${use720 ? info.preview720Url! : info.localUrl}${qBust}`,
            downloadUrl: `${info.localUrl}${qBust}`,
            mode: use720 ? "local-720p" : "local-range",
            canToggle720p: info.hasFfmpeg,
          });
          return;
        } catch {
          if (!active) return;
          // Fall through to Paseo native blob URL
        }
      }

      // Tier 3: Paseo native file.url() Blob fallback
      setState({ status: "loading" });
      try {
        const blobUrl = await file.url();
        if (!active) return;
        setState({
          status: "ready",
          url: blobUrl,
          downloadUrl: blobUrl,
          mode: "blob",
          canToggle720p: false,
        });
      } catch (err) {
        if (!active) return;
        setState({
          status: "error",
          message: err instanceof Error ? err.message : String(err),
        });
      }
    };

    void load();
    return () => {
      active = false;
    };
  }, [file, workspaceDir, preferStream, quality, stage, proxyFailed, version, getMediaStream]);

  const fallbackNext = useCallback((): "downgraded-quality" | "fallback" | "exhausted" => {
    if (quality === "720p" && !proxyFailed) {
      setProxyFailed(true);
      return "downgraded-quality";
    }
    if (stage === 0) {
      setStage(1);
      return "fallback";
    }
    if (stage === 1) {
      setStage(2);
      return "fallback";
    }
    return "exhausted";
  }, [quality, proxyFailed, stage]);

  return { state, fallbackNext };
}

function transportBadge(mode: StreamTransport): string {
  switch (mode) {
    case "drover-720p":
    case "local-720p":
      return "720p 流畅";
    case "drover":
      return "流式 Range";
    case "local-range":
      return "本地 Range";
    case "blob":
      return "LOCAL";
  }
}

// ---------------- Shared UI Primitives ----------------

export function PillButton({
  label,
  icon,
  active,
  onPress,
  theme,
  compact,
}: {
  label?: string;
  icon?: string;
  active?: boolean;
  onPress: () => void;
  theme: PluginTheme;
  compact?: boolean;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label ?? icon ?? "Action"}
      onPress={onPress}
      style={{
        flexDirection: "row",
        alignItems: "center",
        gap: 5,
        paddingHorizontal: compact ? 8 : 10,
        paddingVertical: 5,
        borderRadius: 6,
        borderWidth: 1,
        borderColor: active ? theme.colors.accent : theme.colors.border,
        backgroundColor: active ? theme.colors.accent : theme.colors.surface2,
      }}
    >
      {icon ? (
        <Icon
          name={icon}
          size={13}
          color={active ? theme.colors.accentForeground : theme.colors.foreground}
        />
      ) : null}
      {label ? (
        <Text
          numberOfLines={1}
          style={{
            fontSize: 12,
            fontWeight: active ? "600" : "500",
            color: active ? theme.colors.accentForeground : theme.colors.foreground,
          }}
        >
          {label}
        </Text>
      ) : null}
    </Pressable>
  );
}

export function PanelHeader({
  title,
  meta,
  badge,
  theme,
  compact,
  children,
}: {
  title: string;
  meta: string;
  badge?: string;
  theme: PluginTheme;
  compact: boolean;
  children?: React.ReactNode;
}) {
  return (
    <View
      style={{
        flexDirection: "row",
        flexWrap: "wrap",
        alignItems: "center",
        justifyContent: "space-between",
        rowGap: 8,
        columnGap: 12,
        paddingHorizontal: compact ? 10 : 14,
        paddingVertical: 9,
        borderBottomWidth: 1,
        borderBottomColor: theme.colors.border,
        backgroundColor: theme.colors.surface1,
      }}
    >
      <View
        style={{
          flexDirection: "row",
          alignItems: "center",
          gap: 8,
          flexGrow: 1,
          flexShrink: 1,
          minWidth: 220,
        }}
      >
        <Text
          numberOfLines={1}
          style={{
            color: theme.colors.foreground,
            fontSize: 13,
            fontWeight: "600",
            flexShrink: 1,
          }}
        >
          {title}
        </Text>
        {badge ? (
          <View
            style={{
              paddingHorizontal: 6,
              paddingVertical: 2,
              borderRadius: 4,
              backgroundColor: theme.colors.surface2,
              borderWidth: 1,
              borderColor: theme.colors.border,
              flexShrink: 0,
            }}
          >
            <Text style={{ fontSize: 10, fontWeight: "600", color: theme.colors.foregroundMuted }}>
              {badge}
            </Text>
          </View>
        ) : null}
        {meta ? (
          <Text
            numberOfLines={1}
            style={{ color: theme.colors.foregroundMuted, fontSize: 12, flexShrink: 1 }}
          >
            {meta}
          </Text>
        ) : null}
      </View>
      {children ? (
        <View
          style={{
            flexDirection: "row",
            flexWrap: "wrap",
            alignItems: "center",
            gap: 6,
            maxWidth: "100%",
            flexShrink: 1,
          }}
        >
          {children}
        </View>
      ) : null}
    </View>
  );
}

export function ErrorBox({ message, theme }: { message: string; theme: PluginTheme }) {
  return (
    <View style={{ flex: 1, alignItems: "center", justifyContent: "center", padding: 24, gap: 10 }}>
      <Icon name="AlertCircle" size={28} color={theme.colors.statusDanger} />
      <Text style={{ color: theme.colors.statusDanger, fontSize: 13, textAlign: "center" }}>
        {message}
      </Text>
    </View>
  );
}

export function RevealFolderButton({
  workspaceId,
  targetPath,
  theme,
  compact,
  label = "打开文件夹",
}: {
  workspaceId: string;
  targetPath?: string;
  theme: PluginTheme;
  compact?: boolean;
  label?: string;
}) {
  const workspaceDir = useWorkspace(workspaceId, (w) => w.directory);
  const reveal = useRpc(revealInFolderRpc);
  const toast = useToast();

  if (!workspaceDir) return null;

  return (
    <PillButton
      label={label}
      icon="FolderOpen"
      theme={theme}
      compact={compact}
      onPress={() => {
        void reveal({ workspaceDir, targetPath })
          .then(async (res) => {
            if (res.opened) {
              toast.show(`已打开目录：${res.path}`, { variant: "success" });
            } else {
              await copyText(res.path).catch(() => {});
              toast.show(
                `${res.message ?? "当前主机无桌面环境"}，已复制路径：${res.path}`,
                { variant: "info" },
              );
            }
          })
          .catch((err) => {
            toast.error(err instanceof Error ? err.message : "打开文件夹失败");
          });
      }}
    />
  );
}

// ---------------- 1. Video File Panel ----------------

const VIDEO_RATES = [0.25, 0.5, 1, 1.5, 2] as const;

export function VideoFilePanel({ file, workspaceId, theme, layout }: PluginFilePanelProps) {
  const toast = useToast();
  const [quality, setQuality] = useState<"original" | "720p">("original");
  const { state, fallbackNext } = useMediaSourceUrl(file, workspaceId, true, quality);
  const [rateIdx, setRateIdx] = useState(2); // 1x
  const [loop, setLoop] = useState(false);
  const [meta, setMeta] = useState<{ width: number; height: number; duration: number } | null>(null);
  const [curTime, setCurTime] = useState(0);
  const [resumeSeek, setResumeSeek] = useState(0);
  const controlRef = useRef<{
    stepFrame: (delta: number) => void;
    captureFrame: () => void;
    togglePlay: () => void;
  } | null>(null);

  useEffect(() => {
    setQuality("original");
    setCurTime(0);
    setResumeSeek(0);
    setMeta(null);
  }, [file]);

  const rate = VIDEO_RATES[rateIdx];

  const metaLine = useMemo(() => {
    const parts: string[] = [formatBytes(file.size)];
    if (meta && meta.width > 0 && meta.height > 0) parts.push(`${meta.width}×${meta.height}`);
    if (meta && meta.duration > 0) parts.push(`${formatDuration(curTime)} / ${formatDuration(meta.duration)}`);
    return parts.join(" · ");
  }, [file.size, meta, curTime]);

  const is720pActive = state.status === "ready" && (state.mode === "drover-720p" || state.mode === "local-720p");

  return (
    <View style={{ flex: 1, minHeight: 0, backgroundColor: theme.colors.surface0 }}>
      <PanelHeader
        title={file.name}
        meta={metaLine}
        badge={state.status === "ready" ? transportBadge(state.mode) : undefined}
        theme={theme}
        compact={layout.compact}
      >
        {state.status === "ready" && state.canToggle720p && isWebPlatform() ? (
          <PillButton
            label={is720pActive ? "流畅 720p" : "原画"}
            icon={is720pActive ? "Zap" : "Sparkles"}
            active={is720pActive}
            onPress={() => {
              setResumeSeek(curTime);
              setQuality((q) => (q === "original" ? "720p" : "original"));
            }}
            theme={theme}
            compact={layout.compact}
          />
        ) : null}
        <PillButton
          label={`${rate}x`}
          icon="Gauge"
          onPress={() => setRateIdx((i) => (i + 1) % VIDEO_RATES.length)}
          theme={theme}
          compact={layout.compact}
        />
        <PillButton
          label="循环"
          icon="Repeat"
          active={loop}
          onPress={() => setLoop((v) => !v)}
          theme={theme}
          compact={layout.compact}
        />
        {isWebPlatform() ? (
          <>
            <PillButton
              label="-1帧"
              icon="StepBack"
              onPress={() => controlRef.current?.stepFrame(-1)}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="+1帧"
              icon="StepForward"
              onPress={() => controlRef.current?.stepFrame(1)}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="截帧"
              icon="Camera"
              onPress={() => controlRef.current?.captureFrame()}
              theme={theme}
              compact={layout.compact}
            />
          </>
        ) : null}
        <RevealFolderButton
          workspaceId={workspaceId}
          targetPath={file.path}
          theme={theme}
          compact={layout.compact}
        />
        {state.status === "ready" ? (
          <PillButton
            label="下载"
            icon="Download"
            onPress={() => downloadUrl(state.downloadUrl, file.name)}
            theme={theme}
            compact={layout.compact}
          />
        ) : null}
      </PanelHeader>

      <View style={{ flex: 1, minHeight: 0, padding: layout.compact ? 8 : 12 }}>
        {state.status === "loading" ? (
          <Loading />
        ) : state.status === "error" ? (
          <ErrorBox message={state.message} theme={theme} />
        ) : isWebPlatform() ? (
          <WebVideoView
            src={state.url}
            fileName={file.name}
            theme={theme}
            playbackRate={rate}
            loop={loop}
            initialSeek={resumeSeek}
            loadingLabel={
              is720pActive ? "正在生成 720p 流畅预览（首次转码后缓存）…" : "正在缓冲首帧…"
            }
            controlRef={controlRef}
            onMeta={setMeta}
            onTimeUpdate={setCurTime}
            onError={() => {
              const res = fallbackNext();
              if (res === "downgraded-quality") {
                setQuality("original");
                toast.show("720p 流畅预览不可用，已自动切回原画流式播放", { variant: "info" });
              }
            }}
          />
        ) : (
          <View style={{ flex: 1, alignItems: "center", justifyContent: "center", gap: 12, padding: 20 }}>
            <Icon name="Film" size={36} color={theme.colors.foregroundMuted} />
            <Text style={{ color: theme.colors.foreground, fontSize: 14, fontWeight: "600" }}>
              {file.name}
            </Text>
            <Text style={{ color: theme.colors.foregroundMuted, fontSize: 12, textAlign: "center" }}>
              移动端暂不支持内嵌视频播放，可点下方按钮使用系统播放器打开。
            </Text>
            <PillButton
              label="系统打开"
              icon="ExternalLink"
              active
              onPress={() => void openExternalUrl(state.url)}
              theme={theme}
            />
          </View>
        )}
      </View>
    </View>
  );
}

// ---------------- 2. Audio File Panel ----------------

const AUDIO_RATES = [0.75, 1, 1.25, 1.5, 2] as const;

export function AudioFilePanel({ file, workspaceId, theme, layout }: PluginFilePanelProps) {
  const { state, fallbackNext } = useMediaSourceUrl(file, workspaceId, true);
  const [rateIdx, setRateIdx] = useState(1);
  const [loop, setLoop] = useState(false);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const rate = AUDIO_RATES[rateIdx];

  const metaLine = `${file.extension.toUpperCase()} · ${formatBytes(file.size)}${
    duration > 0 ? ` · ${formatDuration(duration)}` : ""
  }`;

  return (
    <View style={{ flex: 1, minHeight: 0, backgroundColor: theme.colors.surface0 }}>
      <PanelHeader
        title={file.name}
        meta={metaLine}
        badge={state.status === "ready" ? transportBadge(state.mode) : undefined}
        theme={theme}
        compact={layout.compact}
      >
        <PillButton
          label={`${rate}x`}
          icon="Gauge"
          onPress={() => setRateIdx((i) => (i + 1) % AUDIO_RATES.length)}
          theme={theme}
          compact={layout.compact}
        />
        <PillButton
          label="循环"
          icon="Repeat"
          active={loop}
          onPress={() => setLoop((v) => !v)}
          theme={theme}
          compact={layout.compact}
        />
        <RevealFolderButton
          workspaceId={workspaceId}
          targetPath={file.path}
          theme={theme}
          compact={layout.compact}
        />
        {state.status === "ready" ? (
          <PillButton
            label="下载"
            icon="Download"
            onPress={() => downloadUrl(state.downloadUrl, file.name)}
            theme={theme}
            compact={layout.compact}
          />
        ) : null}
      </PanelHeader>

      <View style={{ flex: 1, alignItems: "center", justifyContent: "center", padding: 24, gap: 18 }}>
        {state.status === "loading" ? (
          <Loading />
        ) : state.status === "error" ? (
          <ErrorBox message={state.message} theme={theme} />
        ) : (
          <>
            <View
              style={{
                width: 84,
                height: 84,
                borderRadius: 20,
                alignItems: "center",
                justifyContent: "center",
                backgroundColor: theme.colors.surface1,
                borderWidth: 1,
                borderColor: playing ? theme.colors.accent : theme.colors.border,
              }}
            >
              <Icon
                name={playing ? "Volume2" : "Music"}
                size={36}
                color={playing ? theme.colors.accent : theme.colors.foregroundMuted}
              />
            </View>
            <View style={{ alignItems: "center", gap: 4 }}>
              <Text style={{ color: theme.colors.foreground, fontSize: 16, fontWeight: "600" }}>
                {file.name}
              </Text>
              <Text style={{ color: theme.colors.foregroundMuted, fontSize: 12 }}>
                {metaLine}
              </Text>
            </View>
            {isWebPlatform() ? (
              <WebAudioView
                src={state.url}
                theme={theme}
                playbackRate={rate}
                loop={loop}
                onMeta={(m) => setDuration(m.duration)}
                onPlayStateChange={setPlaying}
                onError={() => {
                  fallbackNext();
                }}
              />
            ) : (
              <PillButton
                label="使用系统播放器打开"
                icon="ExternalLink"
                active
                onPress={() => void openExternalUrl(state.url)}
                theme={theme}
              />
            )}
          </>
        )}
      </View>
    </View>
  );
}

// ---------------- 3. PDF File Panel ----------------

export function PdfFilePanel({ file, workspaceId, theme, layout }: PluginFilePanelProps) {
  // DocumentFrame requires a blob: URL from Paseo's file.url() for cross-platform sandbox-free PDF rendering.
  const { state } = useMediaSourceUrl(file, workspaceId, false);
  const streamUrl = useMemo(() => resolveDroverStreamUrl(file.path), [file.path]);

  return (
    <View style={{ flex: 1, minHeight: 0, backgroundColor: theme.colors.surface0 }}>
      <PanelHeader
        title={file.name}
        meta={`PDF · ${formatBytes(file.size)}`}
        theme={theme}
        compact={layout.compact}
      >
        <RevealFolderButton
          workspaceId={workspaceId}
          targetPath={file.path}
          theme={theme}
          compact={layout.compact}
        />
        {state.status === "ready" ? (
          <>
            <PillButton
              label="新窗口"
              icon="ExternalLink"
              onPress={() => void openExternalUrl(streamUrl ?? state.url)}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="下载"
              icon="Download"
              onPress={() => downloadUrl(streamUrl ?? state.url, file.name)}
              theme={theme}
              compact={layout.compact}
            />
          </>
        ) : null}
      </PanelHeader>
      <View style={{ flex: 1, minHeight: 0 }}>
        {state.status === "loading" ? (
          <Loading />
        ) : state.status === "error" ? (
          <ErrorBox message={state.message} theme={theme} />
        ) : (
          <DocumentFrame url={state.url} testID="media-pdf-preview" />
        )}
      </View>
    </View>
  );
}

// ---------------- 4. 3D Model / Point Cloud File Panel ----------------

export function Model3DFilePanel({ file, workspaceId, theme, layout }: PluginFilePanelProps) {
  const [status, setStatus] = useState<
    { kind: "loading" } | { kind: "ready"; mesh: ParsedMesh } | { kind: "error"; message: string }
  >({ kind: "loading" });
  const [mode, setMode] = useState<RenderMode3D>("solid");
  const [showGrid, setShowGrid] = useState(true);
  const [rev, setRev] = useState(0);
  const cameraRef = useRef<{ setView: (preset: "iso" | "front" | "top" | "side") => void } | null>(null);

  useEffect(() => {
    return file.watch((ev) => {
      if (ev.type === "deleted") {
        setStatus({ kind: "error", message: "文件已在磁盘上被删除。" });
      } else {
        setRev((v) => v + 1);
      }
    });
  }, [file]);

  useEffect(() => {
    let active = true;
    setStatus({ kind: "loading" });

    const load = async () => {
      try {
        let bytes: Uint8Array | null = null;
        const streamUrl = resolveDroverStreamUrl(file.path);
        if (streamUrl) {
          try {
            const res = await fetch(`${streamUrl}${rev > 0 ? `&v=${rev}` : ""}`);
            if (res.ok) {
              bytes = new Uint8Array(await res.arrayBuffer());
            }
          } catch {
            // fall back to file.readBytes()
          }
        }
        if (!bytes) {
          bytes = await file.readBytes();
        }
        if (!active) return;
        const parsed = parse3DModel(bytes, file.extension);
        if (!active) return;
        setMode(parsed.isPointCloud ? "points" : "solid");
        setStatus({ kind: "ready", mesh: parsed });
      } catch (err) {
        if (!active) return;
        setStatus({
          kind: "error",
          message: err instanceof Error ? err.message : String(err),
        });
      }
    };

    void load();
    return () => {
      active = false;
    };
  }, [file, rev]);

  const metaLine = useMemo(() => {
    if (status.kind !== "ready") return `${file.extension.toUpperCase()} · ${formatBytes(file.size)}`;
    const m = status.mesh;
    const dx = (m.boundsMax[0] - m.boundsMin[0]).toFixed(2);
    const dy = (m.boundsMax[1] - m.boundsMin[1]).toFixed(2);
    const dz = (m.boundsMax[2] - m.boundsMin[2]).toFixed(2);
    const geom = m.isPointCloud
      ? `${m.vertexCount.toLocaleString()} 点`
      : `${m.triangleCount.toLocaleString()} 面`;
    return `${m.formatLabel} · ${geom} · ${dx}×${dy}×${dz} · ${formatBytes(file.size)}`;
  }, [status, file.extension, file.size]);

  return (
    <View style={{ flex: 1, minHeight: 0, backgroundColor: theme.colors.surface0 }}>
      <PanelHeader title={file.name} meta={metaLine} theme={theme} compact={layout.compact}>
        {status.kind === "ready" && !status.mesh.isPointCloud ? (
          <>
            <PillButton
              label="实体"
              active={mode === "solid"}
              onPress={() => setMode("solid")}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="线框"
              active={mode === "wireframe"}
              onPress={() => setMode("wireframe")}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="点云"
              active={mode === "points"}
              onPress={() => setMode("points")}
              theme={theme}
              compact={layout.compact}
            />
          </>
        ) : null}
        <PillButton
          label="网格"
          icon="Grid3x3"
          active={showGrid}
          onPress={() => setShowGrid((v) => !v)}
          theme={theme}
          compact={layout.compact}
        />
        {isWebPlatform() && status.kind === "ready" ? (
          <>
            <PillButton
              label="透视"
              onPress={() => cameraRef.current?.setView("iso")}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="正视"
              onPress={() => cameraRef.current?.setView("front")}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="俯视"
              onPress={() => cameraRef.current?.setView("top")}
              theme={theme}
              compact={layout.compact}
            />
          </>
        ) : null}
        <RevealFolderButton
          workspaceId={workspaceId}
          targetPath={file.path}
          theme={theme}
          compact={layout.compact}
        />
      </PanelHeader>

      <View style={{ flex: 1, minHeight: 0, padding: layout.compact ? 8 : 12 }}>
        {status.kind === "loading" ? (
          <Loading />
        ) : status.kind === "error" ? (
          <ErrorBox message={status.message} theme={theme} />
        ) : isWebPlatform() ? (
          <Web3DView
            mesh={status.mesh}
            mode={mode}
            showGrid={showGrid}
            theme={theme}
            cameraActionRef={cameraRef}
          />
        ) : (
          <View style={{ flex: 1, alignItems: "center", justifyContent: "center", gap: 10, padding: 24 }}>
            <Icon name="Box" size={36} color={theme.colors.foregroundMuted} />
            <Text style={{ color: theme.colors.foreground, fontSize: 14, fontWeight: "600" }}>
              {status.mesh.formatLabel}
            </Text>
            <Text style={{ color: theme.colors.foregroundMuted, fontSize: 12, textAlign: "center" }}>
              {metaLine}（WebGL 交互预览支持桌面端与浏览器）
            </Text>
          </View>
        )}
      </View>
    </View>
  );
}

// ---------------- 5. Extra Image File Panel (AVIF / BMP / ICO) ----------------

const ZOOM_STEPS: Array<number | "fit"> = ["fit", 0.5, 1, 1.5, 2];

export function ExtraImageFilePanel({ file, workspaceId, theme, layout }: PluginFilePanelProps) {
  const { state, fallbackNext } = useMediaSourceUrl(file, workspaceId, true);
  const [zoomIdx, setZoomIdx] = useState(0);
  const [checker, setChecker] = useState(true);
  const [dims, setDims] = useState<{ width: number; height: number } | null>(null);
  const zoom = ZOOM_STEPS[zoomIdx];

  const metaLine = `${file.extension.toUpperCase()} · ${formatBytes(file.size)}${
    dims && dims.width > 0 ? ` · ${dims.width}×${dims.height}` : ""
  }`;

  return (
    <View style={{ flex: 1, minHeight: 0, backgroundColor: theme.colors.surface0 }}>
      <PanelHeader title={file.name} meta={metaLine} theme={theme} compact={layout.compact}>
        {isWebPlatform() ? (
          <>
            <PillButton
              label={zoom === "fit" ? "适应" : `${Math.round(zoom * 100)}%`}
              icon="ZoomIn"
              onPress={() => setZoomIdx((i) => (i + 1) % ZOOM_STEPS.length)}
              theme={theme}
              compact={layout.compact}
            />
            <PillButton
              label="透明格"
              icon="Grid2x2"
              active={checker}
              onPress={() => setChecker((v) => !v)}
              theme={theme}
              compact={layout.compact}
            />
          </>
        ) : null}
        <RevealFolderButton
          workspaceId={workspaceId}
          targetPath={file.path}
          theme={theme}
          compact={layout.compact}
        />
        {state.status === "ready" ? (
          <PillButton
            label="下载"
            icon="Download"
            onPress={() => downloadUrl(state.downloadUrl, file.name)}
            theme={theme}
            compact={layout.compact}
          />
        ) : null}
      </PanelHeader>

      <View style={{ flex: 1, minHeight: 0, padding: layout.compact ? 8 : 12 }}>
        {state.status === "loading" ? (
          <Loading />
        ) : state.status === "error" ? (
          <ErrorBox message={state.message} theme={theme} />
        ) : isWebPlatform() ? (
          <WebExtraImageView
            src={state.url}
            alt={file.name}
            zoom={zoom}
            checkerboard={checker}
            theme={theme}
            onMeta={setDims}
            onError={() => {
              fallbackNext();
            }}
          />
        ) : (
          <Image
            source={{ uri: state.url }}
            resizeMode="contain"
            style={{ flex: 1, width: "100%", height: "100%" }}
          />
        )}
      </View>
    </View>
  );
}

// ---------------- 6. Workspace Media Gallery Panel ----------------

const KIND_TABS: Array<{ key: "all" | MediaKind; label: string; icon: string }> = [
  { key: "all", label: "全部", icon: "LayoutGrid" },
  { key: "image", label: "图片", icon: "Image" },
  { key: "video", label: "视频", icon: "Film" },
  { key: "audio", label: "音频", icon: "Music" },
  { key: "pdf", label: "PDF", icon: "FileText" },
  { key: "document", label: "文档", icon: "BookOpen" },
  { key: "table", label: "表格", icon: "Table" },
  { key: "html", label: "HTML", icon: "Globe" },
  { key: "model3d", label: "3D", icon: "Box" },
];

const KIND_ICON: Record<MediaKind, string> = {
  image: "Image",
  video: "Film",
  audio: "Music",
  pdf: "FileText",
  document: "BookOpen",
  table: "Table",
  html: "Globe",
  model3d: "Box",
};

function GalleryCard({
  item,
  workspaceDir,
  theme,
  compact,
  onOpen,
}: {
  item: MediaItem;
  workspaceDir: string;
  theme: PluginTheme;
  compact: boolean;
  onOpen: (item: MediaItem) => void;
}) {
  const readThumb = useRpc(readMediaThumbRpc);
  const readVideoThumb = useRpc(readVideoThumbRpc);
  const droverImageUrl = useMemo(
    () => (item.kind === "image" ? resolveDroverStreamUrl(item.absPath) : null),
    [item.absPath, item.kind],
  );
  const droverVideoThumbUrl = useMemo(
    () => (item.kind === "video" ? resolveDroverStreamUrl(item.absPath, { thumb: true }) : null),
    [item.absPath, item.kind],
  );
  const droverVideoHoverUrl = useMemo(
    () => (item.kind === "video" ? resolveDroverStreamUrl(item.absPath) : null),
    [item.absPath, item.kind],
  );
  const [droverFailed, setDroverFailed] = useState(false);

  useEffect(() => {
    setDroverFailed(false);
  }, [item.absPath, item.modifiedAt]);

  const needInlineImageThumb =
    item.kind === "image" && (!droverImageUrl || droverFailed) && item.size <= 1.5 * 1024 * 1024;
  const needRpcVideoThumb = item.kind === "video" && !droverVideoThumbUrl;

  const imageThumbQuery = useQuery({
    queryKey: ["media-thumb", workspaceDir, item.relPath, item.modifiedAt],
    queryFn: () => readThumb({ workspaceDir, relPath: item.relPath }),
    enabled: needInlineImageThumb,
    staleTime: 60_000,
  });

  const videoThumbQuery = useQuery({
    queryKey: ["media-video-thumb", workspaceDir, item.relPath, item.modifiedAt],
    queryFn: () => readVideoThumb({ workspaceDir, relPath: item.relPath }),
    enabled: needRpcVideoThumb,
    staleTime: 5 * 60_000,
    retry: false,
  });

  const posterSrc =
    item.kind === "image"
      ? !droverFailed && droverImageUrl
        ? droverImageUrl
        : imageThumbQuery.data?.ok && imageThumbQuery.data.dataUrl
          ? imageThumbQuery.data.dataUrl
          : null
      : item.kind === "video"
        ? !droverFailed && droverVideoThumbUrl
          ? droverVideoThumbUrl
          : videoThumbQuery.data?.ok && videoThumbQuery.data.dataUrl
            ? videoThumbQuery.data.dataUrl
            : null
        : null;

  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={`预览 ${item.relPath}`}
      onPress={() => onOpen(item)}
      style={{
        width: compact ? "100%" : 210,
        flexGrow: compact ? 0 : 1,
        maxWidth: compact ? "100%" : 280,
        borderRadius: 10,
        overflow: "hidden",
        borderWidth: 1,
        borderColor: theme.colors.border,
        backgroundColor: theme.colors.surface1,
      }}
    >
      <View
        style={{
          height: 126,
          backgroundColor: theme.colors.surface2,
          alignItems: "center",
          justifyContent: "center",
          position: "relative",
          overflow: "hidden",
        }}
      >
        <View
          style={{
            position: "absolute",
            top: 0,
            right: 0,
            bottom: 0,
            left: 0,
            alignItems: "center",
            justifyContent: "center",
            gap: 6,
          }}
        >
          <Icon name={KIND_ICON[item.kind]} size={30} color={theme.colors.foregroundMuted} />
          <Text style={{ fontSize: 11, fontWeight: "600", color: theme.colors.foregroundMuted }}>
            {item.ext.toUpperCase()}
          </Text>
        </View>

        {(posterSrc || (item.kind === "video" && droverVideoHoverUrl)) && isWebPlatform() ? (
          <View style={{ position: "absolute", top: 0, right: 0, bottom: 0, left: 0 }}>
            <WebGalleryThumb
              kind={item.kind}
              src={posterSrc}
              hoverVideoSrc={item.kind === "video" ? droverVideoHoverUrl : null}
              alt={item.name}
              theme={theme}
              onImageError={() => setDroverFailed(true)}
            />
          </View>
        ) : posterSrc && (item.kind === "image" || item.kind === "video") ? (
          <Image
            source={{ uri: posterSrc }}
            resizeMode="cover"
            style={{ position: "absolute", top: 0, right: 0, bottom: 0, left: 0, width: "100%", height: "100%" }}
          />
        ) : null}

        <View
          style={{
            position: "absolute",
            top: 8,
            right: 8,
            paddingHorizontal: 6,
            paddingVertical: 2,
            borderRadius: 4,
            backgroundColor: theme.colors.surface0,
            borderWidth: 1,
            borderColor: theme.colors.border,
            opacity: 0.92,
          }}
        >
          <Text style={{ fontSize: 10, fontWeight: "700", color: theme.colors.foreground }}>
            {item.ext.toUpperCase()}
          </Text>
        </View>
      </View>

      <View style={{ paddingHorizontal: 10, paddingVertical: 8, gap: 3 }}>
        <Text
          numberOfLines={1}
          style={{ color: theme.colors.foreground, fontSize: 12.5, fontWeight: "600" }}
        >
          {item.name}
        </Text>
        <View style={{ flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
          <Text
            numberOfLines={1}
            style={{ color: theme.colors.foregroundMuted, fontSize: 11, flex: 1 }}
          >
            {item.dir || "."}
          </Text>
          <Text style={{ color: theme.colors.foregroundMuted, fontSize: 11 }}>
            {formatBytes(item.size)}
          </Text>
        </View>
      </View>
    </Pressable>
  );
}

const GALLERY_PAGE_SIZE = 48;

export function MediaGalleryPanel({ workspaceId, theme, layout }: PluginWorkspacePanelProps) {
  const workspaceDir = useWorkspace(workspaceId, (w) => w.directory);
  const workspaceLayout = useWorkspaceLayout(workspaceId);
  const toast = useToast();
  const listMedia = useRpc(listWorkspaceMediaRpc);

  const [kind, setKind] = useState<"all" | MediaKind>("all");
  const [sort, setSort] = useState<"newest" | "size" | "name">("newest");
  const [subDir, setSubDir] = useState("");
  const [queryText, setQueryText] = useState("");
  const [debouncedSubDir, setDebouncedSubDir] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [visibleCount, setVisibleCount] = useState(GALLERY_PAGE_SIZE);

  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedSubDir(subDir.trim());
      setDebouncedQuery(queryText.trim());
    }, 250);
    return () => clearTimeout(t);
  }, [subDir, queryText]);

  useEffect(() => {
    setVisibleCount(GALLERY_PAGE_SIZE);
  }, [kind, sort, debouncedSubDir, debouncedQuery]);

  const mediaQuery = useQuery({
    queryKey: ["workspace-media", workspaceDir, debouncedSubDir, kind, sort, debouncedQuery],
    queryFn: () =>
      listMedia({
        workspaceDir: workspaceDir ?? "",
        subDir: debouncedSubDir || undefined,
        kind,
        sort,
        query: debouncedQuery || undefined,
        limit: 200,
      }),
    enabled: Boolean(workspaceDir),
    staleTime: 10_000,
  });

  const handleOpenItem = useCallback(
    (item: MediaItem) => {
      try {
        workspaceLayout.open(
          { panelId: "paseo/file", params: { path: item.relPath } },
          { placement: { type: layout.compact ? "focused" : "beside" } },
        );
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "无法打开预览标签页");
      }
    },
    [workspaceLayout, layout.compact, toast],
  );

  const counts = mediaQuery.data?.counts;
  const totalAll = counts
    ? counts.image +
      counts.video +
      counts.audio +
      counts.pdf +
      counts.document +
      counts.table +
      counts.html +
      counts.model3d
    : 0;

  return (
    <View style={{ flex: 1, minHeight: 0, backgroundColor: theme.colors.surface0 }}>
      <PanelHeader
        title="多媒体画廊"
        meta={
          mediaQuery.data
            ? `${mediaQuery.data.total} 项${mediaQuery.data.truncated ? "（已截断）" : ""}`
            : workspaceDir ?? ""
        }
        theme={theme}
        compact={layout.compact}
      >
        <RevealFolderButton
          workspaceId={workspaceId}
          targetPath={debouncedSubDir || "."}
          theme={theme}
          compact={layout.compact}
        />
        <PillButton
          label={sort === "newest" ? "按时间" : sort === "size" ? "按大小" : "按名称"}
          icon="ArrowUpDown"
          onPress={() =>
            setSort((s) => (s === "newest" ? "size" : s === "size" ? "name" : "newest"))
          }
          theme={theme}
          compact={layout.compact}
        />
        <PillButton
          label="刷新"
          icon="RefreshCw"
          onPress={() => void mediaQuery.refetch()}
          theme={theme}
          compact={layout.compact}
        />
      </PanelHeader>

      <View
        style={{
          paddingHorizontal: layout.compact ? 10 : 14,
          paddingVertical: 10,
          gap: 10,
          borderBottomWidth: 1,
          borderBottomColor: theme.colors.border,
          backgroundColor: theme.colors.surface1,
        }}
      >
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
          {KIND_TABS.map((tab) => {
            const cnt =
              tab.key === "all"
                ? totalAll
                : counts
                  ? counts[tab.key]
                  : 0;
            return (
              <PillButton
                key={tab.key}
                label={counts ? `${tab.label} ${cnt}` : tab.label}
                icon={tab.icon}
                active={kind === tab.key}
                onPress={() => setKind(tab.key)}
                theme={theme}
                compact={layout.compact}
              />
            );
          })}
        </View>

        <View style={{ flexDirection: layout.compact ? "column" : "row", gap: 8 }}>
          <View
            style={{
              flex: 1,
              flexDirection: "row",
              alignItems: "center",
              gap: 8,
              paddingHorizontal: 10,
              paddingVertical: 6,
              borderRadius: 8,
              borderWidth: 1,
              borderColor: theme.colors.border,
              backgroundColor: theme.colors.surface0,
            }}
          >
            <Icon name="FolderOpen" size={14} color={theme.colors.foregroundMuted} />
            <TextInput
              value={subDir}
              onChangeText={setSubDir}
              placeholder="子目录限定（可选，如 drover-v2/outputs）"
              placeholderTextColor={theme.colors.foregroundMuted}
              style={{
                flex: 1,
                color: theme.colors.foreground,
                fontSize: 12.5,
                paddingVertical: 2,
              }}
            />
            {subDir ? (
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="清空子目录"
                onPress={() => setSubDir("")}
              >
                <Icon name="X" size={14} color={theme.colors.foregroundMuted} />
              </Pressable>
            ) : null}
          </View>

          <View
            style={{
              flex: 1,
              flexDirection: "row",
              alignItems: "center",
              gap: 8,
              paddingHorizontal: 10,
              paddingVertical: 6,
              borderRadius: 8,
              borderWidth: 1,
              borderColor: theme.colors.border,
              backgroundColor: theme.colors.surface0,
            }}
          >
            <Icon name="Search" size={14} color={theme.colors.foregroundMuted} />
            <TextInput
              value={queryText}
              onChangeText={setQueryText}
              placeholder="按文件名或路径筛选媒体…"
              placeholderTextColor={theme.colors.foregroundMuted}
              style={{
                flex: 1,
                color: theme.colors.foreground,
                fontSize: 12.5,
                paddingVertical: 2,
              }}
            />
            {queryText ? (
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="清空搜索"
                onPress={() => setQueryText("")}
              >
                <Icon name="X" size={14} color={theme.colors.foregroundMuted} />
              </Pressable>
            ) : null}
          </View>
        </View>

        {/* Breadcrumb + immediate subdirectories for folder browsing */}
        {(() => {
          const normSub = subDir.trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
          const segs = normSub ? normSub.split("/") : [];
          const dirs = mediaQuery.data?.dirs ?? [];
          if (segs.length === 0 && dirs.length === 0) return null;
          return (
            <View style={{ gap: 6 }}>
              <View style={{ flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 4 }}>
                <PillButton
                  label="根目录"
                  icon="Home"
                  active={segs.length === 0}
                  onPress={() => setSubDir("")}
                  theme={theme}
                  compact
                />
                {segs.map((seg, idx) => {
                  const target = segs.slice(0, idx + 1).join("/");
                  return (
                    <View key={target} style={{ flexDirection: "row", alignItems: "center", gap: 4 }}>
                      <Text style={{ color: theme.colors.foregroundMuted, fontSize: 12 }}>/</Text>
                      <PillButton
                        label={seg}
                        active={idx === segs.length - 1}
                        onPress={() => setSubDir(target)}
                        theme={theme}
                        compact
                      />
                    </View>
                  );
                })}
                {segs.length > 0 ? (
                  <PillButton
                    label="上级"
                    icon="CornerLeftUp"
                    onPress={() => setSubDir(segs.slice(0, -1).join("/"))}
                    theme={theme}
                    compact
                  />
                ) : null}
              </View>
              {dirs.length > 0 ? (
                <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
                  {dirs.slice(0, 14).map((d) => (
                    <PillButton
                      key={d.relPath}
                      label={d.name}
                      icon="Folder"
                      onPress={() => setSubDir(d.relPath)}
                      theme={theme}
                      compact
                    />
                  ))}
                </View>
              ) : null}
            </View>
          );
        })()}
      </View>

      {!workspaceDir ? (
        <ErrorBox message="当前工作区目录不可用。" theme={theme} />
      ) : mediaQuery.isLoading ? (
        <Loading />
      ) : mediaQuery.isError ? (
        <ErrorBox
          message={
            mediaQuery.error instanceof Error
              ? mediaQuery.error.message
              : "扫描工作区媒体失败"
          }
          theme={theme}
        />
      ) : (mediaQuery.data?.items.length ?? 0) === 0 ? (
        <View style={{ flex: 1, alignItems: "center", justifyContent: "center", padding: 32, gap: 10 }}>
          <Icon name="Images" size={34} color={theme.colors.foregroundMuted} />
          <Text style={{ color: theme.colors.foreground, fontSize: 14, fontWeight: "600" }}>
            未找到匹配的多媒体文件
          </Text>
          <Text style={{ color: theme.colors.foregroundMuted, fontSize: 12, textAlign: "center" }}>
            支持图片、视频、音频、PDF、文档（DOCX/PPTX/MD）、表格（XLSX/CSV/TSV）、HTML 与 3D 模型（GLB/OBJ/STL/PLY）。
          </Text>
        </View>
      ) : (
        <ScrollView
          style={{ flex: 1 }}
          contentContainerStyle={{
            padding: layout.compact ? 10 : 14,
            gap: 14,
          }}
        >
          <View
            style={{
              flexDirection: "row",
              flexWrap: "wrap",
              gap: 12,
            }}
          >
            {mediaQuery.data!.items.slice(0, visibleCount).map((item) => (
              <GalleryCard
                key={item.relPath}
                item={item}
                workspaceDir={workspaceDir}
                theme={theme}
                compact={layout.compact}
                onOpen={handleOpenItem}
              />
            ))}
          </View>
          {mediaQuery.data!.items.length > visibleCount ? (
            <View style={{ alignItems: "center", paddingVertical: 8 }}>
              <PillButton
                label={`加载更多（已显示 ${visibleCount} / ${mediaQuery.data!.items.length}）`}
                icon="ChevronDown"
                onPress={() => setVisibleCount((n) => n + GALLERY_PAGE_SIZE)}
                theme={theme}
              />
            </View>
          ) : null}
        </ScrollView>
      )}
    </View>
  );
}
