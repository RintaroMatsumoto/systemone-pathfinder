# -*- coding: utf-8 -*-
"""Paper 6 Stage 3 ハーネス補助関数のテスト。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from p5_stage3_api import BudgetExceeded  # noqa: E402
from exp_p6_stage3_main import (  # noqa: E402
    P6Budget,
    _parse_letter,
    calibrate_conf_threshold,
    calibrate_youden_threshold,
    newcombe_paired_diff_ci,
)


class TestStage3Helpers(unittest.TestCase):
    def test_youden_and_conf_thresholds(self) -> None:
        y = calibrate_youden_threshold([0.9, 0.8], [0.1, 0.2])
        self.assertTrue(0.2 <= y["threshold"] <= 0.8)
        self.assertEqual(y["tpr"], 1.0)
        self.assertEqual(y["fpr"], 0.0)
        self.assertTrue(y["separable"])
        c = calibrate_conf_threshold([0.4, 0.6], [0.1, 0.2])
        self.assertEqual(c["tpr"], 1.0)
        self.assertEqual(c["specificity"], 1.0)
        self.assertTrue(0.2 < c["threshold"] < 0.4)

    def test_newcombe_and_parse(self) -> None:
        a = [True] * 20
        b = [False] * 20
        ci = newcombe_paired_diff_ci(a, b)
        self.assertEqual(ci["diff"], 1.0)
        self.assertGreater(ci["ci95"][0], 0.5)
        self.assertLessEqual(ci["ci95"][1], 1.0)
        self.assertEqual(_parse_letter('{"answer":"b"}')[0], "B")
        self.assertTrue(_parse_letter('{"answer":"C"}')[1])
        self.assertFalse(_parse_letter("not json")[1])

    def test_budget_cost_cap(self) -> None:
        b = P6Budget(max_api_calls=10, max_cost_usd=0.01)
        b.record({"model": "gemini-3.8-flash", "input_tokens": 100, "output_tokens": 0, "estimated_cost_usd": 0.02})
        with self.assertRaises(BudgetExceeded):
            b.reserve()

    def test_generated_manifest_counts_if_present(self) -> None:
        manifest_p = ROOT / "experiments" / "data" / "p6_main" / "manifest.json"
        if not manifest_p.exists():
            self.skipTest("main media data not generated in this checkout")
        m = json.loads(manifest_p.read_text(encoding="utf-8"))
        self.assertEqual(m["m1"]["test"]["n_frames"], 150)
        self.assertEqual(m["m1"]["test"]["n_qa"], 30)
        self.assertEqual(m["m2"]["test"]["n_clips"], 20)
        self.assertEqual(m["m2"]["test"]["n_qa"], 40)
        self.assertEqual(m["m3"]["counts"]["n_streams"], 24)
        self.assertEqual(m["m4"]["counts"]["boundary1"], 20)
        self.assertEqual(m["m4"]["counts"]["dag_fixtures"], 20)
        leak = json.loads((ROOT / "experiments" / "p6_leak_check_results.json").read_text(encoding="utf-8"))
        self.assertTrue(leak["passed"])
        self.assertEqual(leak["sha256_overlap_count"], 0)
        self.assertEqual(leak["stimulus_leak_violation_count"], 0)


if __name__ == "__main__":
    unittest.main()
