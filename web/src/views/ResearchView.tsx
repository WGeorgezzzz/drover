import { seedProgress } from "../api/filters.mjs";
import {
  buildDynamicResearchLines,
  classifyResearchLine,
  localizeStudyTitle,
} from "../api/researchLines.mjs";
import { formatShortTime } from "../api/time.mjs";
import { useEffect, useState } from "react";
import {
  ArrowLeft,
  Bot,
  ChevronDown,
  ChevronRight,
  Cpu,
  ExternalLink,
  GitBranch,
  Search,
  Sparkles,
  Trophy,
  Wrench,
} from "lucide-react";
import {
  CompeteCardStrip,
  CompetitionDetailPanel,
  EngCardStrip,
  EngineeringDetailPanel,
  ResearchTracksStrip,
  type LiveCompetitionProject,
  type LiveEngineeringProject,
} from "../components/EngCompetePanels";
import {
  api,
  artifact,
  parseRows,
  refresh,
  refreshScoped,
  rows,
  selected,
  useData,
  useDataState,
  type Row,
} from "../api/client";
import { extractColabSummary, formatCu } from "../api/colab";
import {
  Badge,
  CollectButton,
  CollectedTimeTag,
  FilterBar,
  PaseoDispatchModal,
  StatusBadge,
  StatusDot,
  Tabs,
  useListKeyboard,
  Button,
  DataTable,
  Drawer,
  Form,
  Modal,
  options,
  type HealthPayload,
} from "../components/ui";
import {
  DirectionEvolutionGraph,
  type EvolutionMapRef,
} from "../components/DirectionEvolutionGraph";

interface LiveGPUJob {
  id: string;
  status: string;
  server: string;
  gpu_indices: string;
  job: string;
  session: string;
  started_at: string;
  updated_at: string;
}

interface LiveAISession {
  id: string;
  source: string;
  title: string;
  provider: string;
  model: string;
  status: string;
  cwd: string;
  updated_at: string;
  gpu_jobs?: LiveGPUJob[];
  campaigns?: string[];
  research_mode?: string;
  route?: string;
  host?: string;
  labels?: Record<string, string>;
  detail?: string;
}

interface LiveAutoSchedule {
  id: string;
  name: string;
  status: string;
  campaigns?: string[];
  is_fanout?: boolean;
  updated_at: string;
  next_run_at?: string;
  last_run_at?: string;
}

interface LiveResearchPayload {
  captured_at?: string;
  sessions?: LiveAISession[];
  running_jobs?: LiveGPUJob[];
  anchors?: Array<{ uid: string; kind: string; title: string }>;
  auto_schedules?: LiveAutoSchedule[];
  campaign_meta?: Record<string, any>;
  competitions?: LiveCompetitionProject[];
  engineering_projects?: LiveEngineeringProject[];
}

interface ResearchMapsPayload {
  maps?: EvolutionMapRef[];
}

