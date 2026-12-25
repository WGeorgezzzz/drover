import json
import tempfile
import unittest
from pathlib import Path
from common import message
from ablation_sync import read
from gpu_collect import allowed, aliases, decode_gpus, host_specs, tier_for
import quota_collect
from quota_collect import agy_snapshot, codex
from feishu_collect import ps_literal
import watchdog_collect
import learn_classifier as lc
import learn_sync
import infohub_sync
import research_sync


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
        self.assertIn("--chat-id", argv)
        self.assertNotIn("--open-id", argv)
        self.assertNotIn("--user-id", argv)
        self.assertIn("watchdog_collect.py", watchdog_collect.SYNCED_COLLECTORS)

    def test_watchdog_inbox_health_avoids_quiet_period_false_positive(self):
        import datetime as dt
        import sqlite3

        now = dt.datetime(2026, 12, 5, 21, 15, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            hub_db = Path(tmp) / "hub.db"
            con = sqlite3.connect(hub_db)
            con.execute(
                "CREATE TABLE polls (id INTEGER PRIMARY KEY, layer TEXT, source TEXT, started_at REAL, finished_at REAL, status TEXT, error TEXT)"
            )
            # Upstream sync succeeded 12 minutes ago (0 new messages during overnight quiet hours)
            con.execute(
                "INSERT INTO polls (layer, source, started_at, finished_at, status, error) VALUES ('sync', 'all', ?, ?, 'ok', NULL)",
                (now.timestamp() - 740, now.timestamp() - 720),
            )
            con.commit()
            con.close()

            # 1. Quiet hours: MAX(ingested_at) is 180m old, but infohub sync (2m ago) and hub.db poll (12m ago) are fresh -> OK
            issues = watchdog_collect._check_inbox_health(
                now=now,
                infohub_last_ok_at="2026-12-05T21:13:00Z",
                max_inbox_ing="2026-12-05T18:15:00Z",
                infohub_db=hub_db,
            )
            self.assertEqual(issues, [])

            # 2. drover-infohub-sync stalled (>30m) -> inbox_stale
            issues_sync = watchdog_collect._check_inbox_health(
                now=now,
                infohub_last_ok_at="2026-12-05T20:30:00Z",
                max_inbox_ing="2026-12-05T18:15:00Z",
                infohub_db=hub_db,
            )
            self.assertEqual([x["key"] for x in issues_sync], ["inbox_stale"])

            # 3. infohub.service upstream poll stalled (>60m) with latest error -> infohub_poll_stale
            con = sqlite3.connect(hub_db)
            con.execute("DELETE FROM polls")
            con.execute(
                "INSERT INTO polls (layer, source, started_at, finished_at, status, error) VALUES ('sync', 'all', ?, ?, 'ok', NULL)",
                (now.timestamp() - 4600, now.timestamp() - 4500),
            )
            con.execute(
                "INSERT INTO polls (layer, source, started_at, finished_at, status, error) VALUES ('sync', 'all', ?, ?, 'error', 'token expired')",
                (now.timestamp() - 600, now.timestamp() - 590),
            )
            con.commit()
            con.close()
            issues_poll = watchdog_collect._check_inbox_health(
                now=now,
                infohub_last_ok_at="2026-12-05T21:13:00Z",
                max_inbox_ing="2026-12-05T18:15:00Z",
                infohub_db=hub_db,
            )
            self.assertEqual([x["key"] for x in issues_poll], ["infohub_poll_stale"])
            self.assertIn("token expired", issues_poll[0]["detail"])

            # 4. Legacy fallback (no infohub_last_ok_at, no hub.db): stale ingested_at >120m still flags inbox_stale
            issues_fb = watchdog_collect._check_inbox_health(
                now=now,
                infohub_last_ok_at=None,
                max_inbox_ing="2026-12-05T18:15:00Z",
                infohub_db=Path(tmp) / "missing.db",
            )
            self.assertEqual([x["key"] for x in issues_fb], ["inbox_stale"])

    def test_learn_classifier_and_review_payload(self):
        # Canonicalization & source keys
        sk1, aid1 = lc.make_source_key("https://arxiv.org/html/2611.26596v1", "")
        sk2, aid2 = lc.make_source_key("https://arxiv.org/abs/2611.26596", "")
        self.assertEqual(sk1, "arxiv:2611.26596")
        self.assertEqual(sk1, sk2)
        self.assertEqual(aid1, aid2)
        sk_x, _ = lc.make_source_key("https://twitter.com/foo/status/2128667849308983457?s=20", "")
        self.assertEqual(sk_x, "x:2128667849308983457")

        # Distinct GitHub docs must NOT collide onto repo key; generic query params like `s` preserved
        sk_doc1, _ = lc.make_source_key("https://github.com/org/repo/blob/main/control.md", "")
        sk_doc2, _ = lc.make_source_key("https://github.com/org/repo/blob/main/vision.md", "")
        sk_repo, _ = lc.make_source_key("https://github.com/org/repo", "")
        self.assertEqual(sk_repo, "gh:org/repo")
        self.assertNotEqual(sk_doc1, sk_repo)
        self.assertNotEqual(sk_doc1, sk_doc2)
        sk_q1, _ = lc.make_source_key("https://example.org/book?s=ch1", "")
        sk_q2, _ = lc.make_source_key("https://example.org/book?s=ch2", "")
        self.assertNotEqual(sk_q1, sk_q2)

        # Path containing `10.` (DOI, Oct arXiv) must NOT be misclassified as private IP; bad ports must not crash
        self.assertFalse(lc.is_hard_noise("", "https://arxiv.org/abs/2310.01234", "paper群"))
        self.assertFalse(lc.is_hard_noise("", "https://doi.org/10.1145/1234567", "paper群"))
        self.assertTrue(lc.is_hard_noise("", "http://10.0.0.5:8080/admin", "paper群"))
        self.assertTrue(lc.is_hard_noise("", "https://applink.feishu.cn/client/message/open?id=1", "技术群"))
        self.assertFalse(lc.is_hard_noise("公开文档", "https://roboparty.feishu.cn/wiki/abc", "技术群"))
        self.assertEqual(lc.expand_short_url("https://t.co:99999/badport"), "https://t.co:99999/badport")

        # Credential detection & sanitization
        cred_url = "https://user:pass@docs.example.com/file?token=secret123&page=2"
        self.assertTrue(lc.has_sensitive_url_credentials(cred_url))
        san = lc.sanitize_url_for_display(cred_url)
        self.assertNotIn("secret123", san)
        self.assertNotIn("user:pass", san)
        self.assertIn("page=2", san)

        # Narrow hard-noise gate: allows bare arXiv/X/blogs, blocks commerce/meetings/self-promo
        self.assertFalse(lc.is_hard_noise("https://arxiv.org/abs/2611.37700", "https://arxiv.org/abs/2611.37700", "HomeParty Bench"))
        self.assertFalse(lc.is_hard_noise("", "https://cleo.blog/", "Humanoid Party OS"))
        self.assertTrue(lc.is_hard_noise("发糖视频", "https://x.com/RoboPartyLab/status/123", "吃喝玩乐"))
        self.assertTrue(lc.is_hard_noise("入会链接", "https://meeting.dingtalk.com/j/abc", "技术群"))

        # Person alias normalization
        amap = lc.build_alias_map([
            {"name": "徐灵昀", "aliases": ["君", "wxid_tuqsssc7jxlv11"]},
            {"name": "叶雷", "aliases": []},
        ])
        self.assertEqual(lc.normalize_person("君", amap), "徐灵昀")
        self.assertEqual(lc.normalize_person("叶雷 哈工大 上海创智学院", amap), "叶雷")

        # Review payload validation: float string score, score/decision consistency gate, bad score fallback
        cand = {
            "source_key": "arxiv:2612.01678",
            "url": "https://arxiv.org/abs/2612.01678",
            "source": "wechat",
            "channel": "技术群",
            "sender": "孙俊涵",
            "raw_text": "看这篇",
            "mentions": [{"sender": "孙俊涵", "channel": "技术群", "source": "wechat", "shared_at": "2026-12-05T10:00:00Z", "comment": "看这篇"}],
            "occurred_at": "2026-12-05T10:00:00Z",
            "fetched_title": "Test Paper",
            "fetched_desc": "Abstract",
            "inferred_kind": "paper",
        }
        p_merge = learn_sync.build_ingest_payload(cand, {
            "decision": "accept",
            "score": "85.5",
            "reason": "高价值",
            "kind": "paper",
            "clean_title": "测试论文",
            "summary": "核心摘要",
            "tags": ["RL"],
            "merge_block_id": "blk-1",
        }, {"blk-1"})
        self.assertEqual(p_merge["block_id"], "blk-1")
        self.assertEqual(p_merge["review_score"], 86)
        self.assertNotIn("new_block", p_merge)

        # Contradictory accept with score=5 must autonomously resolve to rejected (never needs_review)
        p_low = learn_sync.build_ingest_payload(cand, {
            "decision": "accept",
            "score": 5,
            "reason": "低分却写accept",
            "clean_title": "矛盾样本",
        }, {"blk-1"})
        self.assertEqual(p_low["review_status"], "rejected")

        # Legacy needs_review decision must also autonomously resolve to rejected
        p_border = learn_sync.build_ingest_payload(cand, {
            "decision": "needs_review",
            "score": 60,
            "reason": "边界信息不足",
            "clean_title": "边界样本",
        }, {"blk-1"})
        self.assertEqual(p_border["review_status"], "rejected")

        # Malformed NaN score must safely keep pending without raising
        p_nan = learn_sync.build_ingest_payload(cand, {
            "decision": "accept",
            "score": "NaN",
        }, {"blk-1"})
        self.assertEqual(p_nan["review_status"], "pending")

        p_new = learn_sync.build_ingest_payload(cand, {
            "decision": "accept",
            "score": 82,
            "reason": "新主题",
            "clean_title": "测试论文",
            "summary": "核心摘要",
            "merge_block_id": "nonexistent",
            "new_block_group": "grp-1",
            "new_block": {"category": "rl", "gap_focus": "RL骨架", "priority": "P1", "title": "新块"},
        }, {"blk-1"})
        self.assertNotIn("block_id", p_new)
        self.assertEqual(p_new["new_block_group"], "grp-1")
        self.assertEqual(p_new["new_block"]["title"], "新块")

        p_pend = learn_sync.build_ingest_payload(cand, None, {"blk-1"})
        self.assertEqual(p_pend["review_status"], "pending")

        # IPv6 literal bracket preservation & Bilibili multi-part episode key & generic `feature` param
        ipv6_u = lc.canonical_url("https://[2606:4700:4700::1111]:8443/doc?feature=v2")
        self.assertEqual(ipv6_u, "https://[2606:4700:4700::1111]:8443/doc?feature=v2")
        sk_b1, _ = lc.make_source_key("https://www.bilibili.com/video/BV1JUbxeMEsL?p=1", "")
        sk_b2, _ = lc.make_source_key("https://www.bilibili.com/video/BV1JUbxeMEsL?p=2", "")
        self.assertEqual(sk_b1, "bili:BV1JUbxeMEsL")
        self.assertEqual(sk_b2, "bili:BV1JUbxeMEsL:p2")
        sk_f1, _ = lc.make_source_key("https://example.org/docs?feature=a", "")
        sk_f2, _ = lc.make_source_key("https://example.org/docs?feature=b", "")
        self.assertNotEqual(sk_f1, sk_f2)

        # Out-of-range score (101) rejected -> pending; reject with score=55 -> autonomously stays rejected
        p_oob = learn_sync.build_ingest_payload(cand, {"decision": "accept", "score": 101, "clean_title": "OOB"}, set())
        self.assertEqual(p_oob["review_status"], "pending")
        p_mid_rej = learn_sync.build_ingest_payload(cand, {"decision": "reject", "score": 55, "clean_title": "Mid"}, set())
        self.assertEqual(p_mid_rej["review_status"], "rejected")

        # WeChat string "0" server_id & nested forwarded URL extraction
        import learn_wechat_sync as lws
        id1 = lws.valid_record_msg_id({"server_id": "0", "database": "msg_0.db", "local_id": 101, "timestamp": 1000}, "c1")
        id2 = lws.valid_record_msg_id({"server_id": "0", "database": "msg_0.db", "local_id": 102, "timestamp": 1000}, "c1")
        self.assertNotEqual(id1, id2)
        self.assertNotEqual(id1, "0")
        urls_f, _, _, _ = lws.extract_urls_and_text({
            "base_type": 49,
            "title": "合集",
            "forwarded": [{"title": "子卡片", "link": "https://arxiv.org/abs/2612.01678"}],
        })
        self.assertIn("https://arxiv.org/abs/2612.01678", urls_f)

        # Zhihu canonicalization, dedupe keys, profile filter, HR word boundary, and prefetched metadata reuse
        zh_ans = "https://www.zhihu.com/question/12345/answer/67890?share_code=abc&utm_source=wechat"
        self.assertEqual(lc.canonical_url(zh_ans), "https://www.zhihu.com/question/12345/answer/67890")
        self.assertEqual(lc.make_source_key(zh_ans, "")[0], "zhihu:a:67890")
        self.assertEqual(lc.make_source_key("https://zhuanlan.zhihu.com/p/998877?hb_pro=1", "")[0], "zhihu:p:998877")
        self.assertTrue(lc.is_profile_only_url("https://www.zhihu.com/people/some-user"))
        self.assertTrue(lc.is_profile_only_url("https://link.zhihu.com/?target=https%3A%2F%2Fexample.com"))
        self.assertFalse(lc.is_profile_only_url("https://zhuanlan.zhihu.com/p/998877"))
        self.assertFalse(lc.is_hard_noise("看这篇", "https://arxiv.org/abs/2612.01678", "Chrome 插件交流"))
        self.assertTrue(lc.is_hard_noise("看这篇", "https://arxiv.org/abs/2612.01678", "公司HR通知群"))

        zh_cand = {
            "source_key": "zhihu:p:998877",
            "url": "https://zhuanlan.zhihu.com/p/998877",
            "source": "zhihu",
            "prefetched_title": "世界模型原理拆解",
            "prefetched_desc": "从潜在动力学到控制策略的完整推导",
            "prefetched_kind": "",
        }
        orig_fetch = lc.fetch_url_metadata
        lc.fetch_url_metadata = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not fetch remote zhihu"))
        try:
            learn_sync.enrich_metadata([zh_cand], max_workers=1)
        finally:
            lc.fetch_url_metadata = orig_fetch
        self.assertEqual(zh_cand["fetched_title"], "世界模型原理拆解")
        self.assertEqual(zh_cand["fetched_desc"], "从潜在动力学到控制策略的完整推导")
        self.assertEqual(zh_cand["inferred_kind"], "blog")

    def test_paseo_usage_retries_transient_timeout_and_error(self):
        calls = []
        sleeps = []
        orig_base = quota_collect._paseo_base_argv
        orig_run = quota_collect.run
        try:
            quota_collect._paseo_base_argv = lambda: ["paseo", "usage"]

            # 1. First --refresh times out, second --refresh succeeds -> returns both cards without fallback to stale --json
            def fake_run_timeout_then_ok(argv, timeout=30):
                calls.append((argv, timeout))
                if len(calls) == 1:
                    raise TimeoutError("paseo busy")
                return json.dumps([
                    {
                        "id": "antigravity:d5eea700",
                        "sourceId": "antigravity",
                        "fetchedAt": "2026-12-06T15:35:00Z",
                        "report": {"status": "available", "windows": [{"id": "gemini-weekly", "label": "Gemini · Weekly", "usedPct": 20.0, "resetsAt": "2026-12-12T00:00:00Z"}]},
                    },
                    {
                        "id": "codex:1",
                        "sourceId": "codex",
                        "fetchedAt": "2026-12-06T15:35:00Z",
                        "report": {"status": "available", "windows": [{"id": "weekly", "label": "Weekly", "usedPct": 25.0}]},
                    },
                ])

            quota_collect.run = fake_run_timeout_then_ok
            items = quota_collect.paseo_usage(sleep_fn=sleeps.append)
            self.assertEqual(len(items), 2)
            self.assertEqual({x["provider"] for x in items}, {"agy", "codex"})
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][1], 40)
            self.assertEqual(sleeps, [2])

            # 2. Permanent 'unavailable' on an unused provider must NOT trigger extra retries
            calls.clear()
            sleeps.clear()

            def fake_run_unavailable(argv, timeout=30):
                calls.append((argv, timeout))
                return json.dumps([
                    {"id": "claude:none", "sourceId": "claude", "report": {"status": "unavailable"}},
                    {
                        "id": "codex:1",
                        "sourceId": "codex",
                        "fetchedAt": "2026-12-06T15:35:00Z",
                        "report": {"status": "available", "windows": [{"id": "weekly", "label": "Weekly", "usedPct": 10.0}]},
                    },
                ])

            quota_collect.run = fake_run_unavailable
            items2 = quota_collect.paseo_usage(sleep_fn=sleeps.append)
            self.assertEqual(len(items2), 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(sleeps, [])
        finally:
            quota_collect._paseo_base_argv = orig_base
            quota_collect.run = orig_run

    def test_watchdog_self_heal_quota_triggers_only_on_quota_stale(self):
        calls = []
        orig_req = watchdog_collect.request
        try:
            def fake_req(addr, path, data=None, timeout=15):
                calls.append((addr, path, data, timeout))
                return {"completed": ["quota"]}

            watchdog_collect.request = fake_req
            self.assertFalse(watchdog_collect._try_self_heal_quota("http://127.0.0.1:18097", [{"key": "hosts_stale", "detail": "x"}]))
            self.assertEqual(calls, [])
            self.assertTrue(watchdog_collect._try_self_heal_quota("http://127.0.0.1:18097", [{"key": "quota_stale:agy:Antigravity (云端 · d5eea7)", "detail": "x"}]))
            self.assertEqual(calls, [("http://127.0.0.1:18097", "collectors/refresh", {"name": "quota"}, 130)])
        finally:
            watchdog_collect.request = orig_req

    def test_dynamic_category_and_taxonomy_guardrails(self):
        cand = {
            "source_key": "arxiv:2612.99999",
            "url": "https://arxiv.org/abs/2612.99999",
            "source": "wechat",
            "channel": "群",
            "sender": "王樵之",
            "raw_text": "超表面光学计算",
            "mentions": [],
            "occurred_at": "2026-12-07T00:00:00Z",
        }
        p = learn_sync.build_ingest_payload(cand, {
            "decision": "accept",
            "score": 88,
            "reason": "新光学方向",
            "clean_title": "超表面光学计算",
            "new_block": {
                "category": "Optics / Photonics",
                "gap_focus": "光学计算",
                "priority": "P1",
                "title": "光学计算主题",
                "new_category": {
                    "slug": "optics",
                    "label": "光学与光子学",
                    "description": "超表面与光学器件",
                    "tone": "rose",
                },
            },
        }, set())
        self.assertEqual(p["new_block"]["category"], "optics")
        self.assertEqual(p["new_block"]["new_category"]["label"], "光学与光子学")

        blocks = [
            {"id": "b-guide", "category": "rl", "gap_focus": "MBRL", "title": "HTML图解", "url": "/learn-docs/x.html", "meta_json": "{}"},
            {"id": "b-user", "category": "rl", "gap_focus": "RL", "title": "手改块", "url": "https://a.com", "meta_json": '{"user_edited": true}'},
            {"id": "b-dup", "category": "rl", "gap_focus": "RL", "title": "大家周末好！！ACP", "url": "https://b.com", "meta_json": "{}"},
            {"id": "b-main", "category": "rl", "gap_focus": "RL", "title": "ACP主块", "url": "https://c.com", "meta_json": "{}"},
            {"id": "b-opt", "category": "foundation", "gap_focus": "光子", "title": "光子共振", "url": "https://d.com", "meta_json": "{}"},
        ]
        existing_cats = [{"slug": "foundation"}, {"slug": "rl"}, {"slug": "old_empty"}]
        plan = learn_sync.validate_taxonomy_plan({
            "rationale": "拆分光学并合并重复块",
            "categories": [
                {"slug": "rl", "label": "强化学习", "tone": "amber", "sort_order": 10},
                {"slug": "optics", "label": "光学与光子学", "tone": "rose", "sort_order": 20},
            ],
            "block_merges": [
                {"source_block_id": "b-guide", "target_block_id": "b-main", "reason": "不应允许"},
                {"source_block_id": "b-user", "target_block_id": "b-main", "reason": "不应允许"},
                {"source_block_id": "b-dup", "target_block_id": "b-main", "reason": "合法合并"},
                {"source_block_id": "b-main", "target_block_id": "b-opt", "reason": "链式禁止"},
            ],
            "block_updates": [
                {"id": "b-opt", "category": "optics", "gap_focus": "光子共振", "clean_title": "光子共振器件"},
                {"id": "b-user", "category": "rl", "gap_focus": "RL主线", "clean_title": "不应改用户标题"},
            ],
            "drop_empty_categories": ["old_empty", "rl", "nonexistent"],
        }, blocks, existing_cats)
        self.assertEqual([m["source_block_id"] for m in plan["block_merges"]], ["b-dup"])
        upd_map = {u["id"]: u["patch"] for u in plan["block_updates"]}
        self.assertEqual(upd_map["b-opt"]["category"], "optics")
        self.assertEqual(upd_map["b-opt"]["title"], "光子共振器件")
        self.assertNotIn("title", upd_map["b-user"])
        self.assertEqual(plan["drop_empty_categories"], ["old_empty"])

    def test_infohub_sync_noise_filter(self):
        self.assertTrue(infohub_sync.is_noise("Drover 看门狗检测到异常", "研发群", ()))
        self.assertTrue(infohub_sync.is_noise("正常讨论", "Claude技术交流群", ()))
        self.assertTrue(infohub_sync.is_noise("正常讨论", "系统运维日志", ()))
        self.assertTrue(infohub_sync.is_noise("正常讨论", "MyCustomSkipChat", ("customskip",)))
        self.assertFalse(infohub_sync.is_noise("讨论 S100 方案与评测", "核心研发群", ("customskip",)))

    def test_research_sync_reviewed_study_and_zh_title(self):
        base_study = {
            "id": "rsi-demo-camp",
            "dataset_task": "demo-camp",
            "eval_protocol": "自动整理",
            "sota_arm": "raw_arm",
            "sota_score": "10.0",
            "baseline_arm": "raw_base",
            "baseline_score": "5.0",
            "delta_text": "+5.0",
            "owner": "自动科研整理",
            "takeaways": "auto",
            "arms": [],
        }
        self.assertIs(research_sync.reviewed_study(None, base_study), base_study)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIs(research_sync.reviewed_study(root, base_study), base_study)
            cdir = root / "demo-camp"
            cdir.mkdir(parents=True)
            (cdir / "campaign.yaml").write_text('direction_title: "中文课题标题"\n', encoding="utf-8")
            payload = {
                "campaign": "demo-camp",
                "reviewed_at_beijing": "2026-12-07 03:46",
                "eval_protocol": "官方同口径待测",
                "sota_arm": "官方对照",
                "sota_score": "胜负待测",
                "baseline_arm": "基线",
                "baseline_score": "待复验",
                "delta_text": "未领先",
                "takeaways": "人工复核摘要",
                "rows": [{
                    "key": "a1",
                    "arm_name": "A1 开发集",
                    "primary_metric": "90.00",
                    "protocol": "九条件",
                    "denominator": "324/360",
                    "delta_vs_baseline": "-0.28pp",
                    "training_seeds": 1,
                    "source": "logs/audit.md",
                }],
            }
            (cdir / "reviewed_study.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig")
            out = research_sync.reviewed_study(root, base_study)
            self.assertEqual(out["sota_arm"], "官方对照")
            self.assertEqual(out["takeaways"], "人工复核摘要")
            self.assertEqual(len(out["arms"]), 1)
            self.assertEqual(out["arms"][0]["id"], "rsi-demo-camp-reviewed-a1")
            self.assertEqual(out["arms"][0]["run_date"], "2026-12-07 03:46")

            research_sync.write_status_map(root, "demo-camp", base_study)
            sm_path = cdir / "status_map.md"
            sm_text = sm_path.read_text(encoding="utf-8")
            self.assertIn("官方同口径待测", sm_text)
            self.assertIn("A1 开发集", sm_text)

            # Re-writing identical status_map must be idempotent and preserve mtime
            import os
            old_ts = 1700000000
            os.utime(sm_path, (old_ts, old_ts))
            research_sync.write_status_map(root, "demo-camp", base_study)
            self.assertEqual(int(sm_path.stat().st_mtime), old_ts)

            # Content change must still overwrite status_map.md
            updated_payload = {**payload, "sota_score": "92.50"}
            (cdir / "reviewed_study.json").write_text(json.dumps(updated_payload, ensure_ascii=False), encoding="utf-8")
            research_sync.write_status_map(root, "demo-camp", base_study)
            self.assertIn("92.50", sm_path.read_text(encoding="utf-8"))
            self.assertNotEqual(int(sm_path.stat().st_mtime), old_ts)

            # Restore original payload for subsequent assertions
            (cdir / "reviewed_study.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig")

            collected = research_sync.collect_from_campaigns_dir(root)
            self.assertEqual(len(collected), 1)
            self.assertEqual(collected[0]["dataset_task"], "中文课题标题")

            (cdir / "reviewed_study.json").write_text(json.dumps({**payload, "campaign": "wrong"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                research_sync.reviewed_study(root, base_study)
            (cdir / "reviewed_study.json").write_text(json.dumps({**payload, "rows": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                research_sync.reviewed_study(root, base_study)

    def test_watchdog_self_heal_waits_for_inflight_gpu_and_refreshes_idle_collectors(self):
        # 1. Target extraction covers hosts_stale, collector_fail, collector_overdue, quota_stale
        self.assertEqual(
            watchdog_collect._self_heal_targets([
                {"key": "collector_fail:gpu", "detail": "timeout"},
                {"key": "hosts_stale", "detail": "36 hosts"},
                {"key": "quota_stale:agy:cloud", "detail": "stale"},
                {"key": "collector_drift", "detail": "drift"},
            ]),
            ["gpu", "quota"],
        )

        # 2. When gpu is already running (lockstep race), wait for it to finish instead of calling refresh
        calls = []
        sleeps = []
        health_seq = iter([
            {"collectors": [{"name": "gpu", "running": True}, {"name": "quota", "running": False}]},
            {"collectors": [{"name": "gpu", "running": False}, {"name": "quota", "running": False}]},
        ])
        orig_req = watchdog_collect.request
        try:
            def fake_req(addr, path, data=None, timeout=15):
                calls.append((path, data, timeout))
                if path == "health/collectors":
                    return next(health_seq)
                return {"completed": [data["name"]]}

            watchdog_collect.request = fake_req
            healed = watchdog_collect._try_self_heal_collectors(
                "http://172.29.250.1:18097",
                [
                    {"key": "collector_fail:gpu", "detail": "context deadline exceeded"},
                    {"key": "hosts_stale", "detail": "36 hosts"},
                    {"key": "quota_stale:agy:cloud", "detail": "stale"},
                ],
                max_wait_s=10.0,
                poll_interval_s=2.0,
                sleep_fn=sleeps.append,
            )
            self.assertTrue(healed)
            self.assertEqual(sleeps, [2.0])
            # gpu was already in-flight and completed -> should NOT trigger redundant refresh; quota was idle -> refreshed
            refresh_calls = [c for c in calls if c[0] == "collectors/refresh"]
            self.assertEqual(refresh_calls, [("collectors/refresh", {"name": "quota"}, 130)])
        finally:
            watchdog_collect.request = orig_req

        # 3. When gpu is idle and failed earlier, trigger one deterministic refresh
        calls2 = []
        try:
            def fake_req2(addr, path, data=None, timeout=15):
                calls2.append((path, data, timeout))
                if path == "health/collectors":
                    return {"collectors": [{"name": "gpu", "running": False}]}
                return {"completed": [data["name"]]}

            watchdog_collect.request = fake_req2
            healed2 = watchdog_collect._try_self_heal_collectors(
                "http://172.29.250.1:18097",
                [{"key": "collector_fail:gpu", "detail": "timeout"}],
                max_wait_s=10.0,
                poll_interval_s=2.0,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(healed2)
            refresh_calls2 = [c for c in calls2 if c[0] == "collectors/refresh"]
            self.assertEqual(refresh_calls2, [("collectors/refresh", {"name": "gpu"}, 90)])
        finally:
            watchdog_collect.request = orig_req

    def test_common_local_proxy_bypass_includes_contabo_bind_ip(self):
        import common
        self.assertTrue(common._is_local_addr("http://127.0.0.1:18097"))
        self.assertTrue(common._is_local_addr("http://172.29.250.1:18097"))
        self.assertFalse(common._is_local_addr("https://example.com/api"))

    def test_learn_sync_reasoning_effort_defaults_and_fallback(self):
        import io
        import os
        import urllib.error
        import urllib.request

        # Defaults: bounded batch/review/budget and low reasoning effort for reasoning models
        self.assertEqual(learn_sync.DEFAULT_REVIEW_BATCH_SIZE, 5)
        self.assertEqual(learn_sync.DEFAULT_MAX_REVIEW, 20)
        self.assertEqual(learn_sync.DEFAULT_LLM_TIMEOUT_S, 55.0)
        self.assertEqual(learn_sync.DEFAULT_TIME_BUDGET_S, 105.0)

        prev_env = os.environ.pop("DROVER_LEARN_LLM_REASONING_EFFORT", None)
        orig_env_files = learn_sync.DEFAULT_ENV_FILES
        try:
            learn_sync.DEFAULT_ENV_FILES = ()
            self.assertEqual(learn_sync.resolve_reasoning_effort("gpt-6.2-astra"), "low")
            self.assertEqual(learn_sync.resolve_reasoning_effort("gpt-6.1-sol"), "low")
            self.assertEqual(learn_sync.resolve_reasoning_effort("gpt-6-luna"), "")
            os.environ["DROVER_LEARN_LLM_REASONING_EFFORT"] = "off"
            self.assertEqual(learn_sync.resolve_reasoning_effort("gpt-6.2-astra"), "")
            os.environ["DROVER_LEARN_LLM_REASONING_EFFORT"] = "medium"
            self.assertEqual(learn_sync.resolve_reasoning_effort("gpt-6-luna"), "medium")
        finally:
            learn_sync.DEFAULT_ENV_FILES = orig_env_files
            if prev_env is None:
                os.environ.pop("DROVER_LEARN_LLM_REASONING_EFFORT", None)
            else:
                os.environ["DROVER_LEARN_LLM_REASONING_EFFORT"] = prev_env

        # _post_chat_completions retries once without reasoning_effort on HTTP 400 mentioning reasoning
        sent_payloads = []

        class _FakeResp:
            def __init__(self, obj):
                self._raw = json.dumps(obj).encode("utf-8")
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        class _FakeOpener:
            def open(self, req, timeout=None):
                body = json.loads(req.data.decode("utf-8"))
                sent_payloads.append((body, timeout))
                if len(sent_payloads) == 1:
                    raise urllib.error.HTTPError(
                        req.full_url,
                        400,
                        "Bad Request",
                        {},
                        io.BytesIO(b'{"error":{"message":"unsupported parameter: reasoning_effort"}}'),
                    )
                return _FakeResp({"choices": [{"message": {"content": '{"results":[]}'}}]})

        orig_build = urllib.request.build_opener
        try:
            urllib.request.build_opener = lambda *a, **kw: _FakeOpener()
            out = learn_sync._post_chat_completions(
                "https://api.example.com/v1",
                "k",
                {"model": "custom-model", "reasoning_effort": "low", "messages": []},
                timeout=30.0,
            )
            self.assertIn("choices", out)
            self.assertEqual(len(sent_payloads), 2)
            self.assertEqual(sent_payloads[0][0].get("reasoning_effort"), "low")
            self.assertNotIn("reasoning_effort", sent_payloads[1][0])
            self.assertEqual(sent_payloads[0][1], 30.0)
        finally:
            urllib.request.build_opener = orig_build

        # Watchdog self-heal uses 130s timeout for learn collector (covers bounded 105s run budget)
        calls = []
        orig_req = watchdog_collect.request
        try:
            def fake_req(addr, path, data=None, timeout=15):
                calls.append((path, data, timeout))
                if path == "health/collectors":
                    return {"collectors": [{"name": "learn", "running": False}]}
                return {"completed": [data["name"]]}

            watchdog_collect.request = fake_req
            healed = watchdog_collect._try_self_heal_collectors(
                "http://172.29.250.1:18097",
                [{"key": "collector_fail:learn", "detail": "signal: killed"}],
                max_wait_s=5.0,
                poll_interval_s=1.0,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(healed)
            refresh_calls = [c for c in calls if c[0] == "collectors/refresh"]
            self.assertEqual(refresh_calls, [("collectors/refresh", {"name": "learn"}, 130)])
        finally:
            watchdog_collect.request = orig_req

    def test_colab_argv_ipv4_first_shim_and_retry(self):
        import os
        import sys
        import types
        import common
        import gpu_collect

        # 1. POSIX Python colab CLI script wraps via shebang interpreter with IPv4-first getaddrinfo shim
        with tempfile.TemporaryDirectory() as tmp:
            shim_bin = Path(tmp) / "colab"
            shim_bin.write_text(
                f"#!{sys.executable}\nimport sys\nfrom colab_cli.cli import main\nsys.exit(main())\n",
                encoding="utf-8",
            )
            argv = common.colab_argv(str(shim_bin), ["--auth=adc", "usage"])
            if os.name != "nt":
                self.assertEqual(argv[0], sys.executable)
                self.assertEqual(argv[1], "-c")
                self.assertIn("AF_INET", argv[2])
                self.assertEqual(argv[3:], ["--auth=adc", "usage"])
            else:
                self.assertEqual(argv, [str(shim_bin), "--auth=adc", "usage"])

            # Non-Python binary falls back untouched
            other_bin = Path(tmp) / "colab-bin"
            other_bin.write_bytes(b"\x7fELFbinary")
            self.assertEqual(
                common.colab_argv(str(other_bin), ["--auth=adc", "usage"]),
                [str(other_bin), "--auth=adc", "usage"],
            )

        # 2. gpu_collect.poll_colab_host retries once on transient usage timeout and posts heartbeat
        calls = []
        posted = []
        orig_find = gpu_collect.find_colab_bin
        orig_run = gpu_collect.run
        orig_post = gpu_collect.post
        try:
            gpu_collect.find_colab_bin = lambda: "/tmp/nonexistent-colab-mock"
            def fake_gpu_run(argv, timeout=30):
                calls.append((argv, timeout))
                if len(calls) == 1:
                    raise TimeoutError("transient ipv6 stall")
                if "usage" in argv:
                    return "Current balance: 2421.36 compute units\nUsage rate: 0.00/hr\nActive assignments: 0\n"
                return "[colab] No active sessions found on server.\n"

            gpu_collect.run = fake_gpu_run
            gpu_collect.post = lambda a, path, data: posted.append((path, data))
            fake_args = types.SimpleNamespace(addr="http://127.0.0.1:18097", dry_run=False)
            res = gpu_collect.poll_colab_host(fake_args, [{"id": "host-colab-cloud"}], auth_mode="adc")
            self.assertIsNotNone(res)
            self.assertEqual(res[1], "online")
            self.assertEqual(len(calls), 3)  # usage fail + usage retry ok + sessions ok
            self.assertEqual(calls[0][1], 25)
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0][0], "hosts/host-colab-cloud/heartbeat")
            self.assertEqual(posted[0][1]["status"], "online")
        finally:
            gpu_collect.find_colab_bin = orig_find
            gpu_collect.run = orig_run
            gpu_collect.post = orig_post

        # 3. quota_collect.colab_snapshot retries once on transient timeout and parses CU balance
        q_calls = []
        orig_q_run = quota_collect.run
        orig_which = quota_collect.shutil.which
        try:
            quota_collect.shutil.which = lambda name: "/tmp/nonexistent-colab-mock" if name == "colab" else orig_which(name)
            orig_is_file = Path.is_file
            Path.is_file = lambda self: True if str(self) == "/tmp/nonexistent-colab-mock" else orig_is_file(self)
            try:
                def fake_q_run(argv, timeout=30):
                    q_calls.append((argv, timeout))
                    if len(q_calls) == 1:
                        raise TimeoutError("transient stall")
                    return "Current balance: 2421.36 compute units\nUsage rate: 0.00/hr\nActive assignments: 0\n"

                quota_collect.run = fake_q_run
                snap = quota_collect.colab_snapshot()
                self.assertIsNotNone(snap)
                self.assertEqual(snap["provider"], "colab")
                self.assertEqual(snap["stale"], 0)
                self.assertIn("2,421.36 CU", snap["remaining_text"])
                self.assertEqual(len(q_calls), 2)
                self.assertEqual(q_calls[0][1], 25)
            finally:
                Path.is_file = orig_is_file
        finally:
            quota_collect.run = orig_q_run
            quota_collect.shutil.which = orig_which

    def test_research_sync_remote_ps_filters_shell_utilities(self):
        import shlex
        import subprocess
        import sys
        import types

        captured_py = []
        orig_run = research_sync.subprocess.run
        try:
            def fake_ssh_run(cmd, **kw):
                # Extract the python3 -c <script> payload passed over ssh
                remote_cmd = cmd[-1]
                tokens = shlex.split(remote_cmd)
                self.assertEqual(tokens[:2], ["python3", "-c"])
                captured_py.append(tokens[2])
                return types.SimpleNamespace(returncode=0, stdout='{"dirs":[],"live_jobs":[]}')

            research_sync.subprocess.run = fake_ssh_run
            research_sync._scan_one_remote_host("4090-1", ["/tmp/nonexistent-root"])
        finally:
            research_sync.subprocess.run = orig_run

        self.assertEqual(len(captured_py), 1)
        script = captured_py[0]

        # Execute the generated remote probe locally with stubbed ps/nvidia-smi commands
        stub = (
            "import types, subprocess as _sp\n"
            "def _fake_run(argv, **kw):\n"
            "  if argv and argv[0] == 'ps':\n"
            "    out = '\\n'.join([\n"
            "      '101 50 tail -f /data/wqz/proj-a/runs/arm1/train_log.txt',\n"
            "      '102 40 /usr/bin/cat /data/wqz/proj-a/eval_foo.py',\n"
            "      '103 30 ls -la /data/wqz/proj-a/runs/arm2/run_arm.sh',\n"
            "      '104 20 tmux attach -t train_proj',\n"
            "      '105 90 python3 /data/wqz/proj-a/train_policy.py --arm arm_real --device cuda:2',\n"
            "    ])\n"
            "    return types.SimpleNamespace(returncode=0, stdout=out)\n"
            "  return types.SimpleNamespace(returncode=0, stdout='')\n"
            "_sp.run = _fake_run\n"
        )
        proc = subprocess.run([sys.executable, "-c", stub + script], capture_output=True, text=True, check=True)
        payload = json.loads(proc.stdout)
        jobs = payload["live_jobs"]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["pid"], "105")
        self.assertEqual(jobs[0]["arm"], "arm_real")
        self.assertEqual(jobs[0]["gpu"], "2")

    def test_watchdog_classifies_paseo_auth_rejection_as_external(self):
        import types

        docs = [
            {
                "id": "codex:aaa97235-4b22-42a5-8b09-e5fcba9cc874",
                "sourceId": "codex",
                "account": {"label": "qiaozhiw1@gmail.com"},
                "report": {"status": "unavailable", "problem": {"kind": "rejected", "status": 401, "refreshedBy": "codex"}},
            },
            {
                "id": "antigravity:d5eea700",
                "sourceId": "antigravity",
                "report": {"status": "available", "windows": [{"id": "gemini-weekly", "usedPct": 1.0}]},
            },
            {
                "id": "antigravity:beef0199",
                "sourceId": "antigravity",
                "report": {"status": "unavailable", "problem": {"kind": "rejected", "status": 401}},
            },
            {
                "id": "claude:none",
                "sourceId": "claude",
                "report": {"status": "unavailable", "problem": {"kind": "network"}},
            },
        ]

        # 1. Quota collector surfaces concise auth rejection notes only for auth errors
        notes = quota_collect._paseo_auth_rejection_notes(docs)
        self.assertEqual(notes, ["codex: HTTP 401 rejected", "agy: HTTP 401 rejected"])

        # 2. Watchdog matcher routes auth-rejected single/specific cards to ext_issues, leaving healthy-provider cards auto-fixable
        rejections = watchdog_collect._extract_paseo_auth_rejections(docs)
        self.assertIn("401", watchdog_collect._match_paseo_auth_rejection("codex", "Codex (GPT-6.2 Astra)", rejections) or "")
        self.assertIn("401", watchdog_collect._match_paseo_auth_rejection("agy", "Antigravity (云端 · beef01)", rejections) or "")
        self.assertIsNone(watchdog_collect._match_paseo_auth_rejection("agy", "Antigravity (云端 · d5eea7)", rejections))
        self.assertIsNone(watchdog_collect._match_paseo_auth_rejection("claude", "Claude Code (中转额度)", rejections))

        # 3. End-to-end collect_checks routes Codex 401 stale card to ext_issues (no LLM repair spawn)
        orig_req = watchdog_collect.request
        orig_auth = watchdog_collect._paseo_auth_rejections
        orig_db = watchdog_collect.DROVER_DB
        orig_repo = watchdog_collect.REPO_DIR
        orig_sub = watchdog_collect.subprocess.run
        try:
            now_iso = "2099-01-01T00:00:00Z"

            def fake_req(addr, path, data=None, timeout=15):
                if path == "health/collectors":
                    return {"boot_at": "2026-01-01T00:00:00Z", "collectors": []}
                if path == "quota":
                    return [
                        {
                            "provider": "codex",
                            "account_label": "Codex (GPT-6.2 Astra)",
                            "captured_at": "2026-12-13T21:19:54.923Z",
                            "remaining_text": "剩余 100.0% · 38,078 credits",
                            "stale": 1,
                        },
                        {
                            "provider": "agy",
                            "account_label": "Antigravity (云端 · d5eea7)",
                            "captured_at": "2026-12-13T21:19:54.923Z",
                            "remaining_text": "剩余 99.0%",
                            "stale": 1,
                        },
                    ]
                if path == "hosts":
                    return [{"id": "host-local", "name": "Contabo", "policy": "allowed", "last_seen_at": now_iso}]
                return {}

            watchdog_collect.request = fake_req
            watchdog_collect._paseo_auth_rejections = lambda: rejections
            watchdog_collect.DROVER_DB = Path("/nonexistent/drover.db")
            watchdog_collect.REPO_DIR = Path("/nonexistent/repo")
            watchdog_collect.subprocess.run = lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout="active\n")

            auto_issues, ext_issues = watchdog_collect.collect_checks("http://127.0.0.1:18097")
            self.assertEqual([x["key"] for x in auto_issues], ["quota_stale:agy:Antigravity (云端 · d5eea7)"])
            self.assertEqual([x["key"] for x in ext_issues], ["quota_auth_rejected:codex:Codex (GPT-6.2 Astra)"])
            self.assertIn("HTTP 401", ext_issues[0]["detail"])
        finally:
            watchdog_collect.request = orig_req
            watchdog_collect._paseo_auth_rejections = orig_auth
            watchdog_collect.DROVER_DB = orig_db
            watchdog_collect.REPO_DIR = orig_repo
            watchdog_collect.subprocess.run = orig_sub

    def test_watchdog_classifies_learn_upstream_http_error_as_external_and_retries_transient(self):
        import io
        import types
        import urllib.error
        import urllib.request

        # 1. Matcher only routes external upstream LLM HTTP codes (401/402/403/429/502/503/504) without Traceback
        err_503 = (
            "exit status 1 | learn_sync WARN: LLM batch 1 failed "
            "(HTTP Error 503: Service Unavailable); keeping 13 pending"
        )
        self.assertEqual(watchdog_collect._match_learn_upstream_http_error(err_503), 503)
        self.assertEqual(
            watchdog_collect._match_learn_upstream_http_error(
                "learn_sync WARN: LLM batch 2 failed (HTTP Error 429: Too Many Requests)"
            ),
            429,
        )
        self.assertIsNone(
            watchdog_collect._match_learn_upstream_http_error(
                "learn_sync WARN: LLM batch 1 failed (HTTP Error 400: Bad Request)"
            )
        )
        self.assertIsNone(
            watchdog_collect._match_learn_upstream_http_error(
                "learn_sync WARN: LLM batch 1 failed (The read operation timed out)"
            )
        )
        self.assertIsNone(
            watchdog_collect._match_learn_upstream_http_error(
                "Traceback (most recent call last): learn_sync WARN: LLM batch 1 failed (HTTP Error 503)"
            )
        )

        # 2. End-to-end collect_checks routes learn upstream 503 to ext_issues while keeping 400/other collectors auto
        orig_req = watchdog_collect.request
        orig_db = watchdog_collect.DROVER_DB
        orig_repo = watchdog_collect.REPO_DIR
        orig_sub = watchdog_collect.subprocess.run
        try:
            now_iso = "2099-01-01T00:00:00Z"

            def make_fake_req(learn_err):
                def _fake(addr, path, data=None, timeout=15):
                    if path == "health/collectors":
                        return {
                            "boot_at": "2026-01-01T00:00:00Z",
                            "collectors": [
                                {
                                    "name": "learn",
                                    "interval_minutes": 60,
                                    "running": False,
                                    "consecutive_fails": 3,
                                    "last_ok_at": "2026-12-17T14:41:36Z",
                                    "last_error": learn_err,
                                }
                            ],
                        }
                    if path == "quota":
                        return []
                    if path == "hosts":
                        return [{"id": "host-local", "name": "Contabo", "policy": "allowed", "last_seen_at": now_iso}]
                    return {}
                return _fake

            watchdog_collect.DROVER_DB = Path("/nonexistent/drover.db")
            watchdog_collect.REPO_DIR = Path("/nonexistent/repo")
            watchdog_collect.subprocess.run = lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout="active\n")

            watchdog_collect.request = make_fake_req(err_503)
            auto_issues, ext_issues = watchdog_collect.collect_checks("http://127.0.0.1:18097")
            self.assertEqual(auto_issues, [])
            self.assertEqual([x["key"] for x in ext_issues], ["collector_upstream_http:learn:503"])
            self.assertIn("HTTP 503", ext_issues[0]["detail"])

            watchdog_collect.request = make_fake_req("exit status 1 | learn_sync WARN: LLM batch 1 failed (HTTP Error 400: Bad Request)")
            auto_issues, ext_issues = watchdog_collect.collect_checks("http://127.0.0.1:18097")
            self.assertEqual([x["key"] for x in auto_issues], ["collector_fail:learn"])
            self.assertEqual(ext_issues, [])
        finally:
            watchdog_collect.request = orig_req
            watchdog_collect.DROVER_DB = orig_db
            watchdog_collect.REPO_DIR = orig_repo
            watchdog_collect.subprocess.run = orig_sub

        # 3. learn_sync: gpt-6.3 default model & reasoning default + single bounded retry on transient HTTP 503
        self.assertEqual(learn_sync.DEFAULT_LLM_MODEL, "gpt-6.3-astra")
        orig_env_files = learn_sync.DEFAULT_ENV_FILES
        try:
            learn_sync.DEFAULT_ENV_FILES = ()
            self.assertEqual(learn_sync.resolve_reasoning_effort("gpt-6.3-astra"), "low")
        finally:
            learn_sync.DEFAULT_ENV_FILES = orig_env_files

        class _FakeResp:
            def __init__(self, obj):
                self._raw = json.dumps(obj).encode("utf-8")
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        attempts = []
        sleeps = []

        class _Flaky503Opener:
            def open(self, req, timeout=None):
                attempts.append(timeout)
                if len(attempts) == 1:
                    raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b"busy"))
                return _FakeResp({"choices": [{"message": {"content": '{"results":[]}'}}]})

        orig_build = urllib.request.build_opener
        try:
            urllib.request.build_opener = lambda *a, **kw: _Flaky503Opener()
            out = learn_sync._post_chat_completions(
                "https://api.example.com/v1",
                "k",
                {"model": "gpt-6.3-astra", "messages": []},
                timeout=30.0,
                retry_delay_s=2.0,
                sleep_fn=sleeps.append,
            )
            self.assertIn("choices", out)
            self.assertEqual(attempts, [30.0, 28.0])
            self.assertEqual(sleeps, [2.0])

            # Persistent 503 fails after exactly 2 attempts (no infinite retry)
            always_calls = []

            class _Always503Opener:
                def open(self, req, timeout=None):
                    always_calls.append(timeout)
                    raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b"down"))

            urllib.request.build_opener = lambda *a, **kw: _Always503Opener()
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                learn_sync._post_chat_completions(
                    "https://api.example.com/v1",
                    "k",
                    {"model": "gpt-6.3-astra", "messages": []},
                    timeout=30.0,
                    retry_delay_s=2.0,
                    sleep_fn=lambda _: None,
                )
            self.assertEqual(ctx.exception.code, 503)
            self.assertEqual(len(always_calls), 2)
        finally:
            urllib.request.build_opener = orig_build

    def test_watchdog_classifies_edge_only_codex_quota_as_external_when_cloud_unconfigured(self):
        import os
        import types

        cloud_docs_no_codex = [
            {"id": "copilot:default", "sourceId": "copilot", "report": {"status": "available", "windows": []}},
            {"id": "antigravity:d5eea7", "sourceId": "antigravity", "report": {"status": "available", "windows": []}},
        ]
        cloud_docs_with_codex = [
            *cloud_docs_no_codex,
            {"id": "codex:acct1", "sourceId": "codex", "report": {"status": "available", "windows": []}},
        ]

        with tempfile.TemporaryDirectory() as td:
            codex_home = Path(td)
            # 1. Helper unit checks: False only when Paseo docs are valid & lack codex AND auth.json is absent
            self.assertIs(watchdog_collect._has_local_codex_quota_source(cloud_docs_no_codex, codex_home), False)
            self.assertIs(watchdog_collect._has_local_codex_quota_source(cloud_docs_with_codex, codex_home), True)
            self.assertIsNone(watchdog_collect._has_local_codex_quota_source(None, codex_home))
            self.assertIsNone(watchdog_collect._has_local_codex_quota_source([], codex_home))

            # 2. End-to-end collect_checks: edge-only codex -> ext_issues; cloud agy -> auto_issues
            orig_req = watchdog_collect.request
            orig_auth = watchdog_collect._paseo_auth_rejections
            orig_docs = watchdog_collect._paseo_usage_docs
            orig_db = watchdog_collect.DROVER_DB
            orig_repo = watchdog_collect.REPO_DIR
            orig_sub = watchdog_collect.subprocess.run
            orig_codex_home = os.environ.get("CODEX_HOME")
            try:
                os.environ["CODEX_HOME"] = str(codex_home)
                now_iso = "2099-01-01T00:00:00Z"

                def fake_req(addr, path, data=None, timeout=15):
                    if path == "health/collectors":
                        return {"boot_at": "2026-01-01T00:00:00Z", "collectors": []}
                    if path == "quota":
                        return [
                            {
                                "provider": "codex",
                                "account_label": "Codex (GPT-6.2 Astra)",
                                "captured_at": "2026-12-23T05:13:53.862Z",
                                "remaining_text": "剩余 75.0% · 35,900 credits",
                                "stale": 1,
                            },
                            {
                                "provider": "agy",
                                "account_label": "Antigravity (云端 · d5eea7)",
                                "captured_at": "2026-12-23T05:13:53.862Z",
                                "remaining_text": "剩余 30.4%",
                                "stale": 1,
                            },
                        ]
                    if path == "hosts":
                        return [{"id": "host-local", "name": "Contabo", "policy": "allowed", "last_seen_at": now_iso}]
                    return {}

                watchdog_collect.request = fake_req
                watchdog_collect._paseo_auth_rejections = lambda: {}
                watchdog_collect.DROVER_DB = Path("/nonexistent/drover.db")
                watchdog_collect.REPO_DIR = Path("/nonexistent/repo")
                watchdog_collect.subprocess.run = lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout="active\n")

                # Case A: cloud has no codex source & no auth.json -> codex goes to ext_issues
                watchdog_collect._paseo_usage_docs = lambda: cloud_docs_no_codex
                auto_issues, ext_issues = watchdog_collect.collect_checks("http://127.0.0.1:18097")
                self.assertEqual([x["key"] for x in auto_issues], ["quota_stale:agy:Antigravity (云端 · d5eea7)"])
                self.assertEqual([x["key"] for x in ext_issues], ["quota_stale:codex:Codex (GPT-6.2 Astra)"])
                self.assertIn("Edge-Push", ext_issues[0]["detail"])

                # Case B: Paseo unavailable (None) -> indeterminate, stays auto_issues
                watchdog_collect._paseo_usage_docs = lambda: None
                auto_issues, ext_issues = watchdog_collect.collect_checks("http://127.0.0.1:18097")
                self.assertEqual(
                    [x["key"] for x in auto_issues],
                    ["quota_stale:codex:Codex (GPT-6.2 Astra)", "quota_stale:agy:Antigravity (云端 · d5eea7)"],
                )
                self.assertEqual(ext_issues, [])

                # Case C: local auth.json exists -> stays auto_issues
                (codex_home / "auth.json").write_text("{}", encoding="utf-8")
                self.assertIs(watchdog_collect._has_local_codex_quota_source(cloud_docs_no_codex, codex_home), True)
                watchdog_collect._paseo_usage_docs = lambda: cloud_docs_no_codex
                auto_issues, ext_issues = watchdog_collect.collect_checks("http://127.0.0.1:18097")
                self.assertEqual(
                    [x["key"] for x in auto_issues],
                    ["quota_stale:codex:Codex (GPT-6.2 Astra)", "quota_stale:agy:Antigravity (云端 · d5eea7)"],
                )
                self.assertEqual(ext_issues, [])
            finally:
                watchdog_collect.request = orig_req
                watchdog_collect._paseo_auth_rejections = orig_auth
                watchdog_collect._paseo_usage_docs = orig_docs
                watchdog_collect.DROVER_DB = orig_db
                watchdog_collect.REPO_DIR = orig_repo
                watchdog_collect.subprocess.run = orig_sub
                if orig_codex_home is None:
                    os.environ.pop("CODEX_HOME", None)
                else:
                    os.environ["CODEX_HOME"] = orig_codex_home









