/**
 * Dynamic Research Project-Line builder.
 * Adapts automatically to live ARK Studio topics, Auto-Research tasks (T-0020+),
 * INTACT ablation families, and live AI/GPU sessions across ARK, Paseo, Codex, Claude, and AGY.
 */

const CORE_LINE_DEFS = [
  {
    id: "intact-core",
    title: "INTACT / SADL 表征与策略基准",
    subtitle: "handover_block · shake_bottle · 4-Task · Flow MP · 因子图",
    domain: "WAM 算法主线",
    order: 10,
  },
  {
    id: "rgbd-intact",
    title: "RGB-D 深度表征与 INTACT",
    subtitle: "rgbd-intact-ablation · rgbd-robotwin · 非对称深度融合与抗空洞",
    domain: "RGB-D 多模态主线",
    order: 12,
  },
  {
    id: "vla-posttrain",
    title: "VLA 后训练与 Flow-RL",
    subtitle: "vla-posttrain · vla-flow-rl · ReinFlow / DSRL / RECAP",
    domain: "VLA 后训练主线",
    order: 14,
  },
  {
    id: "intact-goalfree",
    title: "GoalFree 与跨任务泛化",
    subtitle: "GoalFree v1 六物体 / 双瓶 · Five-Lines No-Goal · NieWorkcell",
    domain: "WAM 泛化主线",
    order: 15,
  },
  {
    id: "intact-multitask",
    title: "多任务与架构基线（ClickBell / OpenWAM）",
    subtitle: "ClickBell · MFMT · CLN-TD90 · OpenWAM 50任务 · 弱任务诊断",
    domain: "WAM 多任务主线",
    order: 18,
  },
  {
    id: "intact-dagger-rl",
    title: "INTACT-DAgger-RL（在线 DAgger & 后置 RL）",
    subtitle: "T-0020 冻结表征多轮失败回滚 DAgger · Held-Out C2R",
    domain: "Auto-Research · T-0020",
    order: 20,
  },
  {
    id: "jepa-ttt",
    title: "JEPA-TTT（测试时持久化适应）",
    subtitle: "T-0009 潜空间动力学 LoRA 测试时自适应 · 4-Task TTT",
    domain: "Auto-Research · T-0009",
    order: 25,
  },
  {
    id: "tactile",
    title: "视触觉与盲插拔（VT-JEPA / VLaRL-Tactile）",
    subtitle: "T-0021 解耦双流视触仲裁 · T-0011 残差 RL · TacSL",
    domain: "触觉表征 × 闭环控制",
    order: 30,
  },
  {
    id: "humanoid-real",
    title: "双臂与人形真机操作（G1 / RP1 / Piper）",
    subtitle: "G1 home-bottle / 扔垃圾桶 / 雪碧瓶 · RP1 搬椅子 · RoboRAS",
    domain: "真机上机与标定",
    order: 40,
  },
  {
    id: "r2s2r-bench",
    title: "Real2Sim2Real · RoboHome · 动作 Bench",
    subtitle: "CVPR RoboHome · HomeParty Bench · 动作数据与能力边界",
    domain: "数据生成与基准",
    order: 50,
  },
  {
    id: "wholebody-agent",
    title: "灵巧手 WBC & 全身运控（Dex / PartyMimic / GaP）",
    subtitle: "dex-paradigm-bench · SuperUFO / PartyMimic · T-0010 技能计算图",
    domain: "灵巧手与运控",
    order: 60,
  },
  {
    id: "industrial-bench",
    title: "工业具身 Benchmark & 监督模型",
    subtitle: "西门子 IEB · NVIDIA Factory · 工业仿真真物理核验",
    domain: "工业科研基准",
    order: 70,
  },
];

export const RESEARCH_LINES = CORE_LINE_DEFS;

function cleanStudyHeading(raw) {
  return String(raw || "")
    .replace(/^\[(?:RSI|ARK[^\]]*)\]\s*/i, "")
    .trim();
}

function slugifyLineKey(raw) {
  return String(raw || "")
    .toLowerCase()
    .replace(/^rsi-/, "")
    .replace(/[-_]?202\d{5}$/, "")
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
}

