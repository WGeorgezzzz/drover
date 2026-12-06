"""Regression tests for eng-ship, compete-loop, GPUAllocator card caps, and parallel_dispatch."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from research_engine import compete_loop, eng_review, parallel_dispatch
from research_engine.gpu_allocator import GPUAllocator, GPUStatus


class TestGPUAllocatorCardCap(unittest.TestCase):
    def test_existing_lease_max_self_procs_blocks_other_campaign_without_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            alloc = GPUAllocator(Path(td) / "state.sqlite3")

            def make_gpu(self_pids: int = 0, free_mb: int = 22000) -> list[GPUStatus]:
                return [
                    GPUStatus(
                        host="4090-14",
                        index=2,
                        name="NVIDIA GeForce RTX 4090",
                        total_mb=24564,
                        used_mb=24564 - free_mb,
                        free_mb=free_mb,
                        util_pct=10,
                        active_pids=self_pids,
                        self_pids=self_pids,
                        other_pids=0,
                    )
                ]

            l1 = alloc.acquire(
                ["4090-14"],
                campaign_id="ecm2027-competition-20261205",
                arm_id="ecm_arm_1",
                min_free_vram_mb=4000,
                mode="shared_self",
                reserve_free_gpus=0,
                max_self_procs_per_gpu=2,
                _probe_fn=lambda _: make_gpu(0, 24564),
                _recheck_fn=lambda _: make_gpu(0, 24564),
                _external_free_fn=lambda _: 10,
            )
            self.assertIsNotNone(l1)

            l2 = alloc.acquire(
                ["4090-14"],
                campaign_id="ecm2027-competition-20261205",
                arm_id="ecm_arm_2",
                min_free_vram_mb=4000,
                mode="shared_self",
                reserve_free_gpus=0,
                max_self_procs_per_gpu=2,
                _probe_fn=lambda _: make_gpu(1, 18000),
                _recheck_fn=lambda _: make_gpu(1, 18000),
                _external_free_fn=lambda _: 10,
            )
            self.assertIsNotNone(l2)

            # Third caller from a DIFFERENT campaign omits max_self_procs_per_gpu (defaults to 0).
            # It MUST still be blocked by the existing leases' persisted card cap (2).
            l3 = alloc.acquire(
                ["4090-14"],
                campaign_id="any2sim-track-b",
                arm_id="track_b_photoreal",
                min_free_vram_mb=2000,
                mode="shared_self",
                reserve_free_gpus=0,
                max_self_procs_per_gpu=0,
                _probe_fn=lambda _: make_gpu(2, 14000),
                _recheck_fn=lambda _: make_gpu(2, 14000),
                _external_free_fn=lambda _: 10,
            )
            self.assertIsNone(l3)


class TestEngReviewFixes(unittest.TestCase):
    def test_merge_base_diff_and_untracked_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            (repo / "base.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "base.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

            # Create feature branch before another track commits to main
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/track-b"], check=True, capture_output=True)
            (repo / "track_b.py").write_text("def b():\n    return 2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "track_b.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "track b"], check=True, capture_output=True)

            # Advance main with unrelated Track-A file
            subprocess.run(["git", "-C", str(repo), "checkout", "main"], check=True, capture_output=True)
            (repo / "track_a_only.py").write_text("def a():\n    return 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "track_a_only.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "track a"], check=True, capture_output=True)

            # Switch back to feat/track-b and add an untracked file inside a brand-new directory
            subprocess.run(["git", "-C", str(repo), "checkout", "feat/track-b"], check=True, capture_output=True)
            new_dir = repo / "new_pkg"
            new_dir.mkdir()
            (new_dir / "helper.py").write_text("def h():\n    return 3\n", encoding="utf-8")

            ctx = eng_review.collect_review_context(repo, base_ref="main")
            self.assertIn("track_b.py", ctx["changed_files"])
            self.assertIn("new_pkg/helper.py", ctx["changed_files"])
            self.assertNotIn("track_a_only.py", ctx["changed_files"])

    def test_convergence_p1_normalizes_backticks_and_basenames(self) -> None:
        all_p1 = [
            {"reviewer": "codex:gpt-6.2-astra", "file": "`any2sim/foo.py`:42", "issue": "race"},
            {"reviewer": "antigravity:gemini-4-neon", "file": "foo.py (L45)", "issue": "same race"},
            {"reviewer": "claude:claude-opus-5-5", "file": "any2sim/bar.py:10", "issue": "isolated"},
        ]
        blocking, deferred = eng_review._partition_convergence_p1(
            all_p1,
            known_files=["any2sim/foo.py", "any2sim/bar.py"],
        )
        self.assertEqual(len(blocking), 2)
        self.assertEqual(len(deferred), 1)
        self.assertEqual(deferred[0]["file"], "any2sim/bar.py:10")


class TestCompeteLoopFixes(unittest.TestCase):
    def test_eval_split_isolation_and_secondary_sota_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "cmp"
            compete_loop.init_competition(
                cdir,
                title="DemoComp",
                metric_name="official_13_rate",
                secondary_metric="true_physical_13_rate",
                baseline_score=0.1,
                min_secondary_for_sota=0.05,
            )
            compete_loop.manage_route(cdir, route_id="r1", status="ACTIVE", paradigm="p1")

            # Wide-DR non-primary split must NOT promote SOTA or increment official stale streak
            r_wd = compete_loop.record_attempt(
                cdir,
                name="wd_high",
                score=0.9,
                secondary_score=0.9,
                route="r1",
                stage="full",
                eval_split="wide_dr",
                change="wide dr test",
            )
            self.assertFalse(r_wd["is_sota"])
            self.assertEqual(r_wd["stale_streak"], 0)
            self.assertEqual(r_wd["best_score"], 0.1)

            # High primary score but 0.0 secondary must be blocked by min_secondary_for_sota
            r_cheat = compete_loop.record_attempt(
                cdir,
                name="cheat_off",
                score=0.5,
                secondary_score=0.0,
                route="r1",
                stage="full",
                eval_split="official",
                change="slip on floor",
            )
            self.assertFalse(r_cheat["is_sota"])
            self.assertIn("min_secondary_for_sota", r_cheat["sota_blocked_reason"])
            self.assertEqual(r_cheat["best_score"], 0.1)

            # Valid official score passing secondary gate promotes SOTA
            r_good = compete_loop.record_attempt(
                cdir,
                name="good_off",
                score=0.4,
                secondary_score=0.3,
                route="r1",
                stage="full",
                eval_split="official",
                change="real physical win",
            )
            self.assertTrue(r_good["is_sota"])
            self.assertEqual(r_good["best_score"], 0.4)

    def test_race_uses_spawn_paseo_worker_and_surfaces_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "cmp_race"
            compete_loop.init_competition(cdir, title="RaceComp", metric_name="score")
            compete_loop.manage_route(cdir, route_id="route_a", status="ACTIVE", paradigm="vis")

            with mock.patch.object(parallel_dispatch, "_list_running_paseo_agents", return_value=[]):
                with mock.patch.object(
                    parallel_dispatch,
                    "_spawn_paseo_worker",
                    return_value={"agent_id": "ag-1", "short_id": "ag1", "title": "t"},
                ) as sp:
                    res = compete_loop.race_competition_routes(cdir, max_workers=2)
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["launched_count"], 1)
                    self.assertEqual(sp.call_count, 1)

                with mock.patch.object(
                    parallel_dispatch,
                    "_spawn_paseo_worker",
                    side_effect=RuntimeError("daemon down"),
                ):
                    res_fail = compete_loop.race_competition_routes(cdir, max_workers=2)
                    self.assertFalse(res_fail["ok"])
                    self.assertEqual(res_fail["failed_count"], 1)


class TestParallelDispatchFix(unittest.TestCase):
    def test_race_routes_dry_run_has_no_name_error(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cdir = Path(td) / "demo-campaign"
            cdir.mkdir()
            res = parallel_dispatch.race_routes(
                cdir,
                routes_arg="r1:first approach;r2:second approach",
                db_path=Path(td) / "state.sqlite3",
                portfolio_dir=Path(td) / "portfolio",
                dry_run=True,
            )
            self.assertEqual(len(res["launched"]), 2)


if __name__ == "__main__":
    unittest.main()
