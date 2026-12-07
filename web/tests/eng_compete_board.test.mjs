import test from "node:test";
import assert from "node:assert/strict";
import { buildDynamicResearchLines } from "../src/api/researchLines.mjs";

test("engineering and competition projects become first-class top-row lines", () => {
  const liveData = {
    engineering_projects: [
      {
        id: "eng-any2sim",
        slug: "any2sim",
        title: "Any2Sim 工程交付（3 轨并行）",
        active_tracks: 3,
        done_tracks: 0,
        running_agents: 3,
        active_gpu_jobs: 2,
        tracks: [{ id: "Track-A", name: "NuRec", status: "IN_PROGRESS", ahead_main: 1 }],
        milestones: [{ id: "M0", status: "DONE" }, { id: "M2", status: "IN_PROGRESS" }],
        updated_at: "2026-12-06 20:56:00+08:00",
      },
    ],
    competitions: [
      {
        id: "ecm2027-competition-20261205",
        title: "ECM2027 挑战赛",
        metric_name: "official_13_rate",
        best_score: 0.3,
        target_score: 0.85,
        routes: [{ route_id: "r1", status: "ACTIVE" }],
        watchdog_jobs: [{ arm_id: "a1", host: "4090-12", pid: 100, gpu_index: 1 }],
        updated_at: "2026-12-07 01:00:00 UTC+8",
      },
    ],
    sessions: [
      {
        id: "p1",
        source: "paseo",
        title: "Any2Sim Track-A 续跑巡检",
        status: "running",
        cwd: "/home/drover/embodied/Any2Sim-wt-track-a",
        updated_at: "2026-12-06T17:10:00Z",
      },
    ],
    auto_schedules: [
      { id: "f4fb8532", kind: "engineering", name: "Any2Sim Track-A 并行续跑", status: "active" },
      { id: "74dc0ca5", kind: "competition", name: "自动比赛闭环｜ECM2027", status: "active", campaigns: ["ecm2027-competition-20261205"] },
    ],
    running_jobs: [],
  };

  const { lines } = buildDynamicResearchLines([], liveData);
  assert.equal(lines[0].kind, "engineering");
  assert.equal(lines[0].id, "eng-any2sim");
  assert.equal(lines[0].isAutoResearching, true);
  assert.equal(lines[1].kind, "competition");
  assert.equal(lines[1].isAutoResearching, true);
});

test("Any2Sim M3.5/M4 sessions & phys-refine stay in engineering and team projects are non-autonomous", () => {
  const studies = [
    {
      id: "rsi-any2sim-phys-refine-20261205",
      dataset_task: "Any2Sim 执行驱动物理资产自修复工程迭代报告",
      status: "done",
      arms_count: 4,
    },
    {
      id: "rsi-swe-repo-anchored-compaction-20261207",
      dataset_task: "长程代码修复中的上下文压缩",
      status: "active",
      arms_count: 1,
    },
  ];
  const liveData = {
    engineering_projects: [
      {
        id: "eng-any2sim",
        slug: "any2sim",
        title: "Any2Sim 工程交付（4 轨并行）",
        autonomous: true,
        active_tracks: 4,
        done_tracks: 3,
        running_agents: 4,
        active_gpu_jobs: 2,
        tracks: [
          { id: "M3.5", name: "动作拟人化", status: "IN_PROGRESS", branch: "feat/m35-motion-anthropomorphism" },
          { id: "M4B-EmbodiVerse", name: "EmbodiVerse", status: "IN_PROGRESS", branch: "feat/m4b" },
        ],
        updated_at: "2026-12-08 01:50:00+08:00",
      },
      {
        id: "eng-team-rec123",
        slug: "rec123",
        title: "HomeParty 人形长程任务 Benchmark",
        autonomous: false,
        source_type: "feishu_track",
        owner: "徐圣泽(主导) / 卞雨辰",
        category: "Benchmark与数据生成",
        priority: "P0",
        status_label: "正常推进",
        summary_metric: "已合入视觉 DR 与 Agent-WBC",
        updated_at: "2026-12-07",
        tracks: [],
      },
    ],
    sessions: [
      {
        id: "m4b",
        source: "paseo",
        title: "Any2Sim M4B-EmbodiVerse 执行 Worker",
        status: "running",
        cwd: "/home/drover/.paseo/worktrees/1ct9xpik/m4b-embodiverse",
        updated_at: "2026-12-07T18:00:00Z",
      },
    ],
    campaign_meta: {
      "swe-repo-anchored-compaction-20261207": {
        slug: "swe-repo-anchored-compaction-20261207",
        project_kind: "research",
        lifecycle_state: "PILOT",
        pilot_rounds_done: 2,
        pilot_rounds_max: 4,
        latest_progress: "R2 五道独立题四臂官方评分完成",
        updated_at_cst: "2026-12-08 01:59 CST",
      },
    },
    auto_schedules: [],
    running_jobs: [],
  };

  const { lines } = buildDynamicResearchLines(studies, liveData);
  const r2s2r = lines.find((l) => l.id === "r2s2r-bench");
  assert.equal(r2s2r, undefined, "Any2Sim sessions/studies must not create or activate research r2s2r-bench");

  const any2sim = lines.find((l) => l.id === "eng-any2sim");
  assert.ok(any2sim);
  assert.equal(any2sim.kind, "engineering");
  assert.equal(any2sim.isAutoResearching, true);
  assert.equal(any2sim.studies.length, 1);

  const team = lines.find((l) => l.id === "eng-team-rec123");
  assert.ok(team);
  assert.equal(team.kind, "engineering");
  assert.equal(team.isAutoResearching, false, "Team-led engineering project must NOT be marked auto-running");

  const swe = lines.find((l) => l.studies.some((s) => s.id === "rsi-swe-repo-anchored-compaction-20261207"));
  assert.ok(swe);
  assert.equal(swe.latestProgress, "R2 五道独立题四臂官方评分完成");
  assert.equal(swe.lifecycleBadge, "PILOT 2/4");
  assert.equal(swe.latestActivity, "2026-12-08 01:59");
});

