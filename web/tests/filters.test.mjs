import test from "node:test";
import assert from "node:assert/strict";
import { openFor, seedProgress } from "../src/api/filters.mjs";
import {
  buildDynamicResearchLines,
  classifyResearchLine,
  localizeStudyTitle,
  matchSessionToLine,
} from "../src/api/researchLines.mjs";
test("responsibility filters exclude terminal tasks", () => {
  assert.ok(openFor({ ball_owner: "me", status: "waiting" }, "me"));
  assert.ok(!openFor({ ball_owner: "agent", status: "todo" }, "me"));
  assert.ok(!openFor({ ball_owner: "me", status: "cancelled" }, "me"));
});
test("seed dots preserve incomplete and empty runs", () => {
  assert.equal(seedProgress(2, 3), "●●○");
  assert.equal(seedProgress(0, 0), "");
  assert.equal(seedProgress(100, 100).length, 12);
});
test("research studies and live AI sessions dynamically map to project lines", () => {
  assert.equal(classifyResearchLine({ id: "ark-wam-study-t-0020", dataset_task: "[ARK·WAM] T-0020 INTACT-DAgger-RL" }), "intact-dagger-rl");
  assert.equal(classifyResearchLine({ id: "intact-study-x", dataset_task: "4-Task JEPA TTT (TwoRoom S3b)" }), "jepa-ttt");
  assert.equal(classifyResearchLine({ id: "intact-study-y", dataset_task: "Isaac Lab TacSL in_hand_pivot v3" }), "tactile");
  assert.equal(classifyResearchLine({ id: "intact-study-z", dataset_task: "G1 home-bottle (三视角 ResNet18)" }), "humanoid-real");
  assert.equal(classifyResearchLine({ id: "intact-study-g", dataset_task: "GoalFree v1 六物体入框 (100mm夹爪)" }), "intact-goalfree");
  assert.equal(classifyResearchLine({ id: "intact-study-m", dataset_task: "RoboTwin ClickBell (单头, 500条)" }), "intact-multitask");
  assert.equal(classifyResearchLine({ id: "ark-wam-study-t-0099", dataset_task: "[ARK·WAM] T-0099 Future Dynamic Topic" }), "dyn-t-0099");
  // Sub-studies consolidate into their parent research direction instead of leaking out
  assert.equal(classifyResearchLine({ id: "rsi-dex-lodo-20261203", dataset_task: "dex-lodo-20261203" }), "wholebody-agent");
  assert.equal(classifyResearchLine({ id: "rsi-omniphys-b2v5-20261203", dataset_task: "omniphys-b2v5-20261203" }), "omniphys");
  assert.equal(classifyResearchLine({ id: "rsi-newton-solver-auto-20261204", dataset_task: "newton-solver-auto-20261204" }), "newton-solver");
  assert.equal(classifyResearchLine({ id: "rsi-scene2sim_bench_20261202", dataset_task: "scene2sim_bench_20261202" }), "r2s2r-bench");
  assert.equal(classifyResearchLine({ id: "rsi-industrial-bench-luna-20261127", dataset_task: "industrial-bench-luna-20261127" }), "industrial-bench");
  assert.equal(classifyResearchLine({ id: "intact-study-5a092ad43b23", dataset_task: "Isaac Lab RGB-D 变高度抓放" }), "rgbd-intact");
  // Every study resolves to a Chinese title
  assert.match(localizeStudyTitle({ id: "rsi-dex-lodo-20261203", dataset_task: "dex-lodo-20261203" }), /[\u4e00-\u9fff]/);
  assert.match(localizeStudyTitle({ id: "intact-study-1", dataset_task: "handover_block (三视角)" }), /双臂传递积木/);
  // Unrelated / cross-domain auto-research studies open their own independent heading instead of merging into intact-core
  assert.equal(classifyResearchLine({ id: "rsi-pods-donor-20261204", dataset_task: "[RSI] 数据库供体约简与联合审计" }), "auto-pods-donor");
  assert.equal(classifyResearchLine({ id: "custom-1", track_id: "combinatorial-opt", dataset_task: "组合优化求解器加速" }), "track-combinatorial-opt");
  assert.equal(matchSessionToLine({ title: "[Auto-Research] INTACT-DAgger-RL (Codex)" }, []), "intact-dagger-rl");
  assert.equal(matchSessionToLine({ title: "自动科研永动闭环｜newton-solver-auto-20261204" }, []), "newton-solver");
  assert.equal(matchSessionToLine({ title: "Fix drover CSS layout" }, []), null);
  const built = buildDynamicResearchLines(
    [
      { id: "ark-wam-study-t-0099", dataset_task: "[ARK·WAM] T-0099 Future", arms_count: "3" },
      { id: "rsi-newton-solver-auto-20261204", dataset_task: "newton-solver-auto-20261204", arms_count: "16" },
    ],
    {
      anchors: [{ uid: "T-0099", kind: "auto_research", title: "Future Auto Research" }],
      auto_schedules: [{ id: "bc7f", name: "自动科研永动闭环｜newton-solver-auto-20261204", status: "active" }],
      sessions: [{ id: "s1", title: "T-0099 run", status: "running", model: "gpt-6.2-astra" }, { id: "s2", title: "Fix CSS", status: "idle" }],
    },
  );
  assert.equal(built.lines.length, 2);
  assert.equal(built.lines[0].id, "newton-solver");
  assert.equal(built.lines[0].isAutoResearching, true);
  assert.equal(built.lines[1].id, "dyn-t-0099");
  assert.equal(built.lines[1].sessions.length, 1);
  assert.equal(built.generalSessions.length, 1);

  // pengyun-robot-room consolidates into Any2Sim (r2s2r-bench) and _idea_portfolio never leaks as a separate English card
  assert.equal(
    classifyResearchLine({ id: "rsi-pengyun-robot-room-20261128", dataset_task: "pengyun-robot-room-20261128" }),
    "r2s2r-bench",
  );
  assert.match(
    localizeStudyTitle({ id: "pengyun-robot-room-20261128", dataset_task: "pengyun-robot-room-20261128" }),
    /Any2Sim/,
  );
  assert.match(
    localizeStudyTitle({ id: "_idea_portfolio", dataset_task: "_idea_portfolio" }),
    /自动科研 Idea 整理/,
  );
  const consolidated = buildDynamicResearchLines(
    [{ id: "rsi-any2sim-phys-refine-20261205", dataset_task: "any2sim-phys-refine-20261205", arms_count: "4" }],
    {
      campaign_meta: {
        _idea_portfolio: { slug: "_idea_portfolio" },
        "any2sim-phys-refine-20261205": { slug: "any2sim-phys-refine-20261205" },
      },
      auto_schedules: [
        { id: "s-idea", name: "自动科研｜Idea 定期整理", campaigns: ["_idea_portfolio"], status: "active" },
      ],
      running_jobs: [
        {
          id: "live-4090-14-3658844",
          status: "running",
          server: "4090-14",
          gpu_indices: "2",
          job: "pengyun-robot-room-20261128",
          session: "pengyun-robot-room-20261128",
          campaigns: ["pengyun-robot-room-20261128"],
        },
      ],
    },
  );
  assert.equal(consolidated.lines.some((l) => l.id.includes("idea-portfolio")), false);
  assert.equal(consolidated.lines.some((l) => l.id.includes("pengyun")), false);
  const any2simLine = consolidated.lines.find((l) => l.id === "r2s2r-bench");
  assert.ok(any2simLine);
  assert.match(any2simLine.title, /Any2Sim/);
  assert.equal(any2simLine.gpuJobs.length, 1);

  // Parallel fanout schedules & truncated "并行科研" workers accurately light up runnable lines without leaking paused/terminated ones
  const fanoutBuilt = buildDynamicResearchLines(
    [
      { id: "rsi-acl2027-vlm-shortcut-20261205", dataset_task: "ACL 2027｜VLM 跨模态捷径", arms_count: "10" },
      { id: "rsi-photonics-topo-singularity-20261205", dataset_task: "计算光子学｜非厄米拓扑散射奇点", arms_count: "12" },
      { id: "rsi-photonics-qbic-rcwa-20261205", dataset_task: "计算光子学｜Q-BIC 超表面", arms_count: "12" },
      { id: "rsi-wm-jacobian-align-20261205", dataset_task: "wm-jacobian-align-20261205", arms_count: "5" },
    ],
    {
      campaign_meta: {
        "acl2027-vlm-shortcut-20261205": { slug: "acl2027-vlm-shortcut-20261205", direction_id: "acl2027-vlm-shortcut" },
        "photonics-topo-singularity-20261205": { slug: "photonics-topo-singularity-20261205", direction_id: "photonics-topo-singularity" },
        "photonics-qbic-rcwa-20261205": { slug: "photonics-qbic-rcwa-20261205", direction_id: "photonics-qbic-rcwa", lifecycle_state: "PAUSED" },
        "wm-jacobian-align-20261205": { slug: "wm-jacobian-align-20261205", lifecycle_state: "TERMINATED_FALSIFIED" },
      },
      auto_schedules: [
        {
          id: "9aafc260",
          name: "自动科研并行扇出｜计算光子学三线",
          prompt_hint: "fanout --group photonics (skip photonics-qbic-rcwa-20261205)",
          campaigns: ["photonics-topo-singularity-20261205"],
          is_fanout: true,
          status: "active",
        },
        {
          id: "75f48b3f",
          name: "自动科研并行扇出｜三线与PILOT试水",
          prompt_hint: "跳过已终止的 wm-jacobian-align-20261205，运行 fanout --group tri --include-pilots",
          campaigns: ["phys-graph-jepa-20261205"],
          is_fanout: true,
          status: "active",
        },
      ],
      sessions: [
        {
          id: "paseo:46c0dec9",
          source: "paseo",
          title: "并行科研｜ACL 2027｜视觉语言大模型跨模态捷径与视觉证据｜acl2027-vlm-shortcut-2",
          status: "running",
          campaigns: ["acl2027-vlm-shortcut-20261205"],
          research_mode: "parallel-fanout",
        },
      ],
    },
  );
  const byId = new Map(fanoutBuilt.lines.map((l) => [l.id, l]));
  assert.equal(byId.get("dyn-dir-acl2027-vlm-shortcut")?.isAutoResearching, true);
  assert.equal(byId.get("dyn-dir-photonics-topo-singularity")?.isAutoResearching, true);
  assert.equal(byId.get("dyn-dir-photonics-qbic-rcwa")?.isAutoResearching, false);
  assert.equal(byId.get("wm-jacobian")?.isAutoResearching, false);
});
