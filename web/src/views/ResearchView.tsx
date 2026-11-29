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
    initialId = selected();

  // null = Overview (最新实验时间轴 / 项目线总览); string = Drill-down into that Project Line (分线详情)
  const [activeLineId, setActiveLineId] = useState<string | null>(null);
  const [overviewMode, setOverviewMode] = useState<"recent" | "lines">("recent");
  const [srcFilter, setSrcFilter] = useState("");
  const [q, setQ] = useState("");
  const [s, select] = useState(initialId);
  const [id, arm] = useState("");
  const [add, modal] = useState(false);
  const [paseoAction, setPaseoAction] = useState<string>("");
  const [lineDispatch, setLineDispatch] = useState(false);
  const [showAiRail, setShowAiRail] = useState(false);
  const [collapsedGpuGroups, setCollapsedGpuGroups] = useState<Record<string, boolean>>({});
  const [newRsiOpen, setNewRsiOpen] = useState(false);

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

  const lineById = new Map(lines.map((l) => [l.id, l]));
  const recentStudies = [...allStudies]
    .sort((a, b) => studyRecencyKey(b).localeCompare(studyRecencyKey(a)))
    .filter((st) => {
      if (!q.trim()) return true;
      const needle = q.trim().toLowerCase();
      const lid = classifyResearchLine(st, liveData?.anchors || []);
      const lineTitle = lineById.get(lid)?.title || "";
      const hay =
        `${st.dataset_task || ""} ${st.sota_arm || ""} ${st.owner || ""} ${st.takeaways || ""} ${lineTitle}`.toLowerCase();
      return hay.includes(needle);
    });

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
      {/* Slim Top Command Bar (never blocks main content) */}
      <div className="researchCommandBar">
        <div className="inline">
          {!currentLine ? (
            <Tabs
              values={{
                recent: `最新实验 · 倒序 (${allStudies.length})`,
                lines: `项目线总览 (${lines.length})`,
              }}
              value={overviewMode}
              onChange={(v) => setOverviewMode(v as "recent" | "lines")}
            />
          ) : (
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
          )}
          <span className="researchMetaText">
            {totalArmsAll} 条记录 · {runningJobs.length} GPU 进程（{liveHostCount} 台机）
          </span>
        </div>

        <div className="actions" style={{ margin: 0 }}>
          {!currentLine && (
            <label className="search">
              <Search size={13} />
              <input
                placeholder="搜索实验名 / 项目线 / 方案"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </label>
          )}
          <Button className="primary" onClick={() => setNewRsiOpen(true)}>
            <Sparkles size={13} />
            对话开启自动科研
          </Button>
          <CollectButton name="research" label="刷新增量并整理消融" />
          <CollectButton name="intact" label="同步飞书消融表" />
        </div>
      </div>

      {/* 2-Column Split: Left = Important Research Content | Right = Dedicated Live GPU Rail */}
      <div className="researchSplit">
        <div className="researchMain">
          {/* LEVEL 1: OVERVIEW (最新实验时间轴 / 项目线总览) */}
          {!currentLine ? (
            overviewMode === "recent" ? (
              <div className="researchStudiesWrap">
                <DataTable
                  heads={[
                    "最新时间",
                    "子课题 / 实验名",
                    "所属主线",
                    "GPU 进程",
                    "最优 / 运行方案",
                    "核心指标",
                    "记录数",
                    "最新关键结论",
                  ]}
                  colClasses={[
                    "nowrap",
                    "",
                    "nowrap",
                    "nowrap",
                    "",
                    "numCol",
                    "numCol",
                    "",
                  ]}
                  data={recentStudies}
                  choose={(row) => {
                    const lid = classifyResearchLine(
                      row,
                      liveData?.anchors || [],
                    );
                    setActiveLineId(lid);
                    setSrcFilter("");
                    setQ("");
                    select(row.id);
                    arm("");
                  }}
                  render={(row) => {
                    const rec = studyRecencyKey(row);
                    const lid = classifyResearchLine(
                      row,
                      liveData?.anchors || [],
                    );
                    const ln = lineById.get(lid);
                    const gpus = studyGpuCount(row);
                    const isRunning =
                      gpus > 0 ||
                      Number(row.running_arms_count) > 0 ||
                      row.sota_score === "运行中";
                    const [sotaMain, sotaSub] = splitParen(row.sota_score || "");
                    const [deltaMain] = splitParen(row.delta_text || "");
                    return [
                      <div className="inline">
                        {gpus > 0 && <span className="livePulse" />}
                        <code className="nowrap">{rec || "—"}</code>
                      </div>,
                      <>
                        <strong className="clamp1" title={row.dataset_task}>
                          {row.dataset_task}
                        </strong>
                        <small className="clamp1" title={row.eval_protocol}>
                          {row.eval_protocol}
                        </small>
                      </>,
                      <Badge>{ln?.domain || lid}</Badge>,
                      gpus > 0 ? (
                        <Badge tone="green">{gpus} GPU</Badge>
                      ) : isRunning ? (
                        <Badge tone="amber">进行中</Badge>
                      ) : (
                        <span className="mutedText">—</span>
                      ),
                      <span className="clamp2" title={row.sota_arm}>
                        {row.sota_arm || "—"}
                      </span>,
                      <div className="metricStack">
                        {sotaMain === "运行中" ? (
                          <Badge tone="green">运行中</Badge>
                        ) : (
                          <code className="nowrap" title={row.sota_score}>
                            {sotaMain || "—"}
                          </code>
                        )}
                        {deltaMain ? (
                          <Badge tone="green">{deltaMain}</Badge>
                        ) : sotaSub ? (
                          <small className="clamp1">{sotaSub}</small>
                        ) : null}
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
            ) : (
              <div className="researchOverviewGrid">
                {filteredOverviewLines.map((line) => {
                  const hs = line.headlineStudy;
                  const ls = line.latestStudy;
                  const showLatestSeparately = ls && hs && ls.id !== hs.id;
                  const [sotaMain] = splitParen(hs?.sota_score || "");
                  return (
                    <button
                      key={line.id}
                      type="button"
                      className="researchCard"
                      onClick={() => {
                        setActiveLineId(line.id);
                        setSrcFilter("");
                        setQ("");
                        select("");
                        arm("");
                      }}
                    >
                      <div className="researchCardHead">
                        <Badge>{line.domain}</Badge>
                        <div className="inline">
                          {line.gpuJobs.length > 0 && (
                            <Badge tone="green" title={line.gpuHostSummary}>
                              {line.gpuJobs.length} GPU 在跑
                            </Badge>
                          )}
                          {line.runningSessions > 0 && (
                            <Badge tone="blue">
                              {line.runningSessions} AI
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
                      <p className="researchCardSub clamp1">{line.subtitle}</p>

                      {line.gpuJobs.length > 0 && (
                        <div className="researchCardGpuBar">
                          <span className="livePulse" />
                          <Cpu size={12} />
                          <strong className="nowrap">
                            {line.gpuJobs.length} GPU 进程
                          </strong>
                          <small className="clamp1">{line.gpuHostSummary}</small>
                        </div>
                      )}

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
            )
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
                  <Button
                    className="primary"
                    onClick={() => setLineDispatch(true)}
                  >
                    派发到 Paseo
                  </Button>
                </div>
              </div>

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

              <div className="researchStudiesWrap">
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
                  <div className="researchStudiesWrap">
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
                        <strong>{row.arm_name}</strong>,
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
            </div>
          )}
        </div>

        {/* Right Sticky Sidebar: Dedicated Live GPU Running Column */}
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
            title: `推进研究项目线 · ${currentLine.title}`,
            prompt: `【对话式自动科研 · 高自主度探索】\n研究项目线：${currentLine.title}（${currentLine.studies.length} 个子课题 / ${currentLine.armsTotal} 条记录）。\n\n仅守 3 条硬底线，其余充分自主：\n1. 资源合规：选卡用 \`PYTHONPATH=/opt/drover python3 -m research_engine gpu-probe\`，绝不碰 5090D / H20-4 / H20-96-4，不抢占同组进程；\n2. 评测诚实：不偷偷改原有基线/评测脚本（觉得旧评测有缺陷可新建补充诊断评测并单列）；\n3. 证据留痕：所有成功、翻车与新架构提案如实入账并同步 Drover /research。\n\n行动自主权：先按需用 \`research_engine organize\` 自动整理已有现状避免重复跑；探索期鼓励先诊断、联网调研对比、大步重构甚至质疑/推翻旧数学框架（先打穿上限，有效后再拆解消融）。\n\n我的本轮科研想法：\n`,
          }}
          close={() => setLineDispatch(false)}
        />
      )}
      {newRsiOpen && (
        <PaseoDispatchModal
          initial={{
            title: "自动科研对话（高自主度探索）",
            prompt: `【对话式自动科研 · 自由探索 / 框架共研 / 严格消融】\n仅守 3 条硬底线，其余把思考与架构主动权交给你：\n1. 资源合规：用 \`PYTHONPATH=/opt/drover python3 -m research_engine gpu-probe\` 在 WAM 卡池选卡（绝不碰 5090D / H20-4 / H20-96-4，不杀别人进程）；\n2. 评测诚实：不静默篡改原基线/评测脚本（如发现评测本身有缺陷，可另建补充评测单列）；\n3. 证据留痕：用 \`research_engine\` 自动整理已有现状、记录探索与失败并同步到 Drover /research（无需我手写 YAML）。\n\n鼓励发挥主观能动性：不强制先有数学公式，可先诊断失败案例/调研论文再反推框架；若证据显示当前框架存在结构性上限，直接提出反证与替代数学架构；探索期允许跨模块大改，先打穿再做归因消融。\n\n我的科研痛点、目标或数学想法：\n`,
          }}
          close={() => setNewRsiOpen(false)}
        />
      )}
    </div>
  );
}