test("research lines aggregate offloaded route-race active tracks and coordinator fallback", () => {
  const studies = [
    {
      id: "rsi-vla-compression-safety-law-20261207",
      dataset_task: "具身策略推理压缩与闭环安全",
      status: "active",
      arms_count: 1,
    },
    {
      id: "rsi-wam-cotrain-emergence-20261206",
      dataset_task: "具身多任务跨域相变与长训表征退化机理",
      status: "active",
      arms_count: 1,
    },
  ];
  const liveData = {
    campaign_meta: {
      "vla-compression-safety-law-20261207": {
        slug: "vla-compression-safety-law-20261207",
        project_kind: "research",
        lifecycle_state: "PILOT",
        title: "具身策略推理压缩与闭环安全",
      },
      "wam-cotrain-emergence-20261206": {
        slug: "wam-cotrain-emergence-20261206",
        project_kind: "research",
        lifecycle_state: "PILOT",
        title: "具身多任务跨域相变与长训表征退化机理",
      },
    },
    sessions: [
      {
        id: "p-vla-coord",
        source: "paseo",
        title: "并行科研｜具身策略推理压缩与闭环安全",
        status: "running",
        host: "contabo",
        research_mode: "parallel-fanout",
        campaigns: ["vla-compression-safety-law-20261207"],
        updated_at: "2026-12-07T18:27:00Z",
      },
      {
        id: "p-vla-r1",
        source: "paseo",
        title: "VLA R4 clock_commit",
        status: "running",
        host: "4090-48-1",
        research_mode: "route-race",
        route: "clock_commit",
        campaigns: ["vla-compression-safety-law-20261207"],
        updated_at: "2026-12-07T18:28:00Z",
      },
      {
        id: "p-vla-r2",
        source: "paseo",
        title: "VLA R4 grip_commit",
        status: "running",
        host: "5090D-1",
        research_mode: "route-race",
        route: "grip_commit",
        campaigns: ["vla-compression-safety-law-20261207"],
        updated_at: "2026-12-07T18:28:05Z",
      },
      {
        id: "p-wam-coord",
        source: "paseo",
        title: "并行科研｜具身多任务跨域相变与长训表征退化机理",
        status: "running",
        host: "contabo",
        research_mode: "parallel-fanout",
        campaigns: ["wam-cotrain-emergence-20261206"],
        updated_at: "2026-12-07T18:26:00Z",
      },
    ],
    running_jobs: [
      {
        id: "lease-vlacs-grip-1",
        status: "running",
        server: "4090-48-2",
        gpu_indices: "6",
        job: "vlacs_grip_commit_s37",
        session: "vla-compression-safety-law-20261207",
        campaigns: ["vla-compression-safety-law-20261207"],
      },
      {
        id: "lease-wam-1",
        status: "running",
        server: "4090-48-4",
        gpu_indices: "2",
        job: "r4_l5_seed3073_resume",
        session: "wam-cotrain-emergence-20261206",
        campaigns: ["wam-cotrain-emergence-20261206"],
      },
    ],
  };

  const { lines } = buildDynamicResearchLines(studies, liveData);
  const vla = lines.find((l) => l.studies.some((s) => s.id === "rsi-vla-compression-safety-law-20261207"));
  assert.ok(vla);
  assert.equal(vla.isAutoResearching, true);
  assert.equal(vla.activeResearchTracksCount, 2);
  assert.equal(vla.runningSessions, 3);
  assert.equal(vla.gpuJobs.length, 1);
  const grip = vla.researchTracks.find((t) => t.id === "grip_commit");
  assert.ok(grip);
  assert.equal(grip.host, "5090D-1");
  assert.equal(grip.gpu_jobs_count, 1);

  const wam = lines.find((l) => l.studies.some((s) => s.id === "rsi-wam-cotrain-emergence-20261206"));
  assert.ok(wam);
  assert.equal(wam.activeResearchTracksCount, 1);
  assert.equal(wam.researchTracks[0].id, "主线推进");
  assert.equal(wam.researchTracks[0].gpu_jobs_count, 1);
});
