import assert from "node:assert/strict";
import test from "node:test";
import {
  formatRelativeReset,
  formatShortTime,
  gpuLoadTier,
} from "../src/api/time.mjs";

test("formatShortTime formats same-day, yesterday, and dates cleanly without raw ISO", () => {
  const now = new Date("2026-11-28T03:00:00+08:00").getTime();
  assert.equal(formatShortTime("2026-11-28T00:15:18+08:00", now), "今天 00:15");
  assert.equal(formatShortTime("2026-11-27T09:39:47+08:00", now), "昨天 09:39");
  assert.equal(formatShortTime("2026-11-25T14:05:00+08:00", now), "11-25 14:05");
});

test("formatRelativeReset produces readable hours/days", () => {
  const now = new Date("2026-11-28T03:00:00+08:00").getTime();
  assert.equal(
    formatRelativeReset("2026-11-28T05:15:00+08:00", now),
    "2 小时 15 分钟后重置",
  );
  assert.equal(
    formatRelativeReset("2026-12-01T00:00:00+08:00", now),
    "2 天 21 小时后重置",
  );
});

test("gpuLoadTier classifies healthy, warn (>=80%), and hot (>=95%)", () => {
  assert.equal(gpuLoadTier(18, 4200, 24576), "ok");
  assert.equal(gpuLoadTier(82, 64000, 97871), "warn");
  assert.equal(gpuLoadTier(96, 104200, 143771), "hot");
});
