import test from "node:test";
import assert from "node:assert/strict";
import {
  providerNames,
  workspaceFor,
  commands,
} from "../src/api/workbench.mjs";
test("real discovered providers precede offline mock", () => {
  assert.deepEqual(
    providerNames([
      { name: "mock", available: true },
      { name: "claude", available: false },
      { name: "codex", available: true },
    ]),
    ["codex", "mock"],
  );
  assert.deepEqual(providerNames([]), ["mock"]);
});
test("group by closest directory on the session host", () => {
  const spaces = [
    { id: "lab", path: "D:/lab", host_id: "local" },
    { id: "project", path: "D:/lab/p", host_id: null },
    { id: "other", path: "D:/lab/p/src", host_id: "remote" },
  ];
  assert.equal(
    workspaceFor({ cwd: "d:\\lab\\P\\src", host_id: "local" }, spaces, [
      "local",
    ]),
    "project",
  );
  assert.equal(workspaceFor({ cwd: "D:/laboratory" }, spaces, ["local"]), "");
  assert.equal(
    workspaceFor({ cwd: "D:/lab/p/src", host_id: "remote" }, spaces, ["local"]),
    "other",
  );
  assert.equal(Object.keys(commands).length, 7);
});