function splitParen(text: string): [string, string] {
  const m = text.match(/^([^(（]+?)\s*[(（](.+)[)）]$/);
  return m ? [m[1].trim(), m[2].trim()] : [text, ""];
}

function sourceLabel(src: string): string {
  switch (src) {
    case "ark":
      return "ARK";
    case "paseo":
      return "Paseo";
    case "codex":
      return "Codex";
    case "claude":
      return "Claude";
    case "agy":
      return "AGY";
    default:
      return src;
  }
}

function parseSplitMetrics(raw: string): Array<{ label: string; value: number }> {
  if (!raw || !raw.includes("=")) return [];
  const out: Array<{ label: string; value: number }> = [];
  for (const part of raw.split(/[·,|]/)) {
    const m = part.trim().match(/^([a-zA-Z0-9_-]+)\s*=\s*([0-9]+(?:\.[0-9]+)?)$/);
    if (m) {
      const val = Number(m[2]);
      if (Number.isFinite(val) && val >= 0 && val <= 100) {
        out.push({ label: m[1].replace(/^ood_/, ""), value: val });
      }
    }
  }
  return out;
}

function SplitBars({ raw }: { raw: string }) {
  const splits = parseSplitMetrics(raw);
  if (splits.length < 2) {
    return (
      <span className="clamp2" title={raw}>
        {raw}
      </span>
    );
  }
  return (
    <div className="splitBars" title={raw}>
      {splits.slice(0, 4).map((sp) => {
        const low = sp.label.toLowerCase();
        const tone =
          sp.value < 20
            ? "bad"
            : low.includes("occ")
              ? "occ"
              : low.includes("pert")
                ? "pert"
                : "clean";
        return (
          <div className="splitBarRow" key={sp.label}>
            <span className="splitBarLbl">{sp.label}</span>
            <div className="splitBarTrack">
              <div
                className={`splitBarFill ${tone}`}
                style={{ width: `${Math.max(2, Math.min(100, sp.value))}%` }}
              />
            </div>
            <span className="splitBarVal">{sp.value.toFixed(0)}%</span>
          </div>
        );
      })}
    </div>
  );
}

function cleanSessionTitle(raw: string): string {
  return String(raw || "")
    .replace(/^本机对话\s*·\s*(?:Antigravity|Codex|Claude)\s*·\s*/i, "")
    .replace(/\s*The current local time is:.*$/i, "")
    .trim();
}

function splitJobLabel(raw: string): [string, string] {
  const parts = String(raw || "").split(/\s*·\s*/);
  if (parts.length >= 2) {
    return [parts[0].trim(), parts.slice(1).join(" · ").trim()];
  }
  return [String(raw || "").trim(), ""];
}

function shortDateOnly(raw: string): string {
  const s = String(raw || "").trim();
  const mFull = s.match(/^\d{4}-(\d{2}-\d{2})[ T](\d{2}:\d{2})/);
  if (mFull) {
    return mFull[2] === "00:00" ? mFull[1] : `${mFull[1]} ${mFull[2]}`;
  }
  const m = s.match(/^\d{4}-(\d{2}-\d{2})/);
  return m ? m[1] : s.slice(0, 10);
}

function Evidence({ a }: { a: Row }) {
  const url = artifact(a.path, a.host_id),
    [text, set] = useState("");
  useEffect(() => {
    if (["image", "video"].includes(a.kind)) return;
    const c = new AbortController();
    fetch(url, { signal: c.signal, headers: { Range: "bytes=0-65535" } })
      .then(async (r) => {
        if (!r.ok) throw Error(r.statusText);
        set(await r.text());
      })
      .catch((e) => {
        if (!c.signal.aborted) set(String(e));
      });
    return () => c.abort();
  }, [url, a.kind]);
  return (
    <figure>
      <figcaption>{a.label || a.path}</figcaption>
      {a.kind === "video" ? (
        <video src={url} controls preload="metadata" />
      ) : a.kind === "image" ? (
        <img src={url} alt={a.label} />
      ) : (
        <pre>{text}</pre>
      )}
    </figure>
  );
}

export default function ResearchView() {
  const studiesState = useDataState<Row[]>("ablation/studies", []),
    allStudies = studiesState.data,
    hosts = rows("hosts"),
    quota = rows("quota"),
    colabSummary = extractColabSummary(quota, hosts),
    health = useData<HealthPayload | null>("health", null),
    liveState = useDataState<LiveResearchPayload>("research/live", {}),
    liveData = liveState.data,
    mapsData = useData<ResearchMapsPayload>("research/maps", { maps: [] }),
    initialId = selected();
  const researchFreshness = health?.collected_at?.["/research"];
  const isInitialLoading = !studiesState.loaded || !liveState.loaded;

  // null = Overview (研究/工程/比赛总览); string = Drill-down into that Direction/Project
  const [activeLineId, setActiveLineId] = useState<string | null>(null);
  const [kindFilter, setKindFilter] = useState<"" | "research" | "engineering" | "competition">("");
  const [srcFilter, setSrcFilter] = useState("");
  const [q, setQ] = useState("");
  const [s, select] = useState(initialId);
  const [id, arm] = useState("");
  const [add, modal] = useState(false);
  const [paseoAction, setPaseoAction] = useState<string>("");
  const [lineDispatch, setLineDispatch] = useState(false);
  const [showAiRail, setShowAiRail] = useState(false);
  const [showGpuRail, setShowGpuRail] = useState(false);
  const [detailTab, setDetailTab] = useState<"board" | "map" | "table">("map");
  const [showArmsUnderMap, setShowArmsUnderMap] = useState(false);
  const [collapsedGpuGroups, setCollapsedGpuGroups] = useState<Record<string, boolean>>({});
  const [newRsiOpen, setNewRsiOpen] = useState(false);

  const evolutionMaps: EvolutionMapRef[] = Array.isArray(mapsData?.maps)
    ? mapsData.maps
    : [];

  const findMapForStudy = (st: Row | null | undefined): EvolutionMapRef | null => {
    if (!st || !evolutionMaps.length) return null;
    const sid = String(st.id || "").toLowerCase().replace(/^rsi-/, "");
    const dt = String(st.dataset_task || "").toLowerCase();
    return (
      evolutionMaps.find(
        (m) =>
          m.dir_name.toLowerCase() === sid ||
          m.campaign_id.toLowerCase() === sid ||
          (m.campaign_id && dt.includes(m.campaign_id.toLowerCase())),
      ) || null
    );
  };

  const findMapsForLine = (line: any): EvolutionMapRef[] => {
    if (!line || !evolutionMaps.length) return [];
    const matched: EvolutionMapRef[] = [];
    const seen = new Set<string>();
    for (const st of line.studies || []) {
      const m = findMapForStudy(st);
      if (m && !seen.has(m.dir_name)) {
        seen.add(m.dir_name);
        matched.push(m);
      }
    }
    if (!matched.length) {
      for (const m of evolutionMaps) {
        const lid = classifyResearchLine(
          { id: `rsi-${m.campaign_id}`, dataset_task: m.title || m.dataset_task || m.campaign_id },
          liveData?.anchors || [],
          liveData?.campaign_meta || null,
        );
        if (lid === line.id && !seen.has(m.dir_name)) {
          seen.add(m.dir_name);
          matched.push(m);
        }
      }
    }
    return matched;
  };

  const { lines, generalSessions } = buildDynamicResearchLines(
    allStudies,
    liveData,
  );

  // Auto-refresh live research/engineering/competition status every 5 minutes while tab is visible
  useEffect(() => {
    const idTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        refreshScoped(["ablation", "research", "health"]);
      }
    }, 5 * 60_000);
    return () => window.clearInterval(idTimer);
  }, []);

  // Auto-enter drilldown for deep links (?id=) or compact seed DBs (<= 5 studies)
  useEffect(() => {
    if (initialId && allStudies.length > 0) {
      const hit = lines.find((l) =>
        l.studies.some((st: Row) => st.id === initialId),
      );
      if (hit) setActiveLineId(hit.id);
    } else if (
      activeLineId === null &&
      allStudies.length > 0 &&
      allStudies.length <= 5
    ) {
      const hit = lines.find((l) =>
        l.studies.some((st: Row) => st.id === allStudies[0].id),
      );
      if (hit) setActiveLineId(hit.id);
    }
  }, [initialId, allStudies.length]);

  const effectiveLineId =
    activeLineId ??
    (allStudies.length > 0 && allStudies.length <= 5
      ? (lines.find((l) => l.studies.some((st: Row) => st.id === allStudies[0].id))
          ?.id ?? null)
      : null);

  const currentLine = lines.find((l) => l.id === effectiveLineId) || null;

  const allLiveSessions = Array.isArray(liveData?.sessions)
    ? liveData.sessions
    : [];
  const runningJobs = Array.isArray(liveData?.running_jobs)
    ? liveData.running_jobs
    : [];
  const runningResearchSessions = lines.flatMap((l) =>
    l.sessions
      .filter((x: LiveAISession) => x.status === "running" || x.status === "active")
      .map((x: LiveAISession) => ({ ...x, lineId: l.id, lineTitle: l.title })),
  );

  const scopedStudies: Row[] = currentLine ? currentLine.studies : [];
  const filteredStudies = scopedStudies.filter((st) => {
    const sid = String(st.id || "");
    if (srcFilter === "intact" && sid.startsWith("rsi-")) return false;
    if (srcFilter === "rsi" && !sid.startsWith("rsi-")) return false;
    if (q.trim()) {
      const needle = q.trim().toLowerCase();
      const titleZh = localizeStudyTitle(st, findMapForStudy(st));
      const hay =
        `${titleZh} ${st.dataset_task || ""} ${st.sota_arm || ""} ${st.owner || ""} ${st.takeaways || ""}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });

  // Default selected study prefers the latest study with an evolution map, then latest study
  const defaultMapStudy =
    scopedStudies.find((st) => Boolean(findMapForStudy(st))) || scopedStudies[0];
  const study =
    (detailTab === "map"
      ? scopedStudies.find((x) => x.id === s) || defaultMapStudy
      : filteredStudies.find((x) => x.id === s) || filteredStudies[0]) || null;

  const selectedStudyMap = findMapForStudy(study);
  const lineMaps = currentLine ? findMapsForLine(currentLine) : [];
  const activeDetailMap =
    selectedStudyMap || (scopedStudies.length <= 1 && lineMaps.length > 0 ? lineMaps[0] : null);
  const arms = rows(study ? "ablation/studies/" + study.id + "/arms" : "");
  const r = arms.find((a) => a.id === id);

  useListKeyboard({
    items: filteredStudies,
    activeId: study?.id || "",
    onSelect: (nextId) => {
      select(nextId);
      arm("");
    },
    onClose: () => arm(""),
    disabled: !currentLine || add || Boolean(paseoAction) || lineDispatch,
  });

  const actionLabels: Record<string, string> = {
    fill_seeds: "补跑缺失 Seed",
    debug_failure: "派 Agent 排查失败",
    new_ablation: "基于此 Arm 新建消融",
  };

  const autoResearchingCount = lines.filter((l) => l.isAutoResearching).length;
  const engLinesCount = lines.filter((l) => l.kind === "engineering").length;
  const compLinesCount = lines.filter((l) => l.kind === "competition").length;
  const researchLinesCount = lines.length - engLinesCount - compLinesCount;
  const runningAiCount = allLiveSessions.filter(
    (x) => x.status === "running",
  ).length;
  const liveHostCount = new Set(
    runningJobs.map((j) => j.server).filter(Boolean),
  ).size;

  // Group live GPU jobs by project/experiment directory
  const gpuCountByStudyKey = new Map<string, number>();
  const gpuGroupsMap = new Map<
    string,
    { key: string; label: string; jobs: LiveGPUJob[]; hosts: Record<string, number> }
  >();
  for (const j of runningJobs) {
    const [expName] = splitJobLabel(j.job);
    const key = (j.session || expName || j.job || "other").trim();
    const lowKey = key.toLowerCase();
    gpuCountByStudyKey.set(lowKey, (gpuCountByStudyKey.get(lowKey) || 0) + 1);
    let grp = gpuGroupsMap.get(key);
    if (!grp) {
      const labelZh = localizeStudyTitle(
        { id: key, dataset_task: key },
        null,
        liveData?.campaign_meta,
      );
      grp = { key, label: labelZh || key, jobs: [], hosts: {} };
      gpuGroupsMap.set(key, grp);
    }
    grp.jobs.push(j);
    const srv = j.server || "GPU";
    grp.hosts[srv] = (grp.hosts[srv] || 0) + 1;
  }
  const gpuGroups = [...gpuGroupsMap.values()].sort(
    (a, b) => b.jobs.length - a.jobs.length || a.label.localeCompare(b.label),
  );

  const studyGpuCount = (st: Row): number => {
    const dt = String(st.dataset_task || "").toLowerCase();
    const sid = String(st.id || "").toLowerCase().replace(/^rsi-/, "");
    return gpuCountByStudyKey.get(dt) || gpuCountByStudyKey.get(sid) || 0;
  };

  const jumpToJob = (j: LiveGPUJob) => {
    const [expName] = splitJobLabel(j.job);
    const key = (j.session || expName || "").toLowerCase();
    const targetStudy = allStudies.find(
      (st) =>
        key &&
        (String(st.dataset_task || "").toLowerCase() === key ||
          String(st.id || "").toLowerCase() === `rsi-${key}`),
    );
    if (targetStudy) {
      const lid = classifyResearchLine(targetStudy, liveData?.anchors || [], liveData?.campaign_meta || null);
      setActiveLineId(lid);
      setDetailTab("map");
      select(targetStudy.id);
      arm("");
      return;
    }
    const hit = lines.find((l) =>
      l.gpuJobs.some((g: LiveGPUJob) => g.id === j.id),
    );
    if (hit) {
      setActiveLineId(hit.id);
      setDetailTab("map");
      select("");
      arm("");
    }
  };

  const kindScopedLines = kindFilter
    ? lines.filter((l) => (l.kind || "research") === kindFilter)
    : lines;

  const filteredOverviewLines = q.trim()
    ? kindScopedLines.filter((l) => {
        const needle = q.trim().toLowerCase();
        const hay =
          `${l.title} ${l.subtitle} ${l.domain} ${l.kind || ""} ` +
          (l.engineering?.tracks || []).map((t: any) => `${t.id} ${t.name} ${t.branch || ""}`).join(" ") +
          " " +
          (l.competition?.routes || []).map((r: any) => `${r.route_id} ${r.paradigm || ""}`).join(" ") +
          " " +
          (l.researchTracks || []).map((t: any) => `${t.id} ${t.host || ""}`).join(" ") +
          " " +
          l.studies
            .map((st: Row) => `${st.title_zh || ""} ${st.dataset_task} ${st.sota_arm} ${st.owner}`)
            .join(" ");
        return hay.toLowerCase().includes(needle);
      })
    : kindScopedLines;

  const renderArmsTable = (targetStudy: Row) => (
    <>
      <div className="subhead">
        <div>
          <h2>实验变体明细</h2>
          <small>
            {localizeStudyTitle(targetStudy, findMapForStudy(targetStudy))} ·{" "}
            {targetStudy.eval_protocol}
          </small>
        </div>
        <Button onClick={() => modal(true)}>＋ 记录消融变体</Button>
      </div>
      <div className="researchStudiesWrap armsTable">
        <DataTable
          heads={[
            "方案 / 节点",
            "唯一改动点 / 摘要",
            "核心指标",
            "辅助指标",
            "相对基线 Δ",
            "Seed 进度",
            "状态",
            "主机与来源",
          ]}
          colClasses={[
            "",
            "",
            "numCol",
            "",
            "numCol",
            "numCol",
            "nowrap",
            "",
          ]}
          data={arms}
          active={id}
          choose={(row) => arm(row.id)}
          render={(row) => [
            <strong className="clamp2" title={row.arm_name}>
              {row.arm_name}
            </strong>,
            <>
              <span className="clamp2" title={row.single_change}>
                {row.single_change}
              </span>
              {row.confound_warning && (
                <small className="warn">{row.confound_warning}</small>
              )}
            </>,
            <code className="nowrap">{row.primary_metric}</code>,
            <SplitBars raw={row.aux_metric || ""} />,
            <Badge
              tone={
                row.delta_vs_baseline.startsWith("+")
                  ? "green"
                  : row.delta_vs_baseline.startsWith("-")
                    ? "red"
                    : ""
              }
            >
              {row.delta_vs_baseline}
            </Badge>,
            <code className="seeds nowrap">
              {seedProgress(row.seeds_done, row.seeds_total)}
              <small>
                {row.seeds_done}/{row.seeds_total}
              </small>
            </code>,
            <StatusBadge status={row.status} />,
            <>
              <code className="nowrap">{row.host_id}</code>
              <small className="clamp1" title={row.data_source}>
                {row.data_source}
              </small>
            </>,
          ]}
        />
      </div>
    </>
  );

  return (
    <div className="researchRoot">
      {/* Slim Top Command Bar */}
      <div className="researchCommandBar">
        <div className="inline">
          {!currentLine ? (
            isInitialLoading ? (
              <>
                <strong style={{ fontSize: "13.5px" }}>项目与研究</strong>
                <span className="researchMetaText">正在加载研究进展…</span>
              </>
            ) : (
              <>
                <strong style={{ fontSize: "13.5px" }}>
                  项目与研究（{lines.length}）
                </strong>
                <Tabs
                  values={{
                    "": `全部 (${lines.length})`,
                    research: `科研 (${researchLinesCount})`,
                    engineering: `工程 (${engLinesCount})`,
                    competition: `比赛 (${compLinesCount})`,
                  }}
                  value={kindFilter}
                  onChange={(v) => setKindFilter(v as "" | "research" | "engineering" | "competition")}
                />
                <span className="researchMetaText">
                  {autoResearchingCount > 0 ? `${autoResearchingCount} 条自动推进中` : `共 ${allStudies.length} 个子课题`}
                </span>
              </>
            )
          ) : (
            <>
              <Button
                className="ghost"
                onClick={() => {
                  setActiveLineId(null);
                  setSrcFilter("");
                  setQ("");
                  setShowArmsUnderMap(false);
                  select("");
                  arm("");
                }}
              >
                <ArrowLeft size={14} />
                返回总览
              </Button>
              <span className="researchMetaText">{currentLine.title}</span>
            </>
          )}
        </div>

        <div className="actions" style={{ margin: 0 }}>
          {!currentLine && (
            <label className="search">
              <Search size={13} />
              <input
                placeholder="搜索研究方向"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </label>
          )}
          <CollectedTimeTag
            className="sectionCollected"
            at={researchFreshness?.at || liveData?.captured_at}
            prefix="进展收集"
            source={researchFreshness?.source || "研究进展 & INTACT 同步"}
            running={Boolean(researchFreshness?.running)}
            details={researchFreshness?.details}
          />
          {colabSummary.hasData && (
            <Button
              className="ghost"
              onClick={() => setShowGpuRail((v) => !v)}
              title={colabSummary.tooltip + "\n点击展开/收起算力与 Colab 余额面板"}
            >
              <StatusDot
                status={
                  colabSummary.totalBalance < 100
                    ? "offline"
                    : colabSummary.anyStale
                      ? "idle"
                      : "online"
                }
              />
              Colab {formatCu(colabSummary.totalBalance)} CU
            </Button>
          )}
          <Button
            className="ghost"
            onClick={() => setShowGpuRail((v) => !v)}
            title="按需查看底层 GPU 与 AI 会话状态"
          >
            <Cpu size={13} />
            {showGpuRail ? "隐藏算力" : `算力 (${runningJobs.length})`}
          </Button>
          <Button className="primary" onClick={() => setNewRsiOpen(true)}>
            <Sparkles size={13} />
            发起自动任务
          </Button>
          <CollectButton name="research" label="刷新研究进展" />
        </div>
      </div>

      {/* Main Content */}
      <div className={showGpuRail ? "researchSplit" : "researchSplit singleCol"}>
        <div className="researchMain">
          {/* LEVEL 1: CLEAN BIG-DIRECTION OVERVIEW (仅展示研究大方向，自动研究中的在大标题标出) */}
          {!currentLine ? (
            isInitialLoading ? (
              <div className="researchOverviewGrid" aria-busy="true" aria-label="正在加载研究进展">
                {Array.from({ length: 8 }).map((_, idx) => (
                  <div key={idx} className="researchCard researchCardSkeleton">
                    <div className="researchCardHead">
                      <span className="skelBar" style={{ width: "36%", height: "18px" }} />
                      <span className="skelBar" style={{ width: "22%", height: "16px" }} />
                    </div>
                    <span className="skelBar" style={{ width: "74%", height: "20px" }} />
                    <span className="skelBar" style={{ width: "95%", height: "13px" }} />
                    <span className="skelBar" style={{ width: "68%", height: "13px" }} />
                    <div className="researchCardFoot">
                      <span className="skelBar" style={{ width: "44%", height: "13px" }} />
                      <span className="skelBar" style={{ width: "20%", height: "13px" }} />
                    </div>
                  </div>
                ))}
              </div>
            ) : (
            <div className="researchOverviewGrid">
              {filteredOverviewLines.map((line) => {
                const lineEvoMaps = findMapsForLine(line);
                const primaryMap = lineEvoMaps[0] || null;
                const isEng = line.kind === "engineering";
                const isTeamEng = isEng && line.engineering?.autonomous === false;
                const isComp = line.kind === "competition";
                const liveLabel = isEng ? "自动交付中" : isComp ? "自动冲榜中" : "自动研究中";
                const pillCls = isEng
                  ? "autoResearchPill isEng"
                  : isComp
                    ? "autoResearchPill isComp"
                    : "autoResearchPill";
                const cardKindCls = isEng ? "kindEng" : isComp ? "kindComp" : "";
                return (
                  <button
                    key={line.id}
                    type="button"
                    className={`researchCard ${cardKindCls} ${line.isAutoResearching ? "isAuto" : ""}`}
                    onClick={() => {
                      setActiveLineId(line.id);
                      setDetailTab(isEng || isComp ? "board" : "map");
                      setShowArmsUnderMap(false);
                      setSrcFilter("");
                      setQ("");
                      const preferred =
                        (line.studies || []).find((st: Row) => Boolean(findMapForStudy(st))) ||
                        line.studies?.[0];
                      select(preferred?.id || "");
                      arm("");
                    }}
                  >
                    <div className="researchCardHead">
                      <Badge tone={isEng ? (isTeamEng ? "" : "blue") : isComp ? "yellow" : ""}>
                        {line.domain}
                      </Badge>
                      <div className="inline">
                        {line.isAutoResearching ? (
                          <span className={pillCls}>
                            <span className="livePulse" />
                            {liveLabel}
                          </span>
                        ) : isTeamEng ? (
                          <Badge>团队推进</Badge>
                        ) : line.lifecycleBadge ? (
                          <Badge tone={line.lifecycleBadge.startsWith("PILOT") || line.lifecycleBadge === "ACTIVE" ? "blue" : ""}>
                            {line.lifecycleBadge}
                          </Badge>
                        ) : line.gpuJobs.length > 0 ? (
                          <Badge tone="blue">实验中</Badge>
                        ) : null}
                        {line.latestActivity && (
                          <small className="monoStat">
                            {shortDateOnly(line.latestActivity)}
                          </small>
                        )}
                      </div>
                    </div>

                    <h3>{line.title}</h3>
                    <p className="researchCardSub clamp2">
                      {!isEng && !isComp && line.latestProgress
                        ? line.latestProgress
                        : line.subtitle && line.subtitle !== "独立自动科研方向"
                          ? line.subtitle
                          : primaryMap?.best_progress_plain || line.subtitle}
                    </p>

                    {isEng && line.engineering && <EngCardStrip eng={line.engineering} />}
                    {isComp && line.competition && <CompeteCardStrip comp={line.competition} />}
                    {!isEng && !isComp && line.researchTracks?.length > 0 && (
                      <ResearchTracksStrip tracks={line.researchTracks} compact />
                    )}

                    <div className="researchCardFoot">
                      <span
                        className="monoStat"
                        title={
                          !isEng && !isComp
                            ? `${line.studies.length} 个子课题 · ${line.armsTotal} 组实验`
                            : undefined
                        }
                      >
                        {isTeamEng && line.engineering
                          ? `负责：${(line.engineering.owner || "团队").slice(0, 22)}`
                          : isEng && line.engineering
                            ? `${line.engineering.active_tracks || 0} 活跃轨 / ${line.engineering.tracks?.length || 0} 总轨 · ${line.engineering.running_agents || 0} 会话 · ${line.engineering.active_gpu_jobs || line.gpuJobs.length} GPU`
                            : isComp && line.competition
                              ? `${(line.competition.routes || []).filter((rt: any) => ["ACTIVE", "CHAMPION", "PROBE"].includes(String(rt.status || "").toUpperCase())).length} 活跃路线 · ${line.competition.watchdog_jobs?.length || 0} 看门狗 · ${line.competition.attempts_count || 0} 尝试`
                              : (line.activeResearchTracksCount > 0 || line.runningSessions > 0 || line.gpuJobs.length > 0)
                                ? `${line.activeResearchTracksCount || 0} 活跃轨 · ${line.runningSessions || 0} 会话 · ${line.gpuJobs.length} GPU`
                                : `${line.studies.length} 个子课题 · ${line.armsTotal} 组实验`}
                      </span>
                      <span className="evoEnterLink">
                        {isEng ? (
                          <>
                            <Wrench size={12} /> {isTeamEng ? "进展详情 →" : "工程看板 →"}
                          </>
                        ) : isComp ? (
                          <>
                            <Trophy size={12} /> 冲榜看板 →
                          </>
                        ) : (
                          <>
                            <GitBranch size={12} /> 演进图 →
                          </>
                        )}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
            )
          ) : (
            /* LEVEL 2: RESEARCH / ENGINEERING / COMPETITION DRILL-DOWN */
            <div className="researchDetail">
              <div className="researchLineBanner">
                <div>
                  <div className="inline">
                    <Badge tone={currentLine.kind === "engineering" ? "blue" : currentLine.kind === "competition" ? "yellow" : ""}>
                      {currentLine.domain}
                    </Badge>
                    <h2>{currentLine.title}</h2>
                    {currentLine.isAutoResearching ? (
                      <span
                        className={`autoResearchPill ${
                          currentLine.kind === "engineering"
                            ? "isEng"
                            : currentLine.kind === "competition"
                              ? "isComp"
                              : ""
                        }`}
                      >
                        <span className="livePulse" />
                        {currentLine.kind === "engineering"
                          ? "自动交付中"
                          : currentLine.kind === "competition"
                            ? "自动冲榜中"
                            : "自动研究中"}
                      </span>
                    ) : currentLine.kind === "engineering" && currentLine.engineering?.autonomous === false ? (
                      <Badge>团队人工推进</Badge>
                    ) : null}
                  </div>
                  <small>
                    {currentLine.subtitle}
                    {currentLine.kind === "engineering" && currentLine.engineering
                      ? currentLine.engineering.autonomous === false
                        ? ` · 负责：${currentLine.engineering.owner || "团队"}`
                        : ` · ${currentLine.engineering.active_tracks || 0} 条活跃轨 / ${currentLine.engineering.tracks?.length || 0} 总轨 · ${currentLine.engineering.running_agents || 0} 个运行中会话`
                      : currentLine.kind === "competition" && currentLine.competition
                        ? ` · ${currentLine.competition.attempts_count || 0} 次提分记录 · ${currentLine.competition.watchdog_jobs?.length || 0} 路看门狗`
                        : `${(currentLine.activeResearchTracksCount > 0 || currentLine.runningSessions > 0 || currentLine.gpuJobs.length > 0) ? ` · ${currentLine.activeResearchTracksCount || 0} 条活跃轨 · ${currentLine.runningSessions || 0} 会话 · ${currentLine.gpuJobs.length} GPU` : ""} · ${currentLine.studies.length} 个子课题 · ${currentLine.armsTotal} 条实验记录`}
                  </small>
                  {currentLine.kind === "research" && currentLine.researchTracks?.length > 0 && (
                    <ResearchTracksStrip tracks={currentLine.researchTracks} compact={false} />
                  )}
                </div>
                <div className="actions" style={{ margin: 0 }}>
                  <Tabs
                    values={
                      currentLine.kind === "engineering"
                        ? {
                            board: currentLine.engineering?.autonomous === false ? "项目进展概览" : "工程交付看板",
                            ...(scopedStudies.length > 0 ? { table: "关联记录" } : {}),
                          }
                        : currentLine.kind === "competition"
                          ? {
                              board: "冲榜看板",
                              map: "演进图",
                              table: "子课题明细表",
                            }
                          : { map: "研究演进图", table: "子课题明细表" }
                    }
                    value={detailTab}
                    onChange={(v) => {
                      setDetailTab(v as "board" | "map" | "table");
                      setShowArmsUnderMap(false);
                    }}
                  />
                  {!(currentLine.kind === "engineering" && currentLine.engineering?.autonomous === false) && (
                    <Button
                      className="primary"
                      onClick={() => setLineDispatch(true)}
                    >
                      {currentLine.kind === "engineering"
                        ? "推进工程轨道"
                        : currentLine.kind === "competition"
                          ? "派发冲榜任务"
                          : "继续推进本方向"}
                    </Button>
                  )}
                </div>
              </div>

              {detailTab === "board" && currentLine.kind === "engineering" && currentLine.engineering ? (
                <EngineeringDetailPanel eng={currentLine.engineering} />
              ) : detailTab === "board" && currentLine.kind === "competition" && currentLine.competition ? (
                <CompetitionDetailPanel comp={currentLine.competition} />
              ) : detailTab === "map" ? (
                <div className="researchEvoStage">
                  {/* Direction-level chronological evolution graph for multi-study directions */}
                  {scopedStudies.length > 1 && (
                    <DirectionEvolutionGraph
                      lineTitle={currentLine.title}
                      studies={scopedStudies}
                      activeStudyId={study?.id || ""}
                      onSelect={(nextId) => {
                        select(nextId);
                        setShowArmsUnderMap(false);
                        arm("");
                      }}
                      findMap={findMapForStudy}
                    />
                  )}

                  {/* Selected sub-study detail: embedded LabWeft Evolution Map or clean Chinese summary + arms */}
                  {activeDetailMap ? (
                    <div className="evoEmbedWrap">
                      <div className="evoEmbedBar">
                        <div className="inline">
                          <GitBranch size={14} />
                          <strong>
                            {study
                              ? localizeStudyTitle(study, activeDetailMap)
                              : activeDetailMap.title}
                          </strong>
                          {activeDetailMap.nodes_count ? (
                            <span className="researchMetaText">
                              共 {activeDetailMap.nodes_count} 条探索思路
                            </span>
                          ) : null}
                        </div>
                        <div className="inline">
                          {study && arms.length > 0 && (
                            <Button
                              className="ghost"
                              onClick={() => setShowArmsUnderMap((v) => !v)}
                            >
                              {showArmsUnderMap ? "返回思路演进图" : `实验变体明细 (${arms.length})`}
                            </Button>
                          )}
                          <a
                            href={activeDetailMap.map_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="evoExtLink"
                          >
                            <ExternalLink size={12} /> 新窗口全屏打开
                          </a>
                        </div>
                      </div>
                      {showArmsUnderMap && study ? (
                        <div className="evoArmsInner">{renderArmsTable(study)}</div>
                      ) : (
                        <iframe
                          title={activeDetailMap.title}
                          src={activeDetailMap.map_url}
                          className="evoIframe"
                        />
                      )}
                    </div>
                  ) : study ? (
                    <div className="studySummaryPanel">
                      <div className="studySummaryHead">
                        <div>
                          <h3>{localizeStudyTitle(study)}</h3>
                          <small>
                            {study.latest_run_date ? `${study.latest_run_date} · ` : ""}
                            {study.eval_protocol || "同口径消融对比"}
                          </small>
                        </div>
                        <div className="sotaScoreBox">
                          {study.sota_score && <code>{splitParen(study.sota_score)[0]}</code>}
                          {study.delta_text && (
                            <Badge tone="green">{splitParen(study.delta_text)[0]}</Badge>
                          )}
                        </div>
                      </div>
                      <div className="studySummaryGrid">
                        <div className="studySummaryItem">
                          <small>当前最优方案</small>
                          <strong>{study.sota_arm || "待记录"}</strong>
                        </div>
                        <div className="studySummaryItem">
                          <small>对照基线</small>
                          <strong>
                            {study.baseline_arm || "标准基线"}
                            {study.baseline_score ? `（${study.baseline_score}）` : ""}
                          </strong>
                        </div>
                        <div className="studySummaryItem wide">
                          <small>核心研究结论</small>
                          <p>{study.takeaways || "点击下方任意变体查看详细实验记录与证据。"}</p>
                        </div>
                      </div>
                      {renderArmsTable(study)}
                    </div>
                  ) : null}
                </div>
              ) : (
                <>
                  <FilterBar>
                    <Tabs
                      values={{
                        "": `全部 (${scopedStudies.length})`,
                        intact: "消融台账",
                        rsi: "自动科研与本地同步",
                      }}
                      value={srcFilter}
                      onChange={(v) => {
                        setSrcFilter(v);
                        arm("");
                      }}
                    />
                    <label className="search">
                      <Search size={13} />
                      <input
                        placeholder="搜索本方向子课题 / 方案"
                        value={q}
                        onChange={(e) => setQ(e.target.value)}
                      />
                    </label>
                    <span className="kbdHint">
                      <kbd>j</kbd>/<kbd>k</kbd> 切换子课题
                    </span>
                  </FilterBar>

                  <div className="researchStudiesWrap studiesTable">
                    <DataTable
                      heads={[
                        "子课题（中文标题）",
                        "当前最优方案",
                        "核心指标 / 基线",
                        "净提升 / 规模",
                        "记录数",
                        "最新关键结论",
                      ]}
                      colClasses={[
                        "",
                        "",
                        "numCol",
                        "numCol",
                        "numCol",
                        "",
                      ]}
                      data={filteredStudies}
                      active={study?.id}
                      choose={(row) => {
                        select(row.id);
                        arm("");
                      }}
                      render={(row) => {
                        const rowMap = findMapForStudy(row);
                        const titleZh = localizeStudyTitle(row, rowMap);
                        const gpus = studyGpuCount(row);
                        const [sotaMain, sotaSub] = splitParen(row.sota_score || "");
                        const [deltaMain, deltaSub] = splitParen(row.delta_text || "");
                        return [
                          <>
                            <div className="inline">
                              <strong className="clamp1" title={titleZh}>
                                {titleZh}
                              </strong>
                              {rowMap && <Badge tone="green">思路图</Badge>}
                              {gpus > 0 && <Badge tone="blue">{gpus} GPU</Badge>}
                            </div>
                            <small className="clamp1" title={row.eval_protocol}>
                              {row.latest_run_date ? `${row.latest_run_date} · ` : ""}
                              {row.eval_protocol}
                            </small>
                          </>,
                          <span className="clamp2" title={row.sota_arm}>
                            {row.sota_arm}
                          </span>,
                          <div className="metricStack">
                            <code className="nowrap" title={row.sota_score}>
                              {sotaMain}
                            </code>
                            <small
                              className="clamp1"
                              title={`${row.baseline_arm || ""} ${row.baseline_score || ""}`}
                            >
                              {sotaSub || row.baseline_score || row.baseline_arm}
                            </small>
                          </div>,
                          <div className="metricStack">
                            <Badge tone="green">{deltaMain}</Badge>
                            {deltaSub && <small>{deltaSub}</small>}
                          </div>,
                          <code className="nowrap">
                            {row.arms_count}
                            {Number(row.running_arms_count) > 0
                              ? ` / ${row.running_arms_count}↑`
                              : ""}
                          </code>,
                          <span className="clamp2" title={row.takeaways}>
                            {row.takeaways}
                          </span>,
                        ];
                      }}
                    />
                  </div>

                  {study && renderArmsTable(study)}
                </>
              )}
            </div>
          )}
        </div>

        {/* Right Sticky Sidebar: Live GPU Running Column (collapsed by default) */}
        {showGpuRail && (
          <aside className="researchGpuRail">
            {colabSummary.hasData && (
              <section className="railCard">
                <header className="railCardHead">
                  <div className="inline">
                    <StatusDot
                      status={colabSummary.totalBalance < 100 ? "offline" : "online"}
                    />
                    <strong>Colab 余额</strong>
                  </div>
                  <Badge tone={colabSummary.totalBalance < 100 ? "red" : "green"}>
                    {formatCu(colabSummary.totalBalance)} CU
                  </Badge>
                </header>
                <div style={{ display: "flex", flexDirection: "column", gap: "8px", paddingTop: "4px" }}>
                  {colabSummary.accounts.map((acc) => (
                    <div
                      key={acc.id}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: "8px",
                        fontSize: "12px",
                      }}
                    >
                      <span title={acc.label}>
                        <strong>{acc.shortLabel}</strong>
                        <small style={{ display: "block", opacity: 0.72 }}>
                          {acc.rate.toFixed(2)}/hr · {acc.active} 活跃
                        </small>
                      </span>
                      <Badge tone={acc.balance < 100 ? "red" : "green"}>
                        {formatCu(acc.balance)} CU
                      </Badge>
                    </div>
                  ))}
                  <div style={{ display: "flex", justifyContent: "flex-end", paddingTop: "2px" }}>
                    <CollectButton name="quota" label="刷新余额" />
                  </div>
                </div>
              </section>
            )}
            <section className="railCard">
              <header className="railCardHead">
                <div className="inline">
                  <span className="livePulse" />
                  <strong>GPU 在运行</strong>
                </div>
                <Badge tone={runningJobs.length > 0 ? "green" : ""}>
                  {runningJobs.length} 进程 · {liveHostCount} 台机
                </Badge>
              </header>

              {gpuGroups.length === 0 ? (
                <p className="railEmpty">当前无正在运行的 GPU 实验进程</p>
              ) : (
                <div className="gpuGroupList">
                  {gpuGroups.map((grp) => {
                    const isCollapsed = Boolean(collapsedGpuGroups[grp.key]);
                    const hostSummary = Object.entries(grp.hosts)
                      .sort((a, b) => b[1] - a[1])
                      .map(([h, c]) => `${h}×${c}`)
                      .join(" · ");
                    return (
                      <div className="gpuGroupBlock" key={grp.key}>
                        <button
                          type="button"
                          className="gpuGroupHead"
                          onClick={() =>
                            setCollapsedGpuGroups((prev) => ({
                              ...prev,
                              [grp.key]: !prev[grp.key],
                            }))
                          }
                        >
                          {isCollapsed ? (
                            <ChevronRight size={13} />
                          ) : (
                            <ChevronDown size={13} />
                          )}
                          <div className="gpuGroupTitle">
                            <strong className="clamp1" title={grp.label}>
                              {grp.label}
                            </strong>
                            <small className="clamp1">{hostSummary}</small>
                          </div>
                          <Badge tone="green">{grp.jobs.length} GPU</Badge>
                        </button>

                        {!isCollapsed && (
                          <div className="gpuGroupRows">
                            {grp.jobs.map((j) => {
                              const [, armTag] = splitJobLabel(j.job);
                              const gpuTag =
                                j.gpu_indices && j.gpu_indices !== "?"
                                  ? `G${j.gpu_indices}`
                                  : "GPU";
                              return (
                                <button
                                  key={j.id}
                                  type="button"
                                  className="gpuMiniRow"
                                  title={`${j.server} ${gpuTag} · ${j.job}`}
                                  onClick={() => jumpToJob(j)}
                                >
                                  <code className="gpuMiniHost">
                                    {j.server}
                                    <span>{gpuTag}</span>
                                  </code>
                                  <span className="gpuMiniArm">
                                    {armTag || grp.label}
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>

            <section className="railCard">
              <button
                type="button"
                className="railFoldHead"
                onClick={() => setShowAiRail((v) => !v)}
              >
                <div className="inline">
                  {showAiRail ? (
                    <ChevronDown size={13} />
                  ) : (
                    <ChevronRight size={13} />
                  )}
                  <Bot size={13} />
                  <strong>AI 会话</strong>
                </div>
                <Badge tone={runningAiCount > 0 ? "blue" : ""}>
                  {runningAiCount} 活跃 / {allLiveSessions.length}
                </Badge>
              </button>

              {showAiRail && (
                <div className="railAiList">
                  {runningResearchSessions.slice(0, 16).map((sess) => (
                    <button
                      key={sess.id}
                      type="button"
                      className="railAiRow"
                      title={`${sess.host ? `[${sess.host}] ` : ""}${cleanSessionTitle(sess.title)}`}
                      onClick={() => {
                        setActiveLineId(sess.lineId);
                        setDetailTab("map");
                        select("");
                        arm("");
                      }}
                    >
                      <StatusDot
                        status={sess.status === "running" ? "online" : "idle"}
                      />
                      <Badge tone="blue">{sess.host || sourceLabel(sess.source)}</Badge>
                      <span className="clamp1">
                        {sess.route ? `[${sess.route}] ${cleanSessionTitle(sess.title)}` : cleanSessionTitle(sess.title)}
                      </span>
                      <small className="nowrap">
                        {formatShortTime(sess.updated_at)}
                      </small>
                    </button>
                  ))}
                  {generalSessions.slice(0, 6).map((sess: LiveAISession) => (
                    <div
                      className="railAiRow muted"
                      key={sess.id}
                      title={cleanSessionTitle(sess.title)}
                    >
                      <StatusDot
                        status={sess.status === "running" ? "online" : "idle"}
                      />
                      <Badge>{sourceLabel(sess.source)}</Badge>
                      <span className="clamp1">
                        {cleanSessionTitle(sess.title)}
                      </span>
                      <small className="nowrap">
                        {formatShortTime(sess.updated_at)}
                      </small>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </aside>
        )}
      </div>

      {r && (
        <Drawer title={r.arm_name} close={() => arm("")}>
          <StatusBadge status={r.status} />
          <p>{r.single_change}</p>
          <h2>
            <code>{r.primary_metric}</code>
          </h2>
          {r.confound_warning && <p className="warn">{r.confound_warning}</p>}
          <h3>Seed 明细</h3>
          {parseRows(r.seed_details_json).length ? (
            <DataTable
              heads={["Seed", "状态", "分数", "主机 / 日志"]}
              colClasses={["nowrap", "nowrap", "numCol", ""]}
              data={parseRows(r.seed_details_json).map((v, i) => ({
                ...v,
                id: String(i),
              }))}
              render={(v) => [
                <code>{v.seed}</code>,
                <StatusBadge status={v.status} />,
                <code>{v.score}</code>,
                v.host + " " + (v.log_path || ""),
              ]}
            />
          ) : (
            <p>
              <code>
                {r.seeds_done} / {r.seeds_total}
              </code>{" "}
              · 尚无逐 Seed 记录
            </p>
          )}
          <h3>数据来源</h3>
          <code>{r.data_source}</code>
          {parseRows(r.artifacts_json).map((a) => (
            <Evidence key={a.path} a={a} />
          ))}
          <div className="actions">
            {Object.entries(actionLabels).map(([k, l], idx) => (
              <Button
                key={k}
                className={idx === 0 ? "primary" : ""}
                onClick={() => setPaseoAction(k)}
              >
                {l}（Paseo）
              </Button>
            ))}
          </div>
        </Drawer>
      )}
      {add && study && (
        <Modal title="记录消融变体" close={() => modal(false)}>
          <Form
            fields={[
              ["arm_name", "方案名称"],
              ["single_change", "唯一改动点", "long"],
              ["primary_metric", "核心指标"],
              ["aux_metric", "辅助指标"],
              ["delta_vs_baseline", "相对基线 Δ"],
              ["seeds_done", "已完成 Seed", "number"],
              ["seeds_total", "计划 Seed", "number"],
              [
                "status",
                "状态",
                ["queued", "running", "done", "failed", "discarded"],
              ],
              ["host_id", "主机", options(hosts, "name")],
              ["confound_warning", "混杂因素"],
              ["data_source", "数据来源"],
            ]}
            submit={async (v) => {
              await api("ablation/arms", "POST", { ...v, study_id: study.id });
              modal(false);
              refresh();
            }}
          />
        </Modal>
      )}
      {paseoAction && r && study && currentLine && (
        <PaseoDispatchModal
          initial={{
            title: `${actionLabels[paseoAction]} · ${r.arm_name}`,
            arm_id: r.id,
            prompt: `${actionLabels[paseoAction]}\n研究方向：${currentLine.title}\n子课题：${localizeStudyTitle(study)}\n评测协议：${study.eval_protocol}\n方案：${r.arm_name}\n唯一改动点：${r.single_change}\n指标：${r.primary_metric}（Δ ${r.delta_vs_baseline}）\nSeed 进度：${r.seeds_done}/${r.seeds_total}\n主机/来源：${r.host_id} / ${r.data_source}`,
          }}
          close={() => setPaseoAction("")}
        />
      )}
      {lineDispatch && currentLine && (
        <PaseoDispatchModal
          initial={{
            title:
              currentLine.kind === "engineering"
                ? `推进工程交付 · ${currentLine.title}`
                : currentLine.kind === "competition"
                  ? `推进比赛冲榜 · ${currentLine.title}`
                  : `推进研究方向 · ${currentLine.title}`,
            prompt:
              currentLine.kind === "engineering"
                ? `【自动工程交付 · eng-ship v2】\n工程项目：${currentLine.title}\n仓库路径：${currentLine.engineering?.local_path || ""}\n\n规则：\n1. 严格遵守 eng-ship v2（并行 worktree 轨道、照片级视觉与物理真实性双门禁、最多 2 轮三模型严审 Neon + Astra + Opus 5.5）；\n2. 仅使用 WAM 组可用非 H 算力（4090 / 4090-48 / 5090-12..15 / 5090D-1..6，仿真渲染带 --max-self-procs-per-gpu 2）；\n3. 验收通过后 rebase 合入 origin/main 并同步飞书工程群战报。\n\n本轮目标：\n`
                : currentLine.kind === "competition"
                  ? `【自动比赛冲榜 · compete-loop v2】\n比赛项目：${currentLine.title}\n\n规则：\n1. 严格锁死官方评测脚本 SHA-256，严禁写论文、严禁读特权状态；\n2. 开局先跑 compete watchdog --apply 与 compete status，租卡带 --max-self-procs-per-gpu 2；\n3. 走 probe → full → official_e2e 三段式漏斗，记录 --eval-split，撞瓶颈触发三模型 compete rethink。\n\n本轮冲榜指令：\n`
                  : `【自动科研 · research-loop v2】\n研究方向：${currentLine.title}\n\n规则：\n1. 严格遵守三模型白名单（Gemini 4 Neon + GPT-6.2 Astra + Claude Opus 5.5，禁止其他模型）；\n2. 仅使用 WAM 组可用非 H 算力（4090 / 4090-48 / 5090-12..15 / 5090D-1..6）或 Colab，严禁碰 H200 / H20 / 5090-16..19；\n3. 优先多路线并行 Fast-Probe → Full-Scale，每轮更新纯中文演进图与 status_card.json。\n\n本轮想探索的想法：\n`,
          }}
          close={() => setLineDispatch(false)}
        />
      )}
      {newRsiOpen && (
        <PaseoDispatchModal
          initial={{
            title: "开启新自动科研 / 工程 / 比赛任务",
            prompt: `【自动闭环任务启动 · 三模型白名单 Neon + Astra + Opus 5.5】\n请按任务性质自动匹配闭环：\n- 科研探索 → research-loop v2（deep-survey → pre-kickoff-review → Fast-Probe 并行赛马 → Full-Scale）；\n- 核心工程 → eng-ship v2（并行 worktree → 物理+视觉双门禁 → <=2 轮 eng-review → 推 main）；\n- 比赛冲榜 → compete-loop v2（compete init + audit-spec → watchdog + 多路线 race → official_e2e + pack）。\n仅使用 WAM 组可用非 H GPU（严禁碰 H200 / H20 / 5090-16..19）。\n\n本次需求或想法：\n`,
          }}
          close={() => setNewRsiOpen(false)}
        />
      )}
    </div>
  );
}
