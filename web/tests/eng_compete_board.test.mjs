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