/**
 * Classify a study into a canonical or dynamically derived project line ID.
 * Studies from genuinely new domains get their OWN top-level line heading instead of
 * being dumped into `intact-core`.
 * @param {any} study
 * @param {any[]} [dynamicAnchors]
 */
export function classifyResearchLine(study, dynamicAnchors = []) {
  const id = String(study?.id || "").toLowerCase();
  const trackId = String(study?.track_id || "").trim();
  const title = String(study?.dataset_task || "");
  const low = title.toLowerCase();

  // Explicit custom track_id isolates distinct research directions into their own top-level heading
  if (trackId && !CORE_LINE_DEFS.some((d) => d.id === trackId)) {
    const tSlug = slugifyLineKey(trackId);
    if (tSlug && tSlug !== "default" && tSlug !== "general") {
      return `track-${tSlug}`;
    }
  }
  if (trackId && CORE_LINE_DEFS.some((d) => d.id === trackId)) {
    return trackId;
  }

  // Dynamic future Auto-Research tasks from ARK (e.g. T-0022+) that aren't in the core set
  const mAuto = id.match(/^ark-wam-study-(t-\d+)$/);
  if (mAuto) {
    const uid = mAuto[1].toUpperCase();
    if (uid === "T-0020") return "intact-dagger-rl";
    if (uid === "T-0009") return "jepa-ttt";
    if (uid === "T-0021" || uid === "T-0011" || uid === "T-0015") return "tactile";
    if (uid === "T-0010") return "wholebody-agent";
    return `dyn-${mAuto[1]}`;
  }

  // Dynamic future wam.ark topics (e.g. TP-0013+)
  const mTopic = id.match(/^ark-wam-study-(tp-\d+)$/);
  if (mTopic) {
    const uid = mTopic[1].toUpperCase();
    if (uid === "TP-0005") return "intact-core";
    if (uid === "TP-0006") return "humanoid-real";
    if (uid === "TP-0007" || uid === "TP-0008") return "r2s2r-bench";
    if (uid === "TP-0010") return "tactile";
    if (uid === "TP-0011") return "wholebody-agent";
    return `dyn-${mTopic[1]}`;
  }

  if (id.startsWith("ark-prj-") || title.includes("[ARK·工业")) {
    return "industrial-bench";
  }
  if (
    id.includes("t-0020") ||
    low.includes("dagger-rl") ||
    low.includes("held-out c2r") ||
    low.includes("t-0020")
  ) {
    return "intact-dagger-rl";
  }
  if (
    id.includes("t-0009") ||
    low.includes("jepa ttt") ||
    low.includes("jepa-ttt")
  ) {
    return "jepa-ttt";
  }
  if (
    id.includes("t-0021") ||
    id.includes("t-0011") ||
    id.includes("t-0015") ||
    id.includes("tp-0010") ||
    low.includes("tactile") ||
    low.includes("tacsl") ||
    low.includes("vt-jepa") ||
    low.includes("in_hand_pivot") ||
    low.includes("peg_insert") ||
    title.includes("触觉") ||
    title.includes("盲插拔") ||
    title.includes("物理力信号")
  ) {
    return "tactile";
  }
  if (
    id.includes("tp-0006") ||
    low.includes("g1 ") ||
    low.includes("g1/") ||
    low.includes("rp1 ") ||
    low.includes("piper ") ||
    low.includes("luna_tape") ||
    low.includes("place_bottle_in_tape") ||
    low.includes("roboras") ||
    title.includes("双臂 & 人形真机") ||
    title.includes("搬椅子") ||
    title.includes("雪碧瓶") ||
    title.includes("扔垃圾桶")
  ) {
    return "humanoid-real";
  }
  if (
    id.includes("tp-0007") ||
    id.includes("tp-0008") ||
    low.includes("robohome") ||
    low.includes("homeparty") ||
    title.includes("动作数据生成") ||
    title.includes("能力边界")
  ) {
    return "r2s2r-bench";
  }
  if (
    id.includes("t-0010") ||
    id.includes("tp-0011") ||
    low.includes("partymimic") ||
    low.includes("superufo") ||
    low.includes("dex-paradigm") ||
    low.includes("dex-superufo") ||
    low.includes("dexsolve") ||
    low.includes("gap:") ||
    title.includes("灵巧手") ||
    title.includes("全身运控") ||
    title.includes("技能计算图")
  ) {
    return "wholebody-agent";
  }
  if (
    low.includes("rgbd") ||
    low.includes("depth_pick") ||
    title.includes("深度图")
  ) {
    return "rgbd-intact";
  }
  if (
    low.includes("vla-posttrain") ||
    low.includes("vla-flow") ||
    low.includes("flow-rl") ||
    low.includes("reinflow") ||
    low.includes("dsrl")
  ) {
    return "vla-posttrain";
  }
  if (
    low.includes("goalfree") ||
    low.includes("five-lines") ||
    low.includes("nieworkcell") ||
    title.includes("六物体") ||
    title.includes("双瓶")
  ) {
    return "intact-goalfree";
  }
  if (
    low.includes("clickbell") ||
    low.includes("mfmt") ||
    low.includes("cln-td90") ||
    low.includes("openwam") ||
    low.includes("blocks_ranking") ||
    low.includes("move_stapler") ||
    low.includes("stack_blocks") ||
    low.includes("stamp_seal")
  ) {
    return "intact-multitask";
  }

  // Explicit INTACT / SADL core line matches only (no longer swallows unrelated domains!)
  if (
    id.includes("intact") ||
    id.includes("sadl") ||
    low.includes("intact") ||
    low.includes("sadl") ||
    low.includes("handover") ||
    low.includes("shake_bottle") ||
    low.includes("4-task") ||
    low.includes("flow mp") ||
    title.includes("因子图")
  ) {
    return "intact-core";
  }

  // Check dynamic anchors by keyword fallback
  for (const a of dynamicAnchors || []) {
    const uid = String(a?.uid || "").toLowerCase();
    if (uid && (id.includes(uid) || low.includes(uid))) {
      return `dyn-${uid}`;
    }
  }

  // Distinct / cross-domain auto-research studies automatically open their own top-level heading
  const autoSlug = slugifyLineKey(id || title);
  return autoSlug ? `auto-${autoSlug}` : "intact-core";
}

