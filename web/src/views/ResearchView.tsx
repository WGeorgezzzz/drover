import { seedProgress } from "../api/filters.mjs";
import {
  buildDynamicResearchLines,
  classifyResearchLine,
  studyRecencyKey,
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
} from "lucide-react";
import {
  api,
  artifact,
  parseRows,
  refresh,
  rows,
  selected,
  useData,
  type Row,
} from "../api/client";
import {
  Badge,
  CollectButton,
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
} from "../components/ui";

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
  detail?: string;
}

interface LiveResearchPayload {
  captured_at?: string;
  sessions?: LiveAISession[];
  running_jobs?: LiveGPUJob[];
  anchors?: Array<{ uid: string; kind: string; title: string }>;
}

interface ResearchEvolutionMapItem {
  campaign_id: string;
  dir_name: string;
  title: string;
  dataset_task?: string;
  problem_plain?: string;
  best_progress_plain?: string;
  ruled_out_plain?: string;
  next_step_plain?: string;
  nodes_count?: number;
  elites_count?: number;
  updated_at?: string;
  map_url: string;
}

interface ResearchMapsPayload {
  maps?: ResearchEvolutionMapItem[];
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

function modelLabel(s: LiveAISession): string {
  const prov = (s.provider || "").trim();
  const model = (s.model || "").trim();
  if (model && prov && model.toLowerCase() !== prov.toLowerCase()) {
    return model;
  }
  if (model && model.toLowerCase() !== sourceLabel(s.source).toLowerCase() && model.toLowerCase() !== "antigravity") {
    return model;
  }
  return "";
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
  const allStudies = rows("ablation/studies"),
    hosts = rows("hosts"),
    liveData = useData<LiveResearchPayload>("research/live", {}),
    mapsData = useData<ResearchMapsPayload>("research/maps", { maps: [] }),
    initialId = selected();

  // null = Overview (项目线总览); string = Drill-down into that Project Line (分线详情)
  const [activeLineId, setActiveLineId] = useState<string | null>(null);
  const [srcFilter, setSrcFilter] = useState("");
  const [q, setQ] = useState("");
  const [s, select] = useState(initialId);
  const [id, arm] = useState("");
  const [add, modal] = useState(false);
  const [paseoAction, setPaseoAction] = useState<string>("");
  const [lineDispatch, setLineDispatch] = useState(false);
  const [showAiRail, setShowAiRail] = useState(false);
  const [showGpuRail, setShowGpuRail] = useState(false);
  const [activeOverviewMap, setActiveOverviewMap] = useState<string>("");
  const [showAllMaps, setShowAllMaps] = useState(false);
  const [detailTab, setDetailTab] = useState<"map" | "table">("map");
  const [collapsedGpuGroups, setCollapsedGpuGroups] = useState<Record<string, boolean>>({});
  const [newRsiOpen, setNewRsiOpen] = useState(false);

  const evolutionMaps: ResearchEvolutionMapItem[] = Array.isArray(mapsData?.maps)
    ? mapsData.maps
    : [];

  const findMapForStudy = (st: Row | null | undefined): ResearchEvolutionMapItem | null => {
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

  const findMapsForLine = (line: any): ResearchEvolutionMapItem[] => {
    if (!line || !evolutionMaps.length) return [];
    const matched: ResearchEvolutionMapItem[] = [];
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
      const hay =
        `${st.dataset_task || ""} ${st.sota_arm || ""} ${st.owner || ""} ${st.takeaways || ""}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });

  const study = filteredStudies.find((x) => x.id === s) || filteredStudies[0];
  const lineMaps = currentLine ? findMapsForLine(currentLine) : [];
  const activeDetailMap =
    findMapForStudy(study) || (lineMaps.length > 0 ? lineMaps[0] : null);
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

  const totalArmsAll = allStudies.reduce(
    (sum, st) => sum + (Number(st.arms_count) || 0),
    0,
  );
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
      grp = { key, label: key, jobs: [], hosts: {} };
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
      const lid = classifyResearchLine(targetStudy, liveData?.anchors || []);
      setActiveLineId(lid);
      select(targetStudy.id);
      arm("");
      return;
    }
    const hit = lines.find((l) =>
      l.gpuJobs.some((g: LiveGPUJob) => g.id === j.id),
    );
    if (hit) {
      setActiveLineId(hit.id);
      select("");
      arm("");
    }
  };

  const filteredOverviewLines = q.trim()
    ? lines.filter((l) => {
        const needle = q.trim().toLowerCase();
        const hay =
          `${l.title} ${l.subtitle} ${l.domain} ` +
          l.studies
            .map((st: Row) => `${st.dataset_task} ${st.sota_arm} ${st.owner}`)
            .join(" ");
        return hay.toLowerCase().includes(needle);
      })
    : lines;

  return (
    <div className="researchRoot">
      {/* Slim Top Command Bar (research-first; GPU rail hidden by default) */}
      <div className="researchCommandBar">
        <div className="inline">
          {!currentLine ? (
            <>
              <strong style={{ fontSize: "13.5px" }}>
                研究大方向（{lines.length}）
              </strong>
              <span className="researchMetaText">
                {allStudies.length} 子课题 · {evolutionMaps.length} 份演进图
              </span>
            </>
          ) : (
            <>
              <Button
                className="ghost"
                onClick={() => {
                  setActiveLineId(null);
                  setSrcFilter("");
                  setQ("");
                  select("");
                  arm("");
                }}
              >
                <ArrowLeft size={14} />
                返回总览
              </Button>
              <span className="researchMetaText">
                {currentLine.title}
              </span>
            </>
          )}
        </div>

        <div className="actions" style={{ margin: 0 }}>
          {!currentLine && (
            <label className="search">
              <Search size={13} />
              <input
                placeholder="搜索研究方向 / 方案"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </label>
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
            开启自动科研
          </Button>
          <CollectButton name="research" label="刷新研究进展" />
        </div>
      </div>

      {/* Main Content (full width by default; optional GPU rail when toggled on) */}
      <div className={showGpuRail ? "researchSplit" : "researchSplit singleCol"}>
        <div className="researchMain">
          {/* Embedded Interactive Evolution Map Showcase on Overview */}
          {!currentLine && evolutionMaps.length > 0 && (
            <section className="evoShowcaseCard">
              <div className="evoShowcaseHead">
                <div className="inline">
                  <GitBranch size={15} />
                  <strong>自动科研纯中文演进图（{evolutionMaps.length}）</strong>
                  <span className="researchMetaText">点击直接内嵌查看大白话研究总结与演进脉络</span>
                </div>
                <div className="evoPillRow">
                  {(showAllMaps ? evolutionMaps : evolutionMaps.slice(0, 8)).map((m) => {
                    const isOpen = activeOverviewMap === m.dir_name;
                    return (
                      <button
                        key={m.dir_name}
                        type="button"
                        className={`evoPill ${isOpen ? "active" : ""}`}
                        onClick={() => setActiveOverviewMap(isOpen ? "" : m.dir_name)}
                        title={`${m.title}（${m.nodes_count || 0} 个探索节点）`}
                      >
                        {m.title}
                        {m.nodes_count > 0 ? ` · ${m.nodes_count}` : ""}
                      </button>
                    );
                  })}
                  {evolutionMaps.length > 8 && (
                    <button
                      type="button"
                      className="evoPill"
                      onClick={() => setShowAllMaps((v) => !v)}
                    >
                      {showAllMaps ? "收起历史" : `展开全部 (${evolutionMaps.length})`}
                    </button>
                  )}
                </div>
              </div>
              {activeOverviewMap && (() => {
                const sel = evolutionMaps.find((m) => m.dir_name === activeOverviewMap);
                if (!sel) return null;
                return (
                  <div className="evoEmbedWrap">
                    <div className="evoEmbedBar">
                      <strong>{sel.title}</strong>
                      <div className="inline">
                        <a
                          href={sel.map_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="evoExtLink"
                        >
                          <ExternalLink size={12} /> 新窗口全屏打开
                        </a>
                        <Button className="ghost" onClick={() => setActiveOverviewMap("")}>
                          收起
                        </Button>
                      </div>
                    </div>
                    <iframe
                      title={sel.title}
                      src={sel.map_url}
                      className="evoIframe"
                    />
                  </div>
                );
              })()}
            </section>
          )}

          {/* LEVEL 1: OVERVIEW (研究大方向总览 · 差别大的新方向独立开大标题) */}
          {!currentLine ? (
            <div className="researchOverviewGrid">
              {filteredOverviewLines.map((line) => {
                const hs = line.headlineStudy;
                const ls = line.latestStudy;
                const lineEvoMaps = findMapsForLine(line);
                const primaryMap = lineEvoMaps[0] || null;
                const showLatestSeparately = ls && hs && ls.id !== hs.id;
                const [sotaMain] = splitParen(hs?.sota_score || "");
                return (
                  <button
                    key={line.id}
                    type="button"
                    className="researchCard"
                    onClick={() => {
                      setActiveLineId(line.id);
                      setDetailTab(lineEvoMaps.length > 0 ? "map" : "table");
                      setSrcFilter("");
                      setQ("");
                      select("");
                      arm("");
                    }}
                  >
                    <div className="researchCardHead">
                      <Badge>{line.domain}</Badge>
                      <div className="inline">
                        {primaryMap && (
                          <Badge tone="green">
                            演进图
                          </Badge>
                        )}
                        {line.latestActivity && (
                          <small className="monoStat">
                            {line.latestActivity}
                          </small>
                        )}
                      </div>
                    </div>

                    <h3>{line.title}</h3>
                    <p className="researchCardSub clamp2">
                      {primaryMap?.best_progress_plain || line.subtitle}
                    </p>

                    {showLatestSeparately && (
                      <div className="researchCardSota">
                        <div>
                          <small>
                            最新启动 · {studyRecencyKey(ls)}
                          </small>
                          <strong className="clamp1" title={ls.dataset_task}>
                            {ls.dataset_task}
                          </strong>
                          <span className="clamp1" title={ls.takeaways}>
                            {ls.sota_arm} · {ls.arms_count} 组
                          </span>
                        </div>
                        <div className="sotaScoreBox">
                          <Badge
                            tone={
                              Number(ls.running_arms_count) > 0 ||
                              ls.sota_score === "运行中"
                                ? "green"
                                : "blue"
                            }
                          >
                            {ls.sota_score || "最新"}
                          </Badge>
                        </div>
                      </div>
                    )}

                    {hs && (
                      <div className="researchCardSota">
                        <div>
                          <small>
                            代表基准 / 最优方案 · {studyRecencyKey(hs)}
                          </small>
                          <strong className="clamp1" title={hs.dataset_task}>
                            {hs.dataset_task}
                          </strong>
                          <span className="clamp1" title={hs.sota_arm}>
                            {hs.sota_arm}
                          </span>
                        </div>
                        {sotaMain && (
                          <div className="sotaScoreBox">
                            <code>{sotaMain}</code>
                            {hs.delta_text && (
                              <Badge tone="green">
                                {splitParen(hs.delta_text)[0]}
                              </Badge>
                            )}
                          </div>
                        )}
                      </div>
                    )}

                    <div className="researchCardFoot">
                      <span className="monoStat">
                        {line.studies.length} 子课题 · {line.armsTotal} 实验/节点
                      </span>
                      <small>进入分线 →</small>
                    </div>
                  </button>
                );
              })}
            </div>
          ) : (
            /* LEVEL 2: PROJECT LINE DRILL-DOWN (分线详情页) */
            <div className="researchDetail">
              <div className="researchLineBanner">
                <div>
                  <div className="inline">
                    <Badge>{currentLine.domain}</Badge>
                    <h2>{currentLine.title}</h2>
                    {currentLine.gpuJobs.length > 0 && (
                      <Badge tone="green">
                        {currentLine.gpuJobs.length} GPU 在跑 ·{" "}
                        {currentLine.gpuHostSummary}
                      </Badge>
                    )}
                  </div>
                  <small>
                    {currentLine.subtitle} · {currentLine.studies.length} 个子课题 ·{" "}
                    {currentLine.armsTotal} 条实验记录
                  </small>
                </div>
                <div className="actions" style={{ margin: 0 }}>
                  {activeDetailMap && (
                    <Tabs
                      values={{ map: "研究演进图", table: "实验明细表" }}
                      value={detailTab}
                      onChange={(v) => setDetailTab(v as "map" | "table")}
                    />
                  )}
                  <Button
                    className="primary"
                    onClick={() => setLineDispatch(true)}
                  >
                    继续推进本方向
                  </Button>
                </div>
              </div>

              {activeDetailMap && detailTab === "map" && (
                <div className="evoEmbedWrap">
                  <div className="evoEmbedBar">
                    <div className="inline">
                      <GitBranch size={14} />
                      <strong>{activeDetailMap.title}</strong>
                      {lineMaps.length > 1 && (
                        <div className="evoPillRow">
                          {lineMaps.map((m) => (
                            <button
                              key={m.dir_name}
                              type="button"
                              className={`evoPill ${activeDetailMap.dir_name === m.dir_name ? "active" : ""}`}
                              onClick={() => {
                                const hit = scopedStudies.find(
                                  (st) =>
                                    String(st.id || "").toLowerCase().replace(/^rsi-/, "") ===
                                    m.campaign_id.toLowerCase(),
                                );
                                if (hit) select(hit.id);
                              }}
                            >
                              {m.title}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                    <a
                      href={activeDetailMap.map_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="evoExtLink"
                    >
                      <ExternalLink size={12} /> 新窗口全屏打开
                    </a>
                  </div>
                  <iframe
                    title={activeDetailMap.title}
                    src={activeDetailMap.map_url}
                    className="evoIframe"
                  />
                </div>
              )}

              {(!activeDetailMap || detailTab === "table") && (
              <>

              {currentLine.sessions.length > 0 && (
                <div className="lineAiStrip">
                  <strong className="nowrap">本线活跃 AI：</strong>
                  {currentLine.sessions.map((sess: LiveAISession) => (
                    <span className="lineAiPill" key={sess.id}>
                      <StatusDot
                        status={sess.status === "running" ? "online" : "idle"}
                      />
                      <Badge tone="blue">{sourceLabel(sess.source)}</Badge>
                      <span className="clamp1">
                        {cleanSessionTitle(sess.title)}
                      </span>
                    </span>
                  ))}
                </div>
              )}

              <FilterBar>
                <Tabs
                  values={{
                    "": `全部 (${scopedStudies.length})`,
                    intact: "INTACT 消融表",
                    rsi: "本地消融与自动科研",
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
                    placeholder="搜索本线子课题 / 方案 / 负责人"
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
                    "子课题 / 评测协议",
                    "GPU",
                    "当前最优 / 最新节点",
                    "核心指标 / 基线",
                    "净提升 / 规模",
                    "记录数",
                    "最新关键结论",
                  ]}
                  colClasses={[
                    "",
                    "nowrap",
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
                    const gpus = studyGpuCount(row);
                    const [sotaMain, sotaSub] = splitParen(row.sota_score || "");
                    const [deltaMain, deltaSub] = splitParen(
                      row.delta_text || "",
                    );
                    return [
                      <>
                        <strong className="clamp1" title={row.dataset_task}>
                          {row.dataset_task}
                        </strong>
                        <small className="clamp1" title={row.eval_protocol}>
                          {row.latest_run_date
                            ? `${row.latest_run_date} · `
                            : ""}
                          {row.eval_protocol}
                        </small>
                      </>,
                      gpus > 0 ? (
                        <Badge tone="green">{gpus} GPU</Badge>
                      ) : (
                        <span className="mutedText">—</span>
                      ),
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

              {study && (
                <>
                  <div className="subhead">
                    <div>
                      <h2>同口径消融 / 实验明细</h2>
                      <small>
                        {study.dataset_task} · {study.eval_protocol}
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
                            <small className="warn">
                              {row.confound_warning}
                            </small>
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
              )}
              </>
              )}
            </div>
          )}
        </div>

        {/* Right Sticky Sidebar: Live GPU Running Column (collapsed by default) */}
        {showGpuRail && (
        <aside className="researchGpuRail">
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
                {runningResearchSessions.slice(0, 6).map((sess) => (
                  <button
                    key={sess.id}
                    type="button"
                    className="railAiRow"
                    title={cleanSessionTitle(sess.title)}
                    onClick={() => {
                      setActiveLineId(sess.lineId);
                      select("");
                      arm("");
                    }}
                  >
                    <StatusDot
                      status={sess.status === "running" ? "online" : "idle"}
                    />
                    <Badge tone="blue">{sourceLabel(sess.source)}</Badge>
                    <span className="clamp1">
                      {cleanSessionTitle(sess.title)}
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
            prompt: `${actionLabels[paseoAction]}\n项目线：${currentLine.title}\n研究：${study.dataset_task}\n评测协议：${study.eval_protocol}\n方案：${r.arm_name}\n唯一改动点：${r.single_change}\n指标：${r.primary_metric}（Δ ${r.delta_vs_baseline}）\nSeed 进度：${r.seeds_done}/${r.seeds_total}\n主机/来源：${r.host_id} / ${r.data_source}`,
          }}
          close={() => setPaseoAction("")}
        />
      )}
      {lineDispatch && currentLine && (
        <PaseoDispatchModal
          initial={{
            title: `推进研究方向 · ${currentLine.title}`,
            prompt: `【自动科研 · 主模型 Gemini 4 Neon】\n研究方向：${currentLine.title}\n\n规则：\n1. 主模型默认用 Gemini 4 Neon，只有四模型审查阶段才同时启用 Neon + GPT-6.2 Astra + Claude Opus 5.5 + MiniMax M4；\n2. 仅使用 4090 系列算力或 CPU（严禁碰 H200 / H20 / 5090D），每轮自动更新纯中文大白话演进图（evolution_map.html）；\n3. 汇报只用纯中文大白话讲研究进展与直观结论，不报 GPU 调度细节，不用编号；若探索方向与本大标题差别很大，单独新开大标题课题。\n\n本轮想探索的想法：\n`,
          }}
          close={() => setLineDispatch(false)}
        />
      )}
      {newRsiOpen && (
        <PaseoDispatchModal
          initial={{
            title: "开启新自动科研课题（独立大标题）",
            prompt: `【端到端自动科研 · 先看领域再选会 · 主模型 Gemini 4 Neon】\n请按以下链路推进：\n1. 先调用 research_engine radar 做纯中文大白话领域调研，再匹配主/备会议；\n2. 与现有大方向差别较大时，自动使用独立 track_id 与新大标题，不混入旧大方向；\n3. 内环统一用 Gemini 4 Neon（MAP-Elites + 新颖度预筛 + 仅用 4090 或 CPU），每轮自动生成纯中文大白话演进图并嵌入 Drover /research；\n4. 验证与审稿阶段出动四模型审查（Gemini 4 Neon + GPT-6.2 Astra + Claude Opus 5.5 + MiniMax M4）；写作严格融合个人正式已发表作品风格 + 同方向高质量范文风格。\n\n我想调研的领域或核心想法：\n`,
          }}
          close={() => setNewRsiOpen(false)}
        />
      )}
    </div>
  );
}
