# -*- coding: utf-8 -*-
"""Paper 6 Stage 0 パイロット用テスト（生成データ・動画・キーフレーム・リーク・見積）。"""

from __future__ import annotations

import argparse
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from exp_p6_stage0_pilot import (  # noqa: E402
    ESTIMATE_JSON,
    P6PilotRunner,
    fit_linear_curve,
    suggest_threshold,
)
from p6_pilot_media_generator import (  # noqa: E402
    DEFAULT_OUT_DIR,
    FORBIDDEN_LEAK_PATTERN,
    LEAK_CHECK_PATH,
)


class TestP6PilotHelpers(unittest.TestCase):
    def test_fit_linear_curve(self) -> None:
        fit = fit_linear_curve([(5, 1000), (10, 2000), (15, 3000)])
        self.assertAlmostEqual(fit["tokens_per_sec"], 200.0, places=2)
        self.assertAlmostEqual(fit["intercept"], 0.0, places=2)
        self.assertAlmostEqual(fit["r2"], 1.0, places=3)
        self.assertIsNone(fit_linear_curve([(5, 1000)])["tokens_per_sec"])

    def test_suggest_threshold_separable_and_overlap(self) -> None:
        rows = [
            {"p": 0.1, "y": 0.0},
            {"p": 0.2, "y": 0.0},
            {"p": 0.8, "y": 1.0},
            {"p": 0.9, "y": 1.0},
        ]
        res = suggest_threshold(rows, "p", "y")
        self.assertTrue(res["separable"])
        self.assertAlmostEqual(res["threshold"], 0.5, places=2)
        overlap = [{"p": 0.6, "y": 0.0}, {"p": 0.4, "y": 1.0}]
        self.assertFalse(suggest_threshold(overlap, "p", "y")["separable"])


@unittest.skipUnless((DEFAULT_OUT_DIR / "manifest.json").exists(), "pilot_p6 data not generated")
class TestP6PilotData(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads((DEFAULT_OUT_DIR / "manifest.json").read_text(encoding="utf-8"))

    def test_media_counts_and_leak_check(self) -> None:
        c = self.manifest["counts"]
        self.assertEqual(c["videos"], 3)
        self.assertEqual(c["screenshots"], 28)
        self.assertEqual(c["transition_pairs"], 8)
        self.assertEqual(c["micro_pairs"], 5)
        self.assertGreaterEqual(c["keyframes"], 3)
        leak = json.loads(LEAK_CHECK_PATH.read_text(encoding="utf-8"))
        self.assertTrue(leak["passed"])
        self.assertEqual(leak["sha256_overlap_count"], 0)

    def test_videos_and_decision_keyframes(self) -> None:
        try:
            import cv2
        except Exception:
            self.skipTest("OpenCV not installed (optional media dependency)")

        for v in self.manifest["videos"]:
            path = DEFAULT_OUT_DIR / "videos" / v["id"]
            self.assertTrue(path.is_file())
            cap = cv2.VideoCapture(str(path))
            count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            cap.release()
            self.assertEqual(count, v["frame_count"])
            kfs = [k for k in self.manifest["keyframes"] if k["video_id"] == v["id"]]
            self.assertGreaterEqual(len(kfs), 2)
            decision_kfs = [k for k in kfs if k["is_decision_keyframe"]]
            self.assertGreaterEqual(len(decision_kfs), 1)
            for k in kfs:
                self.assertGreaterEqual(max(int(k["width"]), int(k["height"])), 512)
                self.assertTrue((DEFAULT_OUT_DIR / k["id"]).is_file())

    def test_screenshot_categories_and_micro_leak_zero(self) -> None:
        cats: dict[str, int] = {}
        for s in self.manifest["screenshots"]:
            cats[s["category"]] = cats.get(s["category"], 0) + 1
        self.assertEqual(cats.get("settings_transition"), 10)
        self.assertEqual(cats.get("error_transition"), 6)
        self.assertEqual(cats.get("idle_or_spinner"), 4)
        self.assertEqual(cats.get("confidential_toast"), 4)
        self.assertEqual(cats.get("unrelated_popup"), 4)
        for pair in self.manifest["micro_pairs"]:
            texts = list(pair["text_lines_a"]) + list(pair["text_lines_b"])
            texts += [str(v) for k, v in pair.items() if k not in ("text_lines_a", "text_lines_b")]
            texts += [pair["a"], pair["b"]]
            for t in texts:
                self.assertIsNone(FORBIDDEN_LEAK_PATTERN.search(str(t)), f"leak in {pair['pair_id']}: {t!r}")
            self.assertNotEqual(pair["sha_a"], pair["sha_b"])

    def test_dry_run_estimate_within_budget(self) -> None:
        args = argparse.Namespace(workers=4, max_api_calls=200, opencode_key_file=None, vertex_project=None)
        runner = P6PilotRunner(args)
        est = runner.dry_run_estimate()
        self.assertTrue(est["approval_required"])
        self.assertTrue(est["within_budget"])
        self.assertLessEqual(est["estimated_cost_list_price_total_usd"], 0.20)
        self.assertTrue(est["leak_check"]["passed"])
        if ESTIMATE_JSON.exists():
            saved = json.loads(ESTIMATE_JSON.read_text(encoding="utf-8"))
            self.assertTrue(saved["within_budget"])


if __name__ == "__main__":
    unittest.main()