/**
 * Match a live AI session (from ARK, Paseo, Codex, Claude, AGY) to a research project line ID,
 * or return null for general/engineering sessions.
 * @param {any} session
 * @param {any[]} [lines]
 */
export function matchSessionToLine(session, lines) {
  const hay = `${session?.title || ""} ${session?.cwd || ""} ${
    Array.isArray(session?.gpu_jobs)
      ? session.gpu_jobs.map((j) => j.job).join(" ")
      : ""
  }`.toLowerCase();

  if (!hay.trim()) return null;

  if (hay.includes("t-0020") || hay.includes("dagger-rl") || hay.includes("intact-dagger")) {
    return "intact-dagger-rl";
  }
  if (hay.includes("t-0009") || hay.includes("jepa-ttt") || hay.includes("jepa ttt")) {
    return "jepa-ttt";
  }
  if (
    hay.includes("t-0021") ||
    hay.includes("t-0011") ||
    hay.includes("t-0015") ||
    hay.includes("vt-jepa") ||
    hay.includes("vlarl") ||
    hay.includes("tactile") ||
    hay.includes("tacsl")
  ) {
    return "tactile";
  }
  if (hay.includes("t-0010") || hay.includes("graph-as-policy") || hay.includes("gap ") || hay.includes("partymimic") || hay.includes("superufo") || hay.includes("dex-paradigm") || hay.includes("dex-superufo") || hay.includes("灵巧手")) {
    return "wholebody-agent";
  }
  if (hay.includes("rgbd") || hay.includes("深度图")) {
    return "rgbd-intact";
  }
  if (hay.includes("vla-posttrain") || hay.includes("vla-flow") || hay.includes("flow-rl")) {
    return "vla-posttrain";
  }
  if (
    hay.includes("roboras") ||
    hay.includes("rp1") ||
    hay.includes("g1 ") ||
    hay.includes("humanoid") ||
    hay.includes("t-0004") ||
    hay.includes("t-0019")
  ) {
    return "humanoid-real";
  }
  if (hay.includes("robohome") || hay.includes("homeparty") || hay.includes("inspatio") || hay.includes("real2sim")) {
    return "r2s2r-bench";
  }
  if (hay.includes("goalfree") || hay.includes("five-lines") || hay.includes("nieworkcell")) {
    return "intact-goalfree";
  }
  if (hay.includes("clickbell") || hay.includes("openwam") || hay.includes("mfmt")) {
    return "intact-multitask";
  }
  if (hay.includes("intact") || hay.includes("sadl") || hay.includes("handover") || hay.includes("shake_bottle") || hay.includes("4-task")) {
    return "intact-core";
  }
  if (hay.includes("simbench") || hay.includes("siemens") || hay.includes("ieb") || hay.includes("industrial bench")) {
    return "industrial-bench";
  }

  // Dynamic future line match by UID
  for (const l of lines || []) {
    if (l.id.startsWith("dyn-")) {
      const uid = l.id.slice(4);
      if (hay.includes(uid)) return l.id;
    }
  }
  return null;
}

