import { seedProgress } from "../api/filters.mjs";
import { buildDynamicResearchLines } from "../api/researchLines.mjs";
import { formatShortTime } from "../api/time.mjs";
import { useEffect, useState } from "react";
import {
  ArrowLeft,
  Bot,
  ChevronDown,
  ChevronRight,
  Cpu,
  FolderKanban,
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

function modelLabel(s: LiveAISession): string {
  if (s.model && s.provider) {
    return `${s.provider} · ${s.model}`;
  }
  return s.model || s.provider || sourceLabel(s.source);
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

  // null = Overview Grid (总览大盘); string = Drill-down into that Project Line (分线详情)
  const [activeLineId, setActiveLineId] = useState<string | null>(null);
  const [srcFilter, setSrcFilter] = useState("");
  const [q, setQ] = useState("");
  const [s, select] = useState(initialId);
  const [id, arm] = useState("");
  const [add, modal] = useState(false);
  const [paseoAction, setPaseoAction] = useState<string>("");
  const [lineDispatch, setLineDispatch] = useState(false);
  const [showGeneralAI, setShowGeneralAI] = useState(false);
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
    if (srcFilter === "intact" && sid.startsWith("ark-")) return false;
    if (srcFilter === "ark" && !sid.startsWith("ark-")) return false;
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
  const runningAllCount =
    runningJobs.length +
    allLiveSessions.filter((x) => x.status === "running").length;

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
      {/* Top Live AI + GPU Telemetry Strip (always visible in Overview) */}
      <section className="liveStrip">
        <div className="liveStripHead">
          <div className="inline">
            <Sparkles size={14} className="brandIcon" />
            <strong>实时进行中（AI 会话与 GPU 作业）</strong>
            <Badge tone={runningAllCount > 0 ? "blue" : ""}>
              {runningJobs.length} GPU 在跑 ·{" "}
              {allLiveSessions.filter((x) => x.status === "running").length} AI
              运行中
            </Badge>
            <small>
              共聚合 {allLiveSessions.length} 个近 24h 活跃会话（ARK / Paseo /
              Codex / Claude / AGY）
            </small>
          </div>
          <div className="actions" style={{ margin: 0 }}>
            <Button className="primary" onClick={() => setNewRsiOpen(true)}>
              <Sparkles size={13} />
              对话开启自动科研
            </Button>
            <CollectButton name="intact" label="同步消融表" />
            <CollectButton name="ark" label="同步 ARK" />
          </div>
        </div>

        <div className="liveChips">
          {runningJobs.map((j) => (
            <button
              key={j.id}
              type="button"
              className="liveChip gpuRunning"
              onClick={() => {
                const hit = lines.find((l) =>
                  l.gpuJobs.some((g: LiveGPUJob) => g.id === j.id),
                );
                if (hit) {
                  setActiveLineId(hit.id);
                  select("");
                  arm("");
                }
              }}
            >
              <Cpu size={13} />
              <strong>{j.server}</strong>
              <code>GPU{j.gpu_indices}</code>
              <span className="clamp1">{j.job}</span>
              <Badge tone="green">
                {j.status === "running" ? "运行中" : "排队"}
              </Badge>
            </button>
          ))}
          {runningResearchSessions.slice(0, 6).map((sess) => (
            <button
              key={sess.id}
              type="button"
              className={"liveChip " + sess.status}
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
              <code>{modelLabel(sess)}</code>
              <span className="clamp1" title={sess.title}>
                {sess.title}
              </span>
              <small>{formatShortTime(sess.updated_at)}</small>
            </button>
          ))}
          {runningJobs.length === 0 && runningResearchSessions.length === 0 && (
            <small className="mutedText">
              当前无正在运行的 GPU 作业或活跃科研 AI 会话
            </small>
          )}
        </div>

        {generalSessions.length > 0 && (
          <div className="generalAiFold">
            <button
              type="button"
              className="foldToggle"
              onClick={() => setShowGeneralAI((v) => !v)}
            >
              {showGeneralAI ? (
                <ChevronDown size={13} />
              ) : (
                <ChevronRight size={13} />
              )}
              <Bot size={13} />
              <span>通用 / 工程会话（{generalSessions.length}）</span>
              <small>未命中科研项目线的本机 Paseo / Codex / Claude / AGY 会话</small>
            </button>
            {showGeneralAI && (
              <div className="generalAiList">
                {generalSessions.slice(0, 12).map((sess: LiveAISession) => (
                  <div className="generalAiRow" key={sess.id}>
                    <StatusDot
                      status={sess.status === "running" ? "online" : "idle"}
                    />
                    <Badge>{sourceLabel(sess.source)}</Badge>
                    <code className="nowrap">{modelLabel(sess)}</code>
                    <span className="clamp1" title={sess.title}>
                      {sess.title}
                    </span>
                    <small className="nowrap">
                      {sess.detail || formatShortTime(sess.updated_at)}
                    </small>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      {/* LEVEL 1: OVERVIEW GRID (总览大盘) */}
      {!currentLine ? (
        <>
          <FilterBar>
            <div className="inline">
              <FolderKanban size={15} className="brandIcon" />
              <strong>研究项目线总览（{lines.length} 条动态主线）</strong>
              <small>
                共 {allStudies.length} 个子课题 · {totalArmsAll} 条消融与实验记录
              </small>
            </div>
            <label className="search" style={{ marginLeft: "auto" }}>
              <Search size={13} />
              <input
                placeholder="搜索项目线 / 基准 / 方案 / 负责人"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </label>
          </FilterBar>

          <div className="researchOverviewGrid">
            {filteredOverviewLines.map((line) => {
              const hs = line.headlineStudy;
              const [sotaMain] = splitParen(hs?.sota_score || "");
              const aiModels = [
                ...new Set(
                  line.sessions
                    .map((x: LiveAISession) => modelLabel(x))
                    .filter(Boolean),
                ),
              ].slice(0, 2);
              return (
                <button
                  key={line.id}
                  type="button"
                  className={
                    "researchCard" + (line.hasLiveActivity ? " live" : "")
                  }
                  onClick={() => {
                    setActiveLineId(line.id);
                    setSrcFilter("");
                    setQ("");
                    select("");
                    arm("");
                  }}
                >
                  <div className="researchCardHead">
                    <Badge tone={line.hasLiveActivity ? "blue" : ""}>
                      {line.domain}
                    </Badge>
                    <div className="inline">
                      {line.gpuJobs.length > 0 && (
                        <Badge tone="green">
                          GPU 在跑 · {line.gpuJobs[0].server}
                        </Badge>
                      )}
                      {line.runningSessions > 0 && (
                        <Badge tone="blue">
                          {line.runningSessions} AI 运行中
                        </Badge>
                      )}
                      {!line.hasLiveActivity && line.runningArms > 0 && (
                        <Badge tone="amber">
                          {line.runningArms} 组进行中
                        </Badge>
                      )}
                    </div>
                  </div>

                  <h3>{line.title}</h3>
                  <p className="researchCardSub clamp1">{line.subtitle}</p>

                  {hs && (
                    <div className="researchCardSota">
                      <div>
                        <small>代表基准 / 最优方案</small>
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
                    {aiModels.length > 0 ? (
                      <span className="aiTagList">
                        <Bot size={12} />
                        {aiModels.join(" / ")}
                      </span>
                    ) : (
                      <small>点击进入分线详情 →</small>
                    )}
                  </div>
                </button>
              );
            })}
          </div>
        </>
      ) : (
        /* LEVEL 2: PROJECT LINE DRILL-DOWN (分线详情页) */
        <div className="researchDetail">
          <div className="researchLineBanner">
            <div>
              <div className="inline">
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
                  总览大盘
                </Button>
                <Badge tone="blue">{currentLine.domain}</Badge>
                <h2>{currentLine.title}</h2>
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
              <strong className="nowrap">本线活跃 AI 与 GPU：</strong>
              {currentLine.sessions.map((sess: LiveAISession) => (
                <span className="lineAiPill" key={sess.id}>
                  <StatusDot
                    status={sess.status === "running" ? "online" : "idle"}
                  />
                  <Badge tone="blue">{sourceLabel(sess.source)}</Badge>
                  <code>{modelLabel(sess)}</code>
                  <span className="clamp1">{sess.title}</span>
                  {Array.isArray(sess.gpu_jobs) &&
                    sess.gpu_jobs
                      .filter((j) => j.status === "running")
                      .map((j) => (
                        <Badge key={j.id} tone="green">
                          {j.server} GPU{j.gpu_indices} · {j.job}
                        </Badge>
                      ))}
                </span>
              ))}
            </div>
          )}

          <FilterBar>
            <Tabs
              values={{
                "": `全部 (${scopedStudies.length})`,
                intact: "INTACT 消融表",
                ark: "ARK 研究节点",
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
                "当前最优 / 最新节点",
                "核心指标 / 基线",
                "净提升 / 规模",
                "记录数",
                "最新关键结论",
              ]}
              colClasses={["", "", "numCol", "numCol", "numCol", ""]}
              data={filteredStudies}
              active={study?.id}
              choose={(row) => {
                select(row.id);
                arm("");
              }}
              render={(row) => {
                const [sotaMain, sotaSub] = splitParen(row.sota_score || "");
                const [deltaMain, deltaSub] = splitParen(row.delta_text || "");
                return [
                  <>
                    <strong className="clamp1" title={row.dataset_task}>
                      {row.dataset_task}
                    </strong>
                    <small className="clamp1" title={row.eval_protocol}>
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
                      <small className="warn">{row.confound_warning}</small>
                    )}
                  </>,
                  <code className="nowrap">{row.primary_metric}</code>,
                  <span className="clamp2" title={row.aux_metric}>
                    {row.aux_metric}
                  </span>,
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
            </>
          )}
        </div>
      )}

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
            prompt: `【对话式自动科研 · 先整理再推进】\n研究项目线：${currentLine.title}\n定位：${currentLine.subtitle}\n已有 ${currentLine.studies.length} 个子课题（${currentLine.armsTotal} 条实验记录），当前选中：${study?.dataset_task || ""}。\n\n执行协议：\n1. 先自动整理现状（运行 \`PYTHONPATH=/opt/drover python3 -m research_engine organize ...\` 或读取已有账本/远端结果），梳理基线、已跑 Arm 与失败教训并同步到 Drover /research，不重跑已完成的 Arm；\n2. 基于我的数学框架与调研对比要求，自动更新 \`docs/research_campaigns/<slug>/math_framework.md\` 与 \`campaign.yaml\`（冻结评测脚本与基线，无需我手写 YAML）；\n3. 选卡必须走 \`PYTHONPATH=/opt/drover python3 -m research_engine gpu-probe\`（严禁使用 5090D / H20-4 / H20-96-4），启动/监控/早停/回写指标交由 \`research_engine\` 确定性记录。\n\n我的本轮科研指令：\n（在这里直接写你想调研对比的方向、数学框架调整或实验目标）`,
          }}
          close={() => setLineDispatch(false)}
        />
      )}
      {newRsiOpen && (
        <PaseoDispatchModal
          initial={{
            title: "自动科研对话（先整理现状再推进）",
            prompt: `【对话式自动科研 · Auto-Organize First】\n请按以下闭环推进本次自动科研：\n1. 先自动整理：根据我下方提到的课题/仓库/远端目录，运行 \`PYTHONPATH=/opt/drover python3 -m research_engine organize <源目录或HOST:/路径> /home/drover/embodied/docs/research_campaigns/<课题名>\` 自动梳理已有代码、基线、历史 Arm 指标与失败坑位，同步到 Drover /research；\n2. 调研与数学框架对齐：结合我的自然语言要求做文献/方案横向对比，自动维护 \`math_framework.md\` 与 \`campaign.yaml\`（冻结评测脚本与基线，无需我手填 YAML）；\n3. 安全选卡与完整验证：用 \`PYTHONPATH=/opt/drover python3 -m research_engine gpu-probe\` 在 WAM 允许卡池中选卡（绝不触碰 5090D / H20-4 / H20-96-4），跑完后将真实结果与失败记录如实写入账本并同步 Drover /research。\n\n我的科研目标与数学框架想法：\n`,
          }}
          close={() => setNewRsiOpen(false)}
        />
      )}
    </div>
  );
}
