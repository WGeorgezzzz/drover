import json
import tempfile
import unittest
from pathlib import Path
from common import message
from ablation_sync import read
from gpu_collect import allowed, aliases, decode_gpus, host_specs, tier_for
from quota_collect import agy_snapshot, codex
from feishu_collect import ps_literal
import watchdog_collect


class CollectorTests(unittest.TestCase):
    def test_wam_denies_restricted_ids_names_and_policies(self):
        self.assertTrue(allowed(dict(policy="allowed",ssh_alias="4090-48-2")))
        self.assertTrue(allowed(dict(policy="allowed",ssh_alias="5090-12")))
        self.assertTrue(allowed(dict(policy="allowed",ssh_alias="5090-15")))
        self.assertTrue(allowed(dict(policy="allowed",ssh_alias="5090D-1")))
        self.assertTrue(allowed(dict(policy="allowed",ssh_alias="5090D-6")))
        self.assertTrue(allowed(dict(policy="allowed",ssh_alias="Pro6000D-1")))
        for name in ["H20-4","H20-96-4","H200-1","H20-1","5090D-0","5090D-7","5090D-15","5090-16","5090-19","unknown"]:
            self.assertFalse(allowed(dict(policy="allowed",ssh_alias=name)))
        self.assertFalse(allowed(dict(id="host-h20-4",policy="allowed",ssh_alias="4090-1")))
        self.assertFalse(allowed(dict(policy="restricted",ssh_alias="4090-1")))

    def test_ssh_config_and_gpu_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"config"
            p.write_text("Host H200-1 H20-4\nHost * 5090D-2 5090D-7 5090-16\nHost 4090-1 4090-10 4090-48-2 5090-12 5090-15 Pro6000D-1 H20-96-3 H20-96-4\n")
            self.assertEqual(aliases(p), {"4090-1", "4090-10", "4090-48-2", "5090-12", "5090-15", "5090d-2", "pro6000d-1"})
            specs = host_specs(p)
            self.assertEqual([s["ssh_alias"] for s in specs], ["4090-1", "4090-10", "4090-48-2", "5090-12", "5090-15", "5090D-2", "Pro6000D-1"])
            self.assertEqual(tier_for("4090-48-2"), "4090-48")
            self.assertEqual(tier_for("4090-10"), "4090")
            self.assertEqual(tier_for("5090-12"), "5090")
            self.assertEqual(tier_for("5090D-5"), "5090D")
            self.assertEqual(tier_for("Pro6000D-1"), "Pro6000D")
            self.assertEqual(tier_for("H20-96-3"), "H20")
            self.assertEqual(tier_for("H200-1"), "H200")
        self.assertEqual(decode_gpus("0, H200, 96, 144, 71, 62")[0]["util_pct"], 71)

    def test_chat_normalization(self):
        r = dict(sender="测试",text="会议记录",time="2026-11-01")
        item = message("wechat","group",r)
        self.assertEqual(item,message("wechat","group",r))
        self.assertNotEqual(item["source_key"],message("wechat","other",r)["source_key"])
        self.assertEqual(message("feishu","sheet",dict(content="data",message_id="om_123"))["source_key"],"feishu:sheet:om_123")
        self.assertEqual(ps_literal("a'b"),"'a''b'")

    def test_ablation_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"arms.csv"
            p.write_text("id,study_id,arm_name\na,s,A\n")
            self.assertEqual(read(p)["arms"][0]["study_id"],"s")
            p.write_text("id,study_id,arm_name\n,s,A\n")
            with self.assertRaises(ValueError):
                read(p)

    def test_quota_only_extracts_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"usage.jsonl"
            p.write_text(json.dumps(dict(timestamp="2026-01-01T00:00:00Z", payload=dict(rate_limits=dict(primary=dict(used_percent=30)),other="private"))))
            r = codex(p)
            self.assertEqual(r["used_pct"],30)
            self.assertNotIn("private",str(r))
            q = Path(tmp)/"agy.json"
            q.write_text(json.dumps(dict(used_percent=22, window_label="Gemini 配额")))
            a = agy_snapshot(q, Path(tmp)/"brain")
            self.assertEqual(a["provider"], "agy")
            self.assertEqual(a["used_pct"], 22.0)
            # Explicit quota file still works even when synthetic CLI fallback is disabled
            a_no_fb = agy_snapshot(q, Path(tmp)/"brain", allow_cli_fallback=False)
            self.assertEqual(a_no_fb["used_pct"], 22.0)
            # Missing quota file must NOT emit synthetic Antigravity (agy) card when CLI fallback is disabled
            self.assertIsNone(agy_snapshot(Path(tmp)/"missing.json", Path(tmp)/"brain", allow_cli_fallback=False))

    def test_watchdog_single_flight_and_lark_flag(self):
        # paseo ls --json returns "name" (not "title"); single-flight must match both schemas
        self.assertTrue(watchdog_collect._is_running_repair_agent({
            "status": "running",
            "name": "Drover 自动巡检修复｜quota_stale:agy",
        }))
        self.assertTrue(watchdog_collect._is_running_repair_agent({
            "status": "initializing",
            "title": "Drover 自动巡检修复｜collector_drift",
        }))
        self.assertFalse(watchdog_collect._is_running_repair_agent({
            "status": "idle",
            "name": "Drover 自动巡检修复｜quota_stale:agy",
        }))
        self.assertFalse(watchdog_collect._is_running_repair_agent({
            "status": "running",
            "name": "普通科研任务",
        }))
        argv = watchdog_collect._feishu_send_argv("/usr/bin/lark-cli", "hello")
        self.assertIn("--user-id", argv)
        self.assertNotIn("--open-id", argv)
        self.assertIn("watchdog_collect.py", watchdog_collect.SYNCED_COLLECTORS)