export function studyRecencyKey(st) {
  const rd = String(st?.latest_run_date || "").trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(rd)) return rd;
  const hay = `${st?.dataset_task || ""} ${st?.id || ""}`;
  const m8 = hay.match(/(202\d)(\d{2})(\d{2})/);
  if (m8) return `${m8[1]}-${m8[2]}-${m8[3]} 00:00`;
  const m10 = hay.match(/(202\d-\d{2}-\d{2})/);
  if (m10) return `${m10[1]} 00:00`;
  return String(st?.updated_at || st?.created_at || "").slice(0, 16);
}

/**
 * Dynamically build the active project-line catalog from live studies, anchors, and live AI sessions.
 * @param {any[]} [studies]
 * @param {any} [liveData]
 */
export function buildDynamicResearchLines(studies = [], liveData = null) {
  const anchors = Array.isArray(liveData?.anchors) ? liveData.anchors : [];
  const sessions = Array.isArray(liveData?.sessions) ? liveData.sessions : [];

  const defs = new Map();
  for (const d of CORE_LINE_DEFS) {
    defs.set(d.id, { ...d, studies: [], sessions: [], gpuJobs: [] });
  }

  // Register any brand-new ARK topics / Auto-Research tasks dynamically
  for (const a of anchors) {
    const uid = String(a.uid || "").toUpperCase();
    const mapped = classifyResearchLine({
      id: `ark-wam-study-${uid.toLowerCase()}`,
      dataset_task: a.title || uid,
    });
    if (!defs.has(mapped)) {
      defs.set(mapped, {
        id: mapped,
        title: `${uid} · ${a.title || "新研究线"}`,
        subtitle: a.kind === "auto_research" ? "ARK Auto-Research 动态课题" : "ARK Studio 专题",
        domain: a.kind === "auto_research" ? `Auto-Research · ${uid}` : `ARK · ${uid}`,
        order: 28,
        studies: [],
        sessions: [],
        gpuJobs: [],
      });
    }
  }

  // Assign studies; unrelated directions automatically open independent top-level headings
  for (const st of studies) {
    const lid = classifyResearchLine(st, anchors);
    if (!defs.has(lid)) {
      const cleanTitle = cleanStudyHeading(st.dataset_task) || lid;
      const isAuto = lid.startsWith("auto-") || lid.startsWith("track-") || String(st.id || "").startsWith("rsi-");
      defs.set(lid, {
        id: lid,
        title: cleanTitle,
        subtitle: st.takeaways || st.eval_protocol || "独立自动科研方向",
        domain: isAuto ? "独立自动科研" : "科研方向",
        order: isAuto ? 15 : 80,
        studies: [],
        sessions: [],
        gpuJobs: [],
      });
    }
    defs.get(lid).studies.push(st);
  }

  const allLines = [...defs.values()];
  const generalSessions = [];
  const runningJobs = Array.isArray(liveData?.running_jobs)
    ? liveData.running_jobs
    : [];

  // Assign live AI sessions & session-attached GPU jobs
  const seenGpuByLine = new Map();
  const addGpuToLine = (lid, job) => {
    if (!lid || !defs.has(lid) || !job) return;
    let seen = seenGpuByLine.get(lid);
    if (!seen) {
      seen = new Set();
      seenGpuByLine.set(lid, seen);
    }
    const key = job.id || `${job.server}:${job.gpu_indices}:${job.job}`;
    if (seen.has(key)) return;
    seen.add(key);
    defs.get(lid).gpuJobs.push(job);
  };

  for (const sess of sessions) {
    const lid = matchSessionToLine(sess, allLines);
    if (lid && defs.has(lid)) {
      const target = defs.get(lid);
      target.sessions.push(sess);
      if (Array.isArray(sess.gpu_jobs)) {
        for (const j of sess.gpu_jobs) {
          if (j.status === "running" || j.status === "queued") {
            addGpuToLine(lid, j);
          }
        }
      }
    } else {
      generalSessions.push(sess);
    }
  }

  // Also route top-level live GPU jobs (from WAM cluster scan) directly to their matching project line
  for (const j of runningJobs) {
    if (j.status !== "running" && j.status !== "queued") continue;
    const text = `${j.session || ""} ${j.job || ""}`.trim();
    if (!text) continue;
    const lid =
      matchSessionToLine({ title: text, cwd: j.session || "" }, allLines) ||
      classifyResearchLine({ id: j.session || "", dataset_task: text }, anchors);
    addGpuToLine(lid, j);
  }

  // Filter out empty lines when studies exist, compute aggregate metrics, sort newest-first (reverse chronological)
  const activeLines = allLines
    .filter((l) => studies.length === 0 || l.studies.length > 0 || l.sessions.length > 0 || l.gpuJobs.length > 0)
    .map((l) => {
      l.studies.sort((a, b) => studyRecencyKey(b).localeCompare(studyRecencyKey(a)));
      const armsTotal = l.studies.reduce((acc, s) => acc + (Number(s.arms_count) || 0), 0);
      const runningArms = l.studies.reduce((acc, s) => acc + (Number(s.running_arms_count) || 0), 0);
      const runningSessions = l.sessions.filter((s) => s.status === "running").length;
      const hostCounts = {};
      for (const j of l.gpuJobs) {
        const srv = j.server || "GPU";
        hostCounts[srv] = (hostCounts[srv] || 0) + 1;
      }
      const gpuHostSummary = Object.entries(hostCounts)
        .sort((a, b) => b[1] - a[1])
        .map(([h, c]) => `${h} ×${c}`)
        .join(" · ");
      const latestStudyDate = l.studies.length ? studyRecencyKey(l.studies[0]) : "";
      const latestSessionDate = l.sessions.length
        ? String(l.sessions[0].updated_at || "").slice(0, 16).replace("T", " ")
        : "";
      const latestActivity = latestStudyDate >= latestSessionDate ? latestStudyDate : latestSessionDate;
      const sotaStudy =
        l.studies.find((s) => s.sota_score && s.sota_score !== "运行中") ||
        l.studies[0];
      return {
        ...l,
        armsTotal,
        runningArms,
        runningSessions,
        gpuHostSummary,
        latestActivity,
        latestStudy: l.studies[0] || null,
        hasLiveActivity: l.gpuJobs.length > 0 || runningSessions > 0,
        headlineStudy: sotaStudy || null,
      };
    })
    .sort((a, b) => {
      if (a.latestActivity !== b.latestActivity) {
        return b.latestActivity.localeCompare(a.latestActivity);
      }
      if (a.gpuJobs.length !== b.gpuJobs.length) return b.gpuJobs.length - a.gpuJobs.length;
      return a.order - b.order;
    });

  return { lines: activeLines, generalSessions };
}
