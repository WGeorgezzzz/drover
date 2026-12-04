import test from "node:test";
import assert from "node:assert/strict";
import { openFor, seedProgress } from "../src/api/filters.mjs";
import {
  buildDynamicResearchLines,
  classifyResearchLine,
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
  // Unrelated / cross-domain auto-research studies open their own independent heading instead of merging into intact-core
  assert.equal(classifyResearchLine({ id: "rsi-pods-donor-20261204", dataset_task: "[RSI] 数据库供体约简与联合审计" }), "auto-pods-donor");
  assert.equal(classifyResearchLine({ id: "custom-1", track_id: "combinatorial-opt", dataset_task: "组合优化求解器加速" }), "track-combinatorial-opt");
  assert.equal(matchSessionToLine({ title: "[Auto-Research] INTACT-DAgger-RL (Codex)" }, []), "intact-dagger-rl");
  assert.equal(matchSessionToLine({ title: "Fix drover CSS layout" }, []), null);
  const built = buildDynamicResearchLines(
    [{ id: "ark-wam-study-t-0099", dataset_task: "[ARK·WAM] T-0099 Future", arms_count: "3" }],
    {
      anchors: [{ uid: "T-0099", kind: "auto_research", title: "Future Auto Research" }],
      sessions: [{ id: "s1", title: "T-0099 run", status: "running", model: "gpt-6.2-astra" }, { id: "s2", title: "Fix CSS", status: "idle" }],
    },
  );
  assert.equal(built.lines.length, 1);
  assert.equal(built.lines[0].id, "dyn-t-0099");
  assert.equal(built.lines[0].sessions.length, 1);
  assert.equal(built.generalSessions.length, 1);
});
